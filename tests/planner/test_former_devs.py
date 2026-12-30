"""What ends when a person is no longer a Muxxy dev (planner/former_devs.py, docs/technical-design.md, "Users"): their
goals on Muxxy's own repo pause and start no more, their tasks there are canceled, and their open pull requests there
close, as the GitHub App, with a comment that says why. No test calls GitHub."""

import json

import pytest
from fastapi.testclient import TestClient

from meta_harness import acting, code_hosts, db
from meta_harness.planner import former_devs, muxxy_devs, reach, store
from meta_harness.planner.service import create_app
from meta_harness.work import Work

import goal_rows

from .test_muxxy_devs import OWN, _people
from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

# OPERATOR's key is dave's, who is a sysadmin.
ROOT, PAT, ANA = "dave@example.com", "pat@example.com", "ana@example.com"
OTHER = "acme/api"
BRANCH = "mh/fix-it"


class Hub:
    """GitHub, behind the App: each pull request by number, and every call made with whose access made it."""

    def __init__(self) -> None:
        self.pulls: dict[int, dict] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.comments: list[str] = []
        self.down = False

    def open(self, number: int, **fields: object) -> str:
        self.pulls[number] = {
            "number": number, "state": "open", "html_url": f"https://github.com/{OWN}/pull/{number}",
            "head": {"ref": f"{BRANCH}-{number}", "sha": "h1"}, "base": {"ref": "main"}, **fields,
        }  # fmt: skip
        return self.pulls[number]["html_url"]

    async def answer(self, who: str, method: str, path: str, body: dict) -> object:
        self.calls.append((who, method, path))
        if self.down:
            raise code_hosts.CodeHostError("GitHub did not answer", status=502)
        if method == "GET" and "/pulls/" in path:
            return self.pulls[int(path.rsplit("/", 1)[1])]
        if method == "PATCH":
            self.pulls[int(path.rsplit("/", 1)[1])].update(body)
        if method == "POST" and path.endswith("/comments"):
            self.comments.append(body["body"])
        return {}


@pytest.fixture
def hub(monkeypatch):
    made = Hub()

    async def call(self: code_hosts.GitHub, repo, permissions, method, path, **kwargs):
        return await made.answer(self._who(repo), method, path, kwargs.get("json") or {})

    monkeypatch.setattr(code_hosts.GitHub, "_github", call)
    return made


@pytest.fixture
def world(migrated, registry, hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    acting._held.clear()
    reach._held.clear()
    _people((ROOT, "admin", False, "active"), (PAT, "user", True, "active"), (ANA, "user", False, "active"))
    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, FakeTracker(), tasks, operator_keys={"op-key": ROOT}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, tasks, events
    _people()
    acting._held.clear()
    reach._held.clear()


def _goal(owner: str, repo: str = OWN, status: str = "active") -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, repos=[repo], status=status, title="Faster checks", acts_as=owner)


def _read(goal_id: str) -> dict:
    with db.connect(autocommit=True) as conn:
        return store.get(conn, goal_id)


def _task(tasks: FakeTasks, goal_id: str, status: str, pr_url: str | None = None, repo: str = OWN) -> str:
    ref = f"{repo}#{len(tasks.tasks) + 1}"
    made = tasks.create(external_ref=ref, repo=repo, goal_id=goal_id, title="Fix it", task_type="bug", description="x")
    made.update(status=status, pr_url=pr_url)
    return made["id"]


