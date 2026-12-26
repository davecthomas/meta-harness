"""The goal pages that were slow on their own: each reads other services a fixed number of times, however much the
goal has done, and the code host's reads that do not depend on each other run side by side."""

import asyncio
import collections

import pytest

from meta_harness import code_hosts, kept
from meta_harness.code_hosts import github as gh

from .test_intake import yolo_offered  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import _feature, _planned, draft
from .test_planning import world  # noqa: F401

pytestmark = pytest.mark.db
REPO = "davecthomas/meta-harness"


def _counted(monkeypatch, tasks, events) -> collections.Counter:
    """Each read of the Task API and of the event service a request makes, by kind."""
    counts: collections.Counter = collections.Counter()
    for name in ("get", "list", "page"):
        real = getattr(tasks, name)

        def wrapped(*args, _real=real, _name=name, **kwargs):
            counts[f"tasks.{_name}"] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(tasks, name, wrapped)
    real_read = events.read

    def read(*args, **kwargs):
        counts["events.read"] += 1
        return real_read(*args, **kwargs)

    monkeypatch.setattr(events, "read", read)
    return counts


@pytest.mark.parametrize("runs", [3, 30])
def test_a_yolo_goals_plan_is_read_in_four_reads_however_often_it_planned(
    world,  # noqa: F811
    yolo_offered,  # noqa: F811
    monkeypatch,
    runs,
):
    """Its plan's page asks whether the planner may plan on by itself (planning_spend.refusal). That once read the
    goal's tasks twice, and for each planning run every request event in the deployment and the run's costs. One more
    read is the model call that wrote the plan, which is one event."""
    client, events, tracker, tasks = world
    goal = _feature(client, autonomy="yolo")
    _planned(client, events, tasks, goal, [draft("store"), draft("api")])
    for n in range(runs):
        task = tasks.create(
            goal_id=goal["id"], task_type="plan", external_ref=f"plan:{goal['id']}:{n}:continue", repo=REPO,
            title="plan", description="", created_at=f"2026-12-1{n % 9}T00:00:00Z",
        )  # fmt: skip
        events.emit("plan_requested", {"goal_id": goal["id"], "task_id": task["id"]}, actor="planner", tags={"goal_id": goal["id"]})  # fmt: skip
        events.emit("attempt_finished", {"spent_usd": "0.10"}, task_id=task["id"])
    counts = _counted(monkeypatch, tasks, events)

    assert client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).status_code == 200

    assert counts == {"tasks.list": 1, "events.read": 3}


def test_a_goals_spend_page_reads_its_tasks_events_in_one_read(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _feature(client)
    for n in range(12):
        task = tasks.create(
            goal_id=goal["id"], task_type="bug", external_ref=f"x{n}", repo=REPO, title="t", description=""
        )
        events.emit("attempt_finished", {"spent_usd": "0.50", "kind": "task"}, task_id=task["id"])
    counts = _counted(monkeypatch, tasks, events)

    spent = client.get(f"/v1/goals/{goal['id']}/spend", headers=OPERATOR)

    assert spent.status_code == 200, spent.text
    assert counts["events.read"] == 1, "one read for its tasks, not one for each"
    assert spent.json()["usd"] == "6.00"


def test_a_pull_requests_checks_are_read_with_the_code_hosts_independent_reads_side_by_side(world, monkeypatch):  # noqa: F811
    """A commit's check runs, its statuses and what GitHub wrote on each failed job do not wait for each other."""
    client, events, tracker, tasks = world
    goal = _feature(client)
    task = tasks.create(
        goal_id=goal["id"], task_type="bug", external_ref="x", repo=REPO, title="t", description="",
        pr_url=f"https://github.com/{REPO}/pull/7",
    )  # fmt: skip
    failed = [
        {"id": 1000 + n, "name": f"check {n}", "status": "completed", "conclusion": "failure",
         "app": {"slug": "github-actions"}, "head_sha": "abc", "details_url": f"https://github.com/{REPO}/actions/runs/5{n}/job/1{n}"}
        for n in range(3)
    ]  # fmt: skip
    # Only the reads of the jobs' notes are counted: the check runs, the statuses and the usual times are read side
    # by side as well, and would make the count with the notes read one after another.
    notes = {"now": 0, "most": 0}

    async def call(self, repo, permissions, method, path, **kwargs):
        await asyncio.sleep(0.05)
        if path.endswith("/pulls/7"):
            return {"state": "open", "head": {"sha": "abc"}, "base": {"ref": "main"}}
        if path.endswith("abc/check-runs"):
            return {"check_runs": failed}
        return {}

    async def pages(self, repo, permissions, path, most=None):
        noted = path.endswith("/annotations")
        notes["now"] += noted
        notes["most"] = max(notes["most"], notes["now"])
        await asyncio.sleep(0.05)
        notes["now"] -= noted
        return [], False

    monkeypatch.setattr(code_hosts.GitHub, "_github", call)
    monkeypatch.setattr(code_hosts.GitHub, "_pages", pages)
    monkeypatch.setattr(gh, "_read_notes", {})
    kept.reset()

    checks = client.get(f"/v1/pulls/{task['id']}/checks", headers=OPERATOR)

    assert checks.status_code == 200, checks.text
    assert checks.json()["failed"] == ["check 0", "check 1", "check 2"]
    assert notes["most"] >= 3, "the failed jobs' notes are read side by side"
    kept.reset()
