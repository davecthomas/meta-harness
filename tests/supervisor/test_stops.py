"""Each stuck stop is one log line whose template names its cause, so System health groups stops by cause."""

import logging

from meta_harness import problems
from meta_harness.supervisor import stops


def test_stops_with_one_cause_are_one_problem_and_another_cause_is_another(caplog):
    caplog.set_level(logging.WARNING, logger="meta_harness.supervisor")
    stops.logged("t-0123456789ab", "review_unresolved", "its fix rounds did not settle the review")
    stops.logged("t-ba9876543210", "review_unresolved", "its fix rounds did not settle the review")
    stops.logged("t-0123456789ab", "merge_tries_used", "it kept coming back")

    first, second, third = caplog.records
    assert problems.signature(first) == problems.signature(second) != problems.signature(third)
    assert problems.mark(first) == "defect"
    assert problems.NAMED.findall(first.getMessage()) == ["t-0123456789ab"]


def test_a_set_aside_or_a_stuck_situation_a_person_has_is_a_stop_and_one_the_task_manager_acts_on_is_not():
    assert stops.stopped("planner", "set_aside", "set_aside")
    assert stops.stopped("operator", "merge_tries_used", "merge_tries_used")
    assert not stops.stopped("supervisor", "review_clean_conflict", "review_clean_conflict"), "it merges it"
    assert not stops.stopped("operator", "merge_waiting", "merge_waiting")
    assert not stops.stopped("operator", "failed", "failed_goal_held"), "its goal's resume moves it"
