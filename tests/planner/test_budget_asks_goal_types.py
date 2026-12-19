"""A goal's budget is per month when goal_types says its issues come in by a watch (goal_types.takes_in), and the
planner's budget code asks it in place of reading the goal's watch (docs/specs/goal-from-a-document.md, step 2)."""

from datetime import UTC, datetime
from types import SimpleNamespace

from meta_harness.events.client import stable_event_id
from meta_harness.planner import actions, budget, budget_api, goal_types
from meta_harness.tasks import spend

from .test_goal_budget import _goal, _sweep, world  # noqa: F401 - world is a fixture
from .test_planner import migrated, registry  # noqa: F401 - fixtures
from .test_watch_budget import _reached, _run

GOAL = {
    "id": "g",
    "status": "budget_exhausted",
    "max_usd": "10",
    "spent_usd": "12",
    "budget_mode": "block",
    "budget_overage_percent": 10,
    "budget_resume_to": None,
}


def test_the_budget_period_is_monthly_as_goal_types_says(monkeypatch):
    assert budget.view(dict(GOAL))["budget_period"] is None

    monkeypatch.setattr(goal_types, "takes_in", lambda goal: True)

    assert budget.view(dict(GOAL))["budget_period"] == "month"


def test_the_budget_need_says_this_month_as_goal_types_says(monkeypatch):
    assert "this month" not in actions._budget_said(GOAL, watching=False)

    monkeypatch.setattr(goal_types, "takes_in", lambda goal: True)

    assert "this month" in actions._budget_said(GOAL, watching=False)


def test_the_budget_reached_is_recorded_for_the_month_when_goal_types_says_the_goal_takes_its_issues_in(
    world,  # noqa: F811
    monkeypatch,
):
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    monkeypatch.setattr(budget_api, "goal_types", SimpleNamespace(takes_in=lambda goal: True))

    _run(events, tasks, goal, "12", datetime.now(UTC))
    _sweep(client, goal)

    month = spend.month_start().date().isoformat()
    assert list(_reached(events)) == [stable_event_id("goal_budget_reached", goal["id"], "10.0000", month)]
