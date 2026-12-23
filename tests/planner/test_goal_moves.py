"""What a person may do to a goal, its budget alert and what canceling it does, decided by the planner."""

import asyncio
import json
from decimal import Decimal

import pytest

from meta_harness import shown
from meta_harness.planner import goal_moves, plan_pass, sweep
from meta_harness.planner.store import AUTONOMY
from meta_harness.tasks.store import TRANSITIONS


def _goal(status: str = "active", autonomy: str = "standard", **fields) -> dict:
    return {
        "id": "g-1",
        "status": status,
        "autonomy": autonomy,
        "started_at": "2026-12-01T00:00:00+00:00",
        "max_usd": None,
        "budget_policy": "block",
        "budget_block_at": None,
        "budget_state": "ok",
        "spent_usd": "0",
        "cost_usd": "0",
        **fields,
    }


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_each_status_offers_its_owner_the_goals_controls_best_first_at_every_autonomy(autonomy):
    # Nothing here is a step Muxxy takes by itself at any level: each autonomy is offered the same.
    assert goal_moves.for_goal(_goal("active", autonomy)) == ["pause", "cancel", "change", "follow_up"]
    assert goal_moves.for_goal(_goal("paused", autonomy, started_at=None)) == ["start", "cancel", "change", "follow_up"]
    assert goal_moves.for_goal(_goal("paused", autonomy)) == ["resume", "cancel", "change", "follow_up"]
    assert goal_moves.for_goal(_goal("stalled", autonomy)) == ["resume", "cancel", "change", "follow_up"]
    assert goal_moves.for_goal(_goal("planning", autonomy)) == ["cancel", "change", "follow_up"]
    assert goal_moves.for_goal(_goal("met", autonomy)) == ["reopen", "follow_up"]
    assert goal_moves.for_goal(_goal("canceled", autonomy)) == ["reopen", "follow_up", "delete"]


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_a_goal_that_only_planned_offers_build_this_plan_once_its_plan_is_approved(autonomy):
    planned = _goal(
        "paused", autonomy, started_at=None, stops_after="plan", plan_approved_at="2026-12-04T15:00:00+00:00"
    )
    assert goal_moves.for_goal(planned) == ["build", "cancel", "change", "follow_up"]
    # Paused while it still plans: its plan is not approved, so there is nothing to build yet.
    assert goal_moves.for_goal(_goal("paused", autonomy, started_at=None, stops_after="plan")) == [
        "start",
        "cancel",
        "change",
        "follow_up",
    ]
    # Once it builds, it is a goal like any other.
    assert goal_moves.for_goal(_goal("active", autonomy, stops_after="build")) == [
        "pause",
        "cancel",
        "change",
        "follow_up",
    ]


def test_a_goal_at_work_under_its_approved_plan_or_that_only_planned_may_plan_again():
    approved = "2026-12-04T15:00:00+00:00"
    assert goal_moves.replannable(_goal("active", plan_approved_at=approved))
    assert goal_moves.replannable(_goal("stalled", plan_approved_at=approved))
    assert goal_moves.replannable(_goal("paused", stops_after="plan", plan_approved_at=approved))
    # Paused by its owner, ended, stopped by its budget or still planning: no move takes it back to planning.
    for status in ("paused", "met", "canceled", "budget_exhausted", "planning"):
        assert not goal_moves.replannable(_goal(status, plan_approved_at=approved))
    # Paused while it still plans: it has no approved plan to plan again.
    assert not goal_moves.replannable(_goal("paused", stops_after="plan"))


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_raising_the_budget_is_always_the_owners_and_comes_first_once_the_budget_stops_the_goal(autonomy):
    over = _goal("active", autonomy, max_usd="10", budget_block_at="11", cost_usd="10.50")
    assert goal_moves.for_goal(over) == ["raise_budget", "pause", "cancel", "change", "follow_up"]
    stopped = _goal("budget_exhausted", autonomy, max_usd="10", budget_block_at="11", cost_usd="11")
    assert goal_moves.for_goal(stopped) == ["raise_budget", "cancel", "change", "follow_up"]
    # A budget the deployment's policy only tracks stops nothing, so raising it is not asked.
    tracked = _goal("active", autonomy, max_usd="10", budget_policy="track", cost_usd="12")
    assert "raise_budget" not in goal_moves.for_goal(tracked)
    assert "raise_budget" not in goal_moves.for_goal(_goal("active", autonomy, max_usd="10", cost_usd="3"))


