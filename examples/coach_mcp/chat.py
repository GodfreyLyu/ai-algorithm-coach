"""Run a terminal chat host that drives the algorithm coach stdio MCP server with Pydantic AI.

The host keeps model credentials and multi-turn messages in its own memory.
It hides submission_id from the model, fills it in before each send, and
confirms lost receipts and storage errors from problem history. Feedback calls
run one at a time. The MCP wire schema is unchanged.
"""

import argparse
import asyncio
import contextlib
import copy
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import sys
from typing import Any, AsyncIterator, Callable, Mapping
import uuid

ROOT = Path(__file__).resolve().parents[2]
try:
    import algorithm_coach
except ImportError:
    # Fall back to the source checkout when the package is not installed.
    sys.path.insert(0, str(ROOT / "src"))
    import algorithm_coach

from algorithm_coach.mcp_server import FEEDBACK_TOOL, HISTORY_TOOL, PLAN_TOOL
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.mcp import MCPToolset, StdioTransport
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset

MODEL_ENV = "ALGORITHM_COACH_MODEL"
DEFAULT_SKILL = ROOT / "skills" / "algorithm-coach-mcp" / "SKILL.md"
HIDDEN_FIELD = "submission_id"
Report = Callable[[str], None]


@dataclass(frozen=True)
class Skill:
    """A Skill file loaded at host startup."""

    name: str
    path: Path
    body: str


def load_skill(path: Path) -> Skill:
    """Read a Skill file and split its YAML frontmatter from its body.

    Inputs: The path of a SKILL.md file.
    Outputs: The Skill name, path, and Markdown body.
    Logic: Require the frontmatter markers and a name line. Use the body as instructions.
    Dependencies: pathlib.
    """
    text = path.read_text(encoding="utf-8")
    end = text.find("\n---\n", 4)
    if not text.startswith("---\n") or end < 0:
        raise ValueError(f"{path} has no YAML frontmatter.")
    names = [line.split(":", 1)[1].strip() for line in text[4:end].splitlines() if line.startswith("name:")]
    if len(names) != 1 or not names[0]:
        raise ValueError(f"{path} needs one name in its frontmatter.")
    return Skill(names[0], path, text[end + 5:].strip())


def resolve_model(cli_value: str | None, environ: Mapping[str, str]) -> str | None:
    """Pick the model name from the command line or the environment.

    Inputs: The --model value and an environment mapping.
    Outputs: A Pydantic AI model name, or None when neither is set.
    Logic: The command line wins over ALGORITHM_COACH_MODEL.
    Dependencies: MODEL_ENV.
    """
    return cli_value or environ.get(MODEL_ENV) or None


def server_transport(data_dir: Path, log_file: Any = None) -> StdioTransport:
    """Build the stdio transport that starts the existing MCP server.

    Inputs: The workspace data directory and an optional server log target.
    Outputs: A StdioTransport for the current Python interpreter.
    Logic: Pass only PYTHONPATH as extra environment. The MCP SDK adds a small safe
    base set, so model credentials stay in the host. Stop the child on exit.
    Dependencies: sys.executable, the algorithm_coach package path, and StdioTransport.
    """
    package_root = str(Path(algorithm_coach.__file__).resolve().parents[1])
    return StdioTransport(command=sys.executable,
                          args=["-m", "algorithm_coach.mcp_server", "--data-dir", str(data_dir)],
                          env={"PYTHONPATH": package_root}, keep_alive=False, log_file=log_file)


def _normalize(value: Any) -> Any:
    """Normalize a JSON value so equal numbers compare equal.

    Inputs: A JSON-ready value.
    Outputs: The same value with whole floats turned into ints.
    Logic: Recurse into dicts and lists. Keep None, so null stays distinct from omission.
    Dependencies: None.
    """
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def canonical_changes(changes: Any) -> str:
    """Encode feedback changes as a stable key.

    Inputs: The changes object from a feedback request.
    Outputs: Sorted compact JSON text.
    Logic: An omitted field is absent. A null field appears as null.
    Dependencies: json and _normalize.
    """
    return json.dumps(_normalize(changes), sort_keys=True, separators=(",", ":"))


