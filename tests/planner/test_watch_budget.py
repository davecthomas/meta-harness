# Created by the meta-harness in run t-d046086f32e3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A watching goal's budget is per month, from the one sum of a goal's spend (tasks/spend.py).

Admission, the planner's check and the run service's hold read that sum, and a goal stopped by its budget is
active again at the first check of the next month.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from meta_harness import db
from meta_harness.events.client import stable_event_id
from meta_harness.planner import store
from meta_harness.tasks import spend

from .test_goal_budget import OPERATOR, _goal, _read, _sweep, world  # noqa: F401 - world is a fixture
from .test_planner import migrated, registry  # noqa: F401 - fixtures


def _watch(goal: dict) -> None:
    """Makes the goal one that watches its label: its watch, and the type that goes with it (goal_types.WATCH), as a
    goal made to watch has. No route adds a watch to a goal made without one."""
    with db.session(autocommit=True) as conn:
        store.set_watch(conn, goal["id"], {"repos": [], "since": "2025-01-01T00:00:00+00:00", "stopped_at": None})
        conn.execute("UPDATE planner.goal SET goal_type = 'watch' WHERE id = %s", (goal["id"],))


def _run(events, tasks, goal: dict, usd: str, at: datetime) -> None:
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    events.emit("attempt_finished", {"spent_usd": usd}, task_id=task["id"], goal_id=goal["id"], time_utc=at.isoformat())


def _last_month() -> datetime:
    return spend.month_start() - timedelta(days=1)


def _reached(events) -> dict[str, dict]:
    """The goal_budget_reached events the event service kept, by event id: a resent copy is kept once."""
    return {i: e for i, e in events.stored.items() if e["event_type"] == "goal_budget_reached"}


