"""Canceling a goal ends the tasks it has not started, and a goal no sweep covers reads its issues' states
from the tracker when its page asks for them."""

import asyncio
import dataclasses

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner import sweep
from meta_harness.planner.service import create_app
from meta_harness.trackers.base import TrackerError

from .test_planner import (  # noqa: F401 - the fixtures these tests run on
    OPERATOR,
    REPO,
    Events,
    FakeTasks,
    FakeTracker,
    _goal,
    _label,
    _no_title,
    _number,
    _sweep,
    migrated,
    registry,
)

pytestmark = pytest.mark.db


class Tasks(FakeTasks):
    """A task service that cancels as the real one does: a running task is only asked to stop."""

    def __init__(self):
        super().__init__()
        self.cancels: list[tuple[str, str, str | None]] = []

    def cancel(self, task_id, reason="", actor=None, goal_ended=""):
        self.cancels.append((task_id, reason, actor))
        task = self.tasks[task_id]
        task["goal_ended"] = goal_ended
        if task["status"] == "running":
            task["cancel_requested"] = True
        else:
            task["status"] = "canceled"
        return task


@pytest.fixture
def parts():
    return Events(), FakeTracker(), Tasks()


@pytest.fixture
def api(parts):
    events, tracker, tasks = parts
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client


def _tasks_by_ref(tasks) -> dict[str, dict]:
    return {task["external_ref"]: task for task in tasks.tasks.values()}


def test_the_fake_tasks_never_share_an_id(monkeypatch):
    import uuid

    same, other = uuid.UUID(int=1 << 100), uuid.UUID(int=2 << 100)
    made = iter([same, same, other])
    monkeypatch.setattr(uuid, "uuid4", lambda: next(made))
    tasks = Tasks()

    first = tasks.create(external_ref="ref-1", goal_id="g-ids", title="One")
    second = tasks.create(external_ref="ref-2", goal_id="g-ids", title="Two")

    assert first["id"] != second["id"] and len(tasks.tasks) == 2


def test_canceling_a_goal_ends_every_task_of_a_goal_with_more_than_a_thousand():
    import asyncio

    from meta_harness.planner.sweep import cancel_goal_tasks

    tasks = Tasks()
    for n in range(1001):
        tasks.create(external_ref=f"ref-{n}", goal_id="g-many", title=f"Task {n}")

    done = asyncio.run(cancel_goal_tasks({"id": "g-many"}, tasks, "dave"))

    assert len(done["canceled"]) == 1001 and done["errors"] == []
    assert {task["status"] for task in tasks.tasks.values()} == {"canceled"}


def test_canceling_a_goal_cancels_its_unstarted_tasks_and_leaves_one_with_a_pull_request(api, parts):
    _, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    first = _number()
    queued = tracker.add(REPO, first, labels=[label])
    blocked = tracker.add(REPO, _number(), body=f"Depends on: #{first}\n", labels=[label])
    running = tracker.add(REPO, _number(), labels=[label])
    published = tracker.add(REPO, _number(), labels=[label])
    ready = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)
    by_ref = _tasks_by_ref(tasks)
    assert by_ref[blocked]["status"] == "blocked"
    by_ref[running]["status"] = "running"
    by_ref[published].update(status="running", pr_url=f"https://github.com/{REPO}/pull/1")
    by_ref[ready].update(status="ready", pr_url=f"https://github.com/{REPO}/pull/2")

    canceled = api.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).json()

    assert canceled["status"] == "canceled"
    assert by_ref[queued]["status"] == "canceled" and by_ref[blocked]["status"] == "canceled"
    assert by_ref[running]["status"] == "running" and by_ref[running]["cancel_requested"], "asked to stop"
    # A running task is asked to stop whether it has a pull request or not: a canceled goal spends no more.
    assert by_ref[published]["status"] == "running" and by_ref[published]["cancel_requested"]
    assert by_ref[ready]["status"] == "ready"
    assert sorted(canceled["tasks"]["canceled"]) == sorted([by_ref[queued]["id"], by_ref[blocked]["id"]])
    assert sorted(canceled["tasks"]["stopping"]) == sorted([by_ref[running]["id"], by_ref[published]["id"]])
    assert canceled["tasks"]["left"] == [by_ref[ready]["id"]]
    assert canceled["tasks"]["errors"] == []
    assert {(reason, actor) for _, reason, actor in tasks.cancels} == {("its goal was canceled", "dave")}
    # Each keeps that its goal took it along, a running one too: nobody decided about that task (aside.canceled).
    assert all(by_ref[ref]["goal_ended"] == "canceled" for ref in (queued, blocked, running, published))


