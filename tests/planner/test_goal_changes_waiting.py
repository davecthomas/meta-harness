# Created by the meta-harness in run t-b395a16fb918:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A change saved while a plan drafts revises that plan before any review or approval, YOLO included."""

from datetime import datetime, timedelta
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.config import store as config_store
from meta_harness.planner import goal_changes, store
from meta_harness.planner.service import create_app

from .test_goal_changes_apply import _ask, _plans
from .test_planner import Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


@pytest.fixture
def world():
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client, events, tasks


def _reviews(tasks) -> list[dict]:
    return [t for t in tasks.tasks.values() if t["task_type"] != "plan"]


# How far off the database's clock a builder's machine ran: tens of milliseconds, here made a minute so a test
# run's own pace cannot hide it.
OFF = timedelta(minutes=1)


def python_clock_off(monkeypatch: pytest.MonkeyPatch, by: timedelta, *modules: ModuleType) -> None:
    """Python's clock, as these modules read it, runs `by` off the database's, as a builder's Docker Postgres does."""

    class Off(datetime):
        @classmethod
        def now(cls, tz=None) -> datetime:
            return datetime.now(tz) + by

    for module in modules:
        monkeypatch.setattr(module, "datetime", Off)


@pytest.mark.parametrize("by", [OFF, -OFF], ids=["ahead", "behind"])
def test_a_change_goes_into_the_run_it_was_sent_before_and_waits_for_the_run_it_was_sent_during(world, monkeypatch, by):
    """Whichever way Python's clock is off the database's, the order of a change and a planning run stays."""
    client, events, tasks = world
    python_clock_off(monkeypatch, by, goal_changes)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])

    _ask(client, goal["id"], "Use less memory.")
    _ask(client, goal["id"], "Keep it under 1 MB.")
    shown = _planned(client, events, tasks, goal, [draft("api", title="Build api, lean")])

    changes = client.get(f"/v1/goals/{goal['id']}", headers={"Authorization": "Bearer op-key"}).json()["changes"]
    assert [c["plan_version"] for c in changes] == [shown["plan"]["version"], None]
    assert "Use less memory." in shown["plan"]["note"]
    runs = _plans(tasks, goal["id"])
    assert len(runs) == 3, "the change sent while the revising run drafted starts one more"


def test_a_change_saved_while_a_run_drafts_starts_a_revising_run_when_the_plan_is_saved(world):
    client, events, tasks = world
    goal = _feature(client)

    _ask(client, goal["id"], "Also export to CSV.")
    assert len(_plans(tasks, goal["id"])) == 1

    _planned(client, events, tasks, goal, [draft("api")])

    runs = _plans(tasks, goal["id"])
    assert len(runs) == 2 and "Also export to CSV." in runs[-1]["description"]
    assert not _reviews(tasks)


def test_two_waiting_changes_go_into_one_revising_run(world):
    client, events, tasks = world
    goal = _feature(client)

    _ask(client, goal["id"], "Also export to CSV.")
    _ask(client, goal["id"], "Keep it under 1 MB.")
    _planned(client, events, tasks, goal, [draft("api")])

    runs = _plans(tasks, goal["id"])
    assert len(runs) == 2
    text = runs[-1]["description"]
    assert text.index("Also export to CSV.") < text.index("Keep it under 1 MB.")


def test_at_yolo_the_plan_without_the_change_is_never_approved(world, monkeypatch):
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), "autonomy_modes": ["full", "yolo"]} if kind == "task_policy" else current(kind),
    )
    client, events, tasks = world
    goal = _feature(client)
    with db.connect(autocommit=True) as conn:
        store.update(conn, goal["id"], autonomy="yolo")
    _ask(client, goal["id"], "Also export to CSV.")

    _planned(client, events, tasks, goal, [draft("api")])

    after = client.get(f"/v1/goals/{goal['id']}", headers={"Authorization": "Bearer op-key"}).json()
    assert after["status"] == "planning" and after["plan_task_id"]
    assert "plan_approved" not in events.types()


def test_a_change_to_a_paused_drafting_goal_starts_no_run_when_the_plan_is_saved(world):
    client, events, tasks = world
    goal = _feature(client)
    assert client.post(f"/v1/goals/{goal['id']}/pause", headers={"Authorization": "Bearer op-key"}).status_code == 200
    _ask(client, goal["id"], "Also export to CSV.")

    _planned(client, events, tasks, goal, [draft("api")])

    assert len(_plans(tasks, goal["id"])) == 1
