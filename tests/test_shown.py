"""One status for a task on every page (shown.py)."""

import re
from pathlib import Path

import pytest

from meta_harness import shown

STATUS_TS = Path(__file__).parents[1] / "console/src/components/status.ts"


def _task(status: str = "running", **more) -> dict:
    return {"id": "t-1", "status": status, **more}


@pytest.mark.parametrize(
    "task,goal,expected",
    [
        (_task("queued"), "active", "queued"),
        (_task("queued"), "paused", "paused_with_goal"),
        # 2026-12-05: a blocked task of a paused goal said "Blocked until" an issue that had closed.
        (_task("blocked"), "paused", "paused_with_goal"),
        (_task("running"), "active", "running"),
        (_task("running"), "paused", "pausing"),
        (_task("running", reason_kind="paused_with_goal"), "paused", "paused_with_goal"),
        (_task("running", pr_url="https://x/pull/1"), "active", "in_review"),
        # A review goes on while the goal is paused, and says so.
        (_task("running", pr_url="https://x/pull/1"), "paused", "in_review"),
        (_task("running", pr_url="https://x/pull/1", reason_kind="merge_checks_waiting"), "active", "merged"),
        (_task("running", waiting_on="budget"), "active", "needs_budget"),
        (
            _task("running", waiting_on="budget", budget_request={"manager": {"raising": True}}),
            "active",
            "raising_budget",
        ),
        (_task("running", waiting_on="review"), "paused", "review_window"),
        (_task("running", waiting_on="operator_review"), "active", "person_reviewing"),
        (_task("running", waiting_on="workflow_change"), "active", "needs_approval"),
        (_task("failed"), "paused", "failed"),
        (_task("closed", reason_kind="paused_with_goal"), "paused", "closed"),
        (_task("failed", standing={"owner": "outside"}), "active", "waits_outside"),
        (_task("queued", held={"kind": "outside"}), "paused", "waits_outside"),
        (_task("review_unresolved"), "paused", "review_unresolved"),
        (_task("queued"), None, "queued"),
    ],
)
def test_a_task_shows_one_status_from_its_own_state_and_its_goals(task, goal, expected):
    assert shown.of_task(task, goal) == expected


def test_every_name_a_task_can_show_has_a_label_in_the_console():
    labels = set(re.findall(r"^  ([a-z_]+): \{ label:", STATUS_TS.read_text(), re.M))
    assert not set(shown.NAMES) - labels


CONSOLE = Path(__file__).parents[1] / "console/src"
# A badge drawn from a task's or an issue's own stored status, with no served `shown` beside it.
RAW_BADGE = re.compile(r"<StatusBadge status=\{[^\n]*?\b(task_status|(?:task|t|i|issue|read)\??\.status)\b[^\n]*?/>")


def test_no_page_draws_a_tasks_badge_from_its_stored_status_alone():
    """Every page shows the served status (statusOf, or a row's `shown`): 2026-12-05 the Table said Blocked and
    the Board said Paused for one task, each by its own rule."""
    found = []
    for path in sorted(CONSOLE.rglob("*.tsx")):
        if ".test." in path.name:
            continue
        for line in path.read_text().splitlines():
            hit = RAW_BADGE.search(line)
            if hit and "shown" not in hit.group(0) and "statusOf(" not in hit.group(0):
                found.append(f"{path.relative_to(CONSOLE)}: {line.strip()[:120]}")
    assert found == []


def test_the_consoles_old_rules_for_a_tasks_label_are_gone():
    source = "\n".join(p.read_text() for p in CONSOLE.rglob("*.ts*") if ".test." not in p.name)
    for rule in ("withGoalPaused", "waitingStatus", "listedStatus", "cardStatus", "shownStatus("):
        assert rule not in source, rule


def test_a_pause_tells_every_page_that_the_goals_tasks_and_issues_changed():
    from meta_harness.events.types import CHANGES

    assert {"goal", "task", "issue", "needs"} <= set(CHANGES["goal_changed"])