def test_a_running_task_with_a_pull_request_is_stopped_and_its_issue_stays_open(api, parts):
    """The cancel stopped a running task with a pull request open and closed the issue the plan created for it,
    though its pull request was still open. Close-left-open did the same once the stopped task had ended."""
    from meta_harness import db
    from meta_harness.planner import store

    _, tracker, tasks = parts
    closed: list[str] = []

    async def close_unplanned(ref):
        tracker.issues[ref].state = "closed"
        closed.append(ref)
        return True

    tracker.close_unplanned = close_unplanned
    label = _label()
    goal = _goal(api, label)
    signed = f"Provenance: meta-harness 0.138.0; kind issue; goal {goal['id']}; task t-1; by dave"
    published = tracker.add(REPO, _number(), body=f"Do one thing.\n\n{signed}", labels=[label], title="One")
    plain = tracker.add(REPO, _number(), body=f"Do another.\n\n{signed}", labels=[label], title="Another")
    _sweep(api, goal)
    by_ref = _tasks_by_ref(tasks)
    by_ref[published].update(status="running", pr_url=f"https://github.com/{REPO}/pull/3")
    by_ref[plain]["status"] = "running"

    canceled = api.post(f"/v1/goals/{goal['id']}/cancel", json={"close_issues": True}, headers=OPERATOR).json()

    assert by_ref[published]["cancel_requested"], "stopped: a canceled goal spends no more"
    assert sorted(canceled["tasks"]["stopping"]) == sorted([by_ref[published]["id"], by_ref[plain]["id"]])
    assert canceled["issues"] == {"closed": [plain], "errors": []}
    assert closed == [plain] and tracker.issues[published].state == "open", "its pull request is still open"

    # The stop ends the task, with its pull request still open: close-left-open keeps its issue open too.
    by_ref[published]["status"] = "canceled"
    kept = api.post(f"/v1/goals/{goal['id']}/close-left-open", headers=OPERATOR)
    assert kept.status_code == 200 and kept.json() == {"closed": [], "errors": []}
    assert tracker.issues[published].state == "open"
    assert api.get(f"/v1/goals/{goal['id']}/left-open", headers=OPERATOR).json() == {"issues": []}

    # Once the pull request's end is recorded, the issue is closed like the rest.
    with db.connect(autocommit=True) as conn:
        store.save_pull_request_end(conn, by_ref[published]["id"], by_ref[published]["pr_url"], "closed")
    done = api.post(f"/v1/goals/{goal['id']}/close-left-open", headers=OPERATOR)
    assert done.json() == {"closed": [published], "errors": []}


def test_a_close_refused_after_the_comment_is_tried_again_without_a_second_comment(api, parts):
    """The cancel's tracker took the comment that says why and refused the close. Close left open then only
    closes the issue (closing.py)."""
    _, tracker, tasks = parts
    refuse = [True]

    async def close_unplanned(ref):
        if refuse[0]:
            raise TrackerError("the tracker is busy", retryable=False)
        tracker.issues[ref].state = "closed"
        return True

    tracker.close_unplanned = close_unplanned
    label = _label()
    goal = _goal(api, label)
    signed = f"Provenance: meta-harness 0.138.0; kind issue; goal {goal['id']}; task t-1; by dave"
    ref = tracker.add(REPO, _number(), body=f"Do one thing.\n\n{signed}", labels=[label], title="One")
    _sweep(api, goal)

    canceled = api.post(f"/v1/goals/{goal['id']}/cancel", json={"close_issues": True}, headers=OPERATOR).json()
    assert canceled["issues"] == {"closed": [], "errors": [f"{ref}: the tracker is busy"]}

    refuse[0] = False
    done = api.post(f"/v1/goals/{goal['id']}/close-left-open", headers=OPERATOR)

    assert done.json() == {"closed": [ref], "errors": []}
    said = [body for r, body in getattr(tracker, "comments", []) if r == ref]
    assert len(said) == 1, "the comment is posted once"


