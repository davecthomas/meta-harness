# Created by the meta-harness in run t-9789dcb9122b:run-1 on harness:pi-lean/claude:claude-opus-5-5.

"""A goal's page waits on its reads, so the reads that need no answer of another's run together.

The edge warned about reads of a goal's updates, its issues and the needs list that took over half a second
(edge/slow.py). Each waited on outside calls one after another: the tracker for each issue of a goal no sweep
covers, the Task API for each open goal, and the update's check before the goal's needs. Each test here makes
one outside call slow and fails when the route makes those calls one at a time again. The needs list reads every
open goal's tasks in one Task API read, and its test fails when it reads them goal by goal again.
"""

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner.service import create_app

from .test_planner import (  # noqa: F401
    OPERATOR,
    REPO,
    Events,
    FakeTasks,
    FakeTracker,
    _label,
    _no_title,
    _number,
    migrated,
    registry,
)

pytestmark = pytest.mark.db
# Long enough that two calls made together are sure to overlap, short enough to keep the tests quick.
SLOW_SECONDS = 0.2


class Overlap:
    """Counts how many slow calls are in flight at once, from threads or from the event loop."""

    def __init__(self) -> None:
        self.now = 0
        self.most = 0
        self.lock = threading.Lock()

    def start(self) -> None:
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)

    def end(self) -> None:
        with self.lock:
            self.now -= 1


class SlowTracker(FakeTracker):
    """A tracker whose reads are slow, while `slow` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.overlap = Overlap()
        self.slow = False

    async def read(self, ref):
        if not self.slow:
            return await super().read(ref)
        self.overlap.start()
        try:
            await asyncio.sleep(SLOW_SECONDS)
            return await super().read(ref)
        finally:
            self.overlap.end()


class SlowTasks(FakeTasks):
    """A Task API whose list of a goal's tasks is slow, while `slow` is set. It counts each read of goals' tasks made
    while `slow` is set, for one goal or for several (of_goals)."""

    def __init__(self) -> None:
        super().__init__()
        self.overlap = Overlap()
        self.slow = False
        self.reads = 0

    def list(self, statuses=None, goal_id=None, limit=100):
        self.reads += self.slow
        if not (self.slow and goal_id):
            return super().list(statuses, goal_id, limit)
        self.overlap.start()
        try:
            time.sleep(SLOW_SECONDS)
            return super().list(statuses, goal_id, limit)
        finally:
            self.overlap.end()

    def of_goals(self, goal_ids):
        self.reads += self.slow
        return super().of_goals(goal_ids)


@pytest.fixture
def parts():
    return Events(), SlowTracker(), SlowTasks()


@pytest.fixture
def api(parts):
    events, tracker, tasks = parts
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client


def _goal(api, tracker, issues: int) -> dict:
    """An open goal, swept, with this many issues and a task for each."""
    label = _label()
    goal = api.post(
        "/v1/goals", json={"statement": "Fix bugs", "repos": [REPO], "label": label}, headers=OPERATOR
    ).json()
    for n in range(issues):
        tracker.add(REPO, _number(), body="Broken.", labels=[label], title=f"Bug {n}")
    assert api.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
    return goal


def test_a_goal_no_sweep_covers_reads_its_issues_states_together(api, parts):
    """Its page reads each open issue's state from the tracker: one at a time, it waited for each read in turn."""
    _, tracker, _ = parts
    goal = _goal(api, tracker, 4)
    assert api.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200
    closed = next(ref for ref, issue in tracker.issues.items() if issue.title == "Bug 0")
    tracker.issues[closed].state = "closed"
    tracker.slow = True

    shown = api.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()

    assert shown["states_checked_at"] and shown["states_complete"]
    assert {i["ref"]: i["state"] for i in shown["issues"]}[closed] == "closed"
    assert tracker.overlap.most > 1, "the issues' states were read one at a time"


def test_the_needs_list_reads_the_open_goals_tasks_at_once(api, parts):
    """The list reads every open goal's tasks in one Task API read: a read for each goal, even run together, grew
    with every open goal."""
    _, tracker, tasks = parts
    for _ in range(3):
        _goal(api, tracker, 1)
    tasks.slow = True

    answer = api.get("/v1/needs", headers=OPERATOR)

    assert answer.status_code == 200
    assert tasks.reads == 1, "the goals' tasks were read goal by goal"


def test_a_goals_updates_check_the_update_and_read_the_needs_together(api, parts):
    """Whether the latest update is out of date and what the goal needs each read the goal's tasks: one after the
    other, the read waited on the Task API twice."""
    _, tracker, tasks = parts
    goal = _goal(api, tracker, 1)
    tasks.slow = True

    shown = api.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()

    assert "needs" in shown and shown["enabled"] is True
    assert tasks.overlap.most > 1, "the update's check and the goal's needs were read one after the other"
