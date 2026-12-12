"""The buttons a task's page draws are served with its standing (moves.served), at every level of autonomy: a
step Muxxy takes itself is never offered, a person is offered what is theirs, best first, and work an outside
system holds offers nothing. These run without Postgres."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import budget_request
from meta_harness.planner.service import supervisor_late
from meta_harness.scheduler import holds
from meta_harness.supervisor import moves
from meta_harness.supervisor.rules import Facts, decide, over

LEVELS = ("ask", "standard", "full", "yolo")


def _served(facts: Facts, **task: object) -> dict:
    """The standing the Task API serves for a task in these facts: the supervisor's decision as its record saves
    it, then moves.served with the task's live fields."""
    decision = decide(facts)
    standing = {
        "owner": decision.owner,
        "situation": decision.situation,
        "reason": decision.reason,
        "moves": list(decision.moves),
        "over": over(decision.owner, decision.situation),
        "system": decision.system,
    }
    live = {"status": facts.status, "waiting_on": facts.waiting_on, "task_type": "issue", **task}
    served = moves.served(standing, live, facts.autonomy)
    assert served is not None
    return served


@pytest.mark.parametrize("autonomy", LEVELS)
def test_merge_is_offered_only_where_muxxy_does_not_merge_itself(autonomy):
    """A ready pull request of a goal that merges by itself: Muxxy merges it, so no Merge is drawn, except on a
    goal that asks before each step, where Merge is the first button."""
    served = _served(Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="clean", autonomy=autonomy))
    if autonomy == "ask":
        assert served["recommended"] == "merge" and served["moves"][0] == "merge"
    else:
        assert "merge" not in served["moves"] and served["recommended"] is None
        assert served["moves"] == ["cancel"], "a person may always stop work that has not ended"


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_ready_task_of_a_goal_that_does_not_merge_offers_merge_at_every_level(autonomy):
    served = _served(Facts("ready", pull="open", goal="active", mergeable="clean", autonomy=autonomy))
    assert served["recommended"] == "merge"
    assert served["moves"] == ["merge", "cancel"]


@pytest.mark.parametrize("autonomy", LEVELS)
def test_retry_is_offered_only_where_the_task_manager_does_not_retry_itself(autonomy):
    served = _served(
        Facts("failed", goal="active", failure="transient", retry_due=True, autonomy=autonomy),
        status_reason="WorkerShutdown",
    )
    if autonomy == "ask":
        assert served["recommended"] == "retry"
    else:
        assert "retry" not in served["moves"] and served["recommended"] is None
    assert "cancel" not in served["moves"], "a failed task has ended: the Task API refuses to cancel it"
    assert served["diagnosis"]["kind"] == "infrastructure"


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_failed_task_a_person_has_offers_retry_and_never_a_cancel_the_task_api_refuses(autonomy):
    # With no drives left, so a person has it at YOLO too: there Muxxy presses Retry itself while it may.
    stopped = Facts("failed", goal="active", failure="permanent", autonomy=autonomy, drives_left=False)
    served = _served(stopped, status_reason="x")
    if autonomy in ("full", "yolo"):
        assert served["situation"] == "set_aside"
    # Retry stays a choice, and none is marked: no move offered addresses what stopped the task (VL-15038).
    assert served["moves"] == ["retry"] and served["recommended"] is None


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_budget_hold_offers_its_panel_while_the_task_still_waits(autonomy):
    facts = Facts("running", workflow="running", goal="active", waiting_on="budget", autonomy=autonomy)
    goal_hold = budget_request.hold_reason("run 2", "3", budget_request.goal_why("g-1", "9", "10", "0.5", 2))
    served = _served(facts, status_reason=goal_hold)
    assert served["moves"] == ["raise_task_budget", "end_task", "cancel"]
    assert served["recommended"] == "raise_task_budget"
    # The goal's budget, as the page's panel offers it from the same reason (budget_request.for).
    assert served["diagnosis"]["kind"] == "budget_hold_goal"
    # The record is a pass behind: the task was answered and runs on, so its form is gone at once.
    gone = _served(facts, waiting_on="")
    assert gone["moves"] == ["cancel"]
    assert gone["recommended"] is None


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_hold_at_its_own_limit_is_ended_by_muxxy_where_it_asks_nobody(autonomy):
    facts = Facts("running", workflow="running", goal="active", waiting_on="budget", own_limit=True, autonomy=autonomy)
    served = _served(facts)
    if autonomy in ("full", "yolo"):
        assert served["owner"] == "supervisor" and served["moves"] == ["cancel"]
    else:
        assert served["moves"][:2] == ["raise_task_budget", "end_task"]