def write_key(request: Mapping[str, Any]) -> tuple:
    """Build the same-turn deduplication key of one feedback request.

    Inputs: A request with attempt_id, expected_revision, kind, and changes.
    Outputs: A hashable key.
    Logic: Two requests share an ID only when all four parts match.
    Dependencies: canonical_changes.
    """
    return (request["attempt_id"], request["expected_revision"], request["kind"],
            canonical_changes(request["changes"]))


def hide_submission_id(schema: dict) -> dict:
    """Remove submission_id from the model-facing feedback schema.

    Inputs: The record_feedback input schema from the MCP server.
    Outputs: A copy without the submission_id property or requirement.
    Logic: Fail loudly if the server contract no longer has the field.
    Dependencies: copy and HIDDEN_FIELD.
    """
    hidden = copy.deepcopy(schema)
    if HIDDEN_FIELD not in hidden.get("properties", {}):
        raise RuntimeError("The record_feedback schema has no submission_id field.")
    del hidden["properties"][HIDDEN_FIELD]
    hidden["required"] = [name for name in hidden.get("required", []) if name != HIDDEN_FIELD]
    return hidden


@dataclass
class WriteRecord:
    """One host-owned feedback request and its stable submission ID."""

    submission_id: str
    request: dict


@dataclass
class FeedbackLedger:
    """In-memory host state for feedback writes. Nothing here is persisted."""

    turn: int = 0
    writes: dict = field(default_factory=dict)
    conflicts: set = field(default_factory=set)
    problems: dict = field(default_factory=dict)
    sent: list = field(default_factory=list)

    def start_turn(self) -> None:
        """Begin a new user turn.

        Inputs: None.
        Outputs: None.
        Logic: Forget same-turn IDs and conflict holds. Keep known problem IDs and the send log.
        Dependencies: None.
        """
        self.turn += 1
        self.writes.clear()
        self.conflicts.clear()

    def record_for(self, request: dict) -> tuple[WriteRecord, bool]:
        """Return the write record for a request in this turn.

        Inputs: A feedback request without submission_id.
        Outputs: The record with the full wire request, and whether it was reused.
        Logic: Reuse the ID and the original full request for the same key.
        Otherwise create a new ID before anything is sent.
        Dependencies: write_key and uuid.
        """
        key = write_key(request)
        record = self.writes.get(key)
        if record is not None:
            return record, True
        submission_id = f"chat-{uuid.uuid4().hex}"
        record = WriteRecord(submission_id, {**copy.deepcopy(request), HIDDEN_FIELD: submission_id})
        self.writes[key] = record
        return record, False


def _failure(code: str, message: str, details: Any = None) -> dict:
    """Build a host-side failure envelope in the server shape.

    Inputs: A code, a message, and optional details.
    Outputs: The {"ok": false, "error": ...} envelope.
    Logic: Keep one error shape for server and host errors.
    Dependencies: None.
    """
    return {"ok": False, "error": {"code": code, "message": message, "details": details}}


