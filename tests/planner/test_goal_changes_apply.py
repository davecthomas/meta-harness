# Created by the meta-harness in run t-5b6f3a5d5b42:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A saved goal change revises the plan by the goal's state, and every planning run keeps the goal's changes."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import goal_changes, goal_changes_apply, planning, plans
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


@pytest.fixture
def built():
    """The planner's API with its tracker, which keeps the issues an approval writes."""
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client, events, tasks, tracker


@pytest.fixture
def world(built):
    client, events, tasks, _ = built
    return client, events, tasks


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


def _only_planned(client, events, tasks) -> dict:
    """A goal that only planned: its first plan approved, its issues written, and the goal paused for Build this
    plan."""
    goal = _feature(client, stops_after="plan")
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert _status(client, goal["id"]) == "paused"
    return goal


def _coding(tasks, goal_id: str) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal_id and t["task_type"] != "plan"]


def test_a_change_to_a_goal_that_only_planned_sends_it_back_to_planning_and_build_builds_the_revised_plan(built):
    """A change once left the goal paused with its revised plan, which nobody could approve, and Build this plan
    built the plan from before the change."""
    client, events, tasks, tracker = built
    goal = _only_planned(client, events, tasks)

    answer = _ask(client, goal["id"], "Add docs too.")

    assert answer["status"] == "planning"
    assert len(_plans(tasks, goal["id"])) == 2 and "Add docs too." in _plans(tasks, goal["id"])[-1]["description"]
    # Nothing is offered to build while the revised plan is in the making.
    assert "build" not in client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["moves"]

    shown = _planned(client, events, tasks, goal, [draft("docs")])

    assert shown["plan"]["version"] == 2 and shown["status"] == "planning"
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert approved.status_code == 200, approved.text
    after = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert after["status"] == "paused" and after["moves"] == ["build", "cancel", "change", "follow_up"]
    [docs] = [i for i in tracker.created if i.title == "Build docs"]

    assert client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR).status_code == 200
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert docs.ref in {t["external_ref"] for t in _coding(tasks, goal["id"])}


def test_a_change_to_a_goal_that_only_planned_whose_run_cannot_start_leaves_it_waiting_for_build(world, monkeypatch):
    client, events, tasks = world
    goal = _only_planned(client, events, tasks)
    monkeypatch.setattr(planning.planning_spend, "runaway", lambda goal_id, tasks: "too many planning runs")

    answer = _ask(client, goal["id"], "Add docs too.")

    assert answer["status"] == "paused"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["moves"] == [
        "build",
        "cancel",
        "change",
        "follow_up",
    ]
    assert answer["said"] == [goal_changes_apply.unstarted("too many planning runs")]
    assert [c["text"] for c in answer["changes"]] == ["Add docs too."]
    assert len(_plans(tasks, goal["id"])) == 1


