# Created by Muxxy in run t-9eefb6c784f8:run-2 on harness:pi-careful/claude:claude-opus-5-5.

"""What one read of the list of needs costs (needs.gather_both, needs.served). These tests need Postgres.

Reads of /v1/needs ran over half a second a hundred times a week, the slowest for three seconds: each read asked the
Task API for each open goal's tasks, one goal after another, and every open tab built the whole list again after
each change.
"""

import time
from collections import Counter
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, kept
from meta_harness.planner import needs, store
from meta_harness.tasks.client import TaskApiError

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


class CountingTasks(FakeTasks):
    """The fake Task API, counting each call that reads tasks."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: Counter[str] = Counter()
        # The goals each read of goals' tasks named, and how many tasks the reads answered with.
        self.goals_read: list[list[str]] = []
        self.served = 0

    def list(self, statuses=None, goal_id=None, limit=100):
        self.calls["list"] += 1
        return super().list(statuses, goal_id, limit)

    def page(self, statuses=None, goal_id=None, limit=25, offset=0, brief=False, pr=None):
        self.calls["page"] += 1
        return super().page(statuses, goal_id, limit, offset, brief, pr)

    def of_goals(self, goal_ids):
        self.calls["of_goals"] += 1
        self.goals_read.append(sorted(goal_ids))
        found = super().of_goals(goal_ids)
        self.served += len(found)
        return found

    def held_by(self, owner, limit=200):
        self.calls["held_by"] += 1
        return super().held_by(owner, limit)

    def get(self, task_id):
        self.calls["get"] += 1
        return super().get(task_id)


@pytest.fixture
def world(migrated):  # noqa: F811
    from meta_harness.planner.service import create_app

    events, tasks = Events(), CountingTasks()
    app = create_app(
        events, WritingTracker(), tasks, operator_keys={"op-key": "dave"}, service_keys={"edge-key": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tasks


def _open_goals(client, events, tasks, count: int) -> list[str]:
    """Makes this many open goals, each with a plan that waits for approval. Returns their ids."""
    made = []
    for n in range(count):
        goal = _feature(client, statement=f"Add exports {n}")
        _planned(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])
        made.append(goal["id"])
    return made


def _one_read(tasks: CountingTasks, events: Events) -> tuple[CountingTasks, list[dict]]:
    """The Task API calls of one build of the list, counted on a fake of their own that holds the same tasks, so a
    pass the app runs meanwhile counts on the other, and the needs it built."""
    counted = CountingTasks()
    counted.tasks = tasks.tasks
    found, _ = needs.gather_both(counted, events)
    return counted, found


def _calls_of_one_read(tasks: CountingTasks, events: Events) -> tuple[int, list[dict]]:
    """How many Task API calls one build of the list makes, and the needs it built."""
    counted, found = _one_read(tasks, events)
    return sum(counted.calls.values()), found


def test_the_task_api_calls_of_one_read_of_the_list_do_not_grow_with_the_open_goals(world):
    client, events, tasks = world
    goals = _open_goals(client, events, tasks, 2)
    with_two, _ = _calls_of_one_read(tasks, events)

    goals += _open_goals(client, events, tasks, 8)
    with_ten, found = _calls_of_one_read(tasks, events)

    assert with_ten == with_two, f"{with_two} calls with 2 open goals, {with_ten} with 10"
    asked = {goal_id: [n["action"] for n in found if n["goal_id"] == goal_id] for goal_id in goals}
    assert asked == dict.fromkeys(goals, ["approve_plan"]), "each goal is still asked to approve its plan"


def test_one_read_of_the_list_reads_the_open_goals_tasks_and_none_of_an_ended_goals(world):
    """The tasks of ended goals grow with every goal ever run: a read of every task paged through all of them."""
    client, events, tasks = world
    goals = _open_goals(client, events, tasks, 2)
    for n in range(50):
        tasks.tasks[f"t-old-{n}"] = {"id": f"t-old-{n}", "goal_id": "g-ended", "status": "closed", "title": "Old"}

    counted, _ = _one_read(tasks, events)

    [read] = counted.goals_read
    assert set(goals) <= set(read) and "g-ended" not in read, "the open goals' tasks are read, and no other's"
    assert counted.calls["list"] == counted.calls["page"] == 0, "no read of every task"
    assert counted.served == sum(1 for task in tasks.tasks.values() if task.get("goal_id") in read)


def test_each_goal_is_asked_from_its_own_tasks_as_when_it_is_read_alone(world):
    """The one read of the Task API serves every open goal: each goal's part takes its own tasks from it."""
    client, events, tasks = world
    goals = _open_goals(client, events, tasks, 3)
    # One goal's plan is approved, and its approval makes its tasks. One of them has a pull request ready to merge,
    # which asks its owner.
    assert client.post(f"/v1/goals/{goals[0]}/approve", headers={"Authorization": "Bearer op-key"}).status_code == 200
    with db.connect(autocommit=True) as conn:
        linked = next(link["task_id"] for link in store.links(conn, goals[0]) if link.get("task_id"))
    tasks.tasks[linked].update(status="ready", pr_url="https://github.com/o/r/pull/1")

    found, _ = needs.gather_both(tasks, events)
    assert any(n["task_id"] == linked for n in found), "the ready task is asked about"

    for goal_id in goals:
        alone = [(n["action"], n["ref"], n["task_id"]) for n in needs.by_id(goal_id, tasks)[1]]
        listed = [(n["action"], n["ref"], n["task_id"]) for n in found if n["goal_id"] == goal_id]
        assert listed == alone, goal_id


