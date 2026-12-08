"""Verify the stdio MCP plan adapter with synthetic stores and a real client process."""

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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from algorithm_coach.errors import CoachError
from algorithm_coach.mcp_server import (DB_NAME, PLAN_TOOL, daily_plan_tool, problem_history_tool,
                                        record_feedback_tool)
from algorithm_coach.service import Coach

MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None


def _server_env() -> dict:
    """Build the environment for a server child process.

    Inputs: The current process environment.
    Outputs: A copy that can import the source package.
    Logic: Prepend the repository src directory to PYTHONPATH.
    Dependencies: os and the repository layout.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), env.get("PYTHONPATH")]))
    return env


def _init_store(data_dir: Path) -> str:
    """Initialize a synthetic workspace and return its identity.

    Inputs: A data directory that may not exist yet.
    Outputs: The new workspace_id.
    Logic: Initialize through Coach with three daily items, then close it.
    Dependencies: Coach and DB_NAME.
    """
    coach = Coach(data_dir / DB_NAME)
    try:
        coach.initialize({"timezone": "UTC", "daily_count": 3})
        return coach.get_workspace_identity()["workspace_id"]
    finally:
        coach.close()


def _plan_exists(db_path: Path, training_date: str) -> bool:
    """Report whether a store holds a plan for one date.

    Inputs: A database path and a YYYY-MM-DD date.
    Outputs: True when Coach finds the plan.
    Logic: Read through Coach and treat not_found as absence.
    Dependencies: Coach and CoachError.
    """
    coach = Coach(db_path)
    try:
        coach.get_plan(training_date)
        return True
    except CoachError as exc:
        if exc.code != "not_found":
            raise
        return False
    finally:
        coach.close()


def _identity(db_path: Path) -> str:
    """Read the workspace_id of a store.

    Inputs: A database path.
    Outputs: The saved workspace_id.
    Logic: Open and close one Coach.
    Dependencies: Coach.
    """
    coach = Coach(db_path)
    try:
        return coach.get_workspace_identity()["workspace_id"]
    finally:
        coach.close()


class PlanToolTests(unittest.TestCase):
    """Test the dependency-free plan handler against a synthetic store."""

    def setUp(self) -> None:
        """Create an initialized synthetic workspace.

        Inputs: None.
        Outputs: A temporary data directory with a current-schema store.
        Logic: Initialize through Coach and close it before tool calls.
        Dependencies: tempfile, pathlib, and Coach.
        """
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "workspace"
        self.db = self.data_dir / DB_NAME
        self.workspace_id = _init_store(self.data_dir)

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Delete the temporary directory.
        Dependencies: tempfile.
        """
        self.temp.cleanup()

    def _call(self, **arguments: object) -> dict:
        """Call the plan handler with the bound store.

        Inputs: Tool arguments.
        Outputs: The tool envelope.
        Logic: Pass the fixture database path and identity as the startup binding.
        Dependencies: daily_plan_tool.
        """
        return daily_plan_tool(self.db, self.workspace_id, **arguments)

    def test_missing_then_explicit_create_then_same_plan(self) -> None:
        """Read without writing, then create only on request.

        Inputs: Three calls for one synthetic date.
        Outputs: missing, a created ready plan, then the same plan ID.
        Logic: The default call must not publish a plan.
        Dependencies: daily_plan_tool and Coach.
        """
        missing = self._call(training_date="2026-01-01")
        self.assertEqual(missing, {"ok": True, "data": {"status": "missing",
                                                        "training_date": "2026-01-01", "created": False}})
        self.assertEqual(self._call(training_date="2026-01-01")["data"]["status"], "missing")
        created = self._call(training_date="2026-01-01", create_if_missing=True)["data"]
        self.assertEqual((created["status"], created["created"]), ("ready", True))
        self.assertEqual(len(created["items"]), 3)
        again = self._call(training_date="2026-01-01")["data"]
        self.assertEqual((again["plan_id"], again["created"]), (created["plan_id"], False))
        repeat = self._call(training_date="2026-01-01", create_if_missing=True)["data"]
        self.assertEqual((repeat["plan_id"], repeat["created"]), (created["plan_id"], False))

    def test_ready_items_carry_revision_and_feedback_summary(self) -> None:
        """Expose identity, reason, revision, and a short feedback summary.

        Inputs: A plan and one saved D report.
        Outputs: Item fields that match the stored attempt.
        Logic: Submit through Coach, then read through the tool.
        Dependencies: Coach.submit_feedback and daily_plan_tool.
        """
        plan = self._call(training_date="2026-01-01", create_if_missing=True)["data"]
        item = plan["items"][0]
        self.assertEqual(set(item), {"position", "problem_id", "title", "attempt_id",
                                     "revision", "reason", "feedback"})
        self.assertIsNone(item["feedback"])
        coach = Coach(self.db)
        try:
            coach.submit_feedback(item["attempt_id"], "mcp-summary", 0,
                                  {"result": "D", "elapsed_minutes": 15, "boundary_tests": False},
                                  occurred_at="2026-01-01T12:00:00+00:00")
        finally:
            coach.close()
        updated = self._call(training_date="2026-01-01")["data"]["items"][0]
        self.assertEqual(updated["revision"], 1)
        self.assertEqual(updated["feedback"], {"result": "D", "elapsed_minutes": 15})

    def test_policy_conflicts_are_forwarded_without_rewriting(self) -> None:
        """Forward the Coach policy conflict hints for a frozen plan.

        Inputs: A saved plan and a Coach reading that reports one conflict.
        Outputs: The same items with the Coach match flag and conflicts.
        Logic: Activation refuses new conflicts, so wrap the real reading.
        Dependencies: unittest.mock, Coach.get_plan, and daily_plan_tool.
        """
        plan = self._call(training_date="2026-01-02", create_if_missing=True)["data"]
        self.assertTrue(plan["current_policy_match"])
        self.assertEqual(plan["current_policy_conflicts"], [])
        conflict = {"attempt_id": plan["items"][0]["attempt_id"],
                    "problem_id": plan["items"][0]["problem_id"], "reasons": ["problem_not_allowed"]}
        original = Coach.get_plan

        def conflicting(coach: Coach, training_date: str | None = None) -> dict:
            """Return the real plan with one synthetic conflict.

            Inputs: The Coach and the requested date.
            Outputs: The saved plan with conflict fields replaced.
            Logic: Keep plan membership and change only the policy hint.
            Dependencies: The original Coach.get_plan.
            """
            return {**original(coach, training_date), "current_policy_match": False,
                    "current_policy_conflicts": [conflict]}

        with mock.patch.object(Coach, "get_plan", conflicting):
            after = self._call(training_date="2026-01-02")["data"]
        self.assertEqual(after["plan_id"], plan["plan_id"])
        self.assertEqual(after["items"], plan["items"])
        self.assertFalse(after["current_policy_match"])
        self.assertEqual(after["current_policy_conflicts"], [conflict])

    def test_blocked_keeps_the_coach_reason(self) -> None:
        """Report a blocked date with the Coach reason and no saved plan.

        Inputs: A one-problem scope whose only problem was just completed.
        Outputs: blocked status with the Coach reason, then still missing.
        Logic: Follow the cooldown case from the policy tests.
        Dependencies: Coach policy and feedback operations.
        """
        coach = Coach(self.db)
        try:
            revision = coach.get_policy("2026-01-02")["latest_revision"]
            proposal = coach.propose_policy({"effective_from": "2026-01-02", "problem_ids": ["leetcode:104"]},
                                            revision, "mcp-blocked-proposal")
            coach.activate_policy(proposal["proposal_id"], proposal["base_revision"],
                                  proposal["content_hash"], "mcp-blocked-activation")
            item = coach.ensure_plan("2026-01-02")["items"][0]
            coach.submit_feedback(item["attempt_id"], "mcp-blocked-feedback", 0, {"result": "A"},
                                  occurred_at="2026-01-02T12:00:00+00:00")
            expected = coach.ensure_plan("2026-01-03")["diagnostics"]["reason"]
        finally:
            coach.close()
        blocked = self._call(training_date="2026-01-03", create_if_missing=True)
        self.assertTrue(blocked["ok"])
        self.assertEqual(blocked["data"]["status"], "blocked")
        self.assertEqual(blocked["data"]["reason"], expected)
        self.assertEqual(blocked["data"]["diagnostics"]["reason"], expected)
        self.assertEqual(self._call(training_date="2026-01-03")["data"]["status"], "missing")

    def test_omitted_date_uses_workspace_timezone(self) -> None:
        """Resolve an omitted date through the Coach date rule.

        Inputs: A call without training_date.
        Outputs: The same date Coach resolves for this workspace.
        Logic: Compare with Coach.resolve_training_date.
        Dependencies: Coach and daily_plan_tool.
        """
        coach = Coach(self.db)
        try:
            today = coach.resolve_training_date()
        finally:
            coach.close()
        result = self._call()
        self.assertEqual(result["data"]["training_date"], today)

    def test_invalid_input_returns_validation_errors(self) -> None:
        """Reject malformed arguments with the error envelope.

        Inputs: Wrong types and an impossible calendar date.
        Outputs: validation_error envelopes and no saved plan.
        Logic: Validate at the adapter before any write.
        Dependencies: daily_plan_tool.
        """
        for arguments in ({"training_date": 20260101}, {"create_if_missing": "true"},
                          {"create_if_missing": 1}, {"training_date": "2026-02-30"},
                          {"training_date": "2026-1-1", "create_if_missing": True}):
            with self.subTest(arguments=arguments):
                result = self._call(**arguments)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "validation_error")
                self.assertEqual(set(result["error"]), {"code", "message", "details"})

    def test_other_workspace_is_refused_before_plan_access(self) -> None:
        """Refuse a store whose identity differs from the startup identity.

        Inputs: A second synthetic store and the first store's identity.
        Outputs: workspace_mismatch for read and create, and no saved plan.
        Logic: The identity check runs before get_plan and ensure_plan.
        Dependencies: _init_store, daily_plan_tool, and _plan_exists.
        """
        other_dir = Path(self.temp.name) / "other"
        other_id = _init_store(other_dir)
        for flag in (False, True):
            result = daily_plan_tool(other_dir / DB_NAME, self.workspace_id, "2026-01-01", flag)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "workspace_mismatch")
            self.assertEqual(result["error"]["details"], {"expected_workspace_id": self.workspace_id,
                                                          "actual_workspace_id": other_id})
        self.assertFalse(_plan_exists(other_dir / DB_NAME, "2026-01-01"))

    def test_history_and_feedback_check_identity_and_fields(self) -> None:
        """Apply the identity check and the feedback field limit to the new handlers.

        Inputs: A plan item, a second store, and an out-of-scope feedback field.
        Outputs: workspace_mismatch, validation_error, then one applied revision.
        Logic: Rejected calls must not reach Coach.submit_feedback.
        Dependencies: problem_history_tool, record_feedback_tool, and _init_store.
        """
        item = self._call(training_date="2026-01-04", create_if_missing=True)["data"]["items"][0]
        other_dir = Path(self.temp.name) / "other"
        _init_store(other_dir)
        mismatches = [problem_history_tool(other_dir / DB_NAME, self.workspace_id, item["problem_id"]),
                      record_feedback_tool(other_dir / DB_NAME, self.workspace_id, item["attempt_id"],
                                           "unit-mismatch", 0, {"result": "C"})]
        for result in mismatches:
            self.assertEqual(result["error"]["code"], "workspace_mismatch")
        extra = record_feedback_tool(self.db, self.workspace_id, item["attempt_id"], "unit-extra", 0,
                                     {"result": "C", "explanation": "clear"})
        self.assertEqual((extra["error"]["code"], extra["error"]["details"]),
                         ("validation_error", {"unknown_fields": ["explanation"]}))
        saved = record_feedback_tool(self.db, self.workspace_id, item["attempt_id"], "unit-ok", 0,
                                     {"result": "C", "elapsed_minutes": 28})
        self.assertEqual((saved["data"]["revision"], saved["data"]["status"]), (1, "applied"))
        history = problem_history_tool(self.db, self.workspace_id, item["problem_id"])["data"]
        self.assertEqual([entry["submission_id"] for entry in history["attempts"][0]["revisions"]],
                         ["unit-ok"])

    def test_history_reads_summary_and_revisions_from_one_snapshot(self) -> None:
        """Keep the current revision and the revision list from one snapshot.

        Inputs: One saved D/10 revision and a second Coach that writes C/28.
        Outputs: Every history response has a summary that matches its last revision.
        Logic: Patch _feedback_history so the competing commit runs after _attempts
        has read the summary and before the revision list is read. The second
        connection has no busy wait, so a blocked commit fails at once.
        Dependencies: problem_history_tool, record_feedback_tool, Coach, and mock.
        """
        item = self._call(training_date="2026-01-05", create_if_missing=True)["data"]["items"][0]
        first = record_feedback_tool(self.db, self.workspace_id, item["attempt_id"], "race-d-10", 0,
                                     {"result": "D", "elapsed_minutes": 10})
        self.assertEqual(first["data"]["revision"], 1)
        original = Coach._feedback_history
        outcomes: list = []

        def write_at_boundary(coach: Coach, attempt: dict) -> dict:
            """Try one competing commit, then read the revision list.

            Inputs: The reading Coach and its resolved attempt.
            Outputs: The original _feedback_history result.
            Logic: Run the write once, on a second real SQLite connection.
            Record its receipt or its CoachError code.
            Dependencies: Coach.submit_feedback and the original reader.
            """
            if not outcomes:
                writer = Coach(self.db)
                try:
                    writer._db().execute("PRAGMA busy_timeout = 0")
                    receipt = writer.submit_feedback(item["attempt_id"], "race-c-28", 1,
                                                     {"result": "C", "elapsed_minutes": 28})
                    outcomes.append(("applied", receipt["revision"]))
                except CoachError as exc:
                    outcomes.append(("error", exc.code))
                finally:
                    writer.close()
            return original(coach, attempt)

        with mock.patch.object(Coach, "_feedback_history", write_at_boundary):
            raced = problem_history_tool(self.db, self.workspace_id, item["problem_id"])
        self.assertEqual(len(outcomes), 1)
        self.assertIn(outcomes[0], [("error", "storage_error"), ("applied", 2)])
        (attempt,) = raced["data"]["attempts"]
        self.assertEqual((attempt["revision"], attempt["feedback"]), (1, {"result": "D", "elapsed_minutes": 10}))
        self.assertEqual([(entry["revision"], entry["submission_id"]) for entry in attempt["revisions"]],
                         [(1, "race-d-10")])
        if outcomes[0][0] == "error":
            retry = record_feedback_tool(self.db, self.workspace_id, item["attempt_id"], "race-c-28", 1,
                                         {"result": "C", "elapsed_minutes": 28})
            self.assertEqual(retry["data"]["revision"], 2)
        (after,) = problem_history_tool(self.db, self.workspace_id, item["problem_id"])["data"]["attempts"]
        self.assertEqual(after["revision"], after["revisions"][-1]["revision"])
        self.assertEqual((after["revision"], after["feedback"]),
                         (2, {"result": "C", "elapsed_minutes": 28, "assistance": "solution"}))
        self.assertEqual([entry["submission_id"] for entry in after["revisions"]], ["race-d-10", "race-c-28"])

    def test_uninitialized_store_differs_from_missing_plan(self) -> None:
        """Return an error for a missing store and leave its directory unchanged.

        Inputs: An empty synthetic directory.
        Outputs: A not_initialized error and no created files.
        Logic: Coach opens existing files only.
        Dependencies: daily_plan_tool.
        """
        empty = Path(self.temp.name) / "empty"
        empty.mkdir()
        for flag in (False, True):
            result = daily_plan_tool(empty / DB_NAME, self.workspace_id, "2026-01-01", flag)
            self.assertEqual((result["ok"], result["error"]["code"]), (False, "not_initialized"))
        self.assertEqual(list(empty.iterdir()), [])


