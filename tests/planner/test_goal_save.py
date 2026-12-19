# Created by the meta-harness in run t-f5bccf551821:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""POST /v1/goals/{id}/change saves a whole change and plans it once (planner/goal_save.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner import budget_api, goal_save
from meta_harness.planner.service import create_app

from .test_goal_edits import OTHER, _link, _set, _task, world  # noqa: F401
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, WritingTracker, _feature


NEW = "davecthomas/ai-api-unified"
APPROVED = "2026-01-01T00:00:00+00:00"


def _issue(client, number: int | None = None) -> str:
    """An open issue in the goal's repo that the fake tracker knows, as a ref."""
    number = number or uuid.uuid4().int % 90000 + 10000
    client.tracker.add(REPO, number)
    return f"github:{REPO}#{number}"


def _post(client, goal_id: str, **body):
    return client.post(f"/v1/goals/{goal_id}/change", json=body, headers=OPERATOR)


def _runs(tasks: FakeTasks, goal_id: str) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal_id]


@pytest.fixture
def served(migrated, registry):  # noqa: F811
    tasks = FakeTasks()
    tracker = WritingTracker()
    app = create_app(
        Events(),
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        client.tracker = tracker
        yield client, tasks


def test_a_change_what_happens_refuses_saves_nothing(served):
    client, _ = served
    goal = _feature(client, label="x")

    refused = _post(client, goal["id"], fields={"label": "new", "repos": []})
    assert refused.status_code == 422

    after = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert after["label"] == "x" and after["repos"] == [REPO]


def test_removing_a_repo_with_started_tasks_needs_running(served):
    client, _ = served
    goal = _feature(client, label="x")
    _set(goal["id"], repos=[REPO, OTHER])
    _task(goal["id"], OTHER, "running")

    refused = _post(client, goal["id"], fields={"repos": [REPO]})

    assert refused.status_code == 422
    assert f"Choose what happens to the tasks running in {OTHER}." in refused.text
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["repos"] == [REPO, OTHER]


@pytest.mark.parametrize(
    "name", ["source", "tracker", "tracker_settings", "spec", "create_epic", "stops_after", "start_after"]
)
def test_a_setting_fixed_at_creation_is_refused(served, name):
    client, _ = served
    goal = _feature(client, label="x")

    assert _post(client, goal["id"], fields={name: "x"}).status_code == 422
    assert _post(client, goal["id"], **{name: "x"}).status_code == 422


def test_adding_issues_to_an_active_goal_starts_no_sweep(served, monkeypatch):
    client, tasks = served
    goal = _feature(client, label="x")
    _set(goal["id"], status="active", plan_task_id=None, plan_approved_at=APPROVED)
    before = set(tasks.tasks)

    answer = _post(client, goal["id"], refs=[_issue(client)])

    assert answer.status_code == 200, answer.text
    # The new plan takes the issue in: the only task made is the planning run, not one from the old plan.
    made = [t for task_id, t in tasks.tasks.items() if task_id not in before]
    assert [t["task_type"] for t in made] == ["plan"]


def test_a_budget_back_to_active_runs_the_budget_look_before_the_plan(served, monkeypatch):
    client, _ = served
    goal = _feature(client, label="x")
    _set(goal["id"], status="budget_exhausted", max_usd=1, plan_task_id=None, plan_approved_at=APPROVED)
    seen = []

    async def changed(goal, tasks, events, who):
        seen.append(goal["max_usd"])
        from meta_harness import db
        from meta_harness.planner import store

        with db.connect(autocommit=True) as conn:
            store.update(conn, goal["id"], status="active")

    monkeypatch.setattr(budget_api, "changed", changed)

    answer = _post(client, goal["id"], fields={"max_usd": "50"})

    assert answer.status_code == 200, answer.text
    assert len(seen) == 1
    assert answer.json()["status"] != "budget_exhausted"


def test_one_run_and_one_note_for_the_whole_change(served):
    client, tasks = served
    goal = _feature(client, label="x")
    _set(goal["id"], plan_task_id=None)
    before = len(_runs(tasks, goal["id"]))
    one, two = _issue(client), _issue(client)

    answer = _post(
        client,
        goal["id"],
        fields={"repos": [REPO, NEW], "label": "auth-work"},
        refs=[one, two],
        text="Take auth out of the login page.",
    )

    assert answer.status_code == 200, answer.text
    notes = answer.json()["changes"]
    assert len(notes) == 1
    text = notes[0]["text"]
    assert text.startswith("Take auth out of the login page.")
    assert f"Repos: added {NEW}." in text and "Label: now auth-work." in text and "Issues added:" in text
    assert answer.json()["said"] == [] and len(_runs(tasks, goal["id"])) == before + 1


def test_budget_and_priority_alone_start_no_run(served):
    client, tasks = served
    goal = _feature(client, label="x")
    before = len(tasks.tasks)

    answer = _post(client, goal["id"], fields={"priority": 3, "max_usd": "40"})

    assert answer.status_code == 200, answer.text
    assert answer.json()["priority"] == 3 and answer.json()["changes"] == []
    assert len(tasks.tasks) == before


def test_the_same_change_sent_twice_notes_nothing_twice(served):
    client, _ = served
    goal = _feature(client, label="x")
    body = {"fields": {"repos": [REPO, NEW]}, "text": "Add the other repo."}

    first = _post(client, goal["id"], **body)
    second = _post(client, goal["id"], **body)

    assert first.status_code == second.status_code == 200
    assert len(second.json()["changes"]) == 1


def test_the_note_lists_each_part():
    what = {"removed": ["acme/web-legacy"], "added": ["acme/web-app"]}

    note = goal_save.note_of("Move it.", what, "auth-work", True, ["github:acme/web-app#12", "github:acme/web-app#14"])

    assert note.splitlines() == [
        "Move it.",
        "Repos: removed acme/web-legacy, added acme/web-app.",
        "Label: now auth-work.",
        "Issues added: acme/web-app#12, acme/web-app#14.",
    ]
    assert goal_save.note_of("", {"removed": [], "added": []}, None, False, []) == ""


def test_a_bad_ref_saves_nothing(served):
    client, tasks = served
    goal = _feature(client, label="x")
    before = len(_runs(tasks, goal["id"]))

    refused = _post(
        client, goal["id"], fields={"label": "auth-work"}, refs=["github:nobody/nothing#1"], text="Move it."
    )

    assert refused.status_code == 422
    after = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert after["label"] == "x"
    assert len(_runs(tasks, goal["id"])) == before