def test_plan_again_on_a_goal_that_only_planned_sends_it_back_to_planning_and_build_builds_the_new_plan(built):
    """The Plan page offers Plan again on its approved plan, and the route takes it: the button shows exactly where
    its route accepts it (goal_moves.replannable)."""
    client, events, tasks, tracker = built
    goal = _only_planned(client, events, tasks)
    shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    assert [b["action"] for b in shown["decision"]["buttons"]] == ["replan"]

    answer = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Add docs too."}, headers=OPERATOR)

    assert answer.status_code == 202, answer.text
    assert _status(client, goal["id"]) == "planning"
    assert len(_plans(tasks, goal["id"])) == 2 and "Add docs too." in _plans(tasks, goal["id"])[-1]["description"]
    _planned(client, events, tasks, goal, [draft("docs")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    after = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert after["status"] == "paused" and after["moves"] == ["build", "cancel", "change", "follow_up"]
    assert "Build docs" in [i.title for i in tracker.created]


def test_plan_again_on_a_goal_paused_by_its_owner_is_refused_and_offered_nowhere(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).status_code == 200

    shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    answer = client.post(f"/v1/goals/{goal['id']}/replan", headers=OPERATOR)

    assert shown["decision"]["buttons"] == []
    assert answer.status_code == 409 and "it is paused" in answer.json()["detail"]
    assert len(_plans(tasks, goal["id"])) == 1


def test_a_paused_goal_starts_no_revising_run_for_its_waiting_changes(world):
    """A goal that only planned and has a waiting change goes to planning at the planner's next pass first: a run
    started while it stays paused writes a plan nobody can approve."""
    client, events, tasks = world
    goal = _only_planned(client, events, tasks)
    goal_changes.add(goal["id"], "Add docs too.", "dave", events)
    paused = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()

    async def issues_of(goal: dict) -> list:
        return []

    started = client.portal.call(planning.revise_for_waiting, paused, {"version": 1}, tasks, events, issues_of)

    assert started is False
    assert len(_plans(tasks, goal["id"])) == 1


def test_build_this_plan_never_builds_an_older_plan_while_a_newer_one_waits(built):
    """A goal a change left paused with a revised plan, before a change sent it back to planning: Build this plan
    sends it to planning, so its owner approves the newer plan, and then builds that one."""
    client, events, tasks, tracker = built
    goal = _only_planned(client, events, tasks)
    with db.connect(autocommit=True) as conn:
        plans.save(conn, goal["id"], [draft("docs")], [], "planned", "planner")

    answer = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "planning" and answer.json()["said"] == [goal_changes_apply.NEWER_PLAN]
    assert _coding(tasks, goal["id"]) == []
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert _status(client, goal["id"]) == "paused"
    assert "Build docs" in [i.title for i in tracker.created]
    built_now = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR).json()
    assert built_now["status"] == "active" and "said" not in built_now


def test_the_planners_pass_sends_a_goal_that_only_planned_with_a_newer_plan_back_to_planning(world):
    """Its revising run started while it stayed paused, before a change sent it back to planning: the pass moves
    it to planning, and a plan turn saves the run's plan for its owner to approve."""
    client, events, tasks = world
    goal = _only_planned(client, events, tasks)
    run = tasks.create(
        external_ref=f"plan:{goal['id']}:2:0", repo=goal["repos"][0], task_type="plan", goal_id=goal["id"]
    )
    with db.connect(autocommit=True) as conn:
        plans.set_plan_task(conn, goal["id"], run["id"], [])
    events.emit("issue_drafted", draft("docs"), task_id=run["id"])
    run["status"] = "closed"

    client.portal.call(client.app.state.plans_turn)
    client.portal.call(client.app.state.plans_turn)

    after = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert after["status"] == "planning" and not after["plan_task_id"]
    assert client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["plan"]["version"] == 2


def test_a_change_whose_run_cannot_start_answers_why_and_a_resend_saves_nothing_new(world, monkeypatch):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    monkeypatch.setattr(planning.planning_spend, "runaway", lambda goal_id, tasks: "too many planning runs")

    first = _ask(client, goal["id"], "Use less memory.")
    again = _ask(client, goal["id"], "Use less memory.")

    for answer in (first, again):
        assert answer["status"] == "planning"
        assert answer["said"] == [goal_changes_apply.unstarted("too many planning runs")]
        assert [c["text"] for c in answer["changes"]] == ["Use less memory."]
    assert events.types().count("goal_change_asked") == 1
    assert len(_plans(tasks, goal["id"])) == 1


def test_a_change_to_an_active_goal_whose_run_cannot_start_puts_it_back_to_work(world, monkeypatch):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    monkeypatch.setattr(planning.planning_spend, "runaway", lambda goal_id, tasks: "too many planning runs")

    answer = _ask(client, goal["id"], "Add a flag.")

    assert answer["status"] == "active" and answer["said"]
    assert [c["text"] for c in answer["changes"]] == ["Add a flag."]


def test_plan_again_with_a_note_whose_run_cannot_start_answers_why_and_a_resend_saves_nothing_new(world, monkeypatch):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    monkeypatch.setattr(planning.planning_spend, "runaway", lambda goal_id, tasks: "too many planning runs")

    for _ in range(2):
        answer = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Smaller issues."}, headers=OPERATOR)
        assert answer.status_code == 202, answer.text
        assert answer.json()["said"] == [goal_changes_apply.unstarted("too many planning runs")]

    changes = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"]
    assert [c["text"] for c in changes] == ["Smaller issues."]
    assert events.types().count("goal_change_asked") == 1
    # With no note, nothing was saved: the refusal is the answer.
    bare = client.post(f"/v1/goals/{goal['id']}/replan", headers=OPERATOR)
    assert bare.status_code == 502 and "too many planning runs" in bare.json()["detail"]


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
