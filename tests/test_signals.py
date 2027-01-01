"""The table of what each change tells is built from what the code declares, and the design document holds it
(signals.py)."""

from dataclasses import replace
from pathlib import Path

import pytest

from meta_harness import signals
from meta_harness.events.types import CHANGES
from meta_harness.planner import informs, notices
from meta_harness.signals import NotMapped, Pass, Row


def test_the_design_document_holds_the_table_the_code_builds() -> None:
    document = signals.DOCUMENT.read_text(encoding="utf-8")
    assert document == signals.placed(document, signals.table()), (
        "what each change tells is out of date in docs/technical-design.md. Write it again: "
        "uv run python -m meta_harness.signals"
    )


def test_every_pass_is_read_from_the_source_with_what_wakes_it() -> None:
    declared = signals.passes_declared()
    assert declared["label watch"].on == ("config_changed", "goal_watch_set")
    # Its name is a constant of another module, which only the planner's own names lead to.
    assert declared["work of former Muxxy devs"].on == ("user_role_changed", "user_deprovisioned")
    assert declared["needs watch"].why and not declared["needs watch"].on
    assert all(bool(one.on) != bool(one.why) for one in declared.values())
    assert declared["label watch"].timer and not declared["health permissions"].timer


def test_an_event_type_a_pass_names_with_a_test_of_its_events_is_read_as_the_type(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text(
        'passes.every("sweep", 60, turn, on=("goal_met", passes.On("goal_changed", wakes.status_changed)))\n'
        'passes.on("harvest", turn, on=(passes.On("goal_met", wakes.status_changed),), wait=left)'
    )
    assert signals.passes_declared(tmp_path) == {
        "sweep": Pass("sweep", ("goal_met", "goal_changed"), ""),
        "harvest": Pass("harvest", ("goal_met",), "", timer=False),
    }


def test_each_event_is_registered_and_in_one_row() -> None:
    events = [event for row in signals.ROWS for event in row.events]
    assert len(events) == len(set(events)) and set(events) <= CHANGES.keys()


def test_what_the_code_declares_and_no_row_says_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    declared = [*signals.passes_declared().values(), Pass("harvest", ("unmapped_run",), "")]
    assert signals.unmapped(declared) == ["unmapped_run, which wakes the harvest pass, is in no row of ROWS"]
    monkeypatch.setitem(informs.BUILDERS, "unmapped_invite", lambda payload, problem: None)
    kind = replace(notices.KINDS[notices.TRUSTED], event="unmapped_task")
    monkeypatch.setitem(notices.KINDS, "new_kind", kind)
    found = signals.unmapped(signals.passes_declared().values())
    assert found == [
        "unmapped_invite, which tells every sysadmin, is in no row of ROWS",
        "unmapped_task, which brings the new_kind notice, is in no row of ROWS",
        "the new_kind notice has no words in NOTICES",
    ]
    with pytest.raises(NotMapped, match="unmapped_invite"):
        signals.table()


def test_a_row_that_names_a_pass_no_service_starts_is_found() -> None:
    declared = [one for one in signals.passes_declared().values() if one.name != "label watch"]
    assert signals.unmapped(declared) == ["ROWS names the label watch pass, which no service starts"]


def test_a_row_that_says_what_a_pass_with_no_timer_does_about_a_change_it_never_hears_of_is_found() -> None:
    """The timer of any other pass finds the change at its next turn. One with no timer never does."""
    declared = signals.passes_declared()
    watch = replace(declared["label watch"], on=("config_changed",))
    assert signals.unmapped([*(declared | {"label watch": watch}).values()]) == []
    alone = replace(watch, timer=False)
    assert signals.unmapped([*(declared | {"label watch": alone}).values()]) == [
        "A goal starts or stops watching a label: the label watch pass has no timer, and none of the row's events "
        "wakes it"
    ]


def test_a_row_says_what_wakes_a_pass_and_what_its_timer_finds() -> None:
    row = Row("An issue closes", ("issue_closed", "issue_dropped"), {"sweep": "meets the goal", "harvest": "counts it"})
    woken, partly, timed = Pass("sweep", row.events, ""), Pass("sweep", ("issue_closed",), ""), Pass("sweep", (), "w")
    assert signals._follows(row, [woken]) == "The goal turn meets the goal."
    assert signals._follows(row, [partly]) == "On `issue_closed`, the goal turn meets the goal."
    assert signals._follows(row, [timed]) == "At its next timer turn, the goal turn meets the goal."
    # A pass an event wakes that the row says nothing about still shows.
    assert signals._follows(row, [Pass("lessons", row.events, "")]) == "The lessons looks again."
    assert signals._follows(Row("x", ("issue_closed",)), [timed]) == "Nothing."


def test_a_row_where_someone_owes_something_needs_an_event_that_changes_the_needs() -> None:
    with pytest.raises(NotMapped, match="none of its events changes the needs"):
        signals._told(Row("A task is admitted", ("task_admitted",), owes="The goal's owner"))


def test_a_document_with_no_place_for_the_table_is_refused() -> None:
    with pytest.raises(NotMapped, match="lacks the lines"):
        signals.placed("# Design", "| table |")
