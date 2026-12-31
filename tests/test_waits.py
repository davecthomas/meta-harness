"""Every kind of wait says what ends it, and an event that ends one wakes the pass that looks at it (waits.py)."""

import pytest

from meta_harness import signals, waits
from meta_harness.events.types import CHANGES
from meta_harness.planner import actions
from meta_harness.scheduler import holds
from meta_harness.supervisor import rules
from meta_harness.waits import Ends, Place


def _place(kinds: tuple[str, ...], ends: dict[str, Ends]) -> tuple[Place, ...]:
    return (Place("an issue on hold", "sweep", kinds, ends),)


def test_every_kind_of_wait_says_what_ends_it() -> None:
    assert waits.unsaid() == [], "say in waits.py what ends each of these: an event, a time, a person or a question"


def test_every_event_that_ends_a_wait_wakes_the_pass_that_looks_at_it() -> None:
    declared = signals.passes_declared()
    assert {place.looked_at_by for place in waits.PLACES} <= declared.keys()
    unheard = waits.unheard({name: one.on for name, one in declared.items()})
    assert unheard == [], "name each event in the pass's `on`, or say in waits.py what else ends the wait"


def test_a_kind_with_no_entry_or_an_empty_one_and_an_entry_of_no_kind_are_found() -> None:
    places = _place(
        ("size", "copy", "split"), {"size": Ends(person="presses Split"), "copy": Ends(), "old": Ends(after="1")}
    )
    assert waits.unsaid(places) == [
        "an issue on hold: copy has no entry",
        "an issue on hold: split has no entry",
        "an issue on hold: old is no kind of wait",
    ]


def test_an_event_that_does_not_wake_the_pass_is_found_whatever_other_pass_it_wakes() -> None:
    places = _place(("split",), {"split": Ends(events=("issue_closed", "issue_dropped"))})
    on = {"sweep": ("issue_closed",), "supervisor": ("issue_dropped",)}
    assert waits.unheard(on, places) == [
        "an issue on hold: split ends with issue_dropped, which does not wake the sweep pass"
    ]
    assert waits.unheard({"sweep": ("issue_closed", "issue_dropped")}, places) == []


@pytest.mark.parametrize("place", waits.PLACES, ids=lambda place: place.name)
def test_each_event_an_entry_names_is_registered(place: Place) -> None:
    assert {event for ends in place.ends.values() for event in ends.events} <= CHANGES.keys()


def test_a_wait_a_person_ends_is_one_a_page_offers_an_answer_to() -> None:
    """The entries agree with the lists the pages read: what lifts an issue's hold, and the queued tasks' holds that
    are a person's to lift."""
    assert {kind for kind, ends in waits.ISSUE_HOLDS.items() if ends.person} == {
        k for k, v in actions.LIFTS.items() if v
    }
    assert {kind for kind, ends in waits.QUEUED_HOLDS.items() if ends.person} == set(holds.LIFTED_BY)


def test_a_wait_of_the_task_managers_that_goes_stale_says_how_long_it_lasts() -> None:
    assert all(waits.TASK_MANAGERS[kind].after for kind in rules.GOES_STALE)
