"""Expose plan, history, and feedback tools through an optional stdio MCP adapter over Coach."""

import argparse
import json
import logging
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable, cast

from . import __version__
from .errors import CoachError
from .service import Coach

DB_NAME = "coach.sqlite3"
SERVER_NAME = "algorithm-coach"
PLAN_TOOL = "get_or_create_daily_plan"
HISTORY_TOOL = "get_problem_history"
FEEDBACK_TOOL = "record_feedback"
# These feedback fields form the short per-item summary.
SUMMARY_FIELDS = ("result", "elapsed_minutes", "blocked_on", "assistance", "defer_until", "skip_until")
# The MCP feedback tool accepts only these Coach feedback fields.
FEEDBACK_CHANGE_FIELDS = ("result", "elapsed_minutes", "blocked_on")
# These receipt fields are returned to the client.
RECEIPT_FIELDS = ("submission_id", "attempt_id", "revision", "status", "saved_at", "state_version")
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


def _run_with_coach(db_path: Path, workspace_id: str, tool_name: str,
                    action: Callable[[Coach], dict]) -> dict:
    """Run one tool action on a fresh Coach after the identity check.

    Inputs: The bound database path, the startup workspace_id, a tool name for logs,
    and an action that maps a Coach to tool data.
    Outputs: A success envelope with the action data, or an error envelope.
    Logic: Read the identity on the Coach connection that the action then reuses.
    Map CoachError to its own code and storage failures to storage_error.
    Dependencies: Coach, CoachError, and SQLite errors.
    """
    coach = Coach(db_path)
    try:
        # The identity read opens the connection that every later call reuses.
        actual = coach.get_workspace_identity()["workspace_id"]
        if actual != workspace_id:
            return _workspace_mismatch(workspace_id, actual)
        return _success(action(coach))
    except CoachError as exc:
        return _failure(exc.code, exc.message, exc.details)
    except (OSError, sqlite3.Error):
        LOGGER.exception("Storage failure in %s.", tool_name)
        return _failure("storage_error", "The local database could not be read or written.")
    finally:
        coach.close()


def daily_plan_tool(db_path: Path, workspace_id: str, training_date: object = None,
                    create_if_missing: object = False) -> dict:
    """Read or explicitly create the plan for one training date.

    Inputs: The bound database path, the startup workspace_id, an optional
    YYYY-MM-DD date, and a create flag.
    Outputs: A success envelope with ready, missing, or blocked data, or an error envelope.
    Logic: Validate input, then run on one checked Coach.
    Only an explicit true flag calls ensure_plan. Otherwise get_plan is read-only.
    Dependencies: _run_with_coach and Coach plan operations.
    """
    if training_date is not None and not isinstance(training_date, str):
        return _failure("validation_error", "training_date must be YYYY-MM-DD text or null.")
    if type(create_if_missing) is not bool:
        return _failure("validation_error", "create_if_missing must be a boolean.")

    def action(coach: Coach) -> dict:
        """Read or create the plan on the checked Coach.

        Inputs: A Coach whose identity matched.
        Outputs: ready, missing, or blocked tool data.
        Logic: Treat not_found from get_plan as a missing plan.
        Dependencies: Coach.resolve_training_date, get_plan, and ensure_plan.
        """
        local_date = coach.resolve_training_date(training_date)
        if create_if_missing:
            result = coach.ensure_plan(local_date)
            if result.get("status") == "blocked":
                return _blocked(result)
            return _ready(result, result["created"])
        try:
            plan = coach.get_plan(local_date)
        except CoachError as exc:
            if exc.code != "not_found":
                raise
            return {"status": "missing", "training_date": local_date, "created": False}
        return _ready(plan, False)

    return _run_with_coach(db_path, workspace_id, PLAN_TOOL, action)


def _history_attempt(entry: dict) -> dict:
    """Map one Coach attempt history entry to tool data.

    Inputs: One item of history_for_problem()["attempts"].
    Outputs: Attempt identity, dates, language, current revision, summary, and revisions.
    Logic: Keep every immutable revision with its submission_id, changes, and snapshot.
    Dependencies: The Coach attempt and feedback revision shapes.
    """
    attempt = entry["attempt"]
    revisions = [{
        "revision": item["revision"], "submission_id": item["submission_id"], "kind": item["kind"],
        "changes": item["changes"], "snapshot": item["snapshot"],
        "practice_date": item["practice_date"], "occurred_at": item["occurred_at"],
        "received_at": item["received_at"],
    } for item in entry["revisions"]]
    return {"attempt_id": attempt["id"], "planned_date": attempt["planned_date"],
            "practice_date": attempt["practice_date"], "language": attempt["language"],
            "kind": attempt["kind"], "revision": attempt["revision"],
            "feedback": _feedback_summary(attempt["feedback"]), "revisions": revisions}


