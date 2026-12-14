# Created by the meta-harness in run t-077e392e44cb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a change to a goal would do, said before the save (planner/goal_edits.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import goal_changes, goal_edits, goal_moves, store
from meta_harness.planner.goal_edits import Change
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, WritingTracker, _feature

OTHER = "davecthomas/other"


@pytest.fixture
def world():
    app = create_app(
        Events(),
        WritingTracker(),
        FakeTasks(),
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _set(goal_id: str, **fields) -> dict:
    with db.connect(autocommit=True) as conn:
        sets = ", ".join(f"{name} = %s" for name in fields)
        conn.execute(f"UPDATE planner.goal SET {sets} WHERE id = %s", [*fields.values(), goal_id])
        return store.get(conn, goal_id)


def _task(goal_id: str, repo: str, status: str) -> str:
    task_id = _id("t")
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status, pr_url) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, %s, "
            "'Do it.', '[]', %s, %s)",
            (task_id, _id("ref"), repo, goal_id, f"task {status}", status, f"https://example.test/{task_id}"),
        )
    return task_id


def _link(goal: dict, repo: str, task_id: str | None = None, picked: bool = False) -> str:
    ref = _id("ref")
    with db.connect(autocommit=True) as conn:
        store.save_link(conn, ref, goal["id"], repo, "open", [], task_id, title=f"issue {ref}")
        if picked:
            conn.execute("UPDATE planner.issue_link SET picked = true WHERE ref = %s", (ref,))
    return ref


def _what(goal_id: str, change: Change) -> dict:
    with db.connect(autocommit=True) as conn:
        return goal_edits.what_happens(conn, store.get(conn, goal_id), change)


def _two_repos(world) -> dict:
    goal = _feature(world, label="x")
    return _set(goal["id"], repos=[REPO, OTHER])


def test_a_removed_repo_lists_its_started_tasks_and_its_issues_not_started(world):
    goal = _two_repos(world)
    started = {s: _task(goal["id"], OTHER, s) for s in ("running", "taken_over", "ready", "review_unresolved")}
    _task(goal["id"], OTHER, "closed")
    _task(goal["id"], REPO, "running")
    queued, blocked = _task(goal["id"], OTHER, "queued"), _task(goal["id"], OTHER, "blocked")
    bare, with_queued, with_blocked = _link(goal, OTHER), _link(goal, OTHER, queued), _link(goal, OTHER, blocked)
    _link(goal, OTHER, started["running"])
    # The goal made one issue by splitting another: only that part counts as created.
    parent = _link(goal, REPO)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET split_into = %s WHERE ref = %s", ([with_blocked], parent))

    answer = _what(goal["id"], Change([REPO], "x"))

    assert answer["removed"] == [OTHER] and answer["added"] == []
    assert {t["task_id"]: t["status"] for t in answer["running"]} == {v: k for k, v in started.items()}
    assert all(t["repo"] == OTHER and t["pr_url"] and t["title"] for t in answer["running"])
    by_ref = {i["ref"]: i for i in answer["not_started"]}
    assert set(by_ref) == {bare, with_queued, with_blocked}
    assert {ref for ref, issue in by_ref.items() if issue["created"]} == {with_blocked}


def test_the_same_repos_and_label_change_nothing_to_the_plan(world):
    goal = _two_repos(world)
    answer = _what(goal["id"], Change([REPO, OTHER], "x"))
    assert answer["plan"] == "none" and answer["removed"] == [] and answer["refused"] == []
    assert _what(goal["id"], Change([REPO, OTHER], "x", described=True))["plan"] != "none"
    assert _what(goal["id"], Change([REPO, OTHER], "x", refs=["a/b#1"]))["plan"] != "none"


def test_the_plan_follows_the_goal_state_as_revise_does(world):
    goal = _two_repos(world)
    change = Change([REPO], "x")
    _set(goal["id"], status="planning", plan_task_id=None)
    assert _what(goal["id"], change)["plan"] == "now"
    _set(goal["id"], plan_task_id="t-drafting")
    assert _what(goal["id"], change)["plan"] == "waits"
    _set(goal["id"], status="active", plan_task_id=None, plan_approved_at="2026-01-01T00:00:00+00:00")
    assert _what(goal["id"], change)["plan"] == "now"
    _set(goal["id"], status="paused", plan_approved_at=None, started_at=None)
    answer = _what(goal["id"], change)
    assert answer["plan"] == "kept" and answer["why"]
    assert not goal_moves.replannable(store_goal(goal["id"]))
    _set(goal["id"], status="budget_exhausted", max_usd=1)
    assert "plans the goal again" in _what(goal["id"], change)["why"]


def store_goal(goal_id: str) -> dict:
    with db.connect(autocommit=True) as conn:
        return store.get(conn, goal_id)