@pytest.mark.parametrize("autonomy", LEVELS)
@pytest.mark.parametrize(
    ("waiting_on", "offered"),
    [
        ("review", ["proceed_review"]),
        ("operator_review", ["give_verdict", "release_review"]),
        ("workflow_change", ["approve_workflow_change", "cancel"]),
    ],
)
def test_a_wait_on_a_person_offers_the_moves_its_panel_draws(autonomy, waiting_on, offered):
    # A review a person took over is theirs while they hold it: they give the verdict or give it back.
    claimed = {"review_claimed_by": "ann"} if waiting_on == "operator_review" else {}
    served = _served(
        Facts("running", workflow="running", goal="active", waiting_on=waiting_on, autonomy=autonomy), **claimed
    )
    assert served["moves"][: len(offered)] == offered
    assert served["recommended"] == offered[0]
    answered = Facts("running", workflow="running", goal="active", waiting_on=waiting_on, autonomy=autonomy)
    assert _served(answered, waiting_on="")["moves"] == ["cancel"], "once answered, only what is always open"


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_canceled_task_may_be_run_again_by_a_person(autonomy):
    served = _served(Facts("canceled", goal="active", autonomy=autonomy))
    assert served["moves"] == ["retry"] and served["recommended"] is None
    planning = _served(Facts("canceled", goal="active", autonomy=autonomy), task_type="plan")
    assert planning["moves"] == []


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_running_review_may_be_taken_over_where_the_goal_asks(autonomy):
    """At Assertive and YOLO the owner left the review to the agent, so no take-over is offered."""
    facts = Facts("running", workflow="running", goal="active", autonomy=autonomy)
    offered = ["cancel"] if autonomy in ("full", "yolo") else ["take_over_review", "cancel"]
    assert _served(facts, pr_url="https://github.com/o/r/pull/1")["moves"] == offered
    held = _served(facts, pr_url="https://github.com/o/r/pull/1", review_claimed_by="ann")
    assert held["moves"] == ["release_review", "cancel"], "whoever holds it may give it back"
    assert _served(facts, cancel_requested=True)["moves"] == []


@pytest.mark.parametrize("autonomy", LEVELS)
def test_work_an_outside_system_holds_offers_nothing(autonomy):
    for facts in (
        Facts("failed", goal="active", failure="transient", retry_due=True, outside="github_api", autonomy=autonomy),
        Facts("running", workflow="unknown", goal="active", autonomy=autonomy),
        Facts("queued", goal="active", needs_down=("model_provider",), autonomy=autonomy),
    ):
        served = _served(facts, pr_url="https://github.com/o/r/pull/1")
        assert served["owner"] == "outside"
        assert (served["moves"], served["recommended"]) == ([], None)


# What a person may do whoever has the task, and no step of Muxxy's at any level (moves.served).
PERSONS_ALWAYS = ("cancel", "retry", "release_review")


@pytest.mark.parametrize(
    ("facts", "task"),
    [
        (Facts("running", workflow="running", goal="active"), {"pr_url": "https://github.com/o/r/pull/1"}),
        (Facts("running", workflow="running", goal="active"), {"review_claimed_by": "ann"}),
        (Facts("running", workflow="running", goal="active", waiting_on="budget"), {}),
        (Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="clean"), {}),
        (Facts("ready", pull="open", goal="active", mergeable="conflict"), {}),
        (Facts("failed", goal="active", failure="transient", retry_due=True), {"status_reason": "x"}),
        (Facts("failed", goal="active", failure="permanent"), {"status_reason": "x"}),
        (Facts("failed", goal="active", permission="model_key"), {"status_reason": "x"}),
        (Facts("canceled", goal="active"), {}),
    ],
)
def test_at_yolo_a_tasks_moves_hold_only_the_persons(facts, task):
    """Each move is one the Task Manager ranked for a person, or one a person may always take: none is a step
    Muxxy takes itself at YOLO, such as taking over a running review."""
    yolo = dataclasses.replace(facts, autonomy="yolo")
    decision = decide(yolo)
    asked = decision.moves if decision.owner == "operator" or decision.situation == "set_aside" else ()
    served = _served(yolo, **task)
    assert not set(served["moves"]) & set(moves.MUXXYS_AT_ASKS_NOBODY), served["moves"]
    assert set(served["moves"]) <= {*asked, *PERSONS_ALWAYS}, (served["moves"], decision.kind)


def test_moves_and_the_rules_agree_on_which_levels_ask_nobody():
    from meta_harness import said
    from meta_harness.supervisor import rules

    assert moves.ASKS_NOBODY == rules.ASKS_NOBODY == said.BRIEF_AT


def test_a_task_with_no_standing_yet_is_served_none():
    assert moves.served(None, {"status": "queued"}) is None


@pytest.mark.parametrize(
    ("kind", "detail", "whose"),
    [
        ("goal_budget", {}, {"yours": True, "move": "raise_goal_budget", "restarting": False}),
        ("goal_status", {"status": "paused"}, {"yours": True, "move": "open_goal", "restarting": False}),
        ("goal_status", {"status": "active"}, {"yours": False, "move": None, "restarting": True}),
        ("kill_switch", {}, {"yours": True, "move": None, "restarting": False}),
        ("repo_area", {}, {"yours": False, "move": None, "restarting": False}),
        ("outside", {"system": "github_api"}, {"yours": False, "move": None, "restarting": False}),
    ],
)
def test_a_scheduler_hold_says_whose_it_is_to_lift(kind, detail, whose):
    """A goal's budget is its owner's at every level of autonomy: a spend limit is a hard cap. An outside system's
    hold is nobody's."""
    assert holds.whose(kind, detail) == whose


def test_the_supervisor_is_late_past_five_of_its_periods():
    now = datetime(2026, 12, 2, 10, tzinfo=UTC)
    assert not supervisor_late({"at": (now - timedelta(seconds=30)).isoformat()}, 60, now)
    assert supervisor_late({"at": (now - timedelta(minutes=20)).isoformat()}, 60, now)
    assert supervisor_late(None, 60, now)
    assert not supervisor_late(None, 0, now), "off is said as off, not as late"
    assert not supervisor_late({"at": (now - timedelta(minutes=8)).isoformat()}, 120, now)