def problem_history_tool(db_path: Path, workspace_id: str, problem_id: object) -> dict:
    """Read the practice history of one catalog problem.

    Inputs: The bound database path, the startup workspace_id, and a problem ID.
    Outputs: A success envelope with the problem ID, title, and attempts, or an error envelope.
    Logic: Call Coach.history_for_problem on one checked Coach. Never write.
    Dependencies: _run_with_coach, _history_attempt, and Coach.history_for_problem.
    """
    if not isinstance(problem_id, str):
        return _failure("validation_error", "problem_id must be text.")

    def action(coach: Coach) -> dict:
        """Read and map the problem history.

        Inputs: A Coach whose identity matched.
        Outputs: History tool data.
        Logic: Keep Coach attempt order.
        Dependencies: Coach.history_for_problem.
        """
        history = coach.history_for_problem(problem_id)
        return {"problem_id": history["problem_id"], "title": history["problem"].get("title"),
                "attempts": [_history_attempt(entry) for entry in history["attempts"]]}

    return _run_with_coach(db_path, workspace_id, HISTORY_TOOL, action)


def record_feedback_tool(db_path: Path, workspace_id: str, attempt_id: object, submission_id: object,
                         expected_revision: object, changes: object, kind: object = "progress") -> dict:
    """Record one feedback revision through Coach.submit_feedback.

    Inputs: The bound database path, the startup workspace_id, the target attempt,
    a stable submission ID, the expected revision, field changes, and the kind.
    Outputs: A success envelope with the committed receipt, or an error envelope.
    Logic: Limit changes to the MCP field set, then let Coach validate values,
    check the revision, deduplicate by submission ID, and commit in one transaction.
    Omitted fields stay omitted. An explicit null asks Coach to clear that field.
    Coach rejects a progress null for saved minutes or a completed result.
    Dependencies: _run_with_coach, FEEDBACK_CHANGE_FIELDS, and Coach.submit_feedback.
    """
    if not isinstance(changes, dict):
        return _failure("validation_error", "changes must be an object.")
    unknown = sorted(str(key) for key in changes if key not in FEEDBACK_CHANGE_FIELDS)
    if unknown:
        return _failure("validation_error", "changes accepts only result, elapsed_minutes, and blocked_on.",
                        {"unknown_fields": unknown})

    def action(coach: Coach) -> dict:
        """Submit the feedback and keep the public receipt fields.

        Inputs: A Coach whose identity matched.
        Outputs: The committed receipt fields.
        Logic: A replay returns the original receipt without a new revision.
        Dependencies: Coach.submit_feedback and RECEIPT_FIELDS.
        """
        # Coach validates these values. The casts only satisfy static checks.
        receipt = coach.submit_feedback(cast(str, attempt_id), cast(str, submission_id),
                                        cast(int, expected_revision), changes, cast(str, kind))
        return {key: receipt[key] for key in RECEIPT_FIELDS}

    return _run_with_coach(db_path, workspace_id, FEEDBACK_TOOL, action)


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


def _strict_tool(tool_class: Any, config_dict: Any, fn: Callable[..., Any], name: str,
                 description: str, annotations: Any) -> Any:
    """Build an SDK tool whose arguments reject unknown fields.

    Inputs: The SDK Tool class, pydantic ConfigDict, the handler, its name,
    description, and annotations.
    Outputs: A Tool with a strict argument model and matching inputSchema.
    Logic: The SDK validates calls with arg_model and publishes parameters.
    Replace both with a subclass that forbids extra fields.
    Dependencies: The optional mcp package and pydantic.
    """
    tool = tool_class.from_function(fn, name=name, description=description, annotations=annotations)

    class StrictArguments(tool.fn_metadata.arg_model):
        """Tool arguments. Unknown fields are rejected."""

        model_config = config_dict(extra="forbid")

    tool.fn_metadata.arg_model = StrictArguments
    tool.parameters = StrictArguments.model_json_schema(by_alias=True)
    if tool.parameters.get("additionalProperties") is not False:
        raise RuntimeError(f"The MCP SDK did not apply the strict schema for {name}.")
    return tool