def _role(client: TestClient, email: str, role: str) -> None:
    answer = client.patch(f"/v1/admin/users/{email}", json={"role": role}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text


def _ends_role(client: TestClient, email: str) -> None:
    _role(client, email, "user")


def _ends_account(client: TestClient, email: str) -> None:
    answer = client.delete(f"/v1/admin/users/{email}", headers=OPERATOR)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("end", [_ends_role, _ends_account])
def test_taking_the_role_away_and_ending_the_account_end_their_work_on_muxxys_repo(world, hub, end):
    client, tasks, events = world
    mine, elsewhere, anothers = _goal(PAT), _goal(PAT, OTHER), _goal(ROOT)
    running = _task(tasks, mine, "running")
    ready = _task(tasks, mine, "ready", hub.open(7))
    failed = _task(tasks, mine, "failed", hub.open(8))
    canceled = _task(tasks, mine, "canceled", hub.open(9))
    landed = _task(tasks, mine, "closed", hub.open(10, state="closed", merged=True, merged_at="2026-12-01T00:00:00Z"))
    kept = _task(tasks, elsewhere, "running", repo=OTHER)
    roots = _task(tasks, anothers, "running")

    end(client, PAT)

    states = {task_id: tasks.get(task_id)["status"] for task_id in tasks.tasks}
    assert {states[t] for t in (running, ready, failed, canceled)} == {"canceled"}
    assert states[landed] == "closed" and states[kept] == states[roots] == "running"
    assert [hub.pulls[n]["state"] for n in (7, 8, 9)] == ["closed"] * 3, "every open pull request closes"
    assert len(hub.comments) == 3 and all("no longer works on this repo" in c for c in hub.comments)
    assert not any(PAT in c or "pat" in c.lower().split() for c in hub.comments), "a public comment names no one"
    assert {who for who, *_ in hub.calls} == {""}, "the App closes them, as no one's own work"
    assert ("", "DELETE", f"/repos/{OWN}/git/refs/heads/{BRANCH}-7") in hub.calls
    assert _read(mine)["status"] == "paused" and _read(anothers)["status"] == "active"
    if end is _ends_role:
        assert _read(elsewhere)["status"] == "active", "their goals on other repos go on"
        page = client.get(f"/v1/goals/{mine}", headers=OPERATOR).json()
        assert former_devs.GOAL_WHY in json.dumps(page["standing"])
    ended = [e for e in events.stored.values() if e["event_type"] == "pull_request_closed"]
    assert {e["payload"]["pr_url"] for e in ended} == {hub.pulls[n]["html_url"] for n in (7, 8, 9)}


def test_making_a_muxxy_dev_a_sysadmin_ends_nothing(world, hub):
    client, tasks, _ = world
    goal = _goal(PAT)
    task = _task(tasks, goal, "ready", hub.open(7))
    _role(client, PAT, "admin")
    assert tasks.get(task)["status"] == "ready" and _read(goal)["status"] == "active" and hub.calls == []


def test_a_sysadmin_set_back_to_user_loses_their_work_on_muxxys_repo_too(world, hub):
    client, tasks, _ = world
    _people((ROOT, "admin", False, "active"), (PAT, "admin", False, "active"))
    task = _task(tasks, _goal(PAT), "ready", hub.open(7))
    _role(client, PAT, "user")
    assert tasks.get(task)["status"] == "canceled" and hub.pulls[7]["state"] == "closed"


async def test_the_next_turn_ends_what_github_did_not_let_the_press_end_and_repeats_nothing(world, hub):
    client, tasks, _ = world
    goal = _goal(PAT)
    task = _task(tasks, goal, "ready", hub.open(7))
    hub.down = True
    _role(client, PAT, "user")
    assert _read(goal)["status"] == "paused", "the goal pauses whatever GitHub answers"
    assert hub.pulls[7]["state"] == "open"

    hub.down = False
    assert client.portal is not None
    client.portal.call(client.app.state.end_former_devs)
    assert tasks.get(task)["status"] == "canceled" and hub.pulls[7]["state"] == "closed" and len(hub.comments) == 1

    before = list(hub.calls)
    client.portal.call(client.app.state.end_former_devs)
    assert hub.calls == before, "an end already recorded is read no more"


@pytest.mark.parametrize("status", ["running", "taken_over"])
async def test_a_live_task_is_canceled_whatever_github_answers(world, hub, status):
    """It is still working on Muxxy's repo. Its pull request closes once GitHub answers."""
    client, tasks, _ = world
    goal = _goal(PAT)
    live, ready = _task(tasks, goal, status, hub.open(7)), _task(tasks, goal, "ready", hub.open(8))
    merged = _task(tasks, goal, "ready", hub.open(9, state="closed", merged=True))
    hub.down = True
    _role(client, PAT, "user")
    assert (tasks.get(live)["status"], tasks.get(live)["goal_ended"]) == ("canceled", "paused")
    assert tasks.get(ready)["status"] == "ready", "it may have merged, which GitHub alone can say"
    assert {hub.pulls[n]["state"] for n in (7, 8)} == {"open"}

    hub.down = False
    assert client.portal is not None
    client.portal.call(client.app.state.end_former_devs)
    assert tasks.get(ready)["status"] == "canceled" and tasks.get(merged)["status"] == "ready"
    assert {hub.pulls[n]["state"] for n in (7, 8)} == {"closed"} and len(hub.comments) == 2


def test_a_former_devs_goal_starts_again_only_once_they_are_a_muxxy_dev_again(world):
    client, _, _ = world
    goal = _goal(PAT)
    _role(client, PAT, "user")
    pat = {"Authorization": "Bearer svc", "X-MH-Actor": PAT, "X-MH-Role": "user"}
    refused = client.post(f"/v1/goals/{goal}/resume", headers=pat)
    assert refused.status_code == 409, refused.text
    assert muxxy_devs.NOT_YOURS.format(repo=OWN) in refused.json()["detail"]
    assert _read(goal)["status"] == "paused"
    with db.connect(autocommit=True) as conn, pytest.raises(store.GoalError, match="Only a Muxxy dev"):
        store.update(conn, goal, status="active")

    _role(client, PAT, "muxxy_dev")
    assert client.post(f"/v1/goals/{goal}/resume", headers=pat).status_code == 200
    assert _read(goal)["status"] == "active"


def test_a_goal_the_system_owns_and_one_an_operator_key_owns_are_no_former_devs(world):
    from meta_harness import owners

    _goal(owners.SYSTEM), _goal("ci"), _goal(ROOT), _goal(PAT), _goal(ANA, OTHER)
    ana = _goal(ANA)
    with db.session(Work.for_deployment("a test's look at goals"), autocommit=True) as conn:
        mine = {g["id"] for g in former_devs.goals(conn)}
    assert ana in mine
    with db.connect(autocommit=True) as conn:
        assert {store.get(conn, g)["owner"] for g in mine} == {ANA}


def _moves(client: TestClient, goal: str, who: str = PAT) -> list[str]:
    headers = {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": "user"}
    answer = client.get(f"/v1/goals/{goal}", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()["moves"]


def test_a_former_devs_paused_goal_on_muxxys_repo_offers_no_move_that_puts_it_to_work(world):
    client, _, _ = world
    started, new = _goal(PAT, status="paused"), _goal(PAT, status="paused")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET started_at = now() WHERE id = %s", (started,))
        conn.execute("UPDATE planner.goal SET started_at = NULL WHERE id = %s", (new,))
    assert "resume" in _moves(client, started)
    assert "start" in _moves(client, new)
    _role(client, PAT, "user")
    assert {"resume", "start"}.isdisjoint(_moves(client, started) + _moves(client, new))
    assert "cancel" in _moves(client, started) and "cancel" in _moves(client, new)

    _role(client, PAT, "muxxy_dev")
    assert "resume" in _moves(client, started)
    headers = {"Authorization": "Bearer svc", "X-MH-Actor": PAT, "X-MH-Role": "user"}
    assert client.post(f"/v1/goals/{started}/resume", headers=headers).status_code == 200
    assert _read(started)["status"] == "active"


def test_a_former_devs_canceled_goal_offers_delete_and_no_reopen(world):
    client, _, _ = world
    goal = _goal(PAT, status="canceled")
    assert "reopen" in _moves(client, goal)
    _role(client, PAT, "user")
    offered = _moves(client, goal)
    assert "reopen" not in offered and "delete" in offered


def test_a_former_devs_goal_on_another_repo_keeps_its_moves(world):
    client, _, _ = world
    goal = _goal(PAT, OTHER, status="paused")
    before = _moves(client, goal)
    _role(client, PAT, "user")
    assert _moves(client, goal) == before and "resume" in before


def test_a_list_of_goals_on_muxxys_repo_asks_who_may_work_there_once(world, monkeypatch):
    from meta_harness.planner import goal_moves

    client, _, _ = world
    goals = [{"id": f"g{n}", "repos": [OWN], "owner": PAT, "status": "paused", "access": "change"} for n in range(3)]
    opened: list[int] = []
    real = db.session

    def counting(*args, **kwargs):
        opened.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "session", counting)
    goal_moves.give(goals)
    assert len(opened) == 1
    assert all("start" in goal["moves"] or "resume" in goal["moves"] for goal in goals)
