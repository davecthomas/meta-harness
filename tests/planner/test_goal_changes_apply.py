# Created by the meta-harness in run t-5b6f3a5d5b42:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A saved goal change revises the plan by the goal's state, and every planning run keeps the goal's changes."""

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner import planning
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


@pytest.fixture
def world():
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client, events, tasks


def _ask(client, goal_id: str, text: str):
    answer = client.post(f"/v1/goals/{goal_id}/changes", json={"text": text}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _plans(tasks, goal_id: str) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal_id and t["task_type"] == "plan"]


def _status(client, goal_id: str) -> str:
    return client.get(f"/v1/goals/{goal_id}", headers=OPERATOR).json()["status"]


def test_a_change_to_a_goal_with_a_run_drafting_starts_no_run(world):
    client, _, tasks = world
    goal = _feature(client)

    _ask(client, goal["id"], "Also export to CSV.")

    assert len(_plans(tasks, goal["id"])) == 1


def test_a_change_to_a_planning_goal_with_no_run_drafting_starts_a_revising_run(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])

    _ask(client, goal["id"], "Use less memory.")

    runs = _plans(tasks, goal["id"])
    assert len(runs) == 2
    text = runs[-1]["description"]
    assert "Use less memory." in text and "## api" in text and "[not started]" in text
    assert _status(client, goal["id"]) == "planning"


def test_a_change_to_an_active_goal_moves_it_to_planning_and_running_tasks_go_on(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert _status(client, goal["id"]) == "active"
    coding = [t for t in tasks.tasks.values() if t["task_type"] != "plan"]
    for t in coding:
        t["status"] = "running"

    answer = _ask(client, goal["id"], "Add a flag.")

    assert answer["status"] == "planning"
    assert len(_plans(tasks, goal["id"])) == 2 and "Add a flag." in _plans(tasks, goal["id"])[-1]["description"]
    assert all(t["status"] == "running" for t in coding)


def test_a_change_to_a_paused_planned_goal_starts_a_revising_run_and_the_goal_stays_paused(world):
    client, events, tasks = world
    goal = _feature(client, plan_only=True)
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert _status(client, goal["id"]) == "paused"

    answer = _ask(client, goal["id"], "Name it better.")

    assert answer["status"] == "paused"
    assert len(_plans(tasks, goal["id"])) == 2


def test_a_later_planning_prompt_holds_every_change_oldest_first_after_the_goals_text(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    _ask(client, goal["id"], "first change")
    for t in tasks.tasks.values():
        t["status"] = "failed"
    client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR)

    client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "second change"}, headers=OPERATOR)

    text = _plans(tasks, goal["id"])[-1]["description"]
    assert text.index("Add exports") < text.index("first change") < text.index("second change")


def test_a_plan_saved_from_the_revising_run_sets_each_changes_plan_version(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    _ask(client, goal["id"], "Use less memory.")

    shown = _planned(client, events, tasks, goal, [draft("api", title="Build api, lean")])

    changes = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"]
    assert [c["plan_version"] for c in changes] == [shown["plan"]["version"]]
    assert "Use less memory." in shown["plan"]["note"]


def test_a_draft_heading_marks_a_task_not_started_running_or_done():
    for state in ("not started", "running", "done"):
        line = planning.draft_heading({**draft("api", ("db",)), "state": state})
        assert line.endswith(f"[{state}]") and line.startswith("## api")
    assert "[" not in planning.draft_heading(draft("api"))


def test_the_states_of_an_approved_plan_come_from_the_goals_issue_links(monkeypatch):
    from contextlib import nullcontext

    links = [
        {"ref": "mh:1", "task_id": "t-1", "state": "open"},
        {"ref": "mh:2", "task_id": "t-2", "state": "closed"},
    ]
    monkeypatch.setattr(planning.db, "session", lambda **_: nullcontext(None))
    monkeypatch.setattr(planning.store, "links", lambda conn, goal_id: links)
    latest = {
        "drafts": [draft("a"), draft("b"), draft("c")],
        "created": {"a": "mh:1", "b": "mh:2", "c": "mh:3"},
    }

    marked = planning.with_states("g-1", latest)

    assert [d["state"] for d in marked] == ["running", "done", "not started"]
    text = planning.revising(marked)
    assert "[running]" in text and "[done]" in text