def test_pausing_a_goal_cancels_nothing(api, parts):
    _, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)

    assert api.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).json()["status"] == "paused"

    assert _tasks_by_ref(tasks)[ref]["status"] == "queued" and tasks.cancels == []


def test_a_goal_reopened_after_its_end_canceled_a_task_does_not_end_again_without_it(api, parts):
    """A person completes a goal with a task still queued, and the Task Manager cancels that task for it. Nobody gave
    that task up, so the goal, reopened, still has its issue to do (planner/aside.py)."""
    _, tracker, tasks = parts
    refs = [tracker.add(REPO, _number(), body=f"Fix {n}.\n\n## Acceptance checks\n\n- make test") for n in range(2)]
    made = api.post("/v1/goals", json={"statement": "Fix bugs", "repos": [REPO], "refs": refs}, headers=OPERATOR)
    goal = made.json()
    _sweep(api, goal)
    done, queued = (_tasks_by_ref(tasks)[ref] for ref in refs)
    done["status"] = tracker.issues[refs[0]].state = "closed"
    _sweep(api, goal)
    assert api.post(f"/v1/goals/{goal['id']}/complete", headers=OPERATOR).json()["status"] == "met"
    over = {"owner": "planner", "situation": "canceled", "reason": "the task was canceled"}

    def reopened(goal_ended: str) -> str:
        queued.update(status="canceled", goal_ended=goal_ended, standing=over)
        api.post(f"/v1/goals/{goal['id']}/reopen", headers=OPERATOR)
        return api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"]

    assert reopened("met") == "active"
    # One a person canceled is given up, so the goal ends without it.
    queued.update(status="canceled", goal_ended="")
    _sweep(api, goal)
    assert api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "met"


def test_reopening_a_canceled_goal_sends_its_open_issues_canceled_tasks_back_to_work(api, parts):
    # #256: an open issue in an active goal is worked on; Remove from goal is how an operator keeps one out.
    _, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)
    api.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)

    assert api.post(f"/v1/goals/{goal['id']}/reopen", headers=OPERATOR).json()["status"] == "active"
    _sweep(api, goal)

    assert _tasks_by_ref(tasks)[ref]["status"] == "queued"


def test_a_canceled_goals_page_reads_its_issues_states_from_the_tracker(api, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)
    swept = api.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()
    assert swept["goal_status"] == "active" and swept["states_checked_at"] is None, "its sweep keeps the states"
    api.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)
    # The issue closes after the goal's last sweep.
    tracker.issues[ref].state = "closed"

    shown = api.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()

    assert shown["goal_status"] == "canceled" and shown["states_checked_at"] and shown["states_complete"]
    assert {i["ref"]: i["state"] for i in shown["issues"]} == {ref: "closed"}
    assert ("issue_closed", {"ref": ref}) in events.events
    goal_read = api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert goal_read["issues"][0]["state"] == "closed" and goal_read["states_checked_at"]


def test_an_issue_that_cannot_be_read_keeps_its_state_and_the_page_says_so(api, parts):
    _, tracker, _ = parts
    label = _label()
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)
    api.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)

    async def unreadable(ref):
        raise ValueError("no such issue")

    tracker.read = unreadable

    shown = api.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()

    assert shown["states_complete"] is False
    assert {i["ref"]: i["state"] for i in shown["issues"]} == {ref: "open"}


async def test_a_follow_up_records_an_issue_that_closed_after_the_goal_ended(api, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)
    paused = api.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).json()
    tracker.issues[ref].state = "closed"

    result = await sweep.follow_up_goal(paused, tracker, tasks, events)

    assert result.closed == [ref] and sweep._link(ref)["state"] == "closed"
    assert _tasks_by_ref(tasks)[ref]["status"] == "queued", "a follow-up changes no task"


def test_a_refused_issue_becomes_a_task_once_it_is_given_its_acceptance_checks(api, parts, monkeypatch):
    from meta_harness.planner import repos
    from meta_harness.planner import tracker as tracker_module

    events, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    # The repo names no default checks, and the issue has none: it is refused.
    registered = repos.get(REPO)
    monkeypatch.setattr(repos, "get", lambda name: dataclasses.replace(registered, default_checks=[]))
    assert _sweep(api, goal)["refused"] == [ref]
    assert _sweep(api, goal)["refused"] == [ref], "still refused, and said so once"
    assert [t for t, p in events.events if t == "issue_refused"] == ["issue_refused"]
    assert not tasks.tasks

    issue = tracker.issues[ref]
    issue.body = "Fix it.\n\n## Acceptance checks\n\n- make test\n"
    issue.checks = tracker_module.acceptance_checks(issue.body)
    swept = _sweep(api, goal)

    assert swept["joined"] == [ref] and swept["refused"] == []
    assert _tasks_by_ref(tasks)[ref]["acceptance_checks"] == ["make test"]
    shown = api.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
    assert shown[0]["refused_reason"] is None and shown[0]["task_id"]