class StartupTests(unittest.TestCase):
    """Test startup checks in a child process without the optional SDK."""

    def _start(self, data_dir: str) -> subprocess.CompletedProcess:
        """Start the server module and capture its streams.

        Inputs: A data directory argument.
        Outputs: The completed child process.
        Logic: Close stdin so a started server would exit at once.
        Dependencies: subprocess and the current interpreter.
        """
        return subprocess.run([sys.executable, "-m", "algorithm_coach.mcp_server", "--data-dir", data_dir],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              env=_server_env(), timeout=30, check=False)

    def test_uninitialized_workspace_fails_without_changes(self) -> None:
        """Refuse an empty workspace and keep stdout clean.

        Inputs: An empty synthetic directory.
        Outputs: Exit code 2, a not_initialized error on stderr, and no files.
        Logic: Check the store before importing the MCP SDK.
        Dependencies: _start and json.
        """
        with tempfile.TemporaryDirectory() as temp:
            completed = self._start(temp)
            self.assertEqual(completed.returncode, 2)
            self.assertEqual(completed.stdout, "")
            error = json.loads(completed.stderr.strip().splitlines()[-1])["error"]
            self.assertEqual(error["code"], "not_initialized")
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_relative_data_dir_is_rejected(self) -> None:
        """Require an absolute data directory.

        Inputs: A relative path.
        Outputs: Exit code 2 and a validation_error on stderr.
        Logic: Reject the path before opening anything.
        Dependencies: _start and json.
        """
        completed = self._start("relative-workspace")
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(json.loads(completed.stderr.strip().splitlines()[-1])["error"]["code"],
                         "validation_error")


