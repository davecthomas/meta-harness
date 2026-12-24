# Created by the meta-harness in run t-ca95b44af7ce:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import asyncio

from meta_harness.planner import tracker_progress
from meta_harness.trackers.base import DONE, IN_REVIEW, Moved
from meta_harness.trackers.router import WithOwn

GH = "github:o/r#1"


class Fake:
    def __init__(self, scheme, writes_progress):
        self.scheme, self.writes_progress, self.calls = scheme, writes_progress, []

    def bound(self, source):
        return self

    async def set_status(self, ref, status):
        self.calls.append(("status", ref, status))
        return Moved(status, True)

    async def link_pull_request(self, ref, url, title):
        self.calls.append(("link", ref, url))

    async def link_branch(self, ref, url, branch):
        self.calls.append(("branch", ref, url))

    async def comment(self, ref, body):
        self.calls.append(("comment", ref, body))
        return ""


def _router():
    github = Fake("github", False)
    return WithOwn(github, Fake("own", True)), github


def _write(monkeypatch, router, task, link):
    saved = []

    async def for_tracker(body, *a, **k):
        return body

    class Tasks:
        def list(self, *a):
            return [task]

    monkeypatch.setattr(tracker_progress.outbound, "for_tracker", for_tracker)
    monkeypatch.setattr(tracker_progress, "_links", lambda goal_id: [link])
    monkeypatch.setattr(tracker_progress, "_save", lambda ref, key: saved.append((ref, key)))
    told = asyncio.run(tracker_progress.write({"id": "g"}, router, Tasks(), []))
    return told, saved


def test_github_gets_no_progress_status_but_gets_done():
    router, github = _router()
    assert asyncio.run(router.set_status(GH, IN_REVIEW)) == Moved("", False)
    assert github.calls == []
    assert asyncio.run(router.set_status(GH, DONE)) == Moved(DONE, True)
    assert github.calls == [("status", GH, DONE)]


def test_a_skipped_status_link_and_comment_is_not_saved_as_done(monkeypatch):
    router, github = _router()
    task = {"id": "t1", "status": "ready", "pr_url": "http://pr/1", "title": "T"}
    link = {"ref": GH, "task_id": "t1", "state": "open"}
    assert _write(monkeypatch, router, task, link) == ([], [])
    assert github.calls == []


def test_a_done_task_closes_its_github_issue_and_is_saved(monkeypatch):
    router, github = _router()
    task = {"id": "t1", "status": "closed", "pr_url": "http://pr/1", "title": "T"}
    link = {"ref": GH, "task_id": "t1", "state": "open"}
    told, saved = _write(monkeypatch, router, task, link)
    assert told == [GH] and saved == [(GH, "done")]
    assert github.calls == [("status", GH, DONE)]


def test_the_router_takes_a_done_status_for_an_epic_on_github():
    router, github = _router()
    assert router.tells_status(GH, DONE) and not router.tells_status(GH, IN_REVIEW)
