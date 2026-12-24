# Created by the meta-harness in run t-32039e1eb2af:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""POST /v1/goals/{id}/change ends or keeps the work left in a removed repo (planner/goal_save.py)."""

import uuid

import pytest

from meta_harness import code_hosts, db
from meta_harness.planner import store
from meta_harness.tasks.client import TaskApiError

from .test_goal_edits import OTHER, _set, _task, world  # noqa: F401
from .test_goal_save import APPROVED, _post
from .test_goal_save import served as base_served  # noqa: F401
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature


class Hosts:
    """What the fake code host was asked, and which pull requests it already closed."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, int, str, str]] = []
        self.closed: set[tuple[str, int]] = set()

    async def close(self, host, repo, number, body, branch, provenance=None):
        self.asked.append((repo, number, str(body), branch))
        if (repo, number) in self.closed:
            return "the pull request was already closed, and its branch already deleted"
        self.closed.add((repo, number))
        return "closed the pull request, and deleted the branch " + branch


@pytest.fixture
def host(monkeypatch):
    fake = Hosts()
    monkeypatch.setattr(code_hosts.GitHub, "close_pull_request", lambda *a, **k: fake.close(*a, **k))
    return fake


@pytest.fixture
def tracked(base_served):  # noqa: F811
    """The served app, with a tracker that records each comment and close."""
    client, tasks = base_served
    said, closed = [], []

    async def comment(ref, body):
        said.append((ref, body))
        return ""

    async def close_unplanned(ref):
        closed.append(ref)
        return True

    client.tracker.comment = comment
    client.tracker.close_unplanned = close_unplanned
    client.said, client.closed = said, closed
    return client, tasks


def _link(client, goal: dict, repo: str, task_id: str | None = None) -> str:
    """An open issue the tracker knows, held by the goal in the repo."""
    number = uuid.uuid4().int % 90000 + 10000
    ref = client.tracker.add(repo, number)
    with db.connect(autocommit=True) as conn:
        store.save_link(conn, ref, goal["id"], repo, "open", [], task_id, title=f"issue {number}")
    return ref


def _started(tasks: FakeTasks, goal: dict, status: str, number: int, repo: str = OTHER) -> str:
    """A task of the goal in the repo, in the task service and the database, with a pull request."""
    task_id = _task(goal["id"], repo, status)
    url = f"https://github.com/{repo}/pull/{number}"
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET pr_url = %s WHERE id = %s", (url, task_id))
    tasks.tasks[task_id] = {
        "id": task_id,
        "status": status,
        "goal_id": goal["id"],
        "repo": repo,
        "pr_url": url,
        "external_ref": task_id,
    }
    return task_id


def _two_repos(client) -> dict:
    goal = _feature(client, label="x")
    return _set(goal["id"], repos=[REPO, OTHER])


def _status(tasks: FakeTasks, task_id: str) -> str:
    return tasks.tasks[task_id]["status"]


def test_cancel_ends_each_started_task_and_closes_its_pull_request(tracked, host):
    client, tasks = tracked
    goal = _two_repos(client)
    one, two = _started(tasks, goal, "running", 1), _started(tasks, goal, "ready", 2)
    keep = _started(tasks, goal, "running", 3, REPO)
    for task_id in (one, two, keep):
        _link(client, goal, OTHER if task_id != keep else REPO, task_id)

    answer = _post(client, goal["id"], fields={"repos": [REPO]}, running="cancel")

    assert answer.status_code == 200, answer.text
    assert _status(tasks, one) == _status(tasks, two) == "canceled" and _status(tasks, keep) == "running"
    done = answer.json()["done"]
    assert sorted(done["tasks_canceled"]) == sorted([one, two]) and done["errors"] == []
    assert sorted(done["pull_requests_closed"]) == [f"https://github.com/{OTHER}/pull/{n}" for n in (1, 2)]
    bodies = {body for *_, body, _ in host.asked}
    assert any(f"moved the goal {goal['title'] or goal['id']} off {OTHER}." in body for body in bodies)
    assert all(body.startswith("Closed because dave moved the goal") for body in bodies)


def test_finish_leaves_them_running_and_keeps_their_issues(tracked, host):
    client, tasks = tracked
    goal = _two_repos(client)
    task_id = _started(tasks, goal, "running", 1)
    ref = _link(client, goal, OTHER, task_id)

    answer = _post(client, goal["id"], fields={"repos": [REPO]}, running="finish")

    assert answer.status_code == 200, answer.text
    assert _status(tasks, task_id) == "running" and host.asked == []
    assert answer.json()["done"]["tasks_canceled"] == []
    with db.connect(autocommit=True) as conn:
        kept = conn.execute("SELECT dropped FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()
    assert kept == (False,)


def _made(client, goal: dict, repo: str, task_id: str | None = None) -> str:
    """An issue the goal created: a part of a split of one of its issues."""
    ref = _link(client, goal, repo, task_id)
    parent = _link(client, goal, REPO)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET split_into = %s WHERE ref = %s", ([ref], parent))
    return ref


def test_close_not_started_closes_only_what_the_goal_created(tracked):
    client, tasks = tracked
    goal = _two_repos(client)
    queued = _task(goal["id"], OTHER, "queued")
    tasks.tasks[queued] = {"id": queued, "status": "queued", "goal_id": goal["id"], "external_ref": queued}
    bare, with_task = _made(client, goal, OTHER), _made(client, goal, OTHER, queued)
    theirs = _link(client, goal, OTHER)

    answer = _post(client, goal["id"], fields={"repos": [REPO]}, running="finish", close_not_started=True)

    assert answer.status_code == 200, answer.text
    assert sorted(client.closed) == sorted([bare, with_task]) and theirs not in client.closed
    assert sorted(answer.json()["done"]["issues_closed"]) == sorted([bare, with_task])
    assert len(client.said) == 2
    for _, text in client.said:
        assert f"dave moved the goal this issue was created for off {OTHER}" in text and "canceled" not in text


def test_a_blocked_task_is_canceled_and_its_issue_leaves_as_a_queued_one_does(tracked):
    client, tasks = tracked
    goal = _two_repos(client)
    ids = {}
    for status in ("queued", "blocked"):
        task_id = _task(goal["id"], OTHER, status)
        tasks.tasks[task_id] = {"id": task_id, "status": status, "goal_id": goal["id"], "external_ref": task_id}
        ids[status] = (task_id, _link(client, goal, OTHER, task_id))

    answer = _post(client, goal["id"], fields={"repos": [REPO]})

    assert answer.status_code == 200, answer.text
    assert sorted(answer.json()["done"]["tasks_canceled"]) == sorted(t for t, _ in ids.values())
    for task_id, ref in ids.values():
        assert _status(tasks, task_id) == "canceled"
        with db.connect(autocommit=True) as conn:
            assert conn.execute("SELECT dropped FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone() == (True,)


def test_drop_takes_an_issue_out_of_the_goal_and_cancels_its_task_with_the_one_save(tracked):
    client, tasks = tracked
    goal = _two_repos(client)
    task_id = _task(goal["id"], REPO, "queued")
    tasks.tasks[task_id] = {"id": task_id, "status": "queued", "goal_id": goal["id"], "external_ref": task_id}
    ref = _link(client, goal, REPO, task_id)

    seen = client.get(
        f"/v1/goals/{goal['id']}/change", params={"repos": f"{REPO},{OTHER}", "drop": ref}, headers=OPERATOR
    )
    assert seen.status_code == 200, seen.text
    dropped = seen.json()["dropped"]
    assert [i["ref"] for i in dropped] == [ref] and dropped[0]["leaves_pull_request"] is True

    answer = _post(client, goal["id"], drop=[ref])

    assert answer.status_code == 200, answer.text
    assert answer.json()["done"]["tasks_canceled"] == [task_id]
    assert _status(tasks, task_id) == "canceled"
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT dropped FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone() == (True,)


def test_finish_on_an_active_goal_keeps_its_ready_tasks_and_plans_again(tracked, host):
    client, tasks = tracked
    goal = _two_repos(client)
    _set(goal["id"], status="active", plan_task_id=None, plan_approved_at=APPROVED)
    ready = _started(tasks, goal, "ready", 1)
    _link(client, goal, OTHER, ready)

    answer = _post(client, goal["id"], fields={"repos": [REPO]}, running="finish", text="Leave the other repo.")

    assert answer.status_code == 200, answer.text
    assert _status(tasks, ready) == "ready" and host.asked == []
    assert answer.json()["status"] == "planning"


def test_the_same_change_sent_twice_ends_and_closes_nothing_twice(tracked, host):
    client, tasks = tracked
    goal = _two_repos(client)
    running = _started(tasks, goal, "running", 1)
    _link(client, goal, OTHER, running)
    queued = _task(goal["id"], OTHER, "queued")
    tasks.tasks[queued] = {"id": queued, "status": "queued", "goal_id": goal["id"], "external_ref": queued}
    made = _made(client, goal, OTHER, queued)
    body = {"fields": {"repos": [REPO]}, "running": "cancel", "close_not_started": True}

    first = _post(client, goal["id"], **body)
    second = _post(client, goal["id"], **body)

    assert first.status_code == second.status_code == 200
    assert sorted(first.json()["done"]["tasks_canceled"]) == sorted([running, queued])
    assert first.json()["done"]["issues_closed"] == [made]
    assert len(host.asked) == 1 and client.closed == [made]
    assert second.json()["done"] == {
        "tasks_canceled": [],
        "pull_requests_closed": [],
        "issues_closed": [],
        "errors": [],
    }


def test_a_task_service_failure_leaves_the_fields_saved_and_names_the_failure(tracked, host):
    client, tasks = tracked
    goal = _two_repos(client)
    running = _started(tasks, goal, "running", 1)
    _link(client, goal, OTHER, running)

    def refuse(task_id, reason="", actor=None, ended_by=None):
        raise TaskApiError(503, "the task service is down")

    tasks.cancel = refuse

    answer = _post(client, goal["id"], fields={"repos": [REPO], "label": "y"}, running="cancel")

    assert answer.status_code == 200, answer.text
    assert answer.json()["repos"] == [REPO] and answer.json()["label"] == "y"
    done = answer.json()["done"]
    assert done["tasks_canceled"] == [] and len(done["errors"]) >= 1 and "down" in done["errors"][0]
