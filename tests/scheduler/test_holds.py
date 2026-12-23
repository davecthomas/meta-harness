"""The scheduler's record of why each queued task waits, and the Task API's `held` that serves it."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.scheduler import holds
from meta_harness.scheduler.admission import set_kill_switch
from meta_harness.tasks.service import create_app

from .test_admission import Events, Goals, Tasks, _admission, migrated, repo  # noqa: F401

pytestmark = pytest.mark.db


def _hold(task_id: str) -> dict | None:
    with db.connect(autocommit=True) as conn:
        return holds.get(conn, task_id)


async def test_each_held_task_has_a_kind_and_what_it_names(repo):  # noqa: F811
    tasks, goals = Tasks(), Goals()
    goals.goals["g-paused"] = {"status": "paused", "max_usd": None}
    goals.goals["g-stopped"] = {"status": "budget_exhausted", "max_usd": "1.00"}
    goals.goals["g-one"] = {"status": "active", "max_usd": None, "max_parallel": 1}
    first = tasks.add(repo, paths=["src/api"], goal_id="g-one")
    second = tasks.add(repo, paths=["docs"], goal_id="g-one")
    area = tasks.add(repo, paths=["src/api/tasks.py"])
    paused = tasks.add(f"{repo}-b", goal_id="g-paused")
    stopped = tasks.add(f"{repo}-c", goal_id="g-stopped")
    admission, started = _admission(tasks, goals)

    await admission.pass_once()
    # The goal's running count is read from the locks at the next pass.
    result = await admission.pass_once()

    assert started == [first]
    found = {task_id: _hold(task_id) for task_id in (second, area, paused, stopped)}
    assert {task_id: hold["kind"] for task_id, hold in found.items()} == {
        second: "goal_parallel",
        area: "repo_area",
        paused: "goal_status",
        stopped: "goal_budget",
    }
    assert found[second]["detail"] == {"goal_id": "g-one", "holders": [first]}
    assert found[area]["detail"] == {
        "holders": [first],
        "paths": ["src/api/tasks.py"],
        "held_paths": ["src/api"],
        "goals": {first: "g-one"},
    }
    assert found[paused]["detail"] == {"goal_id": "g-paused", "status": "paused"}
    assert (
        found[stopped]["reason"]
        == "goal g-stopped has spent its budget. Raise the budget to carry on"
        == result.held[stopped]
    )
    assert _hold(first) is None, "a started task waits no longer"


async def test_a_task_past_the_systems_limit_says_how_many_sandboxes_are_in_use(repo):  # noqa: F811
    tasks = Tasks()
    first, second = tasks.add(repo, paths=["a"]), tasks.add(repo, paths=["b"])
    admission, started = _admission(tasks, max_running=1)

    await admission.pass_once()

    hold = _hold(second)
    assert started == [first]
    assert hold["kind"] == "system_parallel" and hold["detail"] == {"sandboxes": 1}
    assert hold["reason"] == "The only task sandbox is in use. This task starts when one is free."


async def test_a_hold_is_recorded_once_and_survives_a_restart(repo):  # noqa: F811
    tasks, goals, events = Tasks(), Goals(), Events()
    goals.goals["g-paused"] = {"status": "paused", "max_usd": None}
    waiting = tasks.add(repo, goal_id="g-paused")
    admission, _ = _admission(tasks, goals, events)
    await admission.pass_once()
    began = _hold(waiting)
    await admission.pass_once()

    # A new scheduler, as after a deploy: the reason is the same, so nothing is recorded again.
    restarted, started = _admission(tasks, goals, events)
    await restarted.pass_once()

    held = [(payload, task_id) for kind, payload, task_id in events.emitted if kind == "task_held"]
    assert held == [({"reason": "goal g-paused is paused", "kind": "goal_status"}, waiting)]
    again = _hold(waiting)
    assert again["since"] == began["since"] and again["last_checked"] > began["last_checked"]

    goals.goals["g-paused"]["status"] = "active"
    await restarted.pass_once()
    assert started == [waiting] and _hold(waiting) is None


async def test_the_kill_switch_holds_every_queued_task(repo):  # noqa: F811
    tasks = Tasks()
    queued = tasks.add(repo)
    admission, _ = _admission(tasks)
    set_kill_switch(True, "test", "stop everything")
    try:
        result = await admission.pass_once()
    finally:
        set_kill_switch(False, "test", "lifted")
    assert _hold(queued)["kind"] == "kill_switch" and "kill switch is on" in result.held[queued]


def test_the_task_api_serves_a_queued_tasks_hold(repo):  # noqa: F811
    class Recorded:
        def emit(self, event_type, payload=None, **fields):
            return "id"

        def read(self, *args, **filters):
            return {"events": []}

    app = create_app(Recorded(), caller_keys={"caller-key": "ops"}, service_keys={"service-key": "scheduler"})
    # As a control-plane service: a caller's key names only a registered repo, and this one is made up.
    as_caller = {"Authorization": "Bearer service-key"}
    with TestClient(app) as api:
        body = {
            "external_ref": f"hold-{repo}",
            "repo": repo,
            "task_type": "bug",
            "title": "Fix it",
            "description": "It is broken.",
            "acceptance_checks": ["make test"],
        }
        task = api.post("/v1/tasks", json=body, headers=as_caller).json()
        assert api.get(f"/v1/tasks/{task['id']}", headers=as_caller).json()["held"] is None

        holds.save(
            {task["id"]: holds.Hold("goal_status", "goal g-1 is paused", {"goal_id": "g-1", "status": "paused"})}
        )
        try:
            held = api.get(f"/v1/tasks/{task['id']}", headers=as_caller).json()["held"]
            assert (held["kind"], held["reason"]) == ("goal_status", "goal g-1 is paused")
            assert held["detail"] == {"goal_id": "g-1", "status": "paused"} and held["since"] and held["last_checked"]
            listed = api.get("/v1/tasks", params={"q": task["id"]}, headers=as_caller).json()["tasks"]
            assert [t["held"]["kind"] for t in listed] == ["goal_status"]
        finally:
            holds.save({})


def test_a_full_set_of_slots_and_an_unread_goal_lift_by_themselves():
    assert holds.whose("system_parallel", {"sandboxes": 12})["yours"] is False
    assert holds.whose("goal_unread", {"goal_id": "g-1"})["yours"] is False
    assert "system_lane" not in holds.KINDS, "no slots are kept for System health's goals"


async def test_with_every_slot_in_use_a_task_has_the_hold_of_whatever_else_holds_it(repo):  # noqa: F811
    """The slot was checked first, so a task that could not have started anyway was said to wait for a slot."""
    tasks, goals = Tasks(), Goals()
    goals.goals["g-paused"] = {"status": "paused", "max_usd": None}
    goals.goals["g-spent"] = {"status": "budget_exhausted", "max_usd": "1.00"}
    goals.goals["g-one"] = {"status": "active", "max_usd": None, "max_parallel": 1}
    running = tasks.add(repo, priority=1, paths=["src/api"], goal_id="g-one")
    admission, started = _admission(tasks, goals, max_running=1)
    await admission.pass_once()
    assert started == [running]
    paused = tasks.add(repo, goal_id="g-paused")
    spent = tasks.add(repo, goal_id="g-spent")
    second = tasks.add(repo, goal_id="g-one")
    area = tasks.add(repo, paths=["src/api/tasks.py"])
    only_a_slot = tasks.add(repo, paths=["docs"])
    beside_it = tasks.add(repo, paths=["docs"])

    result = await admission.pass_once()

    assert result.started == []
    kinds = {
        task_id: (_hold(task_id) or {}).get("kind") for task_id in (paused, spent, second, area, only_a_slot, beside_it)
    }
    assert kinds == {
        paused: "goal_status",
        spent: "goal_budget",
        second: "goal_parallel",
        area: "repo_area",
        only_a_slot: "system_parallel",
        beside_it: "system_parallel",
    }
    with db.connect(autocommit=True) as conn:
        locked = conn.execute(
            "SELECT DISTINCT task_id FROM scheduler.repo_area_lock WHERE repo = %s", (repo,)
        ).fetchall()
    assert locked == [(running,)], "a task that waits for a slot locks no path, so it is in flight nowhere"

    tasks.tasks[running]["status"] = "closed"
    assert (await admission.pass_once()).started == [second], (
        "one slot frees, and one task starts, in the queue's order"
    )