def _as(who: str) -> dict:
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": who, "X-MH-Role": "user"}


@pytest.fixture
def builds(monkeypatch) -> list[str]:
    """Each build of the list, by the person it was built for. The event stream was just heard, as in a running
    planner, so a kept answer may be served."""
    from meta_harness import owners

    made: list[str] = []
    build = needs.gather_both

    def counting(tasks, events=None):
        made.append(owners.asking() or "")
        return build(tasks, events)

    monkeypatch.setattr(needs, "gather_both", counting)
    kept._heard = time.monotonic()
    return made


def test_two_reads_between_changes_build_the_list_once_and_a_needs_change_builds_it_again(world, builds):
    client, _, _ = world
    first = client.get("/v1/needs", headers=_as("ana@example.com")).json()
    second = client.get("/v1/needs", headers=_as("ana@example.com")).json()
    assert builds == ["ana@example.com"] and second == first

    kept.recorded(needs.CHANGED)  # what a needs_changed event does, the watch's or any other's
    client.get("/v1/needs", headers=_as("ana@example.com"))
    assert builds == ["ana@example.com", "ana@example.com"]


def test_a_list_a_failed_task_api_read_left_goals_out_of_is_not_kept(world, builds, monkeypatch):
    """A failed read leaves each goal it was for out of the list. Kept, that list hid them after the Task API was
    back, until the next change."""
    client, events, tasks = world
    goals = _open_goals(client, events, tasks, 2)
    answered = tasks.of_goals

    def down(goal_ids):
        raise TaskApiError(502, "the task service is down")

    monkeypatch.setattr(tasks, "of_goals", down)
    first = client.get("/v1/needs", headers=OPERATOR).json()
    assert [n for n in first["needs"] if n["goal_id"] in goals] == [], "the goals the read was for are left out"

    monkeypatch.setattr(tasks, "of_goals", answered)
    second = client.get("/v1/needs", headers=OPERATOR).json()
    assert {n["goal_id"] for n in second["needs"] if n["goal_id"] in goals} == set(goals)
    assert len(builds) == 2

    third = client.get("/v1/needs", headers=OPERATOR).json()
    assert len(builds) == 2 and third == second, "a list every read answered is kept"


def test_a_change_of_configuration_or_of_system_health_builds_the_list_again(world, builds):
    """The console reads the list again on a configuration change, and an admin's list holds System health's part."""
    client, _, _ = world
    client.get("/v1/needs", headers=_as("ana@example.com"))
    for kind in ("config", "health"):
        kept.drop(kind)
        client.get("/v1/needs", headers=_as("ana@example.com"))
    assert len(builds) == 3


def test_the_list_kept_for_one_person_is_never_served_to_another(world, builds):
    client, _, _ = world
    client.get("/v1/needs", headers=_as("ana@example.com"))
    client.get("/v1/needs", headers=_as("bo@example.com"))
    assert builds == ["ana@example.com", "bo@example.com"]


def test_the_list_is_kept_for_the_watchs_pace_at_most(world, builds, monkeypatch):
    client, _, _ = world
    now = [1000.0 * needs.WATCH_SECONDS]
    monkeypatch.setattr(needs, "time", SimpleNamespace(monotonic=lambda: now[0]))
    client.get("/v1/needs", headers=_as("ana@example.com"))
    now[0] += needs.WATCH_SECONDS - 1
    client.get("/v1/needs", headers=_as("ana@example.com"))
    assert len(builds) == 1
    now[0] += 1
    client.get("/v1/needs", headers=_as("ana@example.com"))
    assert len(builds) == 2, "an answer built WATCH_SECONDS ago is built again"


def test_the_watch_reads_fresh_records_whatever_is_kept(world, builds):
    """The watch finds the changes no event says, so a kept answer would hide them from it."""
    client, events, tasks = world
    client.get("/v1/needs", headers=_as("ana@example.com"))
    needs.forget_watch()
    try:
        needs.watch(tasks, events)
    finally:
        needs.forget_watch()
    assert builds == ["ana@example.com", ""]