def _compact(value: Any) -> str:
    """Encode a value as short JSON for terminal output.

    Inputs: A JSON-ready value.
    Outputs: Compact JSON text.
    Logic: Keep non-ASCII text readable.
    Dependencies: json.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def summarize(name: str, result: Any) -> list[str]:
    """Reduce one tool result to the lines shown in the terminal.

    Inputs: A tool name and its result envelope.
    Outputs: Display lines. Errors and unconfirmed writes have distinct tags.
    Logic: Show plan items with problem_id, history per attempt, and receipt fields.
    Dependencies: _compact.
    """
    if not isinstance(result, dict) or "ok" not in result:
        return [f"<- {name} [unexpected result]"]
    if not result["ok"]:
        error = result["error"]
        tag = "UNCONFIRMED" if error["code"] == "result_unconfirmed" else f"ERROR {error['code']}"
        lines = [f"<- {name} [{tag}] {error['message']}"]
        details = error.get("details") or {}
        if error["code"] == "result_unconfirmed":
            lines.append(f"   attempt_id={details.get('attempt_id')} "
                         f"submission_id={details.get('submission_id')} reason={details.get('reason')}")
        elif error["code"] == "revision_conflict":
            lines.append(f"   current_revision={details.get('current_revision')}")
        return lines
    data = result["data"]
    if name == PLAN_TOOL:
        if data["status"] != "ready":
            return [f"<- {name} [{data['status']}] date={data['training_date']} {data.get('reason', '')}".rstrip()]
        lines = [f"<- {name} [ready] date={data['training_date']} plan_id={data['plan_id']} "
                 f"created={data['created']}"]
        lines += [f"   #{item['position']} {item['problem_id']} {item['title']} "
                  f"attempt_id={item['attempt_id']} revision={item['revision']} "
                  f"feedback={_compact(item['feedback'])}" for item in data["items"]]
        return lines
    if name == HISTORY_TOOL:
        lines = [f"<- {name} problem_id={data['problem_id']} attempts={len(data['attempts'])}"]
        for attempt in data["attempts"]:
            ids = [entry["submission_id"] for entry in attempt["revisions"]]
            lines.append(f"   attempt_id={attempt['attempt_id']} revision={attempt['revision']} "
                         f"feedback={_compact(attempt['feedback'])} submission_ids={_compact(ids)}")
        return lines
    if name == FEEDBACK_TOOL:
        via = " via history" if data.get("confirmed_by") == "history" else ""
        return [f"<- {name} [{data['status']}{via}] attempt_id={data['attempt_id']} "
                f"revision={data['revision']} submission_id={data['submission_id']}"]
    return [f"<- {name} [ok]"]


@dataclass
class GuardedCoachToolset(WrapperToolset):
    """Wrap the MCP toolset with host-owned submission IDs and write checks."""

    ledger: FeedbackLedger = field(default_factory=FeedbackLedger)
    report: Report = print

    def _show(self, lines: list[str]) -> None:
        """Send display lines to the reporter.

        Inputs: Lines from summarize or a call trace.
        Outputs: None.
        Logic: Report each line in order.
        Dependencies: The report callable.
        """
        for line in lines:
            self.report(line)

    async def get_tools(self, ctx: Any) -> dict[str, ToolsetTool]:
        """List the MCP tools with submission_id hidden from the model.

        Inputs: The run context.
        Outputs: Tools keyed by name.
        Logic: Replace only the model-facing schema of record_feedback. The server
        schema and the wire call keep the field. Mark record_feedback sequential,
        so calls from one model response run one at a time in their order.
        Dependencies: hide_submission_id and dataclasses.replace.
        """
        tools = dict(await self.wrapped.get_tools(ctx))
        tool = tools.get(FEEDBACK_TOOL)
        if tool is not None:
            schema = hide_submission_id(tool.tool_def.parameters_json_schema)
            tools[FEEDBACK_TOOL] = replace(tool, tool_def=replace(
                tool.tool_def, parameters_json_schema=schema, sequential=True))
        return tools

    def _learn(self, name: str, result: Any) -> None:
        """Remember which problem each seen attempt belongs to.

        Inputs: A tool name and its result envelope.
        Outputs: None.
        Logic: Plan and history results map attempt_id to problem_id for later checks.
        Dependencies: The ledger.
        """
        if not isinstance(result, dict) or not result.get("ok"):
            return
        data = result["data"]
        if name == PLAN_TOOL and data.get("status") == "ready":
            for item in data["items"]:
                self.ledger.problems[item["attempt_id"]] = item["problem_id"]
        elif name == HISTORY_TOOL:
            for attempt in data["attempts"]:
                self.ledger.problems[attempt["attempt_id"]] = data["problem_id"]

    async def call_tool(self, name: str, tool_args: dict[str, Any], ctx: Any, tool: ToolsetTool) -> Any:
        """Run one model tool call through the host checks.

        Inputs: The tool name, model arguments, run context, and tool.
        Outputs: The result envelope returned to the model.
        Logic: Route feedback writes to _record_feedback. Pass reads through and trace them.
        Dependencies: _record_feedback, _learn, and summarize.
        """
        if name == FEEDBACK_TOOL:
            return await self._record_feedback(tool_args, ctx, tool)
        self.report(f"-> {name} {_compact(tool_args)}")
        try:
            result = await self.wrapped.call_tool(name, tool_args, ctx, tool)
        except Exception as exc:
            self.report(f"<- {name} [ERROR {type(exc).__name__}] {exc}")
            raise
        self._learn(name, result)
        self._show(summarize(name, result))
        return result

    async def _read_history(self, attempt_id: str, ctx: Any) -> tuple[dict | None, str | None]:
        """Read the history of the problem that owns one attempt.

        Inputs: An attempt ID and the run context.
        Outputs: The history data, or None with a reason.
        Logic: Use the problem ID learned from earlier results. Any read failure is a reason.
        Dependencies: The wrapped toolset, _learn, and summarize.
        """
        problem_id = self.ledger.problems.get(attempt_id)
        if problem_id is None:
            return None, "the host has not seen the problem of this attempt"
        arguments = {"problem_id": problem_id}
        self.report(f"-> {HISTORY_TOOL} {_compact(arguments)} (host check)")
        try:
            tools = await self.wrapped.get_tools(ctx)
            result = await self.wrapped.call_tool(HISTORY_TOOL, arguments, ctx, tools[HISTORY_TOOL])
        except Exception as exc:
            self.report(f"<- {HISTORY_TOOL} [ERROR {type(exc).__name__}]")
            return None, f"history read failed: {type(exc).__name__}"
        self._show(summarize(HISTORY_TOOL, result))
        if not isinstance(result, dict) or not result.get("ok"):
            return None, "history read returned an error"
        self._learn(HISTORY_TOOL, result)
        return result["data"], None

    async def _confirm(self, record: WriteRecord, ctx: Any, cause: str) -> dict:
        """Confirm a write whose receipt was lost, using this submission ID only.

        Inputs: The write record, the run context, and the failure cause. The cause
        is a transport failure or a storage_error that may follow a commit.
        Outputs: A success envelope confirmed by history, or result_unconfirmed.
        Logic: Match the submission ID, kind, changes, and next revision. Do not resend.
        Dependencies: _read_history and canonical_changes.
        """
        request = record.request
        self.report(f"<- {FEEDBACK_TOOL} [receipt lost] {cause}; checking history")
        history, reason = await self._read_history(request["attempt_id"], ctx)
        if history is not None:
            attempts = [item for item in history["attempts"] if item["attempt_id"] == request["attempt_id"]]
            matches = [entry for attempt in attempts for entry in attempt["revisions"]
                       if entry["submission_id"] == record.submission_id]
            reason = "no history revision has this submission_id"
            if matches:
                entry = matches[0]
                if (entry["kind"] == request["kind"]
                        and canonical_changes(entry["changes"]) == canonical_changes(request["changes"])
                        and entry["revision"] == request["expected_revision"] + 1):
                    result = {"ok": True, "data": {
                        "submission_id": record.submission_id, "attempt_id": request["attempt_id"],
                        "revision": entry["revision"], "status": "applied",
                        "saved_at": entry["received_at"], "confirmed_by": "history"}}
                    self._show(summarize(FEEDBACK_TOOL, result))
                    return result
                reason = "the history entry does not match this request"
        result = _failure("result_unconfirmed",
                          "The write outcome is unknown. Do not tell the user it was saved.",
                          {"submission_id": record.submission_id, "attempt_id": request["attempt_id"],
                           "reason": reason})
        self._show(summarize(FEEDBACK_TOOL, result))
        return result

    async def _record_feedback(self, tool_args: dict[str, Any], ctx: Any, tool: ToolsetTool) -> Any:
        """Send one feedback write with a host-owned submission ID.

        Inputs: Model arguments without submission_id, the run context, and the tool.
        Outputs: The receipt envelope, a confirmed or unconfirmed result, or an error envelope.
        Logic: Reject a non-integer expected_revision before any ID or send. The tool
        is sequential, so the SDK runs calls from one response in order, and a conflict
        is handled before the next call checks it. Block writes to an attempt with a
        conflict in this turn. Reuse the same ID and full request for the same key in
        this turn. On a transport failure or a storage_error, check history. Other
        server errors keep their own code. On revision_conflict, re-read and keep the
        old expected_revision.
        Dependencies: _check_revision, FeedbackLedger, _confirm, _read_history, and summarize.
        """
        request = {"attempt_id": tool_args["attempt_id"], "expected_revision": tool_args["expected_revision"],
                   "changes": tool_args["changes"], "kind": tool_args.get("kind", "progress")}
        self._check_revision(request)
        if request["attempt_id"] in self.ledger.conflicts:
            result = _failure("conflict_pending",
                              "This attempt had a revision conflict in this turn. Ask the user before writing.",
                              {"attempt_id": request["attempt_id"]})
            self.report(f"-> {FEEDBACK_TOOL} {_compact(request)} (blocked by host)")
            self._show(summarize(FEEDBACK_TOOL, result))
            return result
        record, reused = self.ledger.record_for(request)
        wire = copy.deepcopy(record.request)
        self.report(f"-> {FEEDBACK_TOOL} {_compact(wire)}" + (" (same-turn retry, reused ID)" if reused else ""))
        self.ledger.sent.append(copy.deepcopy(wire))
        try:
            result = await self.wrapped.call_tool(FEEDBACK_TOOL, wire, ctx, tool)
        except ModelRetry as exc:
            if exc.__cause__ is None:
                # The server answered with a tool error, so nothing was written.
                self.report(f"<- {FEEDBACK_TOOL} [ERROR rejected] {exc.message}")
                raise
            return await self._confirm(record, ctx, f"protocol error {type(exc.__cause__).__name__}")
        except Exception as exc:
            return await self._confirm(record, ctx, f"transport error {type(exc).__name__}")
        if not isinstance(result, dict) or "ok" not in result:
            return await self._confirm(record, ctx, "unexpected result shape")
        if not result["ok"] and result["error"]["code"] == "storage_error":
            # The server may fail to read the receipt after its commit.
            self._show(summarize(FEEDBACK_TOOL, result))
            return await self._confirm(record, ctx, "storage_error after send")
        if not result["ok"] and result["error"]["code"] == "revision_conflict":
            self.ledger.conflicts.add(request["attempt_id"])
            self._show(summarize(FEEDBACK_TOOL, result))
            current, reason = await self._read_history(request["attempt_id"], ctx)
            return {**result, "host": {
                "sent_expected_revision": request["expected_revision"], "current_history": current,
                "reread_error": reason,
                "instruction": "Show the current record to the user and ask. Do not resend on your own."}}
        self._show(summarize(FEEDBACK_TOOL, result))
        return result

    def _check_revision(self, request: dict) -> None:
        """Reject an expected_revision that is not a plain integer.

        Inputs: The model's feedback request without submission_id.
        Outputs: None. Raises ModelRetry for a bad value.
        Logic: Python treats 0.0, False, and 0 as equal keys. A bad value must not
        reach the ledger, or a later correct call would replay it. Allow only int.
        Dependencies: ModelRetry and _compact.
        """
        value = request["expected_revision"]
        if type(value) is int:
            return
        message = (f"expected_revision must be a JSON integer such as 0 or 1, not {_compact(value)}. "
                   "Nothing was sent. Call record_feedback again with the integer revision.")
        self.report(f"-> {FEEDBACK_TOOL} {_compact(request)} (rejected by host)")
        self.report(f"<- {FEEDBACK_TOOL} [ERROR invalid_argument] {message}")
        raise ModelRetry(message)


class ChatHost:
    """Hold one agent, its toolset ledger, and the in-memory message history."""

    def __init__(self, agent: Agent, ledger: FeedbackLedger) -> None:
        """Create a host with an empty conversation.

        Inputs: A ready agent and the ledger of its guarded toolset.
        Outputs: None.
        Logic: Keep messages only in this process.
        Dependencies: Agent and FeedbackLedger.
        """
        self.agent = agent
        self.ledger = ledger
        self.messages: list = []

    async def ask(self, text: str) -> str:
        """Run one user turn with the earlier messages.

        Inputs: The user's text.
        Outputs: The model's reply text.
        Logic: Start a ledger turn, run the agent, then keep all messages.
        Dependencies: Agent.run and FeedbackLedger.start_turn.
        """
        self.ledger.start_turn()
        result = await self.agent.run(text, message_history=self.messages)
        self.messages = result.all_messages()
        return result.output


@contextlib.asynccontextmanager
async def open_host(data_dir: Path, model: Any, skill: Skill, report: Report = print,
                    server_log: Any = None,
                    inner: Callable[[MCPToolset], AbstractToolset] | None = None) -> AsyncIterator[ChatHost]:
    """Start the MCP server and yield a chat host bound to it.

    Inputs: The data directory, a model name or Pydantic AI model, the loaded Skill,
    a reporter, an optional server log target, and an optional toolset wrapper.
    Outputs: A ChatHost while the context is open.
    Logic: Use the Skill body as instructions. Keep one stdio session for every turn.
    The inner wrapper sits between the guard and MCP, for example to trace sends.
    Dependencies: MCPToolset, server_transport, GuardedCoachToolset, and Agent.
    """
    toolset = MCPToolset(server_transport(data_dir, server_log))
    ledger = FeedbackLedger()
    guard = GuardedCoachToolset(inner(toolset) if inner else toolset, ledger=ledger, report=report)
    agent = Agent(model, instructions=skill.body, toolsets=[guard])
    async with agent:
        yield ChatHost(agent, ledger)


def _parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Inputs: None.
    Outputs: A parser for the data directory, model, and Skill path.
    Logic: The model may also come from ALGORITHM_COACH_MODEL.
    Dependencies: argparse.
    """
    parser = argparse.ArgumentParser(description="Chat with the algorithm coach through its MCP server.")
    parser.add_argument("--data-dir", required=True, help="Initialized workspace directory.")
    parser.add_argument("--model", help=f"Pydantic AI model name, such as anthropic:<model-id>. "
                                        f"Defaults to ${MODEL_ENV}.")
    parser.add_argument("--skill", type=Path, default=DEFAULT_SKILL, help="SKILL.md to load.")
    return parser


