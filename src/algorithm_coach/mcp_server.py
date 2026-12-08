"""Expose the daily plan through an optional stdio MCP adapter over the shared Coach."""

import argparse
import json
import logging
from pathlib import Path
import sqlite3
import sys
from typing import Any

from . import __version__
from .errors import CoachError
from .service import Coach

DB_NAME = "coach.sqlite3"
SERVER_NAME = "algorithm-coach"
PLAN_TOOL = "get_or_create_daily_plan"
# These feedback fields form the short per-item summary.
SUMMARY_FIELDS = ("result", "elapsed_minutes", "assistance", "defer_until", "skip_until")
LOGGER = logging.getLogger("algorithm_coach.mcp")


def _success(data: dict) -> dict:
    """Wrap a tool result in the shared success envelope.

    Inputs: A JSON-ready data object.
    Outputs: The {"ok": true, "data": ...} envelope.
    Logic: Keep one result shape for every tool.
    Dependencies: None.
    """
    return {"ok": True, "data": data}


def _failure(code: str, message: str, details: Any = None) -> dict:
    """Wrap an expected business error in the shared failure envelope.

    Inputs: A stable code, a safe message, and optional details.
    Outputs: The {"ok": false, "error": ...} envelope.
    Logic: Mirror CoachError.as_dict so clients see one error shape.
    Dependencies: None.
    """
    return {"ok": False, "error": {"code": code, "message": message, "details": details}}


def _feedback_summary(feedback: dict | None) -> dict | None:
    """Reduce the current feedback snapshot to a short summary.

    Inputs: The effective feedback snapshot, or None when unanswered.
    Outputs: Non-empty summary fields, or None when no feedback exists.
    Logic: Keep only answered summary fields so None stays distinct from false.
    Dependencies: SUMMARY_FIELDS.
    """
    if feedback is None:
        return None
    return {key: feedback[key] for key in SUMMARY_FIELDS if feedback.get(key) is not None}


def _ready(plan: dict, created: bool) -> dict:
    """Map a saved Coach plan to the ready tool data.

    Inputs: A plan from Coach.get_plan or Coach.ensure_plan, and the created flag.
    Outputs: Plan identity, items, and current policy conflict hints.
    Logic: Copy stored values without reselecting or rewriting the frozen plan.
    Dependencies: The Coach plan shape.
    """
    items = [{
        "position": item["position"],
        "problem_id": item["problem"]["id"],
        "title": item["problem"]["title"],
        "attempt_id": item["attempt_id"],
        "revision": item["attempt"]["revision"],
        "reason": item["reason"],
        "feedback": _feedback_summary(item["attempt"]["feedback"]),
    } for item in plan["items"]]
    return {"status": "ready", "plan_id": plan["id"], "training_date": plan["training_date"],
            "created": created, "items": items,
            "current_policy_match": plan["current_policy_match"],
            "current_policy_conflicts": plan["current_policy_conflicts"]}


def _blocked(result: dict) -> dict:
    """Map a blocked Coach publication result to tool data.

    Inputs: The blocked result from Coach.ensure_plan.
    Outputs: The date, the Coach reason, and its diagnostics.
    Logic: Preserve the Coach reason instead of inventing a new one.
    Dependencies: The Coach blocked result shape.
    """
    diagnostics = result["diagnostics"]
    return {"status": "blocked", "training_date": result["training_date"], "created": False,
            "reason": diagnostics["reason"], "diagnostics": diagnostics}


def _workspace_mismatch(expected: str, actual: str) -> dict:
    """Build the error for a store whose identity changed after startup.

    Inputs: The startup workspace_id and the one read in this call.
    Outputs: A workspace_mismatch failure envelope.
    Logic: Tell the caller to confirm the data directory and restart.
    Dependencies: _failure.
    """
    return _failure("workspace_mismatch",
                    "The database at the bound data directory belongs to another workspace. "
                    "Confirm the data directory, then restart the MCP server.",
                    {"expected_workspace_id": expected, "actual_workspace_id": actual})


def daily_plan_tool(db_path: Path, workspace_id: str, training_date: object = None,
                    create_if_missing: object = False) -> dict:
    """Read or explicitly create the plan for one training date.

    Inputs: The bound database path, the startup workspace_id, an optional
    YYYY-MM-DD date, and a create flag.
    Outputs: A success envelope with ready, missing, or blocked data, or an error envelope.
    Logic: Validate input, then create, use, and close one Coach in this call.
    Check the workspace identity on that Coach connection before any plan access.
    Only an explicit true flag calls ensure_plan. Otherwise get_plan is read-only.
    Dependencies: Coach, CoachError, and SQLite errors.
    """
    if training_date is not None and not isinstance(training_date, str):
        return _failure("validation_error", "training_date must be YYYY-MM-DD text or null.")
    if type(create_if_missing) is not bool:
        return _failure("validation_error", "create_if_missing must be a boolean.")
    coach = Coach(db_path)
    try:
        # The identity read opens the connection that every later call reuses.
        actual = coach.get_workspace_identity()["workspace_id"]
        if actual != workspace_id:
            return _workspace_mismatch(workspace_id, actual)
        local_date = coach.resolve_training_date(training_date)
        if create_if_missing:
            result = coach.ensure_plan(local_date)
            if result.get("status") == "blocked":
                return _success(_blocked(result))
            return _success(_ready(result, result["created"]))
        try:
            plan = coach.get_plan(local_date)
        except CoachError as exc:
            if exc.code != "not_found":
                raise
            return _success({"status": "missing", "training_date": local_date, "created": False})
        return _success(_ready(plan, False))
    except CoachError as exc:
        return _failure(exc.code, exc.message, exc.details)
    except (OSError, sqlite3.Error):
        LOGGER.exception("Storage failure in %s.", PLAN_TOOL)
        return _failure("storage_error", "The local database could not be read or written.")
    finally:
        coach.close()


