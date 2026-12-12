"""An event's id says which fact it records, so the event service stores each fact once."""

from meta_harness.events.client import stable_event_id
from meta_harness.run_service import events as run_events


def test_a_fact_that_can_happen_again_gets_a_new_id_each_time_and_its_retry_keeps_its_id():
    first = stable_event_id("issue_closed", "github:o/r#7", since="2026-12-11T10:00:00+00:00")

    assert stable_event_id("issue_closed", "github:o/r#7", since="2026-12-11T10:00:00+00:00") == first, "a retry"
    assert stable_event_id("issue_closed", "github:o/r#7", since="2026-12-11T11:00:00+00:00") != first, "again"


def test_a_fact_with_nothing_before_it_keeps_the_id_it_always_had():
    always = stable_event_id("narrative_written", "g-1", "product", "abc")

    assert stable_event_id("narrative_written", "g-1", "product", "abc", since="") == always
    assert stable_event_id("narrative_written", "g-1", "product", "abc", since=0) == always
    assert stable_event_id("narrative_written", "g-1", "product", "abc", since=None) == always
    # The same as a part named last, as the first fact that used one built it.
    assert stable_event_id("narrative_written", "g-1", "product", "abc", since=12) == stable_event_id(
        "narrative_written", "g-1", "product", "abc", 12
    )


def test_the_run_service_makes_its_ids_by_the_one_rule_and_keeps_the_ids_it_made():
    """The run service kept a copy of the rule with no since, so a fact of its own that happens again lost its
    event. Its ids with no since are the ones its events already carry."""
    assert run_events.stable_id("t-1", "task_routed", 1) == "c18a8be3-367d-5ee7-824e-654b4983d9a3"
    assert run_events.stable_id("t-1", "task_routed", 1) == stable_event_id("t-1", "task_routed", 1)
    assert run_events.stable_id("t-1", "rerun_checks", "h1", since=2) == stable_event_id(
        "t-1", "rerun_checks", "h1", since=2
    )
    assert run_events.stable_id("t-1", "rerun_checks", "h1", since=2) != run_events.stable_id(
        "t-1", "rerun_checks", "h1"
    )


def test_a_checks_outcome_at_one_head_has_one_id_and_a_new_outcome_a_new_one():
    failed = run_events.checks_id("t-1", "h1", "failed", ["tests", "lint"])

    assert run_events.checks_id("t-1", "h1", "failed", ["lint", "tests"]) == failed, "whoever saw it, in any order"
    assert run_events.checks_id("t-1", "h1", "passed", []) != failed, "a re-run that passed"
    assert run_events.checks_id("t-1", "h1", "failed", ["tests"]) != failed, "a re-run that failed another way"
    assert run_events.checks_id("t-1", "h2", "failed", ["tests", "lint"]) != failed, "another head"