def build_server(db_path: Path, workspace_id: str) -> Any:
    """Create the MCP server and register the plan, history, and feedback tools.

    Inputs: The database path and workspace_id bound at startup.
    Outputs: An MCPServer instance that is not running yet.
    Logic: Import the optional SDK lazily so the base runtime stays dependency-free.
    Tool schemas have no path argument. The path comes only from startup.
    Every argument model forbids unknown fields, so the SDK rejects them before Coach runs.
    Dependencies: The optional mcp package and pydantic, which it installs.
    """
    from typing import Annotated, Literal

    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.tools import Tool
    from mcp.types import ToolAnnotations
    from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr
    from typing_extensions import TypedDict

    class FeedbackChanges(TypedDict, total=False):
        """Feedback field changes. Omit a field to keep it. Send null to ask to clear it.

        Clearing saved minutes or a completed result needs kind=correction.
        """

        __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]
        result: Annotated[Literal["A", "B", "C", "D", "E", "F"] | None, Field(
            description=("A, B, or C completes the attempt. D, E, or F does not. "
                         "Clearing a completed result, or changing it to D, E, or F, "
                         "needs kind=correction."))]
        elapsed_minutes: Annotated[StrictInt | StrictFloat | None, Field(
            description=("Cumulative minutes spent. Clearing or reducing saved minutes "
                         "needs kind=correction."))]
        blocked_on: Annotated[StrictStr | None, Field(description="Where the attempt got stuck.")]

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

    def get_problem_history(
        problem_id: Annotated[StrictStr, Field(description="Catalog problem ID, such as leetcode:1.")],
    ) -> dict[str, Any]:
        """Run the history tool for one MCP call.

        Inputs: A problem ID from the client.
        Outputs: The tool result envelope.
        Logic: Delegate to problem_history_tool with the startup path and identity.
        Dependencies: problem_history_tool.
        """
        return problem_history_tool(db_path, workspace_id, problem_id)

    def record_feedback(
        attempt_id: Annotated[StrictStr, Field(description="Attempt ID from a plan item.")],
        submission_id: Annotated[StrictStr, Field(
            description="Stable client-chosen ID. Reuse it with the same content to retry safely.")],
        expected_revision: Annotated[StrictInt, Field(
            description="The attempt revision the client last read.")],
        changes: Annotated[FeedbackChanges, Field(
            description=("Fields to change. Omitted fields keep their saved value. Null asks to "
                         "clear a field. Clearing saved elapsed_minutes or a completed result "
                         "needs kind=correction."))],
        kind: Annotated[Literal["progress", "correction"], Field(
            description=("progress adds to the report and cannot undo saved minutes or a "
                         "completed result. correction fixes a wrong report."))] = "progress",
    ) -> dict[str, Any]:
        """Run the feedback tool for one MCP call.

        Inputs: Target attempt, submission ID, expected revision, changes, and kind.
        Outputs: The tool result envelope.
        Logic: Pass only the fields the client sent, so null and omission stay distinct.
        Dependencies: record_feedback_tool.
        """
        return record_feedback_tool(db_path, workspace_id, attempt_id, submission_id,
                                    expected_revision, dict(changes), kind)

    tools = [
        _strict_tool(Tool, ConfigDict, get_or_create_daily_plan, PLAN_TOOL, (
            "Return the daily training plan for a date. Status is ready, missing, or blocked. "
            "By default this only reads. Set create_if_missing to true to publish a missing plan. "
            "An omitted date uses today in the workspace timezone."),
            ToolAnnotations(read_only_hint=False, destructive_hint=False,
                            idempotent_hint=True, open_world_hint=False)),
        _strict_tool(Tool, ConfigDict, get_problem_history, HISTORY_TOOL, (
            "Return every practice attempt of one problem with its feedback revisions. "
            "Each revision keeps its submission_id, so a client can confirm a write "
            "whose receipt was lost."),
            ToolAnnotations(read_only_hint=True, destructive_hint=False,
                            idempotent_hint=True, open_world_hint=False)),
        _strict_tool(Tool, ConfigDict, record_feedback, FEEDBACK_TOOL, (
            "Save self-reported feedback for one attempt. expected_revision must match the "
            "current revision. Retrying with the same submission_id and content returns "
            "the original receipt without a second write. Omitted change fields keep their "
            "saved value. Null asks to clear a field. Use kind=correction to clear saved "
            "elapsed_minutes or to clear or un-complete a completed result."),
            ToolAnnotations(read_only_hint=False, destructive_hint=False,
                            idempotent_hint=True, open_world_hint=False)),
    ]
    return MCPServer(
        name=SERVER_NAME, version=__version__, tools=tools,
        instructions="Read the saved daily algorithm training plan and problem history. "
                     "Create a plan only when the user asks for one. Record feedback only "
                     "from the user's own report, with a stable submission_id.")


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
