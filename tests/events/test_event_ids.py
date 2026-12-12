"""An event's id says which fact it records, so the event service stores each fact once."""

from meta_harness.events.client import stable_event_id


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
