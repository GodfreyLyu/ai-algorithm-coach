"""Verify the Pydantic AI chat host example against a real stdio MCP server with scripted models."""

import asyncio
from dataclasses import dataclass, field
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from typing import TYPE_CHECKING, Any, Callable
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from algorithm_coach.mcp_server import DB_NAME, FEEDBACK_TOOL, HISTORY_TOOL, PLAN_TOOL
from algorithm_coach.service import Coach

DEMO_AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("mcp", "pydantic_ai"))
DAY = "2026-03-02"
SKIP_REASON = "Install the optional mcp-demo extra to run the chat host tests."
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _load_chat() -> Any:
    """Import the example chat module from its file.

    Inputs: None.
    Outputs: The loaded module.
    Logic: The examples directory is not a package, so load it by path.
    Dependencies: importlib.util and the repository layout.
    """
    spec = importlib.util.spec_from_file_location("coach_mcp_chat", ROOT / "examples" / "coach_mcp" / "chat.py")
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load the example script.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if TYPE_CHECKING or DEMO_AVAILABLE:
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai.toolsets import WrapperToolset

    chat = _load_chat()

    @dataclass
    class WireRecorder(WrapperToolset):
        """Record calls sent to MCP and optionally fail one feedback call."""

        calls: list = field(default_factory=list)
        fault: str | None = None

        async def call_tool(self, name: str, tool_args: dict, ctx: Any, tool: Any) -> Any:
            """Record one call and apply the configured fault once.

            Inputs: The tool name, arguments, run context, and tool.
            Outputs: The MCP result, or a synthetic storage_error envelope.
            Logic: "before" drops the request unsent. "after" sends it, then drops the receipt.
            "storage_before" returns storage_error unsent. "storage_after" sends it, then
            replaces the receipt with storage_error, like a failed read after commit.
            Dependencies: The wrapped MCPToolset.
            """
            fault = self.fault if name == FEEDBACK_TOOL else None
            if fault is not None:
                self.fault = None
            storage_error = {"ok": False, "error": {"code": "storage_error", "details": None,
                                                    "message": "The local database could not be read or written."}}
            if fault == "before":
                raise ConnectionResetError("synthetic request loss")
            if fault == "storage_before":
                return storage_error
            self.calls.append((name, dict(tool_args)))
            result = await self.wrapped.call_tool(name, tool_args, ctx, tool)
            if fault == "after":
                raise ConnectionResetError("synthetic receipt loss")
            if fault == "storage_after":
                return storage_error
            return result


def _last_return(messages: list, name: str) -> Any:
    """Find the latest tool return content for one tool.

    Inputs: The message history seen by the model and a tool name.
    Outputs: The returned content, or None.
    Logic: Scan requests from newest to oldest.
    Dependencies: Pydantic AI message classes.
    """
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, ToolReturnPart) and part.tool_name == name:
                    return part.content
    return None


def _returns(messages: list, name: str) -> list:
    """List every tool return part for one tool in order.

    Inputs: The message history seen by the model and a tool name.
    Outputs: ToolReturnPart objects. A ModelRetry appears with outcome "retried".
    Logic: Scan requests from oldest to newest.
    Dependencies: Pydantic AI message classes.
    """
    return [part for message in messages if isinstance(message, ModelRequest)
            for part in message.parts if isinstance(part, ToolReturnPart) and part.tool_name == name]


def _together(*steps: Callable[[list], list]) -> Callable[[list], list]:
    """Join tool-call steps into one model response.

    Inputs: Step callables that each return tool call parts.
    Outputs: A step that returns all parts in order.
    Logic: The parts share one ModelResponse, so Pydantic AI sees one batch.
    Dependencies: None.
    """
    def step(messages: list) -> list:
        """Emit every joined part.

        Inputs: The message history.
        Outputs: The concatenated tool call parts.
        Logic: Keep the order of the steps.
        Dependencies: The joined steps.
        """
        return [part for inner in steps for part in inner(messages)]

    return step


def _first_item(messages: list) -> dict:
    """Return the first plan item the model has seen.

    Inputs: The message history.
    Outputs: The first item of the latest ready plan.
    Logic: Read the latest plan tool return.
    Dependencies: _last_return.
    """
    return _last_return(messages, PLAN_TOOL)["data"]["items"][0]


