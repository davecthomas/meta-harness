"""Each issue Muxxy files is filed once, however often the work that files it is cut short (planner/filings.py)."""

import asyncio
import uuid
from dataclasses import replace

import pytest

from meta_harness import outbound
from meta_harness.planner import filings
from meta_harness.run_service import provenance
from meta_harness.trackers import TrackerError

from .test_planner import migrated  # noqa: F401
from .test_planning import WritingTracker

REPO = "o/filings"


@pytest.fixture
def key(migrated):  # noqa: F811
    return f"test:{uuid.uuid4()}"


def _text(key: str, mark: str | None = None) -> outbound.Checked:
    """An issue's body as outbound.prepare leaves it: ending with a provenance line that carries the mark."""
    signed = provenance.Provenance(provenance.ISSUE, goal="g-1", filing=filings.mark(key) if mark is None else mark)
    context = outbound.Context(outbound.destination_of("github"), outbound.BODY, outbound.FIXED, signed)
    return outbound.Checked(provenance.stamp("Fix the build.", signed), context=context)


def _file(key: str, tracker: WritingTracker, text: outbound.Checked) -> object:
    return asyncio.run(
        filings.once(key, tracker, REPO, text, lambda: tracker.create_issue(REPO, "Fix the build", text, ["muxxy"]))
    )


def test_a_filing_tried_again_after_it_was_recorded_files_nothing_more(key):
    tracker = WritingTracker()

    first = _file(key, tracker, _text(key))
    again = _file(key, tracker, _text(key))

    assert again.ref == first.ref and len(tracker.created) == 1


def test_a_filing_cut_before_its_record_finds_the_issue_by_its_mark(key):
    """A deploy stopped the planner between the tracker's answer and the record of it."""
    tracker = WritingTracker()
    filings._start(key, REPO, "g-1")
    cut = asyncio.run(tracker.create_issue(REPO, "Fix the build", _text(key), ["muxxy"]))

    found = _file(key, tracker, _text(key))

    assert found.ref == cut.ref and len(tracker.created) == 1, "the second try files nothing"
    assert _file(key, tracker, _text(key)).ref == cut.ref, "and the record names it from then on"


def test_a_filing_cut_before_the_tracker_answered_files_the_issue(key):
    tracker = WritingTracker()
    filings._start(key, REPO, "g-1")
    asyncio.run(tracker.create_issue(REPO, "Another issue", _text("test:another"), ["muxxy"]))

    made = _file(key, tracker, _text(key))

    assert len(tracker.created) == 2 and made.ref == tracker.created[-1].ref


def test_an_issue_prepared_without_its_mark_is_refused_before_anything_is_filed(key):
    tracker = WritingTracker()

    with pytest.raises(filings.Unmarked):
        _file(key, tracker, _text(key, mark="another"))

    assert tracker.created == []


def test_every_planner_filing_names_its_key_and_carries_its_mark():
    """A filing that skips once() files twice when it is cut short: each place the planner files goes through it."""
    from pathlib import Path

    planner = Path(filings.__file__).parent
    for name in ("planning", "base_fix", "follow_ups", "security_alerts", "split_issue"):
        text = (planner / f"{name}.py").read_text()
        assert "filings.once(" in text and "filing=filings.mark(key)" in text, name
        assert ".create_issue(" not in text.replace("writer.create_issue, ", "").replace(
            "writer.create_issue(row", ""
        ), f"{name} files an issue outside filings.once"


def test_a_filing_whose_issue_was_closed_since_is_filed_again(key):
    """A split undone closes its parts: the same split asked for later files new ones."""
    tracker = WritingTracker()
    first = _file(key, tracker, _text(key))
    tracker.issues[first.ref].state = "closed"

    again = _file(key, tracker, _text(key))

    assert again.ref != first.ref and len(tracker.created) == 2


def test_an_issue_found_by_its_mark_is_returned_under_the_parent_asked_for(key):
    """GitHub reads no parent back: the caller would report a parent refused that was set."""
    tracker = WritingTracker()
    filings._start(key, REPO, "g-1")
    asyncio.run(tracker.create_issue(REPO, "Fix the build", _text(key), ["muxxy"], parent="github:o/filings#1"))
    tracker.issues = {ref: replace(issue, parent=None) for ref, issue in tracker.issues.items()}
    create = lambda: tracker.create_issue(REPO, "Fix the build", _text(key), ["muxxy"])  # noqa: E731

    found = asyncio.run(filings.once(key, tracker, REPO, _text(key), create, parent="github:o/filings#1"))

    assert found.parent == "github:o/filings#1" and len(tracker.created) == 1


def test_a_filing_whose_issue_is_gone_from_the_tracker_is_filed_again(key, monkeypatch):
    tracker = WritingTracker()
    first = _file(key, tracker, _text(key))

    async def gone(ref):
        raise TrackerError(f"{ref} was not found", retryable=False, status=404)

    monkeypatch.setattr(tracker, "read", gone)
    again = _file(key, tracker, _text(key))

    assert again.ref != first.ref and len(tracker.created) == 2


def test_a_key_held_by_an_open_issue_is_found_and_one_whose_issue_closed_is_not(key):
    """A finding raised again goes on the open issue that holds it, and a closed issue holds nothing."""
    tracker = WritingTracker()
    first = asyncio.run(tracker.create_issue(REPO, "Follow-ups", _text(key), []))
    other = asyncio.run(tracker.create_issue(REPO, "More follow-ups", _text(key), []))
    one, two, unknown = f"{key}:one", f"{key}:two", f"{key}:unknown"

    asyncio.run(filings.hold([one, two], REPO, first.ref))
    assert asyncio.run(filings.holding(tracker, [one, two, unknown])) == {one: first.ref, two: first.ref}

    asyncio.run(filings.hold([two], REPO, other.ref))
    tracker.issues[first.ref].state = "closed"
    assert asyncio.run(filings.holding(tracker, [one, two])) == {two: other.ref}, "held where it was put last"
    assert asyncio.run(filings.holding(tracker, [])) == {}
