"""Read one problem's practice history through the Coach stdio MCP server, without a model.

The client starts `python -m algorithm_coach.mcp_server` with the current
interpreter, opens one MCP session, and calls get_problem_history once.
It needs only the optional `mcp` extra.

stdout carries only the JSON success result. stderr carries diagnostics.
Exit codes: 0 success, 2 client or server startup failure, 3 MCP tool error,
4 service result with ok=false.
"""

import argparse
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, TextIO

ROOT = Path(__file__).resolve().parents[2]
try:
    import algorithm_coach
except ImportError:
    # Fall back to the source checkout when the package is not installed.
    sys.path.insert(0, str(ROOT / "src"))
    import algorithm_coach

HISTORY_TOOL = "get_problem_history"
EXIT_OK = 0
EXIT_CLIENT = 2
EXIT_TOOL_ERROR = 3
EXIT_SERVICE_ERROR = 4
TIMEOUT_SECONDS = 60


def server_parameters(data_dir: Path) -> Any:
    """Describe the server child process for the MCP stdio client.

    Inputs: The absolute workspace data directory.
    Outputs: StdioServerParameters for the current Python interpreter.
    Logic: Pass only PYTHONPATH, so the child imports the same package as this client.
    The MCP SDK adds its small safe base environment.
    Dependencies: The optional mcp package, sys.executable, and algorithm_coach.
    """
    from mcp import StdioServerParameters

    package_root = str(Path(algorithm_coach.__file__).resolve().parents[1])
    return StdioServerParameters(command=sys.executable,
                                 args=["-m", "algorithm_coach.mcp_server", "--data-dir", str(data_dir)],
                                 env={"PYTHONPATH": package_root})


async def call_history(data_dir: Path, problem_id: str, errlog: TextIO) -> Any:
    """Start the server, initialize one MCP session, and call the history tool.

    Inputs: The data directory, the problem ID, and a text file for server stderr.
    Outputs: The CallToolResult from the server.
    Logic: The server process ends when the session closes.
    Dependencies: The optional mcp client, server_parameters, and HISTORY_TOOL.
    """
    from mcp.client.session import ClientSession
    from mcp.client.stdio import stdio_client

    async with stdio_client(server_parameters(data_dir), errlog=errlog) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(HISTORY_TOOL, {"problem_id": problem_id})


def summarize_history(data: dict, snapshots: bool = False) -> dict:
    """Reduce history tool data to fields a person or script can check.

    Inputs: The data of a successful history envelope, and whether to keep snapshots.
    Outputs: Problem ID, title, and each attempt with its current revision and revisions.
    Logic: Read result and elapsed_minutes from each revision snapshot. Keep every
    revision in server order. Add the full snapshot only when asked.
    Dependencies: The get_problem_history data shape.
    """
    attempts = []
    for attempt in data["attempts"]:
        revisions = []
        for entry in attempt["revisions"]:
            row = {"revision": entry["revision"], "submission_id": entry["submission_id"],
                   "kind": entry["kind"], "result": entry["snapshot"].get("result"),
                   "elapsed_minutes": entry["snapshot"].get("elapsed_minutes"),
                   "practice_date": entry["practice_date"], "occurred_at": entry["occurred_at"]}
            if snapshots:
                row["snapshot"] = entry["snapshot"]
            revisions.append(row)
        attempts.append({"attempt_id": attempt["attempt_id"], "revision": attempt["revision"],
                         "planned_date": attempt["planned_date"], "practice_date": attempt["practice_date"],
                         "feedback": attempt["feedback"], "revisions": revisions})
    return {"ok": True, "problem_id": data["problem_id"], "title": data["title"], "attempts": attempts}


def interpret(result: Any, snapshots: bool = False) -> tuple[int, dict]:
    """Classify one tool result and build the output object.

    Inputs: A CallToolResult and the snapshot flag.
    Outputs: An exit code and the object to print. Only code 0 goes to stdout.
    Logic: isError is an MCP tool error. A missing envelope is also a tool error.
    ok=false is a service error with its code, message, and details.
    Dependencies: summarize_history and the exit code constants.
    """
    texts = [part.text for part in result.content if getattr(part, "type", None) == "text"]
    if result.is_error:
        return EXIT_TOOL_ERROR, {"ok": False, "source": "mcp_tool_error", "message": "\n".join(texts)}
    envelope = result.structured_content
    if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
        return EXIT_TOOL_ERROR, {"ok": False, "source": "mcp_tool_error",
                                 "message": "The tool result has no Coach envelope."}
    if not envelope["ok"]:
        return EXIT_SERVICE_ERROR, {"ok": False, "source": "service", "error": envelope["error"]}
    return EXIT_OK, summarize_history(envelope["data"], snapshots)


def server_error(log_text: str) -> dict | None:
    """Find the JSON startup error that the server wrote to stderr.

    Inputs: The captured server stderr text.
    Outputs: The error object, or None when no such line exists.
    Logic: The server prints one {"ok": false, "error": ...} line before it exits.
    Dependencies: json.
    """
    for line in reversed(log_text.splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("ok") is False and isinstance(value.get("error"), dict):
            return value["error"]
    return None


def _parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Inputs: None.
    Outputs: A parser for the data directory, problem ID, and snapshot flag.
    Logic: The data directory becomes an absolute path before the server starts.
    Dependencies: argparse.
    """
    parser = argparse.ArgumentParser(description="Read problem history through the Coach MCP server.")
    parser.add_argument("--data-dir", required=True, help="Initialized workspace directory.")
    parser.add_argument("--problem-id", required=True, help="Catalog problem ID, such as leetcode:1.")
    parser.add_argument("--snapshots", action="store_true", help="Include each full feedback snapshot.")
    return parser


def _emit_error(payload: dict) -> None:
    """Print one diagnostic object on stderr.

    Inputs: A JSON-ready error object.
    Outputs: None.
    Logic: Keep stdout for success results only.
    Dependencies: json and sys.stderr.
    """
    print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    """Query the history once and print the result.

    Inputs: Optional argument strings.
    Outputs: A process exit code.
    Logic: Capture server stderr. On a client or startup failure, report the server's
    own error when it printed one, or the time limit after a timeout. Otherwise
    classify the tool result.
    Dependencies: _parser, call_history, interpret, server_error, and _emit_error.
    """
    args = _parser().parse_args(argv)
    try:
        import mcp  # noqa: F401
    except ImportError:
        _emit_error({"ok": False, "source": "client",
                     "message": "Install the optional MCP extra: pip install 'ai-algorithm-coach[mcp]'."})
        return EXIT_CLIENT
    data_dir = Path(args.data_dir).expanduser().resolve()
    with tempfile.TemporaryFile("w+", encoding="utf-8") as errlog:
        try:
            result = asyncio.run(asyncio.wait_for(call_history(data_dir, args.problem_id, errlog),
                                                  TIMEOUT_SECONDS))
        except Exception as exc:
            errlog.seek(0)
            startup = server_error(errlog.read())
            if startup is not None:
                _emit_error({"ok": False, "source": "server_startup", "error": startup})
            elif isinstance(exc, TimeoutError):
                _emit_error({"ok": False, "source": "client",
                             "message": f"The MCP session did not finish within {TIMEOUT_SECONDS} seconds."})
            else:
                _emit_error({"ok": False, "source": "client",
                             "message": f"The MCP session failed: {type(exc).__name__}: {exc}"})
            return EXIT_CLIENT
    code, payload = interpret(result, args.snapshots)
    if code == EXIT_OK:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _emit_error(payload)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