def _plan_step(messages: list) -> list:
    """Ask the server to create today's synthetic plan.

    Inputs: The message history.
    Outputs: One plan tool call.
    Logic: The user asked to start training, so creation is allowed.
    Dependencies: ToolCallPart.
    """
    return [ToolCallPart(PLAN_TOOL, {"training_date": DAY, "create_if_missing": True})]


def _feedback_step(changes: dict, revision: object = None, **extra: Any) -> Callable[[list], list]:
    """Build a model step that writes feedback for the first plan item.

    Inputs: Changes, an optional fixed expected revision, and extra arguments.
    Outputs: A step callable.
    Logic: Use the revision the plan returned unless a fixed one is given.
    Dependencies: _first_item and ToolCallPart.
    """
    def step(messages: list) -> list:
        """Emit the feedback call.

        Inputs: The message history.
        Outputs: One record_feedback call without submission_id.
        Logic: Read the attempt from the plan the model saw.
        Dependencies: _first_item.
        """
        item = _first_item(messages)
        expected = item["revision"] if revision is None else revision
        return [ToolCallPart(FEEDBACK_TOOL, {"attempt_id": item["attempt_id"], "expected_revision": expected,
                                             "changes": changes, **extra})]

    return step


def _say(text: str) -> Callable[[list], str]:
    """Build a model step that ends the turn with text.

    Inputs: The reply text.
    Outputs: A step callable.
    Logic: Return the text unchanged.
    Dependencies: None.
    """
    def step(messages: list) -> str:
        """Return the reply.

        Inputs: The message history.
        Outputs: The reply text.
        Logic: Ignore the history.
        Dependencies: None.
        """
        return text

    return step


class ScriptedModel:
    """Replay model steps in order and record what the model saw."""

    def __init__(self, steps: list) -> None:
        """Store the steps.

        Inputs: Step callables that return tool calls or text.
        Outputs: None.
        Logic: Steps run once each, across all turns.
        Dependencies: None.
        """
        self.steps = list(steps)
        self.seen: list = []

    def __call__(self, messages: list, info: Any) -> Any:
        """Produce the next model response.

        Inputs: The message history and Pydantic AI AgentInfo.
        Outputs: A ModelResponse.
        Logic: Record tool definitions, instructions, and history length first.
        Dependencies: ModelResponse, TextPart, and the step list.
        """
        self.seen.append({"tools": {tool.name: tool for tool in info.function_tools},
                          "instructions": info.instructions, "messages": list(messages)})
        if not self.steps:
            raise AssertionError("The scripted model ran out of steps.")
        output = self.steps.pop(0)(messages)
        parts = [TextPart(output)] if isinstance(output, str) else output
        return ModelResponse(parts=parts)


