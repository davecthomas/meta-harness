# Created by the meta-harness in run t-4300bfcaf14f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Closing only chosen created issues, with a comment for a goal moved off a repo."""

import asyncio

from meta_harness.planner import cancel_issues

REPO = "acme/web"
MADE, OTHER, THEIRS = "github:acme/web#1", "github:acme/web#2", "github:acme/web#3"


class Tracker:
    """A tracker that records each comment and close."""

    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []
        self.closed: list[str] = []

    async def comment(self, ref: str, body: str) -> str:
        self.said.append((ref, body))
        return ""

    async def close_unplanned(self, ref: str) -> bool:
        self.closed.append(ref)
        return True


def _close(monkeypatch, **kwargs):
    """Runs close_created over two created issues and one the goal did not create (the last is not listed
    as created, so open_created leaves it out)."""
    tracker, saved = Tracker(), []

    async def found(goal, tracker):
        return [{"ref": MADE}, {"ref": OTHER}]

    async def for_tracker(body, *args, **kwargs):
        return body

    async def run(fn, *args):
        if fn is cancel_issues._closed:
            saved.append(args[0])
        return [] if fn is cancel_issues._links else None

    monkeypatch.setattr(cancel_issues, "open_created", found)
    monkeypatch.setattr(cancel_issues.outbound, "for_tracker", for_tracker)
    monkeypatch.setattr(cancel_issues.asyncio, "to_thread", run)
    done = asyncio.run(cancel_issues.close_created({"id": "g-1"}, tracker, "dave", [], None, **kwargs))
    return tracker, saved, done


def test_only_closes_just_the_created_issues_among_its_refs(monkeypatch):
    tracker, saved, done = _close(monkeypatch, only={MADE, THEIRS})

    assert tracker.closed == [MADE] and saved == [MADE]
    assert done == {"closed": [MADE], "errors": []}
    assert [ref for ref, _ in tracker.said] == [MADE]


def test_the_moved_off_comment_names_the_person_and_the_repo(monkeypatch):
    tracker, _, _ = _close(monkeypatch, only={MADE}, moved_off={MADE: REPO})

    ((_, body),) = tracker.said
    assert body == f"Closed as not planned: dave moved the goal this issue was created for off {REPO}."
    assert "canceled" not in body


def test_without_the_new_arguments_it_closes_every_created_issue_as_before(monkeypatch):
    tracker, _, done = _close(monkeypatch)

    assert done == {"closed": [MADE, OTHER], "errors": []}
    assert [body for _, body in tracker.said] == [cancel_issues.reason("dave")] * 2
    assert "canceled the goal" in tracker.said[0][1]
