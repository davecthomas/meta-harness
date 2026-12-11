# Created by the meta-harness in run t-2fcc2bfd87e1:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import asyncio

from meta_harness.planner import tracker_replies
from meta_harness.trackers.base import post_decision
from meta_harness.trackers.router import WithOwn


class Fake:
    def __init__(self, scheme, writes_progress):
        self.scheme = scheme
        self.writes_progress = writes_progress
        self.said = []

    async def comment(self, ref, body):
        self.said.append((ref, body))
        return ""

    def bound(self, source):
        return self


def _router():
    github, own = Fake("github", False), Fake("own", True)
    return WithOwn(github, own), github, own


def test_github_gets_no_progress_comment_but_gets_a_reply():
    router, github, own = _router()
    ref = "github:o/r#1"
    assert asyncio.run(router.post(ref, "x")) is False
    assert github.said == []
    assert asyncio.run(router.post(ref, "x", progress=False)) is True
    assert github.said == [(ref, "x")]
    assert asyncio.run(router.post("own:1", "y")) is True and own.said == [("own:1", "y")]


def test_a_decision_reaches_every_tracker_through_one_function():
    router, github, own = _router()
    assert asyncio.run(post_decision(router, "github:o/r#1", "x")) is True and github.said == [("github:o/r#1", "x")]
    assert asyncio.run(post_decision(router, "own:1", "y")) is True and own.said == [("own:1", "y")]
    plain = Fake("jira", True)
    assert asyncio.run(post_decision(plain, "jira:A-1", "z")) is True and plain.said == [("jira:A-1", "z")]


def _write(monkeypatch, router, link, saved):
    async def for_tracker(body, *a, **k):
        return body

    monkeypatch.setattr(tracker_replies.outbound, "for_tracker", for_tracker)
    monkeypatch.setattr(tracker_replies, "_links", lambda goal_id: [link])
    monkeypatch.setattr(tracker_replies, "_save", lambda ref, reason: saved.append((ref, reason)))
    return asyncio.run(tracker_replies.write({"id": "g"}, router, []))


def _link(**more):
    return {"ref": "github:o/r#1", "state": "open", "held_reason": "held", **more}


def test_a_github_issue_not_started_is_told_and_saved_after_posting(monkeypatch):
    router, github, _ = _router()
    saved = []
    assert _write(monkeypatch, router, _link(), saved) == ["github:o/r#1"]
    assert len(github.said) == 1 and saved == [("github:o/r#1", "held" + tracker_replies.POSTED)]


def test_a_failed_comment_leaves_the_reason_unsaved(monkeypatch):
    router, github, _ = _router()

    async def fail(ref, body):
        raise tracker_replies.TrackerError("no")

    github.comment = fail
    saved = []
    assert _write(monkeypatch, router, _link(), saved) == [] and saved == []


def test_a_skipped_comment_leaves_the_reason_unsaved(monkeypatch):
    class Skips:
        scheme = "github"

        async def post(self, ref, body, progress=True):
            return False

    saved = []
    assert _write(monkeypatch, Skips(), _link(), saved) == [] and saved == []


def test_a_reason_saved_while_skipped_is_posted_once(monkeypatch):
    router, github, _ = _router()
    saved = []
    old = _link(replied="held")
    assert _write(monkeypatch, router, old, saved) == ["github:o/r#1"]
    again = _link(replied=saved[-1][1])
    assert _write(monkeypatch, router, again, saved) == []
    assert len(github.said) == 1
    # Still the old reason of an own issue: it was posted, so nothing is sent again.
    own = {"ref": "own:1", "state": "open", "held_reason": "held", "replied": "held"}
    assert _write(monkeypatch, router, own, saved) == []
