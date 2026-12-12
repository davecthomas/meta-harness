# Created by the meta-harness in run t-9eebd2773ea2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A watching goal's sweep reads only the issues that are open or whose task has not ended."""

import pytest

from meta_harness.planner import sweep
from meta_harness.planner.tracker import Issue

GOAL = "g-watch"
REPO = "davecthomas/meta-harness"


class Events:
    def emit(self, *args, **fields):
        return "id"


class Tracker:
    def __init__(self):
        self.reads = []

    async def read(self, ref):
        self.reads.append(ref)
        number = int(ref.rsplit("#", 1)[1])
        return Issue(ref=ref, repo=REPO, number=number, title="new", body="", labels=["l"], state="closed")


class Tasks:
    def __init__(self, unended):
        self.unended = unended

    def list(self, statuses=None, goal_id=None, limit=100):
        assert goal_id == GOAL and "running" in statuses and "closed" not in statuses
        return [{"id": task_id} for task_id in self.unended]


def _link(number: int, state: str, task_id: str | None) -> dict:
    ref = f"github:{REPO}#{number}"
    return {"ref": ref, "state": state, "task_id": task_id, "title": "old", "labels": ["l"]}


@pytest.fixture
def links(monkeypatch):
    class Held(list):
        saved: list

    held = Held()
    monkeypatch.setattr(sweep, "_links", lambda goal_id: held)
    monkeypatch.setattr(sweep, "_close_link", lambda ref: "2026-12-11T10:00:00+00:00")
    saved = []
    monkeypatch.setattr(sweep, "_set_title", lambda ref, title: saved.append(ref))
    held.saved = saved
    return held


def _goal(watching: bool) -> dict:
    watch = {"repos": [], "since": "2026-01-01", "stopped_at": None} if watching else None
    return {"id": GOAL, "status": "active", "repos": [REPO], "label": "l", "watch": watch}


async def _sweep_reads(goal, tracker, tasks):
    await sweep._record_closed(goal, set(), tracker, Events(), sweep.SweepResult(GOAL), tasks)


async def test_a_watching_sweep_reads_none_of_500_closed_issues_with_ended_tasks(links):
    links.extend(_link(n, "closed", f"t-{n}") for n in range(500))
    tracker = Tracker()
    await _sweep_reads(_goal(True), tracker, Tasks([]))
    assert tracker.reads == []


async def test_a_watching_sweep_still_reads_an_open_issue_and_one_whose_task_runs(links):
    links.extend([_link(1, "open", "t-1"), _link(2, "closed", "t-2"), _link(3, "closed", "t-3")])
    tracker = Tracker()
    await _sweep_reads(_goal(True), tracker, Tasks(["t-2"]))
    assert sorted(tracker.reads) == [f"github:{REPO}#1", f"github:{REPO}#2"]


async def test_a_goal_that_does_not_watch_is_swept_as_before(links):
    links.extend(_link(n, "closed", f"t-{n}") for n in range(3))
    tracker = Tracker()
    await _sweep_reads(_goal(False), tracker, Tasks([]))
    assert len(tracker.reads) == 3


async def test_the_hourly_follow_up_refreshes_the_ended_ones_of_a_watching_goal(links):
    links.extend([_link(1, "open", "t-1"), _link(2, "closed", "t-2"), _link(3, "closed", "t-3")])
    tracker = Tracker()
    result = await sweep.follow_up_goal(_goal(True), tracker, Tasks(["t-2"]), Events())
    assert tracker.reads == [f"github:{REPO}#3"] and not result.errors
    assert links.saved == [f"github:{REPO}#3"]


async def test_a_paused_watching_goal_gets_the_full_follow_up(links, monkeypatch):
    links.extend([_link(1, "open", "t-1"), _link(2, "closed", "t-2")])
    done = []

    async def write(*args):
        done.append("progress")
        return 0

    async def close_done(*args):
        done.append("splits")

    async def refresh_states(*args):
        done.append("states")
        return []

    async def watch_canceled(*args):
        done.append("canceled")

    async def close_epics(*args):
        done.append("epics")

    monkeypatch.setattr(sweep.tracker_progress, "write", write)
    monkeypatch.setattr(sweep.splits, "close_done", close_done)
    monkeypatch.setattr(sweep, "refresh_states", refresh_states)
    monkeypatch.setattr(sweep, "_watch_canceled_pull_requests", watch_canceled)
    monkeypatch.setattr(sweep.epics, "close", close_epics)
    tracker = Tracker()
    await sweep.follow_up_goal({**_goal(True), "status": "paused"}, tracker, Tasks([]), Events())
    assert sorted(tracker.reads) == [f"github:{REPO}#1", f"github:{REPO}#2"]
    assert done == ["progress", "splits", "states", "canceled", "epics"]