def test_a_goal_whose_work_an_outside_system_holds_still_offers_its_owner_only_the_goal_controls():
    held = _goal("active", standing={"state": "outside", "outside": "github_actions"})
    assert goal_moves.for_goal(held) == ["pause", "cancel", "change", "follow_up"]


def test_the_budget_alert_reads_the_spend_now_and_says_whether_the_budget_stops_the_goal():
    assert goal_moves.budget_alert(_goal(max_usd="10", cost_usd="4"))["state"] == "ok"
    over = goal_moves.budget_alert(_goal(max_usd="10", budget_block_at="11.00", cost_usd="10.5"))
    assert (over["state"], over["words"]) == ("over", "over budget, stops at $11.00")
    assert over["says"] == (
        "$10.50 spent of $10.00: over budget, stops at $11.00. The goal keeps running until it reaches that amount."
    )
    # The runs' cost is newer than the planner's last look: it decides.
    blocked = goal_moves.budget_alert(_goal(max_usd="10", budget_block_at="11.00", cost_usd="11", budget_state="over"))
    assert (blocked["state"], blocked["title"]) == ("blocked", "Stopped by its budget")
    tracked = goal_moves.budget_alert(_goal(max_usd="10", budget_policy="track", cost_usd="12"))
    assert tracked["words"] == "over budget, and it keeps going" and "only tracks spend" in tracked["says"]
    assert goal_moves.budget_alert(_goal("budget_exhausted", max_usd="10", cost_usd="1"))["state"] == "blocked"


def test_give_serves_the_moves_alert_and_phase_on_each_goal():
    intake = _goal("active", intake_at="2026-12-01T00:00:00+00:00")
    goals = [_goal("planning"), _goal("met"), intake]
    # The goal row serves both (service.rows): the moves and the alert from here, the planning phase from plan_pass.
    goal_moves.give(goals)
    plan_pass.give(goals)
    assert goals[0]["planning"] and not goals[0]["ended"] and goals[1]["ended"] and not goals[1]["planning"]
    assert goals[1]["moves"] == ["reopen", "follow_up"] and goals[0]["budget_alert"]["state"] == "ok"
    assert intake["planning"], "a watching goal's open intake shows its plan while the goal works"


def test_a_cancel_cancels_what_has_not_started_stops_what_runs_and_leaves_open_pull_requests():
    tasks = [
        {"id": "q", "status": "queued"},
        {"id": "b", "status": "blocked"},
        {"id": "r", "status": "running", "pr_url": "https://github.com/o/r/pull/1"},
        {"id": "p", "status": "ready", "pr_url": "https://github.com/o/r/pull/2"},
        {"id": "u", "status": "review_unresolved"},
        {"id": "c", "status": "closed", "pr_url": "https://github.com/o/r/pull/3"},
        # Sent back to the queue for a review round: its pull request stays open, as the cancel leaves it.
        {"id": "f", "status": "queued", "pr_url": "https://github.com/o/r/pull/4"},
        # A person took it over, and its workflow still runs: the cancel stops it as it stops a running one.
        {"id": "t", "status": "taken_over"},
    ]
    assert goal_moves.cancel_effect(tasks) == {"canceled": ["q", "b"], "stopped": ["r", "t"], "left": ["p", "f"]}


