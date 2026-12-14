"""Verify the synthetic MCP demo: the seed guard, the standalone history client, and a scripted chat run."""

import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from algorithm_coach.errors import CoachError
from algorithm_coach.mcp_server import DB_NAME, FEEDBACK_TOOL, PLAN_TOOL
from algorithm_coach.service import Coach
from test_mcp_chat_host import DEMO_AVAILABLE, SKIP_REASON, ScriptedModel, _feedback_step, _last_return, _returns

MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None
DEMO = ROOT / "examples" / "coach_mcp"
SEED_SCRIPT = DEMO / "seed_demo.py"
HISTORY_SCRIPT = DEMO / "read_history.py"
TURN_CONTINUE = "I only have 30 minutes today. Let's start with the problem I didn't finish yesterday."
TURN_FEEDBACK = "Record a C for that problem. I spent 28 minutes on it in total."


def _run_script(script: Path, *args: str) -> subprocess.CompletedProcess:
    """Run one demo script in a child process with the working tree package.

    Inputs: The script path and its arguments.
    Outputs: The completed process with text stdout and stderr.
    Logic: Put the repository src directory first on PYTHONPATH, so the child
    and any server it starts import this checkout.
    Dependencies: subprocess, sys.executable, and os.
    """
    pythonpath = os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          timeout=120, env={**os.environ, "PYTHONPATH": pythonpath}, check=False)


def _seed(case: unittest.TestCase, data_dir: Path) -> dict:
    """Seed a synthetic demo workspace through the command line entry.

    Inputs: The calling test case and a new directory.
    Outputs: The seed result data.
    Logic: Require exit code 0 and a JSON success envelope on stdout.
    Dependencies: _run_script and json.
    """
    completed = _run_script(SEED_SCRIPT, "--data-dir", str(data_dir))
    case.assertEqual(completed.returncode, 0, completed.stderr)
    envelope = json.loads(completed.stdout)
    case.assertTrue(envelope["ok"])
    return envelope["data"]


def _stderr_json(completed: subprocess.CompletedProcess) -> dict:
    """Parse the JSON diagnostic that a demo script wrote last on stderr.

    Inputs: A completed child process.
    Outputs: The decoded diagnostic object.
    Logic: Use the last non-empty line, so unrelated runtime warnings do not break parsing.
    Dependencies: json.
    """
    lines = [line for line in completed.stderr.splitlines() if line.strip()]
    if not lines:
        raise AssertionError("The child process wrote nothing to stderr.")
    return json.loads(lines[-1])


