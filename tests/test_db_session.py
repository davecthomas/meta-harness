"""Every connection that reads users' rows says who is asking (docs/specs/service-classes/05-database.md).

`db.session(work)` opens a connection and tells the database who the work reads as, so the row policies of the
users' tables can hold a user to their own goals whatever the query says. NOT_MOVED lists the files that still open
a connection with `db.connect`, which says nobody. The list only shrinks: open the connection with `db.session`,
then take the file out.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
CONNECTS = re.compile(r"\bdb\.connect\(")

NOT_MOVED = {
    "acting.py",
    "cli.py",
    "config/store.py",
    "costs/api.py",
    "health/filing.py",
    "health/fixing.py",
    "health/spend.py",
    "health/starting.py",
    "health/store.py",
    "health/summary.py",
    "health/verifying.py",
    "overrides.py",
    "owners.py",
    "planner/aside.py",
    "planner/aside_api.py",
    "planner/assignees.py",
    "planner/auto_split.py",
    "planner/base_fix.py",
    "planner/budget_api.py",
    "planner/cancel_issues.py",
    "planner/close_removed.py",
    "planner/covered.py",
    "planner/enrich.py",
    "planner/epics.py",
    "planner/fix_issue.py",
    "planner/follow_ups.py",
    "planner/github_api.py",
    "planner/health_api.py",
    "planner/informs.py",
    "planner/issue_fix.py",
    "planner/narratives.py",
    "planner/needs.py",
    "planner/next_steps.py",
    "planner/outside_api.py",
    "planner/overview.py",
    "planner/plan_api.py",
    "planner/plan_review.py",
    "planner/planning.py",
    "planner/ready.py",
    "planner/ready_api.py",
    "planner/repo_health.py",
    "planner/security_alerts.py",
    "planner/service.py",
    "planner/similar_goals.py",
    "planner/sizing_api.py",
    "planner/specs.py",
    "planner/split_issue.py",
    "planner/stuck_causes.py",
    "planner/suggestions.py",
    "planner/sweep.py",
    "planner/tracker_progress.py",
    "planner/tracker_replies.py",
    "planner/unstick_api.py",
    "planner/updates.py",
    "planner/user_keys_api.py",
    "planner/users.py",
    "planner/yolo.py",
    "run_service/activities.py",
    "run_service/base_checks.py",
    "run_service/base_repair.py",
    "run_service/goal_grants.py",
    "run_service/resume_activities.py",
    "run_service/task_activities.py",
    "run_service/writing.py",
    "scheduler/admission.py",
    "scheduler/holds.py",
    "spend.py",
    "supervisor/ledger.py",
    "supervisor/loop.py",
    "tasks/service.py",
    "trackers/own.py",
}


def _connecting() -> set[str]:
    return {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "db.py" and CONNECTS.search(path.read_text())
    }


def test_no_new_file_opens_a_connection_that_says_nobody() -> None:
    new = sorted(_connecting() - NOT_MOVED)
    assert not new, f"open the connection with db.session(work), which says who is asking: {new}"


def test_a_file_that_moved_is_taken_out_of_the_list() -> None:
    moved = sorted(NOT_MOVED - _connecting())
    assert not moved, f"these no longer call db.connect: take them out of NOT_MOVED: {moved}"
