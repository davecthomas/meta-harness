"""Each stuck stop is one log line whose template names its cause. A stop is the task's own state, so the line
is INFO with no problem mark, and System health never lists it."""

import logging

from meta_harness import problems
from meta_harness.supervisor import stops


def test_a_stop_is_logged_at_info_with_its_cause_and_no_problem_mark(caplog):
    caplog.set_level(logging.INFO, logger="meta_harness.supervisor")
    stops.logged("t-0123456789ab", "review_unresolved", "its fix rounds did not settle the review")
    stops.logged("t-0123456789ab", "merge_tries_used", "it kept coming back")

    first, second = caplog.records
    assert [r.levelno for r in caplog.records] == [logging.INFO, logging.INFO]
    assert first.getMessage().startswith("a task stopped stuck (review_unresolved): t-0123456789ab, because")
    assert first.msg != second.msg, "the template holds the cause"
    assert not hasattr(first, "problem") and problems.mark(first) is None


def test_a_stop_reaches_no_problem_report(caplog):
    """The reporter takes warnings and errors, so a stop is never a sighting System health counts."""
    caplog.set_level(logging.WARNING, logger="meta_harness.supervisor")
    stops.logged("t-0123456789ab", "review_unresolved", "its fix rounds did not settle the review")

    assert caplog.records == []


def test_a_set_aside_or_a_stuck_situation_a_person_has_is_a_stop_and_one_the_task_manager_acts_on_is_not():
    assert stops.stopped("planner", "set_aside", "set_aside")
    assert stops.stopped("operator", "merge_tries_used", "merge_tries_used")
    assert not stops.stopped("supervisor", "review_clean_conflict", "review_clean_conflict"), "it merges it"
    assert not stops.stopped("operator", "merge_waiting", "merge_waiting")
    assert not stops.stopped("operator", "failed", "failed_goal_held"), "its goal's resume moves it"
