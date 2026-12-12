"""What a person may do to a goal, its budget alert and what canceling it does, decided by the planner."""

import json
from decimal import Decimal

import pytest

from meta_harness.planner import goal_moves
from meta_harness.planner.store import AUTONOMY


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
    assert goal_moves.for_goal(_goal("active", autonomy)) == ["sweep", "pause", "cancel"]
    assert goal_moves.for_goal(_goal("paused", autonomy, started_at=None)) == ["start", "cancel"]
    assert goal_moves.for_goal(_goal("paused", autonomy)) == ["resume", "cancel"]
    assert goal_moves.for_goal(_goal("stalled", autonomy)) == ["resume", "cancel"]
    assert goal_moves.for_goal(_goal("planning", autonomy)) == ["cancel"]
    assert goal_moves.for_goal(_goal("met", autonomy)) == ["reopen"]
    assert goal_moves.for_goal(_goal("canceled", autonomy)) == ["reopen"]


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_a_goal_that_only_planned_offers_build_this_plan_once_its_plan_is_approved(autonomy):
    planned = _goal("paused", autonomy, started_at=None, plan_only=True, plan_approved_at="2026-12-04T15:00:00+00:00")
    assert goal_moves.for_goal(planned) == ["build", "cancel"]
    # Paused while it still plans: its plan is not approved, so there is nothing to build yet.
    assert goal_moves.for_goal(_goal("paused", autonomy, started_at=None, plan_only=True)) == ["start", "cancel"]
    # Once it builds, it is a goal like any other.
    assert goal_moves.for_goal(_goal("active", autonomy, plan_only=False)) == ["sweep", "pause", "cancel"]


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_raising_the_budget_is_always_the_owners_and_comes_first_once_the_budget_stops_the_goal(autonomy):
    over = _goal("active", autonomy, max_usd="10", budget_block_at="11", cost_usd="10.50")
    assert goal_moves.for_goal(over) == ["raise_budget", "sweep", "pause", "cancel"]
    stopped = _goal("budget_exhausted", autonomy, max_usd="10", budget_block_at="11", cost_usd="11")
    assert goal_moves.for_goal(stopped) == ["raise_budget", "cancel"]
    # A budget the deployment's policy only tracks stops nothing, so raising it is not asked.
    tracked = _goal("active", autonomy, max_usd="10", budget_policy="track", cost_usd="12")
    assert "raise_budget" not in goal_moves.for_goal(tracked)
    assert "raise_budget" not in goal_moves.for_goal(_goal("active", autonomy, max_usd="10", cost_usd="3"))


def test_a_goal_whose_work_an_outside_system_holds_still_offers_its_owner_only_the_goal_controls():
    held = _goal("active", standing={"state": "outside", "outside": "github_actions"})
    assert goal_moves.for_goal(held) == ["sweep", "pause", "cancel"]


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
    goals = [_goal("planning"), _goal("met")]
    goal_moves.give(goals)
    assert goals[0]["planning"] and not goals[0]["ended"] and goals[1]["ended"]
    assert goals[1]["moves"] == ["reopen"] and goals[0]["budget_alert"]["state"] == "ok"


def test_a_cancel_cancels_what_has_not_started_stops_what_runs_and_leaves_open_pull_requests():
    tasks = [
        {"id": "q", "status": "queued"},
        {"id": "b", "status": "blocked"},
        {"id": "r", "status": "running", "pr_url": "https://github.com/o/r/pull/1"},
        {"id": "p", "status": "ready", "pr_url": "https://github.com/o/r/pull/2"},
        {"id": "u", "status": "review_unresolved"},
        {"id": "c", "status": "closed", "pr_url": "https://github.com/o/r/pull/3"},
    ]
    assert goal_moves.cancel_effect(tasks) == {"canceled": ["q", "b"], "stopped": ["r"], "left": ["p"]}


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