def _load_seed() -> Any:
    """Import the example seed module from its file.

    Inputs: None.
    Outputs: The loaded module.
    Logic: The examples directory is not a package, so load it by path.
    Dependencies: importlib.util.
    """
    spec = importlib.util.spec_from_file_location("coach_mcp_seed_demo", SEED_SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load the example script.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _coach_history(db_path: Path, problem_id: str) -> dict:
    """Read one problem history directly through Coach.

    Inputs: A database path and a problem ID.
    Outputs: The Coach history_for_problem result.
    Logic: Open and close one Coach, outside any MCP process.
    Dependencies: Coach.
    """
    coach = Coach(db_path)
    try:
        return coach.history_for_problem(problem_id)
    finally:
        coach.close()


def _digest(path: Path) -> str:
    """Hash one file.

    Inputs: A file path.
    Outputs: The SHA-256 hex digest of its bytes.
    Logic: Read the whole synthetic database file.
    Dependencies: hashlib.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_history_client() -> Any:
    """Import the example history client from its file.

    Inputs: None.
    Outputs: The loaded module.
    Logic: The examples directory is not a package, so load it by path.
    Dependencies: importlib.util.
    """
    spec = importlib.util.spec_from_file_location("coach_mcp_read_history", HISTORY_SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load the example script.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SeedDemoTests(unittest.TestCase):
    """Check the seed entry with the base runtime only."""

    def setUp(self) -> None:
        """Create a temporary root outside the repository.

        Inputs: None.
        Outputs: A path for a new demo directory.
        Logic: The demo directory itself does not exist yet.
        Dependencies: tempfile.
        """
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "workspace"
        self.db = self.data_dir / DB_NAME

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Delete the temporary directory.
        Dependencies: tempfile.
        """
        self.temp.cleanup()

    def test_seed_records_one_d_yesterday_and_leaves_today_missing(self) -> None:
        """Seed yesterday's attempt with D and keep today's plan unpublished.

        Inputs: A new synthetic directory.
        Outputs: A seed result that matches the stored plan, attempt, and feedback.
        Logic: Read the store through Coach and compare every reported identifier.
        Dependencies: _seed and Coach.
        """
        data = _seed(self, self.data_dir)
        seeded = data["yesterday"]
        self.assertEqual(data["timezone"], "Asia/Tokyo")
        self.assertEqual(data["today"]["plan_status"], "missing")
        self.assertEqual((seeded["revision_before_seed"], seeded["revision"]), (0, 1))
        self.assertEqual((seeded["result"], seeded["elapsed_minutes"]), ("D", 12))
        coach = Coach(self.db)
        try:
            self.assertEqual(coach.resolve_training_date(None), data["today"]["training_date"])
            with self.assertRaises(CoachError) as caught:
                coach.get_plan(data["today"]["training_date"])
            self.assertEqual(caught.exception.code, "not_found")
            plan = coach.get_plan(seeded["training_date"])
            self.assertEqual(plan["id"], seeded["plan_id"])
            self.assertEqual([item["attempt_id"] for item in plan["items"]], [seeded["attempt_id"]])
            self.assertEqual(plan["items"][0]["problem"]["id"], seeded["problem_id"])
            history = coach.history_for_problem(seeded["problem_id"])
        finally:
            coach.close()
        (attempt,) = history["attempts"]
        (revision,) = attempt["revisions"]
        self.assertEqual(attempt["attempt"]["revision"], 1)
        self.assertEqual(revision["submission_id"], seeded["submission_id"])
        self.assertEqual(revision["practice_date"], seeded["training_date"])
        self.assertEqual(revision["changes"], {"result": "D", "elapsed_minutes": 12})

    def test_repeat_seed_is_refused_and_keeps_the_store(self) -> None:
        """Refuse a second seed on the same directory without any write.

        Inputs: A seeded synthetic directory.
        Outputs: Exit code 2, empty stdout, workspace_exists on stderr, and the same bytes.
        Logic: The guard runs before any database connection opens.
        Dependencies: _seed, _run_script, _digest, and _coach_history.
        """
        data = _seed(self, self.data_dir)
        before = _digest(self.db)
        files = sorted(path.name for path in self.data_dir.iterdir())
        completed = _run_script(SEED_SCRIPT, "--data-dir", str(self.data_dir))
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(_stderr_json(completed)["error"]["code"], "workspace_exists")
        self.assertEqual(_digest(self.db), before)
        self.assertEqual(sorted(path.name for path in self.data_dir.iterdir()), files)
        history = _coach_history(self.db, data["yesterday"]["problem_id"])
        self.assertEqual([entry["submission_id"] for entry in history["attempts"][0]["revisions"]],
                         [data["yesterday"]["submission_id"]])

    def test_seed_refuses_a_directory_inside_the_repository(self) -> None:
        """Keep demo databases out of the source tree.

        Inputs: A path under the repository that does not exist.
        Outputs: Exit code 2 and no created directory.
        Logic: The guard compares the resolved path with the repository root.
        Dependencies: _run_script.
        """
        target = ROOT / f"seed-demo-refusal-{os.getpid()}"
        completed = _run_script(SEED_SCRIPT, "--data-dir", str(target))
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(_stderr_json(completed)["error"]["code"], "validation_error")
        self.assertFalse(target.exists())

    def test_repository_guard_matches_a_differently_cased_path(self) -> None:
        """Refuse a repository path that differs only in letter case.

        Inputs: The repository root with swapped letter case.
        Outputs: True from the guard when the filesystem ignores case.
        Logic: Skip on case-sensitive filesystems, where the path is another directory.
        Dependencies: The seed module and Path.samefile.
        """
        variant = Path(str(ROOT).swapcase())
        if not variant.exists():
            self.skipTest("The filesystem is case-sensitive.")
        seed_module = _load_seed()
        self.assertTrue(seed_module._inside_repository(variant / "demo"))
        self.assertFalse(seed_module._inside_repository(self.data_dir))

    def test_unwritable_directory_returns_a_json_storage_error(self) -> None:
        """Report a directory that cannot be created as JSON with exit code 2.

        Inputs: A data directory path below a regular file.
        Outputs: Exit code 2, empty stdout, and storage_error on stderr.
        Logic: The directory creation fails with an OSError inside initialize.
        Dependencies: _run_script and _stderr_json.
        """
        blocker = Path(self.temp.name) / "plain-file"
        blocker.write_text("synthetic", encoding="utf-8")
        completed = _run_script(SEED_SCRIPT, "--data-dir", str(blocker / "workspace"))
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("Traceback", completed.stderr)
        self.assertEqual(_stderr_json(completed)["error"]["code"], "storage_error")

    def test_failure_after_initialize_marks_a_partial_workspace(self) -> None:
        """Mark the workspace partial when the seed stops after creating the database.

        Inputs: A new directory and a synthetic ensure_plan failure.
        Outputs: The original error code with partial_workspace in its details.
        Logic: Patch Coach.ensure_plan in this process. The database stays for review.
        Dependencies: The seed module, unittest.mock, and CoachError.
        """
        seed_module = _load_seed()
        failure = CoachError("storage_error", "Synthetic plan failure.")
        with mock.patch.object(Coach, "ensure_plan", side_effect=failure):
            with self.assertRaises(CoachError) as caught:
                seed_module.seed(self.data_dir)
        self.assertEqual(caught.exception.code, "storage_error")
        self.assertTrue(caught.exception.details["partial_workspace"])
        self.assertIn("new directory", caught.exception.message)
        self.assertTrue(self.db.exists())


@unittest.skipUnless(MCP_AVAILABLE, "Install the optional mcp extra to run the history client tests.")
class ReadHistoryClientTests(unittest.TestCase):
    """Check the standalone history client against real server processes."""

    def setUp(self) -> None:
        """Seed one synthetic demo workspace.

        Inputs: None.
        Outputs: The data directory and the seed result.
        Logic: Use the seed command, so the client reads what the demo creates.
        Dependencies: tempfile and _seed.
        """
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "workspace"
        self.seeded = _seed(self, self.data_dir)["yesterday"]

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Delete the temporary directory.
        Dependencies: tempfile.
        """
        self.temp.cleanup()

    def test_reads_seeded_history_through_a_new_server(self) -> None:
        """Read the seeded attempt and match it with the store.

        Inputs: The seeded workspace and its problem ID.
        Outputs: Exit code 0, empty stderr, and JSON that matches Coach history.
        Logic: Compare IDs, revisions, results, minutes, and full snapshots.
        Dependencies: _run_script and _coach_history.
        """
        completed = _run_script(HISTORY_SCRIPT, "--data-dir", str(self.data_dir),
                                "--problem-id", self.seeded["problem_id"], "--snapshots")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        (attempt,) = output["attempts"]
        self.assertEqual((output["problem_id"], attempt["attempt_id"], attempt["revision"]),
                         (self.seeded["problem_id"], self.seeded["attempt_id"], 1))
        (entry,) = attempt["revisions"]
        self.assertEqual((entry["revision"], entry["submission_id"], entry["result"], entry["elapsed_minutes"]),
                         (1, self.seeded["submission_id"], "D", 12))
        stored = _coach_history(self.data_dir / DB_NAME, self.seeded["problem_id"])
        self.assertEqual(entry["snapshot"], stored["attempts"][0]["revisions"][0]["snapshot"])

    def test_service_and_startup_errors_go_to_stderr(self) -> None:
        """Separate a Coach ok=false result from a server that cannot start.

        Inputs: An unknown problem ID, then an empty directory.
        Outputs: Exit code 4 with not_found, then exit code 2 with not_initialized.
        Logic: stdout stays empty on failure. The empty directory stays empty.
        Dependencies: _run_script.
        """
        completed = _run_script(HISTORY_SCRIPT, "--data-dir", str(self.data_dir), "--problem-id", "synthetic:none")
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(completed.stdout, "")
        error = _stderr_json(completed)
        self.assertEqual((error["source"], error["error"]["code"]), ("service", "not_found"))
        empty = Path(self.temp.name) / "empty"
        empty.mkdir()
        completed = _run_script(HISTORY_SCRIPT, "--data-dir", str(empty), "--problem-id", "leetcode:1")
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, "")
        error = _stderr_json(completed)
        self.assertEqual((error["source"], error["error"]["code"]), ("server_startup", "not_initialized"))
        self.assertEqual(list(empty.iterdir()), [])

    def test_tool_error_is_distinct_from_a_service_error(self) -> None:
        """Classify an MCP tool error apart from ok=false.

        Inputs: Synthetic CallToolResult objects.
        Outputs: Exit code 3 for isError and for a missing envelope, 4 for ok=false.
        Logic: Use the client's classifier without a server.
        Dependencies: The history client module and mcp.types.
        """
        from mcp.types import CallToolResult, TextContent

        client = _load_history_client()
        code, payload = client.interpret(CallToolResult(
            content=[TextContent(type="text", text="Invalid arguments")], is_error=True))
        self.assertEqual((code, payload["source"], payload["message"]), (3, "mcp_tool_error", "Invalid arguments"))
        code, payload = client.interpret(CallToolResult(content=[], structured_content={"data": {}}))
        self.assertEqual((code, payload["source"]), (3, "mcp_tool_error"))
        failure = {"ok": False, "error": {"code": "storage_error", "message": "m", "details": None}}
        code, payload = client.interpret(CallToolResult(content=[], structured_content=failure))
        self.assertEqual((code, payload["error"]["code"]), (4, "storage_error"))


@unittest.skipUnless(DEMO_AVAILABLE, SKIP_REASON)
class ChatDemoEndToEndTests(unittest.TestCase):
    """Run the README demo with a scripted model, a real server, and the history client."""

    def setUp(self) -> None:
        """Seed one synthetic demo workspace and load the chat host.

        Inputs: None.
        Outputs: The data directory, the seed result, and a trace list.
        Logic: Use the same commands as the README.
        Dependencies: tempfile, _seed, and the chat host test module.
        """
        import test_mcp_chat_host

        self.chat = test_mcp_chat_host.chat
        self.recorder_class = test_mcp_chat_host.WireRecorder
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "workspace"
        self.seed = _seed(self, self.data_dir)
        self.today = self.seed["today"]["training_date"]
        self.lines: list[str] = []

    def tearDown(self) -> None:
        """Remove synthetic data.

        Inputs: The fixture from setUp.
        Outputs: None.
        Logic: Delete the temporary directory.
        Dependencies: tempfile.
        """
        self.temp.cleanup()

    def _plan_read(self, messages: list) -> list:
        """Read today's plan without creating it.

        Inputs: The message history.
        Outputs: One plan tool call.
        Logic: The Skill always reads first. The date is fixed to the seed's today,
        so the test does not depend on midnight in Tokyo.
        Dependencies: ToolCallPart.
        """
        from pydantic_ai.messages import ToolCallPart

        return [ToolCallPart(PLAN_TOOL, {"training_date": self.today})]

    def _plan_create(self, messages: list) -> list:
        """Create today's plan after the read returned missing.

        Inputs: The message history.
        Outputs: One plan tool call with create_if_missing true.
        Logic: The user asked to continue training, so creation is allowed.
        Dependencies: ToolCallPart.
        """
        from pydantic_ai.messages import ToolCallPart

        return [ToolCallPart(PLAN_TOOL, {"training_date": self.today, "create_if_missing": True})]

    def _plan_reply(self, messages: list) -> str:
        """Describe the first plan item as the model would.

        Inputs: The message history.
        Outputs: Reply text with the problem ID and attempt ID.
        Logic: Read the latest plan return.
        Dependencies: _last_return.
        """
        item = _last_return(messages, PLAN_TOOL)["data"]["items"][0]
        return f"Continue {item['problem_id']} (attempt {item['attempt_id']}) first."

    def _receipt_reply(self, messages: list) -> str:
        """Report the feedback receipt as the model would.

        Inputs: The message history.
        Outputs: Reply text with the receipt fields.
        Logic: Read the latest feedback return.
        Dependencies: _last_return.
        """
        data = _last_return(messages, FEEDBACK_TOOL)["data"]
        return f"Saved C / 28: revision {data['revision']}, submission {data['submission_id']}."

    def _chat(self, script: ScriptedModel) -> tuple[list, Any, Any]:
        """Run both demo turns on one host, then close the host and its server.

        Inputs: The scripted model.
        Outputs: The replies, the wire recorder, and the host ledger.
        Logic: The recorder sits between the host guard and MCP, so it sees real sends.
        Dependencies: chat.open_host, WireRecorder, and FunctionModel.
        """
        from pydantic_ai.models.function import FunctionModel

        recorders: list = []

        def inner(toolset: Any) -> Any:
            """Wrap the MCP toolset with a recorder.

            Inputs: The MCPToolset.
            Outputs: The recorder.
            Logic: Keep a handle for assertions.
            Dependencies: WireRecorder.
            """
            recorders.append(self.recorder_class(toolset))
            return recorders[0]

        async def flow() -> tuple[list, Any]:
            """Open the host and send both turns.

            Inputs: The enclosing script.
            Outputs: The replies and the ledger.
            Logic: One host keeps the message history across turns.
            Dependencies: chat.open_host.
            """
            skill = self.chat.load_skill(self.chat.DEFAULT_SKILL)
            with open(os.devnull, "w", encoding="utf-8") as server_log:
                async with self.chat.open_host(self.data_dir, FunctionModel(script), skill, self.lines.append,
                                               server_log=server_log, inner=inner) as host:
                    replies = [await host.ask(TURN_CONTINUE), await host.ask(TURN_FEEDBACK)]
                    return replies, host.ledger

        replies, ledger = asyncio.run(flow())
        self.assertEqual(script.steps, [], "The scripted model did not use every step.")
        return replies, recorders[0], ledger

    def test_continue_yesterday_record_c_and_read_back_after_exit(self) -> None:
        """Continue the seeded attempt, save C / 28, and read it back over a new server.

        Inputs: The seeded workspace and the two README turns.
        Outputs: The same attempt in both plans, one new C revision, and a matching history.
        Logic: Check real MCP sends, Coach records, and the history client output.
        Compare IDs, revisions, results, minutes, and snapshots.
        Dependencies: _chat, _run_script, _coach_history, and Coach.
        """
        seeded = self.seed["yesterday"]
        script = ScriptedModel([self._plan_read, self._plan_create, self._plan_reply,
                                _feedback_step({"result": "C", "elapsed_minutes": 28}), self._receipt_reply])
        replies, recorder, ledger = self._chat(script)
        self.assertEqual([name for name, _ in recorder.calls], [PLAN_TOOL, PLAN_TOOL, FEEDBACK_TOOL])
        plan_returns = _returns(script.seen[-1]["messages"], PLAN_TOOL)
        self.assertEqual(plan_returns[0].content["data"]["status"], "missing")
        created = plan_returns[1].content["data"]
        self.assertEqual((created["status"], created["created"], created["training_date"]), ("ready", True, self.today))
        (item,) = created["items"]
        self.assertEqual((item["problem_id"], item["attempt_id"], item["revision"]),
                         (seeded["problem_id"], seeded["attempt_id"], 1))
        self.assertEqual(item["feedback"], {"result": "D", "elapsed_minutes": 12})
        receipt = _last_return(script.seen[-1]["messages"], FEEDBACK_TOOL)["data"]
        (sent,) = ledger.sent
        self.assertEqual((receipt["status"], receipt["attempt_id"], receipt["revision"]),
                         ("applied", seeded["attempt_id"], 2))
        self.assertEqual(receipt["submission_id"], sent["submission_id"])
        self.assertEqual(recorder.calls[2][1], sent)
        self.assertEqual(sent["changes"], {"result": "C", "elapsed_minutes": 28})
        self.assertEqual(replies[0], f"Continue {seeded['problem_id']} (attempt {seeded['attempt_id']}) first.")
        self.assertIn(f"submission {receipt['submission_id']}", replies[1])
        self.assertIn(f"revision=2 submission_id={receipt['submission_id']}", "\n".join(self.lines))

        coach = Coach(self.data_dir / DB_NAME)
        try:
            today_plan = coach.get_plan(self.today)
            yesterday_plan = coach.get_plan(seeded["training_date"])
        finally:
            coach.close()
        self.assertEqual([entry["attempt_id"] for entry in today_plan["items"]], [seeded["attempt_id"]])
        self.assertEqual([entry["attempt_id"] for entry in yesterday_plan["items"]], [seeded["attempt_id"]])

        completed = _run_script(HISTORY_SCRIPT, "--data-dir", str(self.data_dir),
                                "--problem-id", item["problem_id"], "--snapshots")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        (attempt,) = output["attempts"]
        self.assertEqual((attempt["attempt_id"], attempt["revision"]), (seeded["attempt_id"], 2))
        rows = [(entry["revision"], entry["submission_id"], entry["result"], entry["elapsed_minutes"])
                for entry in attempt["revisions"]]
        self.assertEqual(rows, [(1, seeded["submission_id"], "D", 12), (2, receipt["submission_id"], "C", 28)])
        ids = [entry["submission_id"] for entry in attempt["revisions"]]
        self.assertEqual(ids.count(receipt["submission_id"]), 1)
        self.assertEqual([entry["result"] for entry in attempt["revisions"]].count("C"), 1)
        stored = _coach_history(self.data_dir / DB_NAME, item["problem_id"])
        self.assertEqual([entry["snapshot"] for entry in attempt["revisions"]],
                         [entry["snapshot"] for entry in stored["attempts"][0]["revisions"]])
        # Coach derives other summary fields from C, such as assistance.
        self.assertEqual((attempt["feedback"]["result"], attempt["feedback"]["elapsed_minutes"]), ("C", 28))


if __name__ == "__main__":
    unittest.main()
