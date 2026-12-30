"""With the task policy's `remedies.retry` at 0, the Task Manager makes none of a task's own retries. A failed task it
would have retried goes to a person, with Retry as a move, and never sits with nobody (first principle 1). A try that
is none of the task's own still runs: after the outside system it waited on is back (principle 12), and after Muxxy's
own service restarted (principle 13)."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import said
from meta_harness.supervisor import failures, moves, rules
from meta_harness.supervisor.remedies.drive import Retry
from meta_harness.supervisor.rules import Facts, decide

OFF = Facts("failed", goal="active", failure=failures.TRANSIENT, retry_left=False)
CHANGE = "the pagination API that issue 412 adds"
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
RESTARTED = (
    "TaskFailed: run 1 on harness:a/b:c ended for good: run_harness failed (WorkerShutdown): WorkerShutdown: Worker "
    "is shutting down"
)


@pytest.mark.parametrize("goal", ["none", "active", "budget_exhausted"])
@pytest.mark.parametrize("due", [False, True])
def test_a_failure_outside_the_task_goes_to_a_person_with_retry_as_a_move(goal: str, due: bool):
    decision = decide(dataclasses.replace(OFF, goal=goal, retry_due=due))

    assert (decision.owner, decision.situation, decision.kind) == ("operator", "failed_retry_off", "failed_retry_off")
    assert decision.moves == ("retry", "cancel")
    assert not decision.action, "nothing waits for a retry that does not come"
    on = decide(dataclasses.replace(OFF, goal=goal, retry_due=due, retry_left=True))
    assert on.owner == "supervisor" and on.action == ("retry" if due else "wait")


def test_the_person_reads_why_and_what_to_do():
    decision = decide(OFF)
    text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
    assert text == (
        "The task failed on a problem outside it, and the task policy turns off Muxxy's retries. Retry it, or cancel "
        "it if you no longer want the work."
    )


@pytest.mark.parametrize("level", ["full", "yolo"])
def test_a_goal_that_asks_nobody_sets_it_aside_and_never_retries_it(level: str):
    decision = decide(dataclasses.replace(OFF, retry_due=True, autonomy=level))

    assert (decision.owner, decision.situation) == ("planner", rules.SET_ASIDE)
    assert decision.facts["cause"] == "failed_retry_off"
    assert moves.taken_at_yolo("failed_retry_off", dataclasses.replace(OFF, autonomy=level)) is None
    text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
    assert "turns off Muxxy's retries" in text, text


def test_a_yolo_goal_takes_no_retry_move_for_any_failed_task_with_the_remedy_off():
    """A failed task's move at YOLO runs it again through the retry remedy, whatever stop it is set aside from."""
    for situation in ("failed", "failed_long_ago", "failed_retries_used"):
        facts = dataclasses.replace(OFF, autonomy="yolo", failure=failures.PERMANENT, lift=failures.RUN)
        assert moves.taken_at_yolo(situation, facts) is None, situation
        assert moves.taken_at_yolo(situation, dataclasses.replace(facts, retry_left=True)) == "retry", situation
    parked = Facts("review_unresolved", pull="open", goal="active", autonomy="yolo", retry_left=False)
    assert moves.taken_at_yolo("review_unresolved", parked) == "retry", "a parked task's move is a review, not a retry"


def test_a_goal_that_asks_first_is_asked_with_retry_as_the_first_move():
    decision = decide(dataclasses.replace(OFF, retry_due=True, autonomy="ask"))
    assert (decision.owner, decision.kind, decision.moves[0]) == ("operator", "failed_retry_off", "retry")


def test_a_try_that_is_none_of_the_tasks_own_still_runs():
    back = decide(dataclasses.replace(OFF, after_outside=True))
    assert (back.owner, back.action, back.kind) == ("supervisor", "retry", "retry_after_outside")
    restarted = decide(dataclasses.replace(OFF, restarted=True, retry_due=True))
    assert (restarted.owner, restarted.action, restarted.kind) == ("supervisor", "retry", "retry_due")
    used = decide(dataclasses.replace(OFF, restarted=True, retry_due=True, drives_left=False, restart_retries=5))
    assert (used.owner, used.situation) == ("operator", "failed_restarts_used"), "its own cap still holds"


@pytest.mark.parametrize("moved", [False, True])
def test_a_task_that_needs_a_change_asks_a_person_at_once(moved: bool):
    """Nothing would end its wait: the rerun once the default branch moves is the retry remedy's."""
    waits = dataclasses.replace(OFF, lift=failures.WAIT, unmerged=True, change=CHANGE, retry_due=True, base_moved=moved)

    decision = decide(waits)

    assert (decision.owner, decision.kind) == ("operator", "waits_for_work_stale")
    assert decision.moves == ("retry", "edit_issue", "cancel")
    assert decision.facts == {"change": CHANGE}
    assert "turns off the Task Manager's retries" in decision.reason


def _failed(reason: str, ago: timedelta) -> dict:
    return {"status": "failed", "status_reason": reason, "status_changed_at": (NOW - ago).isoformat()}


def test_the_task_page_says_a_retry_is_coming_only_when_the_task_manager_makes_it():
    """The page reads the same rule: with the remedy off no retry of the task's own is coming, and one after a
    restart still is."""
    on, off = Retry().enabled({}), Retry().enabled({"remedies": {"retry": 0}})
    assert (on, off) == (True, False), "on unless the policy turns it off"
    outage = _failed("TaskFailed: every candidate failed (3 runs)", timedelta(minutes=6))
    none = rules.retry_coming(outage, NOW, enabled=off, failure="transient")
    assert none["coming"] is False and none["reason"] == ""
    assert rules.retry_coming(outage, NOW, enabled=on, failure="transient")["coming"] is True
    restarted = _failed(RESTARTED, timedelta(minutes=6))
    assert rules.retry_coming(restarted, NOW, enabled=off, failure="transient")["coming"] is True