def test_a_change_that_leaves_no_repo_is_refused(world):
    goal = _two_repos(world)
    assert goal_edits.NO_REPO in _what(goal["id"], Change([], "x"))["refused"]


def test_a_change_that_leaves_no_label_and_no_picked_issue_is_refused_in_the_saves_words(world):
    goal = _two_repos(world)
    answer = _what(goal["id"], Change([REPO], ""))
    assert answer["refused"] == ["a goal with no picked issues needs a label: pick its issues first"]
    _link(goal, REPO, picked=True)
    assert _what(goal["id"], Change([REPO], ""))["refused"] == []
    assert _what(goal["id"], Change([REPO], "", refs=["a/b#1"]))["refused"] == []


def test_a_sysadmin_goals_repos_stay_fixed(world):
    goal = _two_repos(world)
    _set(goal["id"], audience="sysadmin")
    assert goal_edits.SYSADMIN_FIXED in _what(goal["id"], Change([REPO], "x"))["refused"]
    assert goal_edits.SYSADMIN_FIXED not in _what(goal["id"], Change([REPO, OTHER], "x"))["refused"]


def test_the_preview_changes_no_row_and_records_no_event(world):
    goal = _two_repos(world)
    _task(goal["id"], OTHER, "running")
    _link(goal, OTHER)

    def snapshot() -> list:
        with db.connect(autocommit=True) as conn:
            return [
                conn.execute("SELECT * FROM planner.goal WHERE id = %s", (goal["id"],)).fetchall(),
                conn.execute(
                    "SELECT * FROM planner.issue_link WHERE goal_id = %s ORDER BY ref", (goal["id"],)
                ).fetchall(),
                conn.execute("SELECT * FROM tasks.task WHERE goal_id = %s ORDER BY id", (goal["id"],)).fetchall(),
                conn.execute("SELECT count(*) FROM events.event").fetchall(),
            ]

    before = snapshot()
    answer = world.get(
        f"/v1/goals/{goal['id']}/change", params={"repos": REPO, "label": "x", "described": "true"}, headers=OPERATOR
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["removed"] == [OTHER] and len(answer.json()["running"]) == 1
    assert snapshot() == before


@pytest.mark.parametrize("status", ["met", "canceled"])
def test_a_closed_goal_is_refused(world, status):
    goal = _two_repos(world)
    _set(goal["id"], status=status)
    answer = world.get(f"/v1/goals/{goal['id']}/change", params={"repos": REPO}, headers=OPERATOR)
    assert answer.status_code == 409 and "reopen it first" in answer.json()["detail"]
    with db.connect(autocommit=True) as conn, pytest.raises(goal_changes.GoalClosed):
        goal_edits.what_happens(conn, store.get(conn, goal["id"]), Change([REPO]))


def _pick_stub(monkeypatch, answer: dict) -> list[dict]:
    seen: list[dict] = []

    async def fake(goal: dict, *args, **kwargs) -> dict:
        seen.append(goal)
        return answer

    monkeypatch.setattr(goal_edits.repo_pick, "pick", fake)
    return seen


def _rows(goal_id: str) -> dict:
    with db.connect(autocommit=True) as conn:
        return store.get(conn, goal_id)


def test_pick_again_answers_for_the_statement_sent_and_saves_nothing(world, monkeypatch):
    goal = _two_repos(world)
    seen = _pick_stub(monkeypatch, {OTHER: "it holds the code"})
    answer = world.post(f"/v1/goals/{goal['id']}/repos/pick", json={"statement": "new words"}, headers=OPERATOR)
    assert answer.status_code == 200 and answer.json() == {"repos": {OTHER: "it holds the code"}}
    assert [g["statement"] for g in seen] == ["new words"]
    assert _rows(goal["id"]) == goal


def test_pick_again_answers_an_empty_pick(world, monkeypatch):
    goal = _two_repos(world)
    _pick_stub(monkeypatch, {})
    answer = world.post(f"/v1/goals/{goal['id']}/repos/pick", json={"statement": "x"}, headers=OPERATOR)
    assert answer.status_code == 200 and answer.json()["repos"] == {}
    assert (
        answer.json()["said"] == "Muxxy found no repo for this goal among the repos you can push to. Choose its repos."
    )
    assert _rows(goal["id"]) == goal


@pytest.mark.parametrize("status", ["met", "canceled"])
def test_pick_again_refuses_a_closed_goal(world, monkeypatch, status):
    goal = _two_repos(world)
    _set(goal["id"], status=status)
    seen = _pick_stub(monkeypatch, {})
    answer = world.post(f"/v1/goals/{goal['id']}/repos/pick", json={"statement": "x"}, headers=OPERATOR)
    assert answer.status_code == 409 and "reopen it first" in answer.json()["detail"]
    assert seen == []
