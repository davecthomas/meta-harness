"""What the planner records of the issues that nothing moves, at the end of each sweep of a goal (planner/stuck.py look):
when it first found each one still, that it is stuck, and Muxxy's own one try to plan it again. test_stuck_goal.py has
what a read makes of those records."""

import json
import logging
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meta_harness import db, problems
from meta_harness.planner import (
    actions,
    check_limits,
    intake,
    issue_standing,
    needs,
    planning,
    plans,
    store,
    stuck,
)

from .test_intake import _approve, _ends, _goal, _joins, _link, _made, _planning, _sweep, _turn_of_plan, _work_tasks
from .test_intake import budgets_stop, client, parts, yolo_offered  # noqa: F401
from .test_planner import _label, migrated, registry  # noqa: F401

# Fixtures come from the files they are imported from, so a test's parameter shares their name.
# ruff: noqa: F811
pytestmark = pytest.mark.db
AT = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
LATER = AT + stuck.AFTER
STUCK_EVENTS = ("issue_stuck", "issue_planned_again", "issue_unstuck")


async def _fails(*args: Any, **more: Any) -> None:
    raise planning.PlanError("no model answered")


@pytest.fixture
def waiting(client, parts, monkeypatch) -> tuple[dict[str, Any], str]:
    """A watching goal and an issue whose planning run cannot start: nothing moves it."""
    _, tracker, _ = parts
    monkeypatch.setattr(planning, "start", _fails)
    label = _label()
    goal = _made(client, label)
    ref = _joins(client, tracker, label)
    _again_from_now(ref)
    return goal, ref


def _again_from_now(ref: str) -> None:
    """Forgets what the sweep that took the issue in recorded, so that a test gives each look its time."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.issue_link SET still_since = NULL, stuck_at = NULL, stuck_step_at = NULL WHERE ref = %s",
            (ref,),
        )


def _waited(ref: str) -> None:
    """The issue's recorded waits, each as if it had begun that much earlier."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.issue_link SET still_since = still_since - %s, stuck_at = stuck_at - %s WHERE ref = %s",
            (stuck.AFTER, stuck.AFTER, ref),
        )


class Plans:
    """Stands in for plan_issue_again.planner's plan."""

    def __init__(self, lifted: bool = False) -> None:
        self.asked: list[tuple[str, str]] = []
        self.lifted = lifted

    async def __call__(self, goal_id: str, ref: str, who: str) -> dict[str, Any]:
        self.asked.append((ref, who))
        return {"ref": ref, "lifted": self.lifted, "said": [] if self.lifted else ["No run started."]}


def _look(client, parts, goal: dict[str, Any], at: datetime, plan: Any = None) -> str | None:
    events, _, tasks = parts
    return client.portal.call(lambda: stuck.look(goal["id"], tasks, events, plan or Plans(), at))


def _said(events: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(kind, body) for kind, body in events.events if kind in STUCK_EVENTS]


