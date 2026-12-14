"""Verify the plan, history, and feedback MCP tools through real stdio server processes."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Awaitable, Callable
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from algorithm_coach.mcp_server import DB_NAME, FEEDBACK_TOOL, HISTORY_TOOL, PLAN_TOOL
from algorithm_coach.service import Coach

MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None
DAY = "2026-03-02"


def _pythonpath() -> str:
    """Build the PYTHONPATH for a server child process.

    Inputs: The current process environment.
    Outputs: A path list that starts with the repository src directory.
    Logic: Keep any existing PYTHONPATH after the source directory.
    Dependencies: os and the repository layout.
    """
    return os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))


def _state_version(db_path: Path) -> int:
    """Read the stored learning state version.

    Inputs: A database path.
    Outputs: The current state_version.
    Logic: Open and close one Coach.
    Dependencies: Coach.learning_state.
    """
    coach = Coach(db_path)
    try:
        return coach.learning_state()["state_version"]
    finally:
        coach.close()


class StartupWithoutSdkTests(unittest.TestCase):
    """Check startup refusal. This needs only the base runtime."""

    def test_empty_workspace_fails_without_creating_a_store(self) -> None:
        """Refuse an empty workspace and leave the directory empty.

        Inputs: An empty synthetic directory and an MCP initialize request on stdin.
        Outputs: Exit code 2, empty stdout, not_initialized on stderr, and no files.
        Logic: The server checks the store before it reads any protocol message.
        Dependencies: subprocess and json.
        """
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "synthetic-test", "version": "0"}}}
        with tempfile.TemporaryDirectory() as temp:
            completed = subprocess.run(
                [sys.executable, "-m", "algorithm_coach.mcp_server", "--data-dir", temp],
                input=json.dumps(request) + "\n", capture_output=True, text=True, timeout=30,
                env={**os.environ, "PYTHONPATH": _pythonpath()}, check=False)
            self.assertEqual(completed.returncode, 2)
            self.assertEqual(completed.stdout, "")
            self.assertEqual(json.loads(completed.stderr.strip().splitlines()[-1])["error"]["code"],
                             "not_initialized")
            self.assertFalse((Path(temp) / DB_NAME).exists())
            self.assertEqual(list(Path(temp).iterdir()), [])


@unittest.skipUnless(MCP_AVAILABLE, "Install the optional mcp extra to run MCP stdio tests.")
class StdioToolTests(unittest.TestCase):
    """Drive all three tools through an independent MCP client and a server subprocess."""

    def setUp(self) -> None:
        """Create one initialized synthetic workspace.

        Inputs: None.
        Outputs: A temporary data directory with a current-schema store.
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

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Delete the temporary directory.
        Dependencies: tempfile.
        """
        self.temp.cleanup()

    def _session(self, steps: Callable[[Any], Awaitable[Any]]) -> Any:
        """Start one server process and run client steps in one MCP session.

        Inputs: An async callable that receives an initialized ClientSession.
        Outputs: The callable's return value.
        Logic: Speak MCP over the child's stdin and stdout only. The process ends
        when the session closes.
        Dependencies: The optional mcp client and asyncio.
        """
        from mcp import StdioServerParameters
        from mcp.client.session import ClientSession
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable, args=["-m", "algorithm_coach.mcp_server", "--data-dir", str(self.data_dir)],
            env={"PYTHONPATH": _pythonpath()})

        async def flow() -> Any:
            """Open the client session and run the steps.

            Inputs: The enclosing params and steps.
            Outputs: The steps' return value.
            Logic: Initialize the session before the first request.
            Dependencies: stdio_client and ClientSession.
            """
            with open(os.devnull, "w", encoding="utf-8") as errlog:
                async with stdio_client(params, errlog=errlog) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return await steps(session)

        return asyncio.run(flow())

    def _calls(self, *requests: tuple[str, dict]) -> list:
        """Send tool calls in order on one fresh server session.

        Inputs: Tool name and argument pairs.
        Outputs: The CallToolResult objects in request order.
        Logic: Use one session so the calls share one server process.
        Dependencies: _session.
        """
        async def steps(session: Any) -> list:
            """Send every request.

            Inputs: An initialized ClientSession.
            Outputs: The results.
            Logic: Await each call before the next one.
            Dependencies: The MCP client session.
            """
            return [await session.call_tool(name, arguments) for name, arguments in requests]

        return self._session(steps)

    def _ok(self, result: Any) -> dict:
        """Assert a successful tool envelope and return its data.

        Inputs: A CallToolResult.
        Outputs: The data object.
        Logic: A normal result is not an MCP error and has ok=true.
        Dependencies: unittest assertions.
        """
        self.assertFalse(result.is_error, result.content)
        self.assertTrue(result.structured_content["ok"], result.structured_content)
        return result.structured_content["data"]

    def _error(self, result: Any, code: str) -> dict:
        """Assert a business error envelope with one code and return the error.

        Inputs: A CallToolResult and the expected code.
        Outputs: The error object.
        Logic: Business errors are normal tool results with ok=false.
        Dependencies: unittest assertions.
        """
        self.assertFalse(result.is_error, result.content)
        envelope = result.structured_content
        self.assertFalse(envelope["ok"])
        self.assertEqual(set(envelope["error"]), {"code", "message", "details"})
        self.assertEqual(envelope["error"]["code"], code, envelope["error"])
        return envelope["error"]

    def _create_plan(self) -> dict:
        """Create the synthetic plan through the tool.

        Inputs: None.
        Outputs: The ready plan data.
        Logic: Use an explicit create request on its own session.
        Dependencies: _calls and _ok.
        """
        (result,) = self._calls((PLAN_TOOL, {"training_date": DAY, "create_if_missing": True}))
        return self._ok(result)

    def _feedback(self, attempt_id: str, submission_id: str, revision: object, changes: dict,
                  **extra: object) -> tuple[str, dict]:
        """Build one record_feedback request.

        Inputs: Target attempt, submission ID, expected revision, changes, and extra arguments.
        Outputs: A tool name and argument pair.
        Logic: Keep the request shape in one place.
        Dependencies: FEEDBACK_TOOL.
        """
        return FEEDBACK_TOOL, {"attempt_id": attempt_id, "submission_id": submission_id,
                               "expected_revision": revision, "changes": changes, **extra}

    def test_tools_list_has_exactly_three_strict_tools(self) -> None:
        """Discover exactly the three tools, each with a strict input schema.

        Inputs: One server session.
        Outputs: Three tool names and additionalProperties=false everywhere.
        Logic: Nested feedback changes must also reject unknown fields.
        Dependencies: _session.
        """
        async def steps(session: Any) -> list:
            """List the tools.

            Inputs: An initialized ClientSession.
            Outputs: The tool descriptions.
            Logic: One tools/list request.
            Dependencies: The MCP client session.
            """
            return (await session.list_tools()).tools

        tools = {tool.name: tool for tool in self._session(steps)}
        self.assertEqual(set(tools), {PLAN_TOOL, HISTORY_TOOL, FEEDBACK_TOOL})
        for tool in tools.values():
            self.assertIs(tool.input_schema["additionalProperties"], False)
        feedback = tools[FEEDBACK_TOOL].input_schema
        self.assertEqual(set(feedback["properties"]),
                         {"attempt_id", "submission_id", "expected_revision", "changes", "kind"})
        changes = feedback["$defs"]["FeedbackChanges"]
        self.assertEqual(set(changes["properties"]), {"result", "elapsed_minutes", "blocked_on"})
        self.assertIs(changes["additionalProperties"], False)
        self.assertTrue(tools[HISTORY_TOOL].annotations.read_only_hint)

    def test_default_read_does_not_create_and_repeat_create_reuses_plan(self) -> None:
        """Read without writing, then create twice and get one plan.

        Inputs: Four plan calls for one synthetic date.
        Outputs: missing twice, then one plan ID created once.
        Logic: Only create_if_missing=true may publish a plan.
        Dependencies: _calls and _ok.
        """
        first, second, created, repeat = (self._ok(result) for result in self._calls(
            (PLAN_TOOL, {"training_date": DAY}), (PLAN_TOOL, {"training_date": DAY}),
            (PLAN_TOOL, {"training_date": DAY, "create_if_missing": True}),
            (PLAN_TOOL, {"training_date": DAY, "create_if_missing": True})))
        self.assertEqual(first, {"status": "missing", "training_date": DAY, "created": False})
        self.assertEqual(second["status"], "missing")
        self.assertEqual((created["status"], created["created"]), ("ready", True))
        self.assertEqual((repeat["plan_id"], repeat["created"]), (created["plan_id"], False))

    def test_feedback_updates_summary_and_revision_but_not_membership(self) -> None:
        """Record C in 28 minutes and keep the frozen plan members.

        Inputs: A created plan and one progress report.
        Outputs: A receipt, then the same attempts with revision 1 and a new summary.
        Logic: Feedback changes attempts. It never reselects plan items.
        Dependencies: _create_plan, _calls, and _ok.
        """
        plan = self._create_plan()
        item = plan["items"][0]
        receipt_result, plan_result, history_result = self._calls(
            self._feedback(item["attempt_id"], "sub-c-28", 0, {"result": "C", "elapsed_minutes": 28}),
            (PLAN_TOOL, {"training_date": DAY}), (HISTORY_TOOL, {"problem_id": item["problem_id"]}))
        receipt = self._ok(receipt_result)
        self.assertEqual(set(receipt), {"submission_id", "attempt_id", "revision", "status",
                                        "saved_at", "state_version"})
        self.assertEqual((receipt["submission_id"], receipt["attempt_id"], receipt["revision"],
                          receipt["status"]), ("sub-c-28", item["attempt_id"], 1, "applied"))
        after = self._ok(plan_result)
        self.assertEqual(after["plan_id"], plan["plan_id"])
        self.assertEqual([entry["attempt_id"] for entry in after["items"]],
                         [entry["attempt_id"] for entry in plan["items"]])
        self.assertEqual([entry["problem_id"] for entry in after["items"]],
                         [entry["problem_id"] for entry in plan["items"]])
        updated = after["items"][0]
        self.assertEqual(updated["revision"], 1)
        self.assertEqual(updated["feedback"], {"result": "C", "elapsed_minutes": 28, "assistance": "solution"})
        self.assertEqual([entry["revision"] for entry in after["items"][1:]], [0, 0])
        history = self._ok(history_result)
        self.assertEqual(history["problem_id"], item["problem_id"])
        (attempt,) = history["attempts"]
        self.assertEqual((attempt["attempt_id"], attempt["revision"]), (item["attempt_id"], 1))
        self.assertEqual(attempt["practice_date"], receipt["saved_at"][:10])
        self.assertIsInstance(attempt["language"], str)
        (revision,) = attempt["revisions"]
        self.assertEqual((revision["revision"], revision["submission_id"], revision["kind"]),
                         (1, "sub-c-28", "progress"))
        self.assertEqual(revision["changes"], {"result": "C", "elapsed_minutes": 28})
        self.assertEqual(revision["snapshot"]["result"], "C")
        self.assertIsNone(revision["snapshot"]["blocked_on"])
        self.assertEqual(revision["received_at"], receipt["saved_at"])

    def test_replay_conflict_and_stale_revision(self) -> None:
        """Keep idempotency, idempotency conflicts, and revision conflicts distinct.

        Inputs: One write, its exact replay, a changed reuse, and a stale new write.
        Outputs: The same receipt, idempotency_conflict, revision_conflict, one revision.
        Logic: Coach checks submission IDs before revisions in one transaction.
        Dependencies: _create_plan, _calls, _ok, _error, and _state_version.
        """
        item = self._create_plan()["items"][0]
        write = self._feedback(item["attempt_id"], "sub-once", 0, {"result": "D", "elapsed_minutes": 10})
        first, replay = (self._ok(result) for result in self._calls(write, write))
        self.assertEqual(replay, first)
        version = _state_version(self.db)
        self.assertEqual(version, first["state_version"])
        changed, stale, history = self._calls(
            self._feedback(item["attempt_id"], "sub-once", 0, {"result": "D", "elapsed_minutes": 12}),
            self._feedback(item["attempt_id"], "sub-stale", 0, {"elapsed_minutes": 20}),
            (HISTORY_TOOL, {"problem_id": item["problem_id"]}))
        self._error(changed, "idempotency_conflict")
        conflict = self._error(stale, "revision_conflict")
        self.assertEqual(conflict["details"]["current_revision"], 1)
        (attempt,) = self._ok(history)["attempts"]
        self.assertEqual(attempt["revision"], 1)
        self.assertEqual([entry["submission_id"] for entry in attempt["revisions"]], ["sub-once"])
        self.assertEqual(_state_version(self.db), version)

    def test_lost_receipt_is_confirmed_from_a_second_client(self) -> None:
        """Confirm a committed write by submission_id after the first client drops its receipt.

        Inputs: One write on a first server process, then a second server process.
        Outputs: The revision found by submission_id and a replay with no new revision.
        Logic: The first session ignores its result and closes. The second session
        reads history from the same store, then retries the original request.
        Dependencies: _create_plan, _calls, _ok, and _state_version.
        """
        item = self._create_plan()["items"][0]
        write = self._feedback(item["attempt_id"], "sub-lost-receipt", 0,
                               {"result": "B", "elapsed_minutes": 35, "blocked_on": "edge cases"})
        self._calls(write)
        version = _state_version(self.db)
        found, replay, again = self._calls((HISTORY_TOOL, {"problem_id": item["problem_id"]}), write,
                                           (HISTORY_TOOL, {"problem_id": item["problem_id"]}))
        (attempt,) = self._ok(found)["attempts"]
        matches = [entry for entry in attempt["revisions"] if entry["submission_id"] == "sub-lost-receipt"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["revision"], 1)
        self.assertEqual(matches[0]["snapshot"]["blocked_on"], "edge cases")
        receipt = self._ok(replay)
        self.assertEqual((receipt["submission_id"], receipt["revision"], receipt["state_version"]),
                         ("sub-lost-receipt", 1, version))
        self.assertEqual(receipt["saved_at"], matches[0]["received_at"])
        (after,) = self._ok(again)["attempts"]
        self.assertEqual(after["revision"], 1)
        self.assertEqual(len(after["revisions"]), 1)
        self.assertEqual(_state_version(self.db), version)

    def test_null_clears_and_omission_keeps_with_correction(self) -> None:
        """Keep omitted fields and clear fields sent as null.

        Inputs: A progress report with blocked_on, then a correction with blocked_on=null.
        Outputs: blocked_on cleared, result and minutes kept, kind recorded.
        Logic: Pass only fields the client sent to Coach.
        Dependencies: _create_plan, _calls, and _ok.
        """
        item = self._create_plan()["items"][0]
        first, second, history = self._calls(
            self._feedback(item["attempt_id"], "sub-progress", 0,
                           {"result": "D", "elapsed_minutes": 15, "blocked_on": "recursion"}),
            self._feedback(item["attempt_id"], "sub-correction", 1, {"blocked_on": None}, kind="correction"),
            (HISTORY_TOOL, {"problem_id": item["problem_id"]}))
        self.assertEqual((self._ok(first)["revision"], self._ok(second)["revision"]), (1, 2))
        (attempt,) = self._ok(history)["attempts"]
        self.assertEqual(attempt["feedback"], {"result": "D", "elapsed_minutes": 15})
        last = attempt["revisions"][-1]
        self.assertEqual((last["kind"], last["changes"]), ("correction", {"blocked_on": None}))
        self.assertIn("blocked_on", last["changes"])

    def test_clearing_saved_facts_needs_correction(self) -> None:
        """Reject progress nulls for saved facts, then clear minutes with a correction.

        Inputs: D/15 with blocked_on, a progress null for minutes, a completed C/20,
        and a progress null for that result. Then a correction null for minutes.
        Outputs: Two validation_error results with no new revision or state change.
        The correction clears minutes and keeps result and blocked_on.
        Logic: Coach keeps omitted fields and allows these clears only as corrections.
        Dependencies: _create_plan, _calls, _ok, _error, and _state_version.
        """
        items = self._create_plan()["items"]
        first, second = items[0], items[1]
        saved, done = (self._ok(result) for result in self._calls(
            self._feedback(first["attempt_id"], "sub-d-15", 0,
                           {"result": "D", "elapsed_minutes": 15, "blocked_on": "recursion"}),
            self._feedback(second["attempt_id"], "sub-c-20", 0, {"result": "C", "elapsed_minutes": 20})))
        self.assertEqual((saved["revision"], done["revision"]), (1, 1))
        version = _state_version(self.db)
        minutes, result, history = self._calls(
            self._feedback(first["attempt_id"], "sub-progress-clear", 1, {"elapsed_minutes": None}),
            self._feedback(second["attempt_id"], "sub-progress-uncomplete", 1, {"result": None}),
            (HISTORY_TOOL, {"problem_id": first["problem_id"]}))
        self._error(minutes, "validation_error")
        self._error(result, "validation_error")
        (kept,) = self._ok(history)["attempts"]
        self.assertEqual((kept["revision"], len(kept["revisions"])), (1, 1))
        self.assertEqual(kept["feedback"], {"result": "D", "elapsed_minutes": 15, "blocked_on": "recursion"})
        self.assertEqual(_state_version(self.db), version)
        corrected, after = self._calls(
            self._feedback(first["attempt_id"], "sub-correction-clear", 1, {"elapsed_minutes": None},
                           kind="correction"),
            (HISTORY_TOOL, {"problem_id": first["problem_id"]}))
        self.assertEqual(self._ok(corrected)["revision"], 2)
        (attempt,) = self._ok(after)["attempts"]
        self.assertEqual(attempt["revision"], 2)
        self.assertEqual(attempt["feedback"], {"result": "D", "blocked_on": "recursion"})
        last = attempt["revisions"][-1]
        self.assertEqual((last["submission_id"], last["kind"], last["changes"]),
                         ("sub-correction-clear", "correction", {"elapsed_minutes": None}))
        self.assertIsNone(last["snapshot"]["elapsed_minutes"])

    def test_schema_and_business_errors(self) -> None:
        """Reject bad shapes as MCP errors and bad values as business errors.

        Inputs: Unknown fields, wrong types, unknown IDs, and Coach-invalid values.
        Outputs: is_error=true for schema failures. ok=false envelopes otherwise.
        Logic: No rejected request may add a revision.
        Dependencies: _create_plan, _calls, _error, and _ok.
        """
        item = self._create_plan()["items"][0]
        attempt_id = item["attempt_id"]
        schema_failures = [
            self._feedback(attempt_id, "bad-1", 0, {"result": "C", "explanation": "clear"}),
            self._feedback(attempt_id, "bad-2", 0, {"elapsed_minutes": "28"}),
            self._feedback(attempt_id, "bad-3", 0, {"elapsed_minutes": True}),
            self._feedback(attempt_id, "bad-4", "0", {"result": "C"}),
            self._feedback(attempt_id, "bad-5", 0, {"result": "G"}),
            self._feedback(attempt_id, "bad-6", 0, {"result": "C"}, kind="note"),
            self._feedback(attempt_id, "bad-7", 0, {"result": "C"}, data_dir="/tmp"),
            (HISTORY_TOOL, {"problem_id": item["problem_id"], "limit": 1}),
            (HISTORY_TOOL, {}),
        ]
        business_failures = [
            (self._feedback(attempt_id, "bad-8", 0, {}), "validation_error"),
            (self._feedback(attempt_id, "bad-9", 0, {"elapsed_minutes": -1}), "validation_error"),
            (self._feedback(attempt_id, "bad-10", -1, {"result": "C"}), "validation_error"),
            (self._feedback(attempt_id, " ", 0, {"result": "C"}), "validation_error"),
            (self._feedback("no-such-attempt", "bad-11", 0, {"result": "C"}), "not_found"),
            ((HISTORY_TOOL, {"problem_id": "leetcode:no-such-problem"}), "not_found"),
        ]
        results = self._calls(*schema_failures, *(request for request, _ in business_failures),
                              (HISTORY_TOOL, {"problem_id": item["problem_id"]}))
        for request, result in zip(schema_failures, results):
            with self.subTest(request=request):
                self.assertTrue(result.is_error)
                self.assertIsNone(result.structured_content)
        for (request, code), result in zip(business_failures, results[len(schema_failures):]):
            with self.subTest(request=request):
                self._error(result, code)
        (attempt,) = self._ok(results[-1])["attempts"]
        self.assertEqual((attempt["revision"], attempt["revisions"]), (0, []))


if __name__ == "__main__":
    unittest.main()