@unittest.skipUnless(DEMO_AVAILABLE, SKIP_REASON)
class ChatHostHelperTests(unittest.TestCase):
    """Check host helpers without a server process."""

    def test_keys_keep_null_distinct_and_numbers_equal(self) -> None:
        """Separate omission from null and merge equal numbers.

        Inputs: Synthetic feedback requests.
        Outputs: Distinct keys for null and omission. One key for 28 and 28.0.
        Logic: Keys use sorted normalized JSON.
        Dependencies: chat.write_key.
        """
        base = {"attempt_id": "a1", "expected_revision": 0, "kind": "progress"}
        self.assertNotEqual(chat.write_key({**base, "changes": {"result": "C"}}),
                            chat.write_key({**base, "changes": {"result": "C", "blocked_on": None}}))
        self.assertEqual(chat.write_key({**base, "changes": {"elapsed_minutes": 28, "result": "C"}}),
                         chat.write_key({**base, "changes": {"result": "C", "elapsed_minutes": 28.0}}))
        self.assertNotEqual(chat.write_key({**base, "changes": {"result": "C"}}),
                            chat.write_key({**base, "kind": "correction", "changes": {"result": "C"}}))

    def test_ledger_reuses_ids_only_within_one_turn(self) -> None:
        """Reuse an ID inside a turn and issue a new one in the next turn.

        Inputs: The same request three times across two turns.
        Outputs: One reused ID, then a new ID.
        Logic: start_turn forgets same-turn records.
        Dependencies: chat.FeedbackLedger.
        """
        ledger = chat.FeedbackLedger()
        request = {"attempt_id": "a1", "expected_revision": 0, "kind": "progress", "changes": {"result": "C"}}
        ledger.start_turn()
        first, reused_first = ledger.record_for(dict(request))
        again, reused_again = ledger.record_for(dict(request))
        self.assertEqual((reused_first, reused_again), (False, True))
        self.assertEqual(again.submission_id, first.submission_id)
        self.assertEqual(first.request, {**request, "submission_id": first.submission_id})
        ledger.start_turn()
        later, reused_later = ledger.record_for(dict(request))
        self.assertFalse(reused_later)
        self.assertNotEqual(later.submission_id, first.submission_id)

    def test_skill_and_model_configuration(self) -> None:
        """Load the MCP Skill and require an explicit model setting.

        Inputs: The checked-in Skill and synthetic environments.
        Outputs: The Skill name, model precedence, and exit code 2 without a model.
        Logic: No model credentials or network calls are needed.
        Dependencies: chat.load_skill, chat.resolve_model, and chat.main.
        """
        skill = chat.load_skill(chat.DEFAULT_SKILL)
        self.assertEqual(skill.name, "algorithm-coach-mcp")
        self.assertTrue(skill.body.startswith("# Algorithm Coach over MCP"))
        self.assertEqual(chat.resolve_model("test", {chat.MODEL_ENV: "other"}), "test")
        self.assertEqual(chat.resolve_model(None, {chat.MODEL_ENV: "other"}), "other")
        self.assertIsNone(chat.resolve_model(None, {}))
        transport = chat.server_transport(Path("/synthetic/workspace"))
        self.assertEqual(transport.command, sys.executable)
        self.assertEqual(set(transport.env), {"PYTHONPATH"})
        saved = os.environ.pop(chat.MODEL_ENV, None)
        try:
            with open(os.devnull, "w", encoding="utf-8") as sink:
                stderr, sys.stderr = sys.stderr, sink
                try:
                    self.assertEqual(chat.main(["--data-dir", "/nonexistent"]), 2)
                finally:
                    sys.stderr = stderr
        finally:
            if saved is not None:
                os.environ[chat.MODEL_ENV] = saved


