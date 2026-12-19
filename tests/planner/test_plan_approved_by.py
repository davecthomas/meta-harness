# Created by the meta-harness in run t-6c54df07eb3f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The plan route says who approved the plan's version: a person by name, Muxxy's own approval as Muxxy."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import yolo
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature


@pytest.fixture
def world():
    events = Events()
    app = create_app(
        events,
        WritingTracker(),
        FakeTasks(),
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client, events


def _plan(client, goal_id: str) -> dict:
    return client.get(f"/v1/goals/{goal_id}/plan", headers=OPERATOR).json()


def test_a_plan_nobody_approved_names_no_approver(world):
    client, _ = world
    goal = _feature(client)
    shown = _plan(client, goal["id"])
    assert shown["approved_by"] is None and shown["approved_version"] is None


@pytest.mark.parametrize(("actor", "said"), [("dave", "dave"), ("planner", "Muxxy")])
def test_the_plan_route_serves_who_approved_the_version(world, actor, said):
    client, events = world
    goal = _feature(client)
    tags = {"goal_id": goal["id"]}
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET plan_approved_at = now() WHERE id = %s", (goal["id"],))
    events.emit("plan_approved", {"goal_id": goal["id"], "version": 1, "issues": []}, actor="erin", tags=tags)
    events.emit("plan_approved", {"goal_id": goal["id"], "version": 2, "issues": []}, actor=actor, tags=tags)
    shown = _plan(client, goal["id"])
    assert shown["approved_by"] == said
    assert shown["approved_version"] == 2


def test_an_approval_pressed_for_the_owner_under_yolo_reads_as_muxxy(world):
    client, events = world
    goal = _feature(client)
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET plan_approved_at = now() WHERE id = %s", (goal["id"],))
    assert yolo.claim(goal["id"], "approve_plan", 3)
    tags = {"goal_id": goal["id"]}
    events.emit("plan_approved", {"goal_id": goal["id"], "version": 3, "issues": []}, actor="dave", tags=tags)
    assert _plan(client, goal["id"])["approved_by"] == "Muxxy"