async def _repl(data_dir: Path, model: str, skill: Skill) -> int:
    """Read user turns from the terminal until exit.

    Inputs: The data directory, model name, and loaded Skill.
    Outputs: Exit code 0, or 2 when the host cannot start.
    Logic: Keep the conversation on one host. A failed turn keeps earlier messages.
    Dependencies: open_host and asyncio.to_thread.
    """
    try:
        async with open_host(data_dir, model, skill) as host:
            while True:
                try:
                    line = (await asyncio.to_thread(input, "you> ")).strip()
                except EOFError:
                    return 0
                if line in {"exit", "quit"}:
                    return 0
                if not line:
                    continue
                try:
                    print(f"coach> {await host.ask(line)}")
                except Exception as exc:
                    print(f"[host error] {type(exc).__name__}: {exc}")
    except Exception as exc:
        print(f"[host error] could not run the MCP host: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    """Load the Skill, resolve the model, and run the chat loop.

    Inputs: Optional argument strings.
    Outputs: A process exit code.
    Logic: Refuse to start without a model setting. Print the Skill and model names only.
    Dependencies: _parser, resolve_model, load_skill, and _repl.
    """
    args = _parser().parse_args(argv)
    model = resolve_model(args.model, os.environ)
    if model is None:
        print(f"Set --model or {MODEL_ENV}, for example anthropic:<model-id>. "
              "The Anthropic provider reads ANTHROPIC_API_KEY.", file=sys.stderr)
        return 2
    skill = load_skill(args.skill)
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    data_dir = Path(args.data_dir).expanduser().resolve()
    print(f"Loaded skill {skill.name} from {skill.path}")
    print(f"Model {model}. Type exit to quit.")
    return asyncio.run(_repl(data_dir, model, skill))


if __name__ == "__main__":
    raise SystemExit(main())
