# Created by the meta-harness in run t-807c97893332:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal with no repos gets them picked by a model before it is planned, over a fake model and a fake list of
the owner's repos. No model, no GitHub and no run is called."""

import asyncio
from types import SimpleNamespace

import pytest

from meta_harness import db, github_user
from meta_harness.planner import actions, plan_pass, planning, reach, repo_pick

from .test_plan_pass import _MADE, _passes, _planning_tasks
from .test_plan_pass import _only_this_tests_goals  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature
from .test_planning import world  # noqa: F401

OTHER = "davecthomas/ai-api-unified"


def _repo(name: str, access: str = "write", pushed: str = "2026-01-01T00:00:00Z") -> dict:
    return {"name": name, "description": "d", "language": "Python", "pushed_at": pushed, "access": access}


class Model:
    """A fake model: answers what it is told to and counts its calls."""

    def __init__(self) -> None:
        self.answer: list[dict] = []
        self.fail: Exception | None = None
        self.calls: list[tuple] = []

    async def ask(self, who, job, model, system, prompt, schema, **more):
        self.calls.append((who, job, str(prompt)))
        if self.fail:
            raise self.fail
        return SimpleNamespace(data={"repos": self.answer}, model=model, usd="0", raw={})


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(repo_pick.ai, "ask", fake.ask)
    return fake


@pytest.fixture
def offered(monkeypatch):
    """The owner's reachable repos, which a test replaces or makes unreadable."""
    state = SimpleNamespace(repos=[_repo(REPO), _repo(OTHER, pushed="2026-02-01T00:00:00Z")], error=None)

    async def fake(identity, transport=None):
        if state.error:
            raise state.error
        return {"repos": state.repos}

    monkeypatch.setattr(reach, "offered", fake)
    return state


def _without_repos(client, tasks, goal: dict) -> dict:
    """The goal as a goal with no repos and no planning run leaves it."""
    for task in _planning_tasks(tasks, goal):
        del tasks.tasks[task["id"]]
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET repos = '{}', repo_reasons = NULL, plan_task_id = NULL WHERE id = %s",
            (goal["id"],),
        )
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()


def _made(client, tasks) -> dict:
    goal = _feature(client)
    _MADE.add(goal["id"])
    return _without_repos(client, tasks, goal)


def test_pick_keeps_only_the_repos_it_was_offered(model, offered):
    model.answer = [
        {"name": OTHER, "reason": "It holds the library."},
        {"name": "someone/else", "reason": "Not listed."},
    ]

    picked = asyncio.run(repo_pick.pick({"id": "g-1", "title": "t", "statement": "s", "owner": "dave"}))

    assert list(picked) == [OTHER] and picked[OTHER]
    who, job, prompt = model.calls[0]
    assert job == "write" and prompt.index(OTHER) < prompt.index(REPO), "the most recent push is listed first"


def test_pick_offers_only_writable_repos(model, offered):
    offered.repos = [_repo(REPO, access="read"), _repo(OTHER)]
    model.answer = [{"name": REPO, "reason": "r"}]

    assert asyncio.run(repo_pick.pick({"id": "g-1", "statement": "s", "owner": "dave"})) == {}
    assert REPO not in model.calls[0][2]


def test_an_unreadable_github_connection_says_to_connect_github(model, offered):
    offered.error = github_user.GitHubUserError("you have not connected GitHub", reconnect=True)

    with pytest.raises(planning.PlanError, match="Connect GitHub"):
        asyncio.run(repo_pick.pick({"id": "g-1", "statement": "s", "owner": "dave"}))
    assert model.calls == []


def test_the_pass_saves_the_picked_repos_before_it_plans_in_them(world, model, offered):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, tasks)
    assert goal["repos"] == []
    model.answer = [{"name": OTHER, "reason": "It holds the library."}]

    _passes(client)

    saved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert saved["repos"] == [OTHER] and list(saved["repo_reasons"]) == [OTHER]
    [task] = _planning_tasks(tasks, goal)
    assert task["repo"] == OTHER
    changed = [p for t, p in events.events if t == "goal_changed" and p["goal_id"] == goal["id"]]
    assert any("repos" in p["changes"] and OTHER in (p["changes"]["repos"]["to"] or "") for p in changed)


def test_a_model_failure_starts_no_planning_task_and_the_next_pass_tries_again(world, model, offered):  # noqa: F811
    client, _, _, tasks = world
    goal = _made(client, tasks)
    model.fail = repo_pick.errors.OutsideError("the model did not answer")

    _passes(client, 2)

    assert _planning_tasks(tasks, goal) == [] and len(model.calls) == 2
    model.fail, model.answer = None, [{"name": REPO, "reason": "It is the product."}]
    _passes(client)
    assert [t["repo"] for t in _planning_tasks(tasks, goal)] == [REPO]


def test_an_answer_with_no_listed_repo_asks_the_owner_and_the_model_is_not_asked_again(world, model, offered):  # noqa: F811
    client, _, _, tasks = world
    goal = _made(client, tasks)
    model.answer = [{"name": "someone/else", "reason": "Not listed."}]

    _passes(client, 3)

    saved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert saved["repos"] == [] and saved["repo_reasons"] == {}
    assert len(model.calls) == 1 and _planning_tasks(tasks, goal) == []
    found = actions.for_goal({**saved, "label": "mh:x"}, [], [])
    assert [n["action"] for n in found] == ["no_repo_found"]
    assert found[0]["asks"] == actions.ASKS["no_repo_found"] and found[0]["what"]
    assert plan_pass.first_run_missing(saved)


def test_check_settings_accepts_the_shipped_settings():
    repo_pick.check_settings()
    assert repo_pick.settings()["max_repos"] == 200