@unittest.skipUnless(DEMO_AVAILABLE, SKIP_REASON)
class ChatHostStdioTests(unittest.TestCase):
    """Drive the chat host through scripted models and a real stdio server process."""

    ledger: Any

    def setUp(self) -> None:
        """Create one initialized synthetic workspace.

        Inputs: None.
        Outputs: A temporary data directory and a server log sink.
        Logic: Initialize through Coach with three daily items, then close it.
        Dependencies: tempfile and Coach.
        """
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "workspace"
        self.db = self.data_dir / DB_NAME
        coach = Coach(self.db)
        try:
            coach.initialize({"timezone": "UTC", "daily_count": 3})
        finally:
            coach.close()
        self.server_log = open(os.devnull, "w", encoding="utf-8")
        self.lines: list[str] = []

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Close the log sink and delete the temporary directory.
        Dependencies: tempfile.
        """
        self.server_log.close()
        self.temp.cleanup()

    def _run(self, script: ScriptedModel, turns: list[str], fault: str | None = None) -> tuple[list, Any]:
        """Run user turns on one host and one server process.

        Inputs: A scripted model, user turn texts, and an optional receipt fault.
        Outputs: The replies and the wire recorder. The host ledger is kept in self.ledger.
        Logic: The recorder sits between the guard and MCPToolset, so it sees wire arguments.
        Dependencies: chat.open_host, WireRecorder, and FunctionModel.
        """
        recorders: list = []

        def inner(toolset: Any) -> Any:
            """Wrap the MCP toolset with a recorder.

            Inputs: The MCPToolset.
            Outputs: The recorder.
            Logic: Keep a handle for assertions.
            Dependencies: WireRecorder.
            """
            recorders.append(WireRecorder(toolset, fault=fault))
            return recorders[0]

        async def flow() -> list:
            """Open the host and send every turn.

            Inputs: The enclosing turns.
            Outputs: The replies.
            Logic: One host keeps the message history across turns.
            Dependencies: chat.open_host.
            """
            skill = chat.load_skill(chat.DEFAULT_SKILL)
            async with chat.open_host(self.data_dir, FunctionModel(script), skill, self.lines.append,
                                      server_log=self.server_log, inner=inner) as host:
                self.ledger = host.ledger
                return [await host.ask(turn) for turn in turns]

        replies = asyncio.run(flow())
        self.assertEqual(script.steps, [], "The scripted model did not use every step.")
        return replies, recorders[0]

    def _revisions(self, problem_id: str) -> list:
        """Read stored feedback revisions of one problem.

        Inputs: A problem ID.
        Outputs: Revision entries of every attempt.
        Logic: Read through Coach, outside the host.
        Dependencies: Coach.history_for_problem.
        """
        coach = Coach(self.db)
        try:
            history = coach.history_for_problem(problem_id)
        finally:
            coach.close()
        return [entry for attempt in history["attempts"] for entry in attempt["revisions"]]

    def _sent(self, recorder: Any, name: str = FEEDBACK_TOOL) -> list:
        """List wire arguments of one tool.

        Inputs: The recorder and a tool name.
        Outputs: Argument dicts in send order.
        Logic: Filter recorded calls.
        Dependencies: WireRecorder.calls.
        """
        return [args for tool, args in recorder.calls if tool == name]

    def _output(self) -> str:
        """Join the host trace lines.

        Inputs: The lines from the reporter.
        Outputs: One text block.
        Logic: Join with newlines.
        Dependencies: None.
        """
        return "\n".join(self.lines)

    def test_normal_path_hides_submission_id_and_keeps_history(self) -> None:
        """Create a plan, then record feedback in a second turn.

        Inputs: Two user turns and a scripted model.
        Outputs: A host ID on the wire and in storage, but not in the model schema.
        Logic: The model sees the Skill as instructions and the first turn in the second.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([_plan_step, _say("Plan ready."),
                                _feedback_step({"result": "C", "elapsed_minutes": 28}), _say("Saved.")])
        replies, recorder = self._run(script, ["Start today's training.", "First one: C in 28 minutes."])
        self.assertEqual(replies, ["Plan ready.", "Saved."])
        for seen in script.seen:
            self.assertIn("# Algorithm Coach over MCP", seen["instructions"])
            schema = seen["tools"][FEEDBACK_TOOL].parameters_json_schema
            self.assertNotIn("submission_id", schema["properties"])
            self.assertNotIn("submission_id", schema.get("required", []))
            self.assertEqual(set(schema["properties"]), {"attempt_id", "expected_revision", "changes", "kind"})
            self.assertIs(schema["additionalProperties"], False)
            self.assertEqual(set(seen["tools"]), {PLAN_TOOL, HISTORY_TOOL, FEEDBACK_TOOL})
        second_turn = script.seen[2]["messages"]
        self.assertIsNotNone(_last_return(second_turn, PLAN_TOOL))
        (wire,) = self._sent(recorder)
        self.assertTrue(wire["submission_id"].startswith("chat-"))
        self.assertEqual(wire["kind"], "progress")
        receipt = _last_return(script.seen[3]["messages"], FEEDBACK_TOOL)
        self.assertEqual((receipt["data"]["status"], receipt["data"]["submission_id"], receipt["data"]["revision"]),
                         ("applied", wire["submission_id"], 1))
        plan = _last_return(script.seen[1]["messages"], PLAN_TOOL)["data"]
        (stored,) = self._revisions(plan["items"][0]["problem_id"])
        self.assertEqual(stored["submission_id"], wire["submission_id"])
        output = self._output()
        for item in plan["items"]:
            self.assertIn(item["problem_id"], output)
        self.assertIn(f"[applied] attempt_id={wire['attempt_id']} revision=1 "
                      f"submission_id={wire['submission_id']}", output)

    def test_same_turn_duplicate_reuses_id_and_original_request(self) -> None:
        """Send the same write twice in one turn and store one revision.

        Inputs: One write with kind omitted and 28, then kind=progress and 28.0.
        Outputs: Two identical wire requests, one receipt, and one stored revision.
        Logic: The host replays the original full request with the same ID.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "C", "elapsed_minutes": 28}),
            _feedback_step({"elapsed_minutes": 28.0, "result": "C"}, kind="progress"),
            _say("Saved.")])
        _, recorder = self._run(script, ["Start today's training.", "C in 28 minutes."])
        first, second = self._sent(recorder)
        self.assertEqual(second, first)
        self.assertEqual(first["changes"], {"result": "C", "elapsed_minutes": 28})
        receipts = [_last_return(script.seen[index]["messages"], FEEDBACK_TOOL) for index in (3, 4)]
        self.assertEqual(receipts[1], receipts[0])
        stored = self._revisions(_first_item(script.seen[2]["messages"])["problem_id"])
        self.assertEqual([entry["submission_id"] for entry in stored], [first["submission_id"]])
        self.assertIn("(same-turn retry, reused ID)", self._output())

    def test_later_different_writes_get_new_ids(self) -> None:
        """Use a new ID for a different write and for a later turn.

        Inputs: D/10 in one turn, then minutes 20 and blocked_on in the next turn.
        Outputs: Three distinct IDs and three stored revisions in order.
        Logic: Only the same key in the same turn shares an ID.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "D", "elapsed_minutes": 10}), _say("Saved."),
            _feedback_step({"elapsed_minutes": 20}, revision=1),
            _feedback_step({"blocked_on": "two pointers"}, revision=2), _say("Saved both.")])
        self._run(script, ["Start today's training.", "D after 10 minutes.", "20 minutes now, stuck on pointers."])
        problem_id = _first_item(script.seen[2]["messages"])["problem_id"]
        stored = self._revisions(problem_id)
        ids = [entry["submission_id"] for entry in stored]
        self.assertEqual([entry["revision"] for entry in stored], [1, 2, 3])
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(all(value.startswith("chat-") for value in ids))

    def test_lost_receipt_after_commit_is_confirmed_by_history(self) -> None:
        """Confirm a committed write whose receipt was lost, without resending it.

        Inputs: One write whose receipt the transport drops after the server commits.
        Outputs: A history check, an applied result confirmed by history, one wire write.
        Logic: The host matches this submission ID, kind, changes, and next revision.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "B", "elapsed_minutes": 35}), _say("Saved.")])
        _, recorder = self._run(script, ["Start today's training.", "B in 35 minutes."], fault="after")
        (wire,) = self._sent(recorder)
        item = _first_item(script.seen[2]["messages"])
        self.assertEqual(self._sent(recorder, HISTORY_TOOL), [{"problem_id": item["problem_id"]}])
        result = _last_return(script.seen[3]["messages"], FEEDBACK_TOOL)
        self.assertEqual(result["data"], {**result["data"], "status": "applied", "confirmed_by": "history",
                                          "submission_id": wire["submission_id"], "revision": 1})
        (stored,) = self._revisions(item["problem_id"])
        self.assertEqual(stored["submission_id"], wire["submission_id"])
        output = self._output()
        self.assertIn("[receipt lost]", output)
        self.assertIn(f"[applied via history] attempt_id={item['attempt_id']} revision=1 "
                      f"submission_id={wire['submission_id']}", output)

    def test_lost_request_stays_unconfirmed(self) -> None:
        """Report an unknown outcome when history has no revision with this ID.

        Inputs: One write that the transport drops before it reaches the server.
        Outputs: result_unconfirmed for the model, an UNCONFIRMED line, and no revision.
        Logic: The host never claims success without a matching history entry.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "C", "elapsed_minutes": 28}), _say("Not confirmed.")])
        _, recorder = self._run(script, ["Start today's training.", "C in 28 minutes."], fault="before")
        self.assertEqual(self._sent(recorder), [])
        item = _first_item(script.seen[2]["messages"])
        result = _last_return(script.seen[3]["messages"], FEEDBACK_TOOL)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "result_unconfirmed")
        self.assertEqual(result["error"]["details"]["reason"], "no history revision has this submission_id")
        self.assertEqual(self._revisions(item["problem_id"]), [])
        output = self._output()
        self.assertIn("[UNCONFIRMED]", output)
        self.assertIn(f"submission_id={result['error']['details']['submission_id']}", output)
        self.assertNotIn("[applied", output)

    def test_revision_conflict_rereads_and_blocks_automatic_resend(self) -> None:
        """Re-read after a stale write and refuse a raised-revision resend in the same turn.

        Inputs: A saved C/20, then a stale write at revision 0, then a resend at revision 1.
        Outputs: revision_conflict with the current history, conflict_pending, one stored revision,
        and two wire writes that both keep expected_revision 0.
        Logic: The host keeps the sent expected_revision. The blocked resend never reaches MCP.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _feedback_step({"result": "C", "elapsed_minutes": 20}), _say("Saved."),
            _feedback_step({"elapsed_minutes": 30}, revision=0),
            _feedback_step({"elapsed_minutes": 30}, revision=1), _say("The record changed.")])
        _, recorder = self._run(script, ["Start training. C in 20 minutes.", "Make it 30 minutes."])
        sent = self._sent(recorder)
        self.assertEqual([entry["expected_revision"] for entry in sent], [0, 0])
        self.assertEqual(sent[1]["changes"], {"elapsed_minutes": 30})
        self.assertNotEqual(sent[1]["submission_id"], sent[0]["submission_id"])
        conflict = _last_return(script.seen[4]["messages"], FEEDBACK_TOOL)
        self.assertEqual(conflict["error"]["code"], "revision_conflict")
        self.assertEqual(conflict["host"]["sent_expected_revision"], 0)
        (attempt,) = conflict["host"]["current_history"]["attempts"]
        self.assertEqual(attempt["revision"], 1)
        blocked = _last_return(script.seen[5]["messages"], FEEDBACK_TOOL)
        self.assertEqual(blocked["error"]["code"], "conflict_pending")
        item = _first_item(script.seen[1]["messages"])
        stored = self._revisions(item["problem_id"])
        self.assertEqual([entry["revision"] for entry in stored], [1])
        output = self._output()
        self.assertIn("[ERROR revision_conflict]", output)
        self.assertIn("(host check)", output)
        self.assertIn("(blocked by host)", output)
        self.assertIn("[ERROR conflict_pending]", output)

    def test_parallel_stale_and_raised_writes_send_only_the_stale_one(self) -> None:
        """Handle the conflict of the first call before the second call of one response.

        Inputs: A saved C/20, then one model response with two calls: revision 0, then 1.
        Outputs: One stale send, one history re-read, conflict_pending for the second call,
        and a database that stays at revision 1.
        Logic: record_feedback is sequential, so the SDK runs the calls in their order.
        The second call sees the conflict hold and never reaches MCP.
        Dependencies: _run, _together, _returns, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _feedback_step({"result": "C", "elapsed_minutes": 20}), _say("Saved."),
            _together(_feedback_step({"elapsed_minutes": 30}, revision=0),
                      _feedback_step({"elapsed_minutes": 30}, revision=1)),
            _say("The record changed.")])
        _, recorder = self._run(script, ["Start training. C in 20 minutes.", "Make it 30 minutes."])
        sent = self._sent(recorder)
        self.assertEqual([entry["expected_revision"] for entry in sent], [0, 0])
        self.assertEqual(sent[1]["changes"], {"elapsed_minutes": 30})
        self.assertEqual(len(self.ledger.sent), 2)
        item = _first_item(script.seen[1]["messages"])
        self.assertEqual(self._sent(recorder, HISTORY_TOOL), [{"problem_id": item["problem_id"]}])
        _, conflict, blocked = [part.content for part in _returns(script.seen[4]["messages"], FEEDBACK_TOOL)]
        self.assertEqual(conflict["error"]["code"], "revision_conflict")
        self.assertEqual(conflict["host"]["sent_expected_revision"], 0)
        (attempt,) = conflict["host"]["current_history"]["attempts"]
        self.assertEqual(attempt["revision"], 1)
        self.assertEqual(blocked["error"]["code"], "conflict_pending")
        self.assertEqual([entry["revision"] for entry in self._revisions(item["problem_id"])], [1])
        output = self._output()
        self.assertLess(output.index("[ERROR revision_conflict]"), output.index("(blocked by host)"))

    def test_storage_error_after_commit_is_confirmed_by_history(self) -> None:
        """Confirm a committed write whose server receipt read failed.

        Inputs: One write that commits, then returns storage_error instead of the receipt.
        Outputs: One wire write, a history check, and applied confirmed by history.
        Logic: storage_error may follow a commit, so the host checks this submission ID.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "B", "elapsed_minutes": 35}), _say("Saved.")])
        _, recorder = self._run(script, ["Start today's training.", "B in 35 minutes."], fault="storage_after")
        (wire,) = self._sent(recorder)
        item = _first_item(script.seen[2]["messages"])
        self.assertEqual(self._sent(recorder, HISTORY_TOOL), [{"problem_id": item["problem_id"]}])
        result = _last_return(script.seen[3]["messages"], FEEDBACK_TOOL)
        self.assertEqual(result["data"], {**result["data"], "status": "applied", "confirmed_by": "history",
                                          "submission_id": wire["submission_id"], "revision": 1})
        (stored,) = self._revisions(item["problem_id"])
        self.assertEqual(stored["submission_id"], wire["submission_id"])
        output = self._output()
        self.assertIn("[ERROR storage_error]", output)
        self.assertIn(f"[applied via history] attempt_id={item['attempt_id']} revision=1 "
                      f"submission_id={wire['submission_id']}", output)

    def test_storage_error_without_matching_write_stays_unconfirmed(self) -> None:
        """Keep a storage_error unconfirmed when history has no revision with this ID.

        Inputs: One write that fails with storage_error before it reaches the server.
        Outputs: result_unconfirmed with the original ID, a history check, and no write.
        Logic: The host checks history once and never resends on its own.
        Dependencies: _run, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "C", "elapsed_minutes": 28}), _say("Not confirmed.")])
        _, recorder = self._run(script, ["Start today's training.", "C in 28 minutes."], fault="storage_before")
        self.assertEqual(self._sent(recorder), [])
        item = _first_item(script.seen[2]["messages"])
        self.assertEqual(self._sent(recorder, HISTORY_TOOL), [{"problem_id": item["problem_id"]}])
        result = _last_return(script.seen[3]["messages"], FEEDBACK_TOOL)
        self.assertEqual(result["error"]["code"], "result_unconfirmed")
        self.assertEqual(result["error"]["details"]["reason"], "no history revision has this submission_id")
        (record,) = self.ledger.writes.values()
        self.assertEqual(result["error"]["details"]["submission_id"], record.submission_id)
        self.assertEqual(self.ledger.sent, [record.request])
        self.assertEqual(self._revisions(item["problem_id"]), [])
        output = self._output()
        self.assertIn("[UNCONFIRMED]", output)
        self.assertNotIn("[applied", output)

    def test_float_revision_is_rejected_before_id_and_send(self) -> None:
        """Let the model fix a float expected_revision in the same turn.

        Inputs: One write with expected_revision 0.0, then the same write with 0.
        Outputs: A retry prompt, one integer wire request, and one stored revision.
        Logic: The host checks the type before it registers an ID, so 0 is not
        replaced by the rejected 0.0 request.
        Dependencies: _run, _returns, _sent, and _revisions.
        """
        script = ScriptedModel([
            _plan_step, _say("Plan ready."),
            _feedback_step({"result": "C", "elapsed_minutes": 28}, revision=0.0),
            _feedback_step({"result": "C", "elapsed_minutes": 28}, revision=0), _say("Saved.")])
        _, recorder = self._run(script, ["Start today's training.", "C in 28 minutes."])
        (wire,) = self._sent(recorder)
        self.assertIs(type(wire["expected_revision"]), int)
        (record,) = self.ledger.writes.values()
        self.assertEqual(record.request, wire)
        self.assertEqual(self.ledger.sent, [wire])
        retry, receipt = _returns(script.seen[4]["messages"], FEEDBACK_TOOL)
        self.assertEqual((retry.outcome, receipt.outcome), ("retried", "success"))
        self.assertIn("expected_revision must be a JSON integer", str(retry.content))
        receipt = receipt.content
        self.assertEqual((receipt["data"]["status"], receipt["data"]["submission_id"]),
                         ("applied", wire["submission_id"]))
        item = _first_item(script.seen[2]["messages"])
        (stored,) = self._revisions(item["problem_id"])
        self.assertEqual(stored["submission_id"], wire["submission_id"])
        output = self._output()
        self.assertIn("(rejected by host)", output)
        self.assertNotIn("same-turn retry", output)


if __name__ == "__main__":
    unittest.main()