def check_workspace(data_dir: Path) -> dict:
    """Verify that the data directory holds an initialized current-schema store.

    Inputs: The data directory from the startup arguments.
    Outputs: The saved workspace identity.
    Logic: Open through Coach, read identity and configuration, then close.
    Never create files. Report an uninitialized workspace with a clear hint.
    Dependencies: Coach, storage schema checks, and CoachError.
    """
    if not data_dir.is_absolute():
        raise CoachError("validation_error", "The data directory must be an absolute path.")
    coach = Coach(data_dir / DB_NAME)
    try:
        identity = coach.get_workspace_identity()
        coach.get_config()
    except CoachError as exc:
        if exc.code == "not_initialized":
            raise CoachError("not_initialized",
                             "No initialized coach database exists in the data directory. "
                             "Run `algorithm-coach --data-dir <dir> init` first.",
                             {"data_dir": str(data_dir)}) from exc
        raise
    finally:
        coach.close()
    return identity


def build_server(db_path: Path, workspace_id: str) -> Any:
    """Create the MCP server and register the plan tool.

    Inputs: The database path and workspace_id bound at startup.
    Outputs: An MCPServer instance that is not running yet.
    Logic: Import the optional SDK lazily so the base runtime stays dependency-free.
    The tool schema has no path argument. The path comes only from startup.
    The argument model forbids unknown fields, so the SDK rejects them before Coach runs.
    Dependencies: The optional mcp package and pydantic, which it installs.
    """
    from typing import Annotated

    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.tools import Tool
    from mcp.types import ToolAnnotations
    from pydantic import ConfigDict, Field, StrictBool

    def get_or_create_daily_plan(
        training_date: Annotated[str | None, Field(
            description="Training date as YYYY-MM-DD. Omit to use today in the workspace timezone.")] = None,
        create_if_missing: Annotated[StrictBool, Field(
            description="Create and freeze the plan when none exists. Defaults to false.")] = False,
    ) -> dict[str, Any]:
        """Run the plan tool for one MCP call.

        Inputs: An optional training date and the create flag from the client.
        Outputs: The tool result envelope.
        Logic: Delegate to daily_plan_tool with the startup path and identity.
        Dependencies: daily_plan_tool. The SDK runs this sync body in one worker thread.
        """
        return daily_plan_tool(db_path, workspace_id, training_date, create_if_missing)

    tool = Tool.from_function(
        get_or_create_daily_plan, name=PLAN_TOOL,
        description=(
            "Return the daily training plan for a date. Status is ready, missing, or blocked. "
            "By default this only reads. Set create_if_missing to true to publish a missing plan. "
            "An omitted date uses today in the workspace timezone."),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                    idempotentHint=True, openWorldHint=False))

    class StrictPlanArguments(tool.fn_metadata.arg_model):
        """Plan tool arguments. Unknown fields are rejected."""

        model_config = ConfigDict(extra="forbid")

    # The SDK validates calls with arg_model and publishes parameters as inputSchema.
    tool.fn_metadata.arg_model = StrictPlanArguments
    tool.parameters = StrictPlanArguments.model_json_schema(by_alias=True)
    if tool.parameters.get("additionalProperties") is not False:
        raise RuntimeError("The MCP SDK did not apply the strict plan argument schema.")
    return MCPServer(
        name=SERVER_NAME, version=__version__, tools=[tool],
        instructions="Read the saved daily algorithm training plan. "
                     "Create it only when the user asks for a new plan.")


def _parser() -> argparse.ArgumentParser:
    """Build the startup argument parser.

    Inputs: None.
    Outputs: A parser that requires the data directory.
    Logic: Bind the store once at startup. Tools never accept paths.
    Dependencies: argparse.
    """
    parser = argparse.ArgumentParser(prog="python -m algorithm_coach.mcp_server",
                                     description="Serve the algorithm coach over stdio MCP.")
    parser.add_argument("--data-dir", required=True, help="Absolute path of an initialized workspace.")
    return parser


def _startup_error(error: dict) -> int:
    """Report a startup failure on stderr.

    Inputs: An error object with code, message, and details.
    Outputs: Exit code 2.
    Logic: Keep stdout free for the MCP protocol.
    Dependencies: json and stderr.
    """
    print(json.dumps({"ok": False, "error": error}, ensure_ascii=False), file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    """Check the workspace and serve MCP over stdio until the client disconnects.

    Inputs: Optional argument strings. None reads the process arguments.
    Outputs: Exit code 0 after a clean shutdown or 2 on a startup failure.
    Logic: Send logs to stderr, verify the store, then run the stdio transport.
    Dependencies: argparse, logging, check_workspace, and build_server.
    """
    args = _parser().parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    data_dir = Path(args.data_dir).expanduser()
    try:
        identity = check_workspace(data_dir)
    except CoachError as exc:
        return _startup_error(exc.as_dict())
    except (OSError, sqlite3.Error):
        return _startup_error({"code": "storage_error",
                               "message": "The local database could not be opened safely.", "details": None})
    try:
        server = build_server(data_dir / DB_NAME, identity["workspace_id"])
    except ImportError:
        return _startup_error({"code": "missing_dependency",
                               "message": "Install the optional MCP extra: pip install 'ai-algorithm-coach[mcp]'.",
                               "details": None})
    LOGGER.info("Serving workspace %s over stdio.", identity["workspace_id"])
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
