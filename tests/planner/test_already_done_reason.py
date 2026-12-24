"""An issue closed because main already has its work gets its reason as a comment, on every tracker, before it closes.

No pull request closes such an issue, and on GitHub nothing else says why it closed. So the comment goes first, and
the close only once the tracker took it: a failed comment leaves the issue open for the next sweep, and a close that
fails after the comment is tried again alone (planner/closing.py).
"""

import pytest

from meta_harness.planner import closing, tracker_progress
from meta_harness.run_service.shared import ALREADY_DONE, ALREADY_DONE_REASON
from meta_harness.trackers.base import DONE, Moved, TrackerError
from meta_harness.trackers.router import WithOwn

REF = "github:o/r#1"
FOUND = "app.py has the fix, from pull request #5"
SAID = f"Already done: {FOUND}. No change was needed, so the task opened no pull request."
TASK = {"id": "t1", "status": "closed", "status_reason": f"{ALREADY_DONE_REASON}{FOUND}.", "title": "T"}


class Fake:
    """An adapter that records its writes, in order, and can refuse a comment or a status."""

    def __init__(self, scheme: str, writes_progress: bool) -> None:
        self.scheme, self.writes_progress = scheme, writes_progress
        self.calls: list[tuple] = []
        self.refuse = ""

    def bound(self, source):
        return self

    async def comment(self, ref, body):
        if self.refuse == "comment":
            raise TrackerError("refused")
        self.calls.append(("comment", ref, body))
        return ""

    async def set_status(self, ref, status):
        if self.refuse == "status":
            raise TrackerError("refused")
        self.calls.append(("status", ref, status))
        return Moved(status, True)


@pytest.fixture
def world(monkeypatch):
    """A goal's one link, what write saved of it, and the closing comments kept on it."""
    state = {"link": {"ref": REF, "task_id": "t1", "state": "open"}, "saved": [], "kept": []}

    async def for_tracker(body, *a, **k):
        return body

    class Tasks:
        def list(self, *a):
            return [TASK]

    def keep(ref, said):
        state["kept"].append((ref, said))
        state["link"]["closing_said"] = said

    def save(ref, key):
        state["saved"].append((ref, key))
        state["link"]["progress"] = key

    monkeypatch.setattr(tracker_progress.outbound, "for_tracker", for_tracker)
    monkeypatch.setattr(tracker_progress, "_links", lambda goal_id: [state["link"]])
    monkeypatch.setattr(tracker_progress, "_save", save)
    monkeypatch.setattr(closing, "_keep", keep)
    state["write"] = lambda tracker, errors: tracker_progress.write({"id": "g"}, tracker, Tasks(), errors)
    return state


@pytest.mark.parametrize("writes_progress", [False, True], ids=["github", "jira"])
async def test_the_reason_reaches_the_issue_before_it_closes_and_the_key_is_saved(world, writes_progress):
    adapter = Fake("github", writes_progress)
    router = WithOwn(adapter, Fake("own", True))

    assert await world["write"](router, []) == [REF]

    assert adapter.calls == [("comment", REF, SAID), ("status", REF, DONE)]
    assert world["saved"] == [(REF, ALREADY_DONE)] and world["kept"] == []


async def test_a_failed_comment_leaves_the_issue_open_and_unsaved_and_the_next_write_tries_again(world):
    adapter = Fake("github", False)
    router = WithOwn(adapter, Fake("own", True))
    adapter.refuse = "comment"
    errors: list[str] = []

    assert await world["write"](router, errors) == []
    assert adapter.calls == [] and world["saved"] == [] and world["kept"] == [], "the issue stays open"
    assert errors and "could not tell its tracker already_done" in errors[0]

    adapter.refuse = ""
    assert await world["write"](router, []) == [REF]
    assert adapter.calls == [("comment", REF, SAID), ("status", REF, DONE)]
    assert world["saved"] == [(REF, ALREADY_DONE)]


async def test_a_close_refused_after_the_comment_is_tried_again_without_the_comment(world):
    adapter = Fake("github", False)
    router = WithOwn(adapter, Fake("own", True))
    adapter.refuse = "status"
    errors: list[str] = []

    assert await world["write"](router, errors) == []
    assert adapter.calls == [("comment", REF, SAID)] and world["saved"] == []
    assert world["kept"] == [(REF, SAID)] and errors

    adapter.refuse = ""
    assert await world["write"](router, []) == [REF]
    assert adapter.calls == [("comment", REF, SAID), ("status", REF, DONE)], "the comment is posted once"
    assert world["saved"] == [(REF, ALREADY_DONE)]


async def test_a_tracker_with_no_router_gets_the_comment_first_too(world):
    adapter = Fake("github", False)

    assert await world["write"](adapter, []) == [REF]

    assert adapter.calls == [("comment", REF, SAID), ("status", REF, DONE)]
