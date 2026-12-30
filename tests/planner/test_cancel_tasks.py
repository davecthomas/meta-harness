"""A sysadmin cancels the tasks of another person's goal on Muxxy's own repo (planner/cancel_tasks_api.py,
docs/technical-design.md, "Users"): the goal stops with the reason its owner reads, and every task of it ends."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

import goal_rows
from meta_harness import db, work
from meta_harness.planner import cancel_tasks_api, goal_moves, muxxy_devs, store
from meta_harness.planner.service import create_app
from meta_harness.tasks.client import TaskApiError

from .test_muxxy_devs import OWN, _people
from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROOT, PAT, SAM = "root@example.com", "pat@example.com", "sam@example.com"
REASON = "It changes the deploy."


def _as(user: str, role: str) -> dict:
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": user, "X-MH-Role": role}


@pytest.fixture
def world(migrated, registry, monkeypatch):  # noqa: F811
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    _people((ROOT, "admin", False, "active"), (PAT, "user", True, "active"), (SAM, "user", True, "active"))
    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, FakeTracker(), tasks, operator_keys={}, service_keys={"edge-key": "edge"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, tasks, events
    work.Work.from_request(None).begin()


def _goal(owner: str, status: str = "active", repo: str = OWN) -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, status=status, repos=[repo], title="Faster checks")


def _read(goal_id: str) -> dict:
    with db.connect(autocommit=True) as conn:
        return store.get(conn, goal_id)


def _tasks(tasks: FakeTasks, goal_id: str, *statuses: str) -> dict[str, str]:
    made = {}
    for status in statuses:
        task = tasks.create(external_ref=f"{OWN}#{uuid.uuid4().hex[:6]}", repo=OWN, goal_id=goal_id, title=status)
        task.update(
            status=status, pr_url=f"https://github.com/{OWN}/pull/7" if status in ("ready", "merging") else None
        )
        made[status] = task["id"]
    return made


def _press(client: TestClient, goal_id: str, who: str = ROOT, role: str = "admin", reason: str = REASON):
    return client.post(f"/v1/goals/{goal_id}/cancel-tasks", json={"reason": reason}, headers=_as(who, role))


@pytest.mark.parametrize("status", ["reviewing", "planning", "active", "paused", "stalled", "budget_exhausted"])
def test_a_sysadmin_cancels_every_task_of_any_goal_on_muxxys_repo_that_has_not_ended(world, status):
    client, tasks, _ = world
    goal = _goal(PAT, status)
    made = _tasks(tasks, goal, "queued", "running", "review_unresolved", "ready", "failed", "closed")
    other = _tasks(tasks, _goal(SAM), "running")
    read = client.get(f"/v1/goals/{goal}", headers=_as(ROOT, "admin")).json()
    assert "cancel_tasks" in read["moves"], status

    answer = _press(client, goal)
    assert answer.status_code == 200, answer.text
    ended = [tasks.get(t) for s, t in made.items() if s != "closed"]
    # Each keeps that its goal was stopped: its owner, who may resume the goal, decided about none of them.
    assert {(t["status"], t["goal_ended"]) for t in ended} == {("canceled", "paused")}
    assert tasks.get(made["closed"])["status"] == "closed" and tasks.get(other["running"])["status"] == "running"
    runs = status in (*goal_moves.PAUSABLE, "paused")
    assert _read(goal)["status"] == ("paused" if runs else status)
    assert _read(goal)["sysadmin_stop_reason"] == (REASON if runs else None)
    notices = client.get("/v1/me/notices", headers=_as(PAT, "muxxy_dev")).json()["notices"]
    [notice] = [n for n in notices if goal in json.dumps(n)]
    assert REASON in json.dumps(notice), "its owner reads why"


def test_why_a_task_ended_names_neither_the_sysadmin_nor_their_reason_since_its_issue_is_public(world, monkeypatch):
    client, tasks, _ = world
    goal = _goal(PAT)
    _tasks(tasks, goal, "running")
    said = []
    kept = tasks.cancel

    def cancel(task_id: str, reason: str = "", actor: str | None = None, goal_ended: str = "") -> dict:
        said.append(reason)
        return kept(task_id, reason, actor, goal_ended)

    monkeypatch.setattr(tasks, "cancel", cancel)
    assert _press(client, goal).status_code == 200
    assert said == [cancel_tasks_api.CANCELED]
    assert REASON not in said[0] and ROOT not in said[0]


def test_only_a_sysadmin_cancels_them_only_on_muxxys_repo_with_a_reason_and_never_on_their_own_goal(world):
    client, tasks, _ = world
    goal = _goal(PAT)
    [running] = _tasks(tasks, goal, "running").values()
    for who, role in ((SAM, "muxxy_dev"), (PAT, "muxxy_dev")):
        assert _press(client, goal, who, role).status_code == 403, who
        moves = client.get(f"/v1/goals/{goal}", headers=_as(who, role)).json()["moves"]
        assert "cancel_tasks" not in moves, who
    assert _press(client, goal, reason=" \n").status_code == 422
    elsewhere = _goal(PAT, repo="acme/api")
    refused = _press(client, elsewhere)
    assert refused.status_code == 409 and "only on Muxxy's own repo" in refused.json()["detail"]
    assert client.get(f"/v1/goals/{elsewhere}", headers=_as(ROOT, "admin")).json()["moves"] == ["stop"]
    assert _press(client, _goal(ROOT)).status_code == 409
    assert _press(client, _goal(PAT, "canceled")).status_code == 409
    assert tasks.get(running)["status"] == "running" and _read(goal)["status"] == "active"
    assert _read(elsewhere)["status"] == "active"


def test_a_cancel_the_task_service_did_not_take_is_said_and_a_second_press_ends_the_rest(world, monkeypatch):
    client, tasks, _ = world
    goal = _goal(PAT)
    made = _tasks(tasks, goal, "running", "queued")
    kept = tasks.cancel

    def refuses(task_id: str, reason: str = "", actor: str | None = None, goal_ended: str = "") -> dict:
        if task_id == made["running"]:
            raise TaskApiError(503, "the task service did not answer")
        return kept(task_id, reason, actor, goal_ended)

    monkeypatch.setattr(tasks, "cancel", refuses)
    answer = _press(client, goal)
    assert answer.status_code == 502, answer.text
    assert "Cancel its tasks again" in answer.text
    assert _read(goal)["status"] == "paused" and tasks.get(made["queued"])["status"] == "canceled"

    monkeypatch.setattr(tasks, "cancel", kept)
    assert _press(client, goal).status_code == 200
    assert tasks.get(made["running"])["status"] == "canceled"
