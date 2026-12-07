"""Each issue Muxxy files is filed once, however often the work that files it is cut short (planner/filings.py)."""

import asyncio
import uuid

import pytest

from meta_harness import outbound
from meta_harness.planner import filings
from meta_harness.run_service import provenance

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