def _sweep_last_month(client, goal: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sweep run during last month: the month a watching goal's spend counts from is last month's."""
    start = spend.month_start(_last_month())
    with monkeypatch.context() as patched:
        patched.setattr(spend, "month_start", lambda now=None: start)
        _sweep(client, goal)


def test_a_goal_stopped_by_its_budget_is_active_after_the_first_check_of_the_next_month(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    _watch(goal)
    _run(events, tasks, goal, "12", datetime.now(UTC))
    _sweep(client, goal)
    stopped = _read(client, goal)
    assert stopped["status"] == "budget_exhausted" and stopped["budget_period"] == "month"
    assert Decimal(stopped["spent_usd"]) == Decimal("12")

    # The month turns: the same run now ended last month.
    events.stored.clear()
    _run(events, tasks, goal, "12", _last_month())
    _sweep(client, goal)
    after = _read(client, goal)
    assert after["status"] == "active" and Decimal(after["spent_usd"]) == 0


def test_a_goal_that_does_not_watch_has_no_budget_period_and_counts_old_runs(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    _run(events, tasks, goal, "12", _last_month() - timedelta(days=90))
    _sweep(client, goal)
    after = _read(client, goal)
    assert after["budget_period"] is None and after["status"] == "budget_exhausted"


def test_admission_the_planners_check_and_the_run_services_hold_return_the_same_spend(world, monkeypatch):  # noqa: F811
    from meta_harness.events import client as events_client
    from meta_harness.planner import budget_api
    from meta_harness.planner import client as planner_client
    from meta_harness.run_service import budget_activities
    from meta_harness.scheduler.admission import Admission

    client, events, tracker, tasks = world
    for watches in (False, True):
        goal = _goal(client, tracker)
        if watches:
            _watch(goal)
        now = datetime.now(UTC)
        _run(events, tasks, goal, "3.00", now)
        _run(events, tasks, goal, "1.25", _last_month())
        record = _read(client, goal)

        class Goals:
            def __init__(self, **kwargs):
                pass

            def get(self, goal_id):
                return record

        class Reader:
            def __init__(self, **kwargs):
                pass

            read = staticmethod(events.read)

        monkeypatch.setattr(planner_client, "GoalsClient", Goals)
        monkeypatch.setattr(events_client, "EventClient", Reader)
        monkeypatch.setattr(budget_activities, "_tasks", lambda: tasks)

        planner = budget_api.figures(record, tasks, events)["spent"]
        admission = Admission(tasks, None, events, None, 5, 0)._goal_spend(goal["id"], record)[0]
        hold = Decimal(budget_activities._goal_budget(goal["id"]).spent_usd)

        expected = Decimal("3.00") if watches else Decimal("4.25")
        assert planner == admission == hold == expected


def test_a_watching_goal_stopped_by_its_budget_offers_to_raise_it_or_stop_watching():
    from meta_harness.planner import actions

    goal = {"id": "g-1", "label": "mh:x", "status": "budget_exhausted", "max_usd": "10", "watch": {"repos": []}}

    [need] = actions.for_goal(goal, [], [])
    assert need["action"] == actions.WATCH_BUDGET
    assert actions.ASKS[need["action"]] == "Raise the budget or stop watching"
    assert "for this month" in actions.said(need, goal, None, None, None)

    [plain] = actions.for_goal({**goal, "watch": None}, [], [])
    assert plain["action"] == "raise_budget"


def test_a_goal_that_stopped_watching_is_asked_only_to_raise_its_monthly_budget():
    """Stop watching does not lift the month's hold, so a goal that stopped is never asked to stop again."""
    from meta_harness.planner import actions

    watch = {"repos": [], "since": "2025-01-01T00:00:00+00:00", "stopped_at": None}
    goal = {"id": "g-1", "label": "mh:x", "status": "budget_exhausted", "max_usd": "10", "watch": watch}
    stopped = {**goal, "watch": {**watch, "stopped_at": "2025-02-01T00:00:00+00:00"}}

    [asked] = actions.for_goal(goal, [], [])
    assert asked["action"] == actions.WATCH_BUDGET
    assert asked["what"] == (
        "The goal has spent its budget of $10.00 for this month. Its work starts again next month, or when you raise "
        "the budget. Until then, new issues join and wait unless you stop watching."
    )

    [plain] = actions.for_goal(stopped, [], [])
    assert plain["action"] == "raise_budget"
    assert plain["what"] == (
        "The goal has spent its budget of $10.00 for this month. Its work starts again next month, or when you raise "
        "the budget."
    )
    # The budget stays monthly after a stop, so the page still labels it per month.
    assert spend.watching(stopped)
    [over] = actions.for_goal({**stopped, "status": "active", "budget_state": "over"}, [], [])
    assert over["what"] == "The goal is past its budget of $10.00 for this month and keeps running."


def test_a_suggestion_to_raise_the_budget_finds_the_watch_budget_need():
    from meta_harness.planner import actions

    goal = {"id": "g-1", "label": "mh:x", "status": "budget_exhausted", "max_usd": "10", "watch": {"repos": []}}
    needs = actions.for_goal(goal, [], [])

    [button] = actions.suggested("raise_budget", goal, needs)
    assert button["action"] == actions.WATCH_BUDGET


def test_a_watching_goal_that_reaches_the_same_budget_in_a_later_month_records_it_again(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    _watch(goal)
    _run(events, tasks, goal, "12", _last_month())
    _sweep_last_month(client, goal, monkeypatch)
    _sweep_last_month(client, goal, monkeypatch)
    assert len(_reached(events)) == 1, "once a month, however many sweeps see it"

    # The next month the goal spends its same $10 budget again: the month's stop is recorded too.
    _run(events, tasks, goal, "12", datetime.now(UTC))
    _sweep(client, goal)
    _sweep(client, goal)

    reached = _reached(events)
    assert len(reached) == 2
    this_month = spend.month_start().date().isoformat()
    assert stable_event_id("goal_budget_reached", goal["id"], "10.0000", this_month) in reached
    assert [e["payload"]["max_usd"] for e in reached.values()] == ["10.0000", "10.0000"]


def test_a_goal_that_does_not_watch_records_its_budget_reached_once_across_months(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    _run(events, tasks, goal, "12", _last_month())
    _sweep_last_month(client, goal, monkeypatch)
    _sweep(client, goal)

    # One event, under the id it has always had, so the events recorded before stay valid.
    assert list(_reached(events)) == [stable_event_id("goal_budget_reached", goal["id"], "10.0000")]
    assert [t for t, _ in events.events].count("goal_budget_reached") == 1