def _asked(goal: dict[str, Any], tasks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    return [n for n in needs.of_goal(_goal(goal["id"]), tasks or []) if n["action"] == actions.STUCK_ISSUE]


def _logged(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.ERROR and "is stuck" in r.getMessage()]


def test_an_issue_is_logged_and_said_to_be_stuck_once_however_often_it_is_looked_at(client, parts, waiting, caplog):
    goal, ref = waiting
    events = parts[0]
    caplog.set_level(logging.ERROR, logger="meta_harness.planner")

    _look(client, parts, goal, AT)
    assert datetime.fromisoformat(_link(ref)["still_since"]) == AT and _link(ref)["stuck_at"] is None
    _look(client, parts, goal, LATER - timedelta(seconds=1))
    assert _logged(caplog) == [] and _said(events) == [], "a sweep may still move it"

    for more in range(3):
        _look(client, parts, goal, LATER + timedelta(minutes=more))

    [logged] = _logged(caplog)
    assert (logged.args, logged.problem) == ((ref, goal["id"]), "defect"), "Muxxy's own fault: System health lists it"
    assert logged.getMessage() == (
        f"issue {ref} of goal {goal['id']} is stuck: "
        "nothing in the goal is running, queued, asked of a person or waited on"
    )
    known = problems.hashed("meta_harness.planner", str(logged.msg))
    assert problems.signature(logged) == problems.with_path(known, "src/meta_harness/planner/actions.py"), (
        "System health keeps one problem for it: its name holds the file that logs it"
    )
    [body] = [body for kind, body in _said(events) if kind == "issue_stuck"]
    assert body == {"ref": ref, "goal_id": goal["id"], "cause": "Muxxy did not start a planning run for it."}


def test_muxxy_plans_a_stuck_issue_again_once_and_asks_only_after(client, parts, waiting):
    goal, ref = waiting
    events, plan = parts[0], Plans()

    _look(client, parts, goal, AT, plan)
    assert plan.asked == [] and _asked(goal) == []
    failed = _look(client, parts, goal, LATER, plan)

    assert plan.asked == [(ref, "planner")], "the unasked planning's own limits apply to it"
    assert failed == f"{ref} is stuck, and could not be planned again: No run started."
    assert _said(events)[-1] == ("issue_planned_again", {"ref": ref, "goal_id": goal["id"], "started": False})
    [need] = _asked(goal)
    assert need["ref"] == ref and "Muxxy tried to plan it again, and that did not help." in need["what"]

    for hours in range(1, 4):
        _look(client, parts, goal, LATER + timedelta(hours=hours), plan)
    assert len(plan.asked) == 1, "one try, however long it stays stuck"


def test_an_issue_is_no_longer_stuck_once_a_need_asks_about_the_run_it_was_given_to(
    client, parts, waiting, monkeypatch
):
    """Which issues a run was given is on the goal's record, so the list of needs and the planner's look both read it."""
    goal, ref = waiting
    _look(client, parts, goal, AT)
    _look(client, parts, goal, LATER)
    assert [need["ref"] for need in _asked(goal)] == [ref]
    with db.session(autocommit=True) as conn:
        issues = [{"ref": ref, "repo": "o/r", "title": "Fix it"}]
        plans.save(conn, goal["id"], [], [], "planned", "planner", task_id="t-run", issues=issues)
    asks = {"what": "", "ref": "", "action": "open_task", "task_id": "t-run", "pr_url": ""}
    monkeypatch.setattr(check_limits, "for_goal", lambda goal: [asks])

    assert _asked(goal) == []
    _look(client, parts, goal, LATER + timedelta(minutes=1))
    after = _link(ref)
    assert after is not None and after["still_since"] is None


def test_two_planners_that_read_at_once_log_it_once_and_take_one_step(client, parts, waiting, monkeypatch, caplog):
    """A deploy runs two planners side by side for a few seconds: the second looks once the first has read the goal's
    issues, and before the first records anything."""
    goal, ref = waiting
    events, _, tasks = parts
    first, read, taken = Plans(), issue_standing.read, []
    _look(client, parts, goal, AT, first)

    def with_a_second_planner(*args: Any) -> issue_standing.Records:
        found = read(*args)
        monkeypatch.setattr(issue_standing, "read", read)
        taken.append(stuck._mark(goal["id"], tasks, events, LATER))
        return found

    monkeypatch.setattr(issue_standing, "read", with_a_second_planner)
    _look(client, parts, goal, LATER, first)

    assert (taken, first.asked) == ([ref], []), "the second took the step, so the first does not"
    assert len(_logged(caplog)) == 1 and [kind for kind, _ in _said(events)] == ["issue_stuck"]


def test_a_goal_that_asks_its_owner_is_asked_at_once_and_muxxy_plans_nothing(client, parts, waiting):
    goal, ref = waiting
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET watch = NULL, goal_type = 'issues' WHERE id = %s", (goal["id"],))
        conn.execute(
            "UPDATE planner.issue_link SET held_reason = NULL, held_kind = NULL, planned_at = now() WHERE ref = %s",
            (ref,),
        )
    plan = Plans()
    _look(client, parts, goal, AT, plan)
    _look(client, parts, goal, LATER, plan)

    assert plan.asked == []
    [need] = _asked(goal)
    assert (need["ref"], need["held_buttons"]) == (ref, ["plan_again_issue", "open_issue", "remove_issue"])


def test_the_wait_starts_again_once_the_goal_is_paused_and_resumed(client, parts, waiting):
    """A paused goal gives its issues no step, so the time it was paused is no wait for one."""
    goal, ref = waiting
    _look(client, parts, goal, AT)
    with db.session(autocommit=True) as conn:
        store.update(conn, goal["id"], status="paused")
        store.update(conn, goal["id"], status="active")

    _look(client, parts, goal, LATER)

    assert datetime.fromisoformat(_link(ref)["still_since"]) == LATER and _link(ref)["stuck_at"] is None


def test_a_read_records_nothing(client, parts, waiting):
    goal, ref = waiting
    assert _asked(goal) == [] and _link(ref)["still_since"] is None
    _look(client, parts, goal, AT)
    before = _link(ref)
    assert _asked(goal) == [] and _link(ref) == before, "nor takes Muxxy's own step"


def test_a_fresh_process_still_finds_the_issue_stuck(client, parts, waiting):
    """A deploy once started the 15 minutes again, since only the planner's memory held them."""
    goal, ref = waiting
    _look(client, parts, goal, AT)
    _look(client, parts, goal, LATER)
    code = (
        "import json, sys\n"
        "from meta_harness import db\n"
        "from meta_harness.planner import needs, store\n"
        "from meta_harness.work import Work\n"
        "with Work.for_deployment('a test').run(), db.session(autocommit=True) as conn:\n"
        "    goal = store.get(conn, sys.argv[1])\n"
        "    found = needs.of_goal(goal, [])\n"
        "print(json.dumps([[need['action'], need['ref']] for need in found]))\n"
    )

    read = subprocess.run([sys.executable, "-c", code, goal["id"]], capture_output=True, text=True, timeout=60)

    assert read.returncode == 0, read.stderr
    assert [actions.STUCK_ISSUE, ref] in json.loads(read.stdout.splitlines()[-1])


def test_a_sweep_plans_a_stuck_issue_again_and_says_when_it_moves(client, parts, monkeypatch):
    """The planner opened the goal's intake, its run never started, and nothing started it again: an intake this
    planner opened is taken as one still starting. A second issue joined after it opened, which no intake would plan."""
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)

    async def opens_only(goal: dict[str, Any], *args: Any) -> None:
        intake._open(goal["id"])

    with monkeypatch.context() as stopped:
        stopped.setattr(intake, "start", opens_only)
        first = _joins(client, tracker, label, title="Fix this")
        second = _joins(client, tracker, label, title="Fix that")
        _sweep(client, goal)
    assert _planning(tasks, goal) == [] and _link(first)["still_since"] and _link(second)["still_since"]
    for ref in (first, second):
        _waited(ref)

    _sweep(client, goal)

    [run] = _planning(tasks, goal)
    assert _goal(goal["id"])["plan_task_id"] == run["id"]
    assert all(f"## {ref} " in run["description"] for ref in (first, second)), "it plans the one that joined later too"
    [again] = [body for kind, body in _said(events) if kind == "issue_planned_again"]
    assert again["started"] is True and _asked(goal, [run]) == []

    _sweep(client, goal)
    assert _planning(tasks, goal) == [run], "its one try"
    _ends(events, run)
    _turn_of_plan(client, goal)
    _approve(client, goal)
    _sweep(client, goal)

    assert {first, second} <= _work_tasks(tasks, goal)
    assert {body["ref"] for kind, body in _said(events) if kind == "issue_unstuck"} == {first, second}
    for ref in (first, second):
        assert [_link(ref)[mark] for mark in stuck.MARKS] == [None, None, None], "a later wait is a new one"
