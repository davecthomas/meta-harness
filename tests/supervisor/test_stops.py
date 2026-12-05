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


def test_a_set_aside_or_a_stuck_situation_is_a_stop_and_a_wait_is_not():
    assert stops.stopped("set_aside") and stops.stopped("merge_tries_used")
    assert not stops.stopped("merge_waiting")
