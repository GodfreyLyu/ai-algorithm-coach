"""Seed a new synthetic workspace for the Coach MCP chat demo through the Coach API.

The seed publishes yesterday's plan and saves one unfinished D report for its
attempt. It leaves today's plan missing, so the demo chat host must create it.
It refuses any directory that already holds a coach database.
"""

import argparse
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sqlite3
import sys
import uuid
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
try:
    import algorithm_coach  # noqa: F401
except ImportError:
    # Fall back to the source checkout when the package is not installed.
    sys.path.insert(0, str(ROOT / "src"))

from algorithm_coach.errors import CoachError
from algorithm_coach.mcp_server import DB_NAME
from algorithm_coach.service import Coach

# The demo uses one daily item, so yesterday's attempt is the whole plan.
DEMO_CONFIG = {"timezone": "Asia/Tokyo", "daily_count": 1}
# These synthetic facts describe an unfinished attempt from yesterday evening.
SEED_CHANGES = {"result": "D", "elapsed_minutes": 12}
SEED_LOCAL_TIME = time(21, 0)


def _inside_repository(data_dir: Path) -> bool:
    """Tell whether a directory is this repository or lies inside it.

    Inputs: An absolute data directory that may not exist yet.
    Outputs: True when the directory or one of its parents is the repository root.
    Logic: Compare paths, then compare existing paths by file identity. This also
    catches a differently cased path on a case-insensitive filesystem.
    Dependencies: ROOT and Path.samefile.
    """
    for candidate in (data_dir, *data_dir.parents):
        if candidate == ROOT:
            return True
        try:
            if candidate.exists() and candidate.samefile(ROOT):
                return True
        except OSError:
            continue
    return False


def _partial(code: str, message: str, data_dir: Path) -> CoachError:
    """Build the error for a seed that stopped after it created the database.

    Inputs: The original error code and message, and the data directory.
    Outputs: A CoachError that marks the workspace as partial.
    Logic: Keep the original code. Tell the user to start again in a new directory.
    Dependencies: CoachError.
    """
    return CoachError(code, f"{message} The directory now holds a partial demo workspace. "
                            "Run the seed again with a new directory.",
                      {"data_dir": str(data_dir), "partial_workspace": True})


def check_new_workspace(data_dir: Path) -> None:
    """Refuse a directory that cannot hold a new demo workspace.

    Inputs: An absolute data directory.
    Outputs: None. Raises CoachError when the directory is not usable.
    Logic: Reject an existing database file or link, so real records stay untouched.
    Reject paths inside this repository, so no database lands in the source tree.
    Dependencies: DB_NAME, ROOT, and CoachError.
    """
    database = data_dir / DB_NAME
    if database.exists() or database.is_symlink():
        raise CoachError("workspace_exists",
                         "The data directory already has a coach database. "
                         "The demo seed needs a new directory and left the existing one unchanged.",
                         {"data_dir": str(data_dir)})
    if _inside_repository(data_dir):
        raise CoachError("validation_error",
                         "Use a demo directory outside the repository, such as one from mktemp -d.",
                         {"data_dir": str(data_dir)})


def seed(data_dir: Path) -> dict:
    """Create the demo workspace, yesterday's plan, and one D report.

    Inputs: An absolute directory without a coach database.
    Outputs: Identity, dates, the seeded attempt, its receipt, and today's plan status.
    Logic: Initialize with DEMO_CONFIG. Use the workspace timezone for today and
    yesterday. Publish yesterday's plan, then save D with a timestamp from yesterday.
    Confirm through get_plan that today's plan is still missing.
    Map file and SQLite failures to storage_error. Mark any failure after this run
    created the database as a partial workspace.
    Dependencies: check_new_workspace, _partial, and the Coach initialize,
    ensure_plan, submit_feedback, and get_plan operations.
    """
    check_new_workspace(data_dir)
    coach = Coach(data_dir / DB_NAME)
    created = False
    try:
        initialized = coach.initialize(DEMO_CONFIG)
        if not initialized["initialized"]:
            raise CoachError("workspace_exists", "Another process initialized this directory first.",
                             {"data_dir": str(data_dir)})
        created = True
        timezone_name = initialized["config"]["config"]["timezone"]
        today = coach.resolve_training_date(None)
        yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        plan = coach.ensure_plan(yesterday)
        if plan.get("status") == "blocked" or len(plan["items"]) != 1:
            raise CoachError("seed_failed", "The demo plan for yesterday did not have exactly one item.",
                             {"training_date": yesterday})
        item = plan["items"][0]
        occurred_at = datetime.combine(date.fromisoformat(yesterday), SEED_LOCAL_TIME,
                                       ZoneInfo(timezone_name)).isoformat()
        submission_id = f"seed-demo-{uuid.uuid4().hex}"
        receipt = coach.submit_feedback(item["attempt_id"], submission_id, item["attempt"]["revision"],
                                        dict(SEED_CHANGES), "progress", occurred_at)
        try:
            coach.get_plan(today)
        except CoachError as exc:
            if exc.code != "not_found":
                raise
        else:
            raise CoachError("seed_failed", "Today's plan exists after the seed.", {"training_date": today})
        return {
            "data_dir": str(data_dir),
            "workspace_id": coach.get_workspace_identity()["workspace_id"],
            "timezone": timezone_name,
            "today": {"training_date": today, "plan_status": "missing"},
            "yesterday": {
                "training_date": yesterday, "plan_id": plan["id"],
                "problem_id": item["problem"]["id"], "title": item["problem"]["title"],
                "attempt_id": item["attempt_id"], "revision_before_seed": item["attempt"]["revision"],
                "revision": receipt["revision"], "submission_id": receipt["submission_id"],
                "occurred_at": occurred_at, **SEED_CHANGES,
            },
        }
    except CoachError as exc:
        if created:
            raise _partial(exc.code, exc.message, data_dir) from exc
        raise
    except (OSError, sqlite3.Error) as exc:
        message = "The demo workspace could not be created or written."
        if created:
            raise _partial("storage_error", message, data_dir) from exc
        raise CoachError("storage_error", message, {"data_dir": str(data_dir)}) from exc
    finally:
        coach.close()


def _parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Inputs: None.
    Outputs: A parser that requires the demo data directory.
    Logic: The directory must not hold a coach database yet.
    Dependencies: argparse.
    """
    parser = argparse.ArgumentParser(description="Seed a new synthetic workspace for the Coach MCP demo.")
    parser.add_argument("--data-dir", required=True, help="New demo directory outside this repository.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the seed and print its result.

    Inputs: Optional argument strings.
    Outputs: Exit code 0 on success or 2 on a refusal or failure.
    Logic: Print the seed result as JSON on stdout. Print errors as JSON on stderr.
    Dependencies: _parser, seed, json, and CoachError.
    """
    args = _parser().parse_args(argv)
    data_dir = Path(args.data_dir).expanduser().resolve()
    try:
        result = seed(data_dir)
    except CoachError as exc:
        print(json.dumps({"ok": False, "error": exc.as_dict()}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, "data": result}, ensure_ascii=False, indent=2))
    print(f"Seeded attempt {result['yesterday']['attempt_id']} on {result['yesterday']['training_date']}. "
          f"The plan for {result['today']['training_date']} is still missing.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
