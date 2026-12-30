"""Where a goal's document lives: reading it there and telling it a review's findings (planner/document_lives.py).
No test here calls the code host or a tracker: each replaces the call."""

import base64
import contextlib
from typing import Any

import pytest

from meta_harness import code_hosts, outbound
from meta_harness.planner import document_lives, specs
from meta_harness.trackers.base import Issue, TrackerError
from meta_harness.trackers.router import WithOwn

REF = "github:o/r#7"
GOAL = {"id": "g-1", "title": "Exports", "statement": "Let users export their data"}
SPEC = {"name": "exports.md", "text": "old", "source": specs.ISSUE, "ref": REF, "created_by": "ann"}


class Tracker:
    """A bare tracker adapter: a comment takes the ref and the body, and nothing else."""

    def __init__(self, scheme: str = "github", issue: Issue | None = None, fail: str = "") -> None:
        self.scheme, self.issue, self.fail = scheme, issue, fail
        self.comments: list[tuple[str, str]] = []

    async def read(self, ref: str) -> Issue:
        if self.fail:
            raise TrackerError(self.fail)
        assert self.issue is not None
        return self.issue

    async def comment(self, ref: str, body: str) -> str:
        self.comments.append((ref, body))
        return "https://github.com/o/r/issues/7#comment"


def _issue(body: str, updated_at: str = "2026-12-18T10:00:00Z") -> Issue:
    return Issue(REF, "o/r", 7, "Exports", body, [], "open", updated_at=updated_at)


async def test_an_issue_is_read_as_its_description_with_when_it_was_updated():
    read = await document_lives.Issue(Tracker(issue=_issue("# Exports\n\nAs CSV.\n"))).read(GOAL, SPEC)

    assert read == document_lives.Read("# Exports\n\nAs CSV.\n", f"{REF} as updated 2026-12-18T10:00:00Z")


async def test_an_issue_with_no_description_cannot_be_read():
    with pytest.raises(document_lives.Unreadable, match="has no description"):
        await document_lives.Issue(Tracker(issue=_issue("  \n"))).read(GOAL, SPEC)


async def test_an_issue_the_tracker_cannot_read_cannot_be_read():
    with pytest.raises(document_lives.Unreadable, match="could not be read: the tracker is down"):
        await document_lives.Issue(Tracker(fail="the tracker is down")).read(GOAL, SPEC)


@pytest.fixture
def prepared(monkeypatch) -> list[tuple[str, str, str, str]]:
    """Each text sent through outbound.for_tracker: its text, where it goes, its kind and who wrote it."""
    sent: list[tuple[str, str, str, str]] = []

    async def for_tracker(text: str, where: str, kind: str, source: str, provenance: Any = None) -> str:
        sent.append((text, where, kind, source))
        return outbound.trusted(f"prepared: {text}")

    monkeypatch.setattr(document_lives.outbound, "for_tracker", for_tracker)
    return sent


async def test_an_issue_gets_the_findings_in_one_comment_as_they_were_written(prepared):
    tracker = Tracker()

    told = await document_lives.Issue(tracker).tell(GOAL, SPEC, "d1-1, Blocks: who may export?", "muxxy")

    assert told is True
    assert prepared == [("d1-1, Blocks: who may export?", REF, outbound.COMMENT, outbound.AS_WRITTEN)]
    assert tracker.comments == [(REF, "prepared: d1-1, Blocks: who may export?")]


async def test_an_issue_of_a_goal_with_muxxys_own_tracker_beside_gets_the_one_comment_too(prepared):
    primary, own = Tracker(), Tracker(scheme="own")

    told = await document_lives.Issue(WithOwn(primary, own)).tell(GOAL, SPEC, "d1-1, Blocks: who?", "muxxy")

    assert told is True, "the findings are a decision on the document, not progress a router may leave out"
    assert primary.comments == [(REF, "prepared: d1-1, Blocks: who?")] and own.comments == []


async def test_a_file_is_read_at_the_commit_it_names(monkeypatch):
    asked: list[tuple[str, str, str]] = []

    async def head_commit(repo: str) -> dict[str, str]:
        return {"sha": "0123456789abcdef0123", "title": "Add exports"}

    async def file(repo: str, path: str, ref: str = "") -> dict[str, Any]:
        asked.append((repo, path, ref))
        return {"type": "file", "encoding": "base64", "content": base64.b64encode(b"# Exports\n").decode()}

    monkeypatch.setattr(code_hosts.GitHub, "head_commit", staticmethod(head_commit))
    monkeypatch.setattr(code_hosts.GitHub, "file", staticmethod(file))
    spec = {**SPEC, "source": specs.FILE, "repo": "o/r", "path": "docs/exports.md"}

    read = await document_lives.File().read(GOAL, spec)

    assert asked == [("o/r", "docs/exports.md", "0123456789abcdef0123")]
    assert read == document_lives.Read("# Exports\n", "o/r docs/exports.md at commit 0123456789ab")


async def test_a_changed_text_is_saved_with_the_specifications_first_author(monkeypatch):
    saved: list[tuple[str, str, str]] = []
    monkeypatch.setattr(document_lives.specs, "of", lambda goal_id: dict(SPEC))
    monkeypatch.setattr(document_lives.db, "session", lambda *_, **__: contextlib.nullcontext(None))
    monkeypatch.setattr(
        document_lives.specs, "save", lambda conn, goal_id, name, body, who, lives: saved.append((name, body, who))
    )

    told: list[tuple[str, str]] = []
    monkeypatch.setattr(
        document_lives, "_READ_HOOKS", [lambda goal, version, events: told.append((goal["id"], version))]
    )

    current = await document_lives.read(GOAL, Tracker(issue=_issue("new")), "muxxy", events=None)

    assert current is not None
    assert saved == [("exports.md", "new", "ann")], "who saved the document, not the reader who found it changed"
    assert (current.spec["text"], current.read_from) == ("new", f"{REF} as updated 2026-12-18T10:00:00Z")
    assert current.version == document_lives.version("new"), "its version is its text's hash"
    assert told == [(GOAL["id"], current.version)], "each read is told to what follows a read"


async def test_an_unreadable_document_is_told_to_nothing(monkeypatch):
    monkeypatch.setattr(document_lives.specs, "of", lambda goal_id: dict(SPEC))
    told: list[str] = []
    monkeypatch.setattr(document_lives, "_READ_HOOKS", [lambda goal, version, events: told.append(version)])

    with pytest.raises(document_lives.Unreadable):
        await document_lives.read(GOAL, Tracker(issue=_issue("")), "muxxy", events=None)

    assert told == [], "the saved text is left as it was, and no read happened"