def test_one_goals_failing_sweep_does_not_stop_the_next_goals_and_is_kept_for_its_page(api):
    swept: list[str] = []
    bad, partly, good = (_goal(api, _label()) for _ in range(3))
    stopped = _goal(api, _label())
    assert api.post(f"/v1/goals/{stopped['id']}/pause", headers=OPERATOR).status_code == 200

    async def one(goal):
        if goal["id"] == bad["id"]:
            raise RuntimeError("the task service is not answering")
        swept.append(goal["id"])
        return sweep.SweepResult(goal["id"], errors=["o/r: GitHub answered 502"] if goal["id"] == partly["id"] else [])

    # The goals as the turn listed them: the last was paused since, and is no longer one to sweep.
    listed = [bad, partly, good, {**stopped, "status": "active"}]
    asyncio.run(api.app.state.each(listed, one, "sweep", sweep.is_swept))

    assert swept == [partly["id"], good["id"]], "the goals after the one that raised are still swept"
    sweeps = api.app.state.sweeps
    assert sweeps[bad["id"]]["errors"] == ["the sweep failed: the task service is not answering"]
    assert sweeps[partly["id"]]["errors"] == ["o/r: GitHub answered 502"] and sweeps[good["id"]]["errors"] == []
    failing = api.get("/v1/supervisor", headers=OPERATOR).json()["sweeps_failing"]
    assert {bad["id"], partly["id"]} <= set(failing) and not {good["id"], stopped["id"]} & set(failing)


class _Side:
    def __init__(self, scheme, writes_progress, post_ok=True):
        self.scheme, self.writes_progress, self.post_ok = scheme, writes_progress, post_ok
        self.said, self.closed = [], []

    async def comment(self, ref, body):
        if not self.post_ok:
            raise TrackerError("refused")
        self.said.append((ref, body))
        return ""

    async def close_unplanned(self, ref):
        self.closed.append(ref)
        return True


def _close(monkeypatch, github, router=None):
    from meta_harness.planner import cancel_issues
    from meta_harness.trackers.router import WithOwn

    ref = f"github:{REPO}#7"
    saved = []

    async def found(goal, tracker):
        return [{"ref": ref}]

    async def for_tracker(body, *args, **kwargs):
        return body

    async def run(fn, *args):
        saved.append(args[:1]) if fn is cancel_issues._closed else None
        return [] if fn is cancel_issues._links else None

    monkeypatch.setattr(cancel_issues, "open_created", found)
    monkeypatch.setattr(cancel_issues.outbound, "for_tracker", for_tracker)
    monkeypatch.setattr(cancel_issues.asyncio, "to_thread", run)
    router = router or WithOwn(github, _Side("own", True))
    done = asyncio.run(cancel_issues.close_created({"id": "g-1"}, router, "dave", [], Events()))
    return ref, saved, done


def test_a_cancel_on_a_with_own_goal_comments_and_closes_the_github_issue(monkeypatch):
    github = _Side("github", False)
    ref, saved, done = _close(monkeypatch, github)

    assert [r for r, _ in github.said] == [ref] and github.closed == [ref]
    assert done == {"closed": [ref], "errors": []} and saved == [(ref,)]


def test_a_comment_that_fails_is_not_saved_as_posted(monkeypatch):
    github = _Side("github", False, post_ok=False)
    ref, saved, done = _close(monkeypatch, github)

    assert github.closed == [] and saved == [] and done["closed"] == [] and done["errors"]


def test_a_skipped_comment_is_not_saved_as_posted_and_leaves_the_issue_open(monkeypatch):
    class Skips(_Side):
        async def post(self, ref, body, progress=True):
            return False

    github = Skips("github", False)
    ref, saved, done = _close(monkeypatch, github, router=github)

    assert github.closed == [] and saved == [] and "skipped" in done["errors"][0]