class _Tasks:
    """A task service that lists the goal's tasks and cancels as the real one does: a task whose workflow runs is
    only asked to stop."""

    def __init__(self, tasks: list[dict]):
        self.tasks = {task["id"]: dict(task) for task in tasks}

    def list(self, statuses: list[str] | None = None, goal_id: str | None = None, limit: int | None = 100) -> list:
        return [dict(task) for task in self.tasks.values() if statuses is None or task["status"] in statuses]

    def cancel(self, task_id: str, reason: str = "", actor: str | None = None, with_goal: bool = False) -> dict:
        task = self.tasks[task_id]
        task["ended_with_goal"] = with_goal
        if task["status"] in shown.LIVE:
            task["cancel_requested"] = True
        else:
            task["status"] = "canceled"
        return dict(task)


def test_the_cancel_dialog_counts_what_the_cancel_does_to_every_task():
    tasks = [
        {"id": f"{status}-{'pr' if pr else 'none'}", "status": status, **({"pr_url": "https://x/pull/1"} if pr else {})}
        for status in TRANSITIONS
        for pr in (False, True)
    ]

    said = goal_moves.cancel_effect(tasks)
    done = asyncio.run(sweep.cancel_goal_tasks({"id": "g-1"}, _Tasks(tasks), "dave"))

    assert done["errors"] == []
    assert said == {"canceled": done["canceled"], "stopped": done["stopping"], "left": done["left"]}


class _Events:
    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict, dict]] = []

    def emit(self, event_type: str, payload: dict, **fields) -> None:
        self.emitted.append((event_type, payload, fields))


def test_a_change_records_a_dict_or_a_list_as_json_a_reader_parses():
    events = _Events()
    reasons = {"o/a": "It holds the exports.", "o/b": "Its 'tests' run them."}
    goal = {"id": "g-1", "repo_reasons": None, "repos": ["o/c"], "start_after_refs": [("o/c#1", "o/c")]}
    changed = {"repo_reasons": reasons, "repos": ["o/a", "o/b"], "start_after_refs": []}
    goal_moves.record_change(events, goal, changed, "ana")
    [(kind, payload, fields)] = events.emitted
    assert kind == "goal_changed" and fields["tags"] == {"goal_id": "g-1"}
    changes = payload["changes"]
    assert json.loads(changes["repo_reasons"]["from"]) == reasons and changes["repo_reasons"]["to"] is None
    assert json.loads(changes["repos"]["from"]) == ["o/a", "o/b"] and json.loads(changes["repos"]["to"]) == ["o/c"]
    assert json.loads(changes["start_after_refs"]["to"]) == [["o/c#1", "o/c"]]


def test_a_change_records_any_other_value_as_its_text_and_an_empty_one_as_null():
    events = _Events()
    goal = {"id": "g-1", "status": "active", "max_usd": Decimal("12.50"), "auto_merge": True, "label": None}
    goal_moves.record_change(events, goal, {"status": "paused", "max_usd": None, "auto_merge": False}, "ana")
    [(_, payload, _)] = events.emitted
    assert payload["changes"] == {
        "status": {"from": "paused", "to": "active"},
        "max_usd": {"from": None, "to": "12.50"},
        "auto_merge": {"from": "False", "to": "True"},
    }
    goal_moves.record_change(events, goal, {}, "ana")
    assert len(events.emitted) == 1


def test_check_for_new_issues_is_offered_only_for_a_goal_that_watches_a_label():
    watch = {"repos": ["a/b"], "since": "2026-12-01T00:00:00+00:00", "stopped_at": None}
    assert goal_moves.for_goal(_goal("active", watch=watch)) == ["sweep", "pause", "cancel", "change", "follow_up"]
    stopped = {**watch, "stopped_at": "2026-12-02T00:00:00+00:00"}
    assert goal_moves.for_goal(_goal("active", watch=stopped)) == ["pause", "cancel", "change", "follow_up"]
    assert goal_moves.for_goal(_goal("paused", watch=watch)) == ["resume", "cancel", "change", "follow_up"]