@unittest.skipUnless(MCP_AVAILABLE, "Install the optional mcp extra to run MCP client tests.")
class StdioClientTests(unittest.TestCase):
    """Drive a real server subprocess through an independent MCP client."""

    def setUp(self) -> None:
        """Create one initialized synthetic workspace.

        Inputs: None.
        Outputs: A temporary root, the bound data directory, and its identity.
        Logic: Initialize through Coach before the server starts.
        Dependencies: tempfile and _init_store.
        """
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data_dir = self.root / "workspace"
        self.db = self.data_dir / DB_NAME
        self.workspace_id = _init_store(self.data_dir)

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Delete the temporary directory.
        Dependencies: tempfile.
        """
        self.temp.cleanup()

    def _run(self, steps: Callable[[Any], Awaitable[Any]]) -> Any:
        """Start the server over stdio and run client steps in one session.

        Inputs: An async callable that receives an initialized ClientSession.
        Outputs: The callable's return value.
        Logic: Speak MCP over the child's stdin and stdout only. Run in a fresh loop.
        Dependencies: The optional mcp client, asyncio, and the server module.
        """
        from mcp import StdioServerParameters
        from mcp.client.session import ClientSession
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable, args=["-m", "algorithm_coach.mcp_server", "--data-dir", str(self.data_dir)],
            env={"PYTHONPATH": _server_env()["PYTHONPATH"]})

        async def session_flow() -> Any:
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

        return asyncio.run(session_flow())

    def test_client_discovers_tool_and_reuses_created_plan(self) -> None:
        """Verify discovery, the strict schema, and missing to ready over stdio.

        Inputs: A synthetic initialized store.
        Outputs: The tool in tools/list and one stable plan ID.
        Logic: Read, create explicitly, then read the same plan again.
        Dependencies: _run.
        """
        async def steps(session: Any) -> tuple[list, list]:
            """List tools and run three plan calls.

            Inputs: An initialized ClientSession.
            Outputs: The tool list and the three call results.
            Logic: Send the calls in order on one session.
            Dependencies: The MCP client session.
            """
            tools = (await session.list_tools()).tools
            results = [await session.call_tool(PLAN_TOOL, arguments) for arguments in (
                {"training_date": "2026-01-01"},
                {"training_date": "2026-01-01", "create_if_missing": True},
                {"training_date": "2026-01-01"})]
            return tools, results

        tools, results = self._run(steps)
        self.assertIn(PLAN_TOOL, [tool.name for tool in tools])
        schema = next(tool.input_schema for tool in tools if tool.name == PLAN_TOOL)
        self.assertEqual(set(schema["properties"]), {"training_date", "create_if_missing"})
        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(schema["properties"]["create_if_missing"]["type"], "boolean")
        self.assertIs(schema["properties"]["create_if_missing"]["default"], False)
        self.assertEqual(schema.get("required", []), [])
        for result in results:
            self.assertFalse(result.is_error)
        missing, created, again = (result.structured_content["data"] for result in results)
        self.assertEqual(missing["status"], "missing")
        self.assertEqual((created["status"], created["created"]), ("ready", True))
        self.assertEqual((again["status"], again["created"]), ("ready", False))
        self.assertEqual(again["plan_id"], created["plan_id"])

    def test_replaced_database_returns_workspace_mismatch(self) -> None:
        """Refuse reads and writes after the bound file becomes another workspace.

        Inputs: Two synthetic stores. The second replaces the first while serving.
        Outputs: workspace_mismatch for read and create, and no plan in either store.
        Logic: Keep one session open. Move the original aside, then move the other in.
        Dependencies: _run, _init_store, _identity, and _plan_exists.
        """
        other_id = _init_store(self.root / "other")
        original = self.root / "original.sqlite3"

        async def steps(session: Any) -> tuple[Any, Any, Any]:
            """Bind, swap the store file, then read and create.

            Inputs: An initialized ClientSession.
            Outputs: The call results before and after the swap.
            Logic: The first call proves the startup binding works.
            Dependencies: os.replace and the MCP client session.
            """
            before = await session.call_tool(PLAN_TOOL, {"training_date": "2026-01-05"})
            os.replace(self.db, original)
            os.replace(self.root / "other" / DB_NAME, self.db)
            read = await session.call_tool(PLAN_TOOL, {"training_date": "2026-01-05"})
            create = await session.call_tool(PLAN_TOOL, {"training_date": "2026-01-05",
                                                         "create_if_missing": True})
            return before, read, create

        before, read, create = self._run(steps)
        self.assertEqual(before.structured_content["data"]["status"], "missing")
        for result in (read, create):
            self.assertFalse(result.is_error)
            self.assertFalse(result.structured_content["ok"])
            error = result.structured_content["error"]
            self.assertEqual(error["code"], "workspace_mismatch")
            self.assertEqual(error["details"], {"expected_workspace_id": self.workspace_id,
                                                "actual_workspace_id": other_id})
        self.assertEqual(_identity(original), self.workspace_id)
        self.assertEqual(_identity(self.db), other_id)
        self.assertFalse(_plan_exists(original, "2026-01-05"))
        self.assertFalse(_plan_exists(self.db, "2026-01-05"))

    def test_unknown_arguments_are_rejected_before_any_write(self) -> None:
        """Reject create requests that carry fields outside the schema.

        Inputs: create_if_missing=true with data_dir, then with another unknown field.
        Outputs: Two MCP tool errors, then a read-only missing result.
        Logic: The strict argument model rejects the call before Coach runs.
        Dependencies: _run and _plan_exists.
        """
        decoy = self.root / "decoy"
        _init_store(decoy)

        async def steps(session: Any) -> list:
            """Send two invalid create requests and one valid read.

            Inputs: An initialized ClientSession.
            Outputs: The three call results.
            Logic: Use the same training date for every call.
            Dependencies: The MCP client session.
            """
            return [await session.call_tool(PLAN_TOOL, arguments) for arguments in (
                {"training_date": "2026-01-06", "create_if_missing": True, "data_dir": str(decoy)},
                {"training_date": "2026-01-06", "create_if_missing": True, "force": True},
                {"training_date": "2026-01-06"})]

        with_data_dir, with_other, read = self._run(steps)
        for result in (with_data_dir, with_other):
            self.assertTrue(result.is_error)
            self.assertIsNone(result.structured_content)
            self.assertIn("extra", result.content[0].text.lower())
        self.assertFalse(read.is_error)
        self.assertEqual(read.structured_content, {"ok": True, "data": {
            "status": "missing", "training_date": "2026-01-06", "created": False}})
        self.assertFalse(_plan_exists(self.db, "2026-01-06"))
        self.assertFalse(_plan_exists(decoy / DB_NAME, "2026-01-06"))

    def test_schema_errors_and_business_errors_have_distinct_shapes(self) -> None:
        """Separate MCP argument errors from Coach validation errors.

        Inputs: A string boolean and an impossible calendar date.
        Outputs: is_error=true for the first. A validation_error envelope for the second.
        Logic: Schema checks run in the SDK. Date checks run in Coach.
        Dependencies: _run and _plan_exists.
        """
        async def steps(session: Any) -> list:
            """Send one schema-invalid and one Coach-invalid request.

            Inputs: An initialized ClientSession.
            Outputs: The two call results.
            Logic: Both requests ask to create, so neither may write.
            Dependencies: The MCP client session.
            """
            return [await session.call_tool(PLAN_TOOL, arguments) for arguments in (
                {"training_date": "2026-01-07", "create_if_missing": "true"},
                {"training_date": "2026-02-30", "create_if_missing": True})]

        string_flag, bad_date = self._run(steps)
        self.assertTrue(string_flag.is_error)
        self.assertIsNone(string_flag.structured_content)
        self.assertIn("create_if_missing", string_flag.content[0].text)
        self.assertFalse(bad_date.is_error)
        self.assertFalse(bad_date.structured_content["ok"])
        self.assertEqual(bad_date.structured_content["error"]["code"], "validation_error")
        self.assertEqual(set(bad_date.structured_content["error"]), {"code", "message", "details"})
        self.assertFalse(_plan_exists(self.db, "2026-01-07"))


if __name__ == "__main__":
    unittest.main()
