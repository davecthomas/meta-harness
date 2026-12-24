"""Which of a task's stops says why it is stopped (stop_steps/stops.py `standing`): the newest, or the one a cancel
came after, unless a run got past that one."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meta_harness.stop_steps.stops import Ran, Stop, Told, standing

PR = "https://github.com/o/r/pull/7"
START = datetime(2027, 1, 4, 9, tzinfo=UTC)


def _at(minute: int) -> datetime:
    return START + timedelta(minutes=minute)


def _stop(minute: int, kind: str | None, status: str = "failed", **fields: Any) -> Stop:
    """A stop on this cause, whose run ended then."""
    fields.setdefault("runs", [{"id": f"r-{minute}"}])
    return Stop(task_id="t-1", at=_at(minute), status=status, cause=kind, reason_kind=kind, **fields)


def _parked(minute: int, kind: str, **fields: Any) -> Stop:
    """A stop at the task's pull request, whose work stands at commit w1."""
    return _stop(minute, kind, "review_unresolved", **{"pr_url": PR, "head_sha": "h1", "work_sha": "w1", **fields})


def _cancel(minute: int, **fields: Any) -> Stop:
    return Stop(
        task_id="t-1", at=_at(minute), status="canceled", reason_kind="run_canceled", ended_by="person", **fields
    )


def _ran(minute: int, turns: int | None, end: str | None = None) -> Ran:
    return Ran(f"r-{minute}", _at(minute), turns, end)


def _told(minute: int, what: str, **says: Any) -> Told:
    return Told(what, _at(minute), says)


def _review(minute: int, head: str, verdict: str = "clean") -> Told:
    return _told(minute, "pull_request_reviewed", head_sha=head, verdict=verdict)


def _fix(minute: int, **says: Any) -> Told:
    return _told(minute, "pull_request_summary", changed=True, **says)


def test_the_newest_stop_stands_when_it_is_no_cancel():
    first, last = _stop(10, "max_turns"), _stop(20, "sandbox_broke")
    assert standing([first, last]) is last
    assert standing([first, _cancel(15), last], [_ran(20, 40)]) is last


def test_a_task_canceled_while_healthy_has_no_stop_in_its_way():
    assert standing([]) is None and standing([_cancel(10)]) is None and standing([_cancel(10), _cancel(20)]) is None


def test_a_cancel_leaves_the_stop_before_it_standing():
    stop = _stop(10, "max_turns")
    assert standing([stop, _cancel(11)]) is stop
    assert standing([stop, _cancel(11), _cancel(12)]) is stop, "and so does each cancel after it"


# With no pull request.


def test_a_task_too_big_for_a_run_is_past_it_only_once_a_run_opens_a_pull_request():
    stop = _stop(10, "max_turns")
    after = [stop, _cancel(30)]
    assert standing(after, [_ran(30, 152)]) is stop, "a longer run that opened nothing got no further"
    assert standing(after, [_ran(30, 40)], [_told(25, "pull_request_opened", pr_url=PR)]) is None
    assert standing([stop, _cancel(30, pr_url=PR)]) is None, "its row says so too"
    assert standing(after, [], [_told(5, "pull_request_opened", pr_url=PR)]) is stop, "one from before the stop is not"


@pytest.mark.parametrize("kind", ("sandbox_broke", "GatewayUnavailable", None))
def test_an_outage_or_a_key_is_past_once_a_run_takes_a_turn_and_does_not_stop_the_same_way(kind):
    stop = _stop(10, kind)
    after = [stop, _cancel(30)]
    assert standing(after, [_ran(30, 1)]) is None
    assert standing(after, [_ran(30, 0)]) is stop and standing(after, [_ran(30, None)]) is stop, "it took no turn"
    assert standing(after, [_ran(10, 40)]) is stop, "the run that stopped it is no run since"
    assert standing(after) is stop
    if kind:
        assert standing(after, [_ran(30, 5, kind)]) is stop, "it met the same outage"
        assert standing(after, [_ran(25, 5, kind), _ran(30, 5)]) is None, "any run since counts"


# On its pull request.


@pytest.mark.parametrize("kind", ("fix_rounds_used", "fix_changed_nothing"))
def test_findings_are_past_once_a_review_passes_newer_work(kind):
    stop = _parked(10, kind)
    after = [stop, _cancel(40, pr_url=PR, head_sha="h2", work_sha="w2")]
    assert standing(after, [], [_fix(20), _review(30, "w2")]) is None
    assert standing(after, [], [_fix(20), _review(30, "w2", "changes")]) is stop
    assert standing(after, [], [_fix(20)]) is stop, "a fix nobody reviewed is no answer"
    assert standing(after, [], [_review(5, "w2")]) is stop, "a review from before the stop"


def test_a_review_that_passes_the_same_work_gets_past_nothing():
    stop = _parked(10, "fix_rounds_used")
    same = _cancel(40, pr_url=PR, head_sha="h2", work_sha="w1")
    brought = _told(20, "base_brought_in", head_sha="h2", review_stands=True)
    assert standing([stop, same], [], [brought, _review(30, "h2")]) is stop
    unsaid = _cancel(40, pr_url=PR)
    assert standing([stop, unsaid], [], [brought, _review(30, "h2")]) is stop, (
        "the events say the head is only the base"
    )
    assert standing([stop, unsaid], [], [_review(30, "h1")]) is stop
    changed = _told(20, "base_brought_in", head_sha="h2", review_stands=False)
    assert standing([stop, unsaid], [], [changed, _review(30, "h2")]) is None, "the base changed its files"


def test_failing_checks_are_past_once_they_pass_on_newer_work():
    stop = _parked(10, "checks_still_fail")
    after = [stop, _cancel(40, pr_url=PR, work_sha="w2")]

    def checks(state: str) -> Told:
        return _told(30, "pull_request_checks", head_sha="w2", state=state)

    assert standing(after, [], [checks("passed")]) is None
    assert standing(after, [], [checks("failed")]) is stop
    assert standing(after, [], [_review(30, "w2")]) is stop, "a review is not its checks"


def test_a_conflict_is_past_once_a_fix_resolved_it():
    stop = _parked(10, "conflict_unresolved")
    after = [stop, _cancel(40, pr_url=PR, work_sha="w2")]
    assert standing(after, [], [_fix(20, asked="conflict")]) is None
    assert standing(after, [], [_fix(20, asked="checks")]) is stop
    assert standing(after, [], [_review(30, "w2")]) is None, "a review runs on a branch that holds its base"


@pytest.mark.parametrize("kind", ("fix_spend_used", "GatewayUnavailable"))
def test_money_or_a_key_is_past_once_a_fix_is_pushed_or_a_review_given(kind):
    stop = _parked(10, kind)
    after = [stop, _cancel(40, pr_url=PR)]
    assert standing(after, [], [_fix(20)]) is None
    assert standing(after, [], [_review(20, "h1", "changes")]) is None, "any verdict"
    assert standing(after, [], [_told(20, "pull_request_summary", changed=False)]) is stop
    assert standing(after) is stop


@pytest.mark.parametrize(
    "made", (_stop(10, "max_turns"), _parked(10, "fix_rounds_used"), _parked(10, "fix_spend_used"))
)
def test_a_task_started_over_is_past_every_stop_before_it(made):
    over = Stop(**{**made.__dict__, "answered_by": "start_over", "answered_at": _at(12)})
    assert standing([over, _cancel(20)]) is None
    assert standing([made, _cancel(20, answered_by="start_over"), _cancel(30)]) is None, "after a cancel of it"
    # A start over from before a stop kept its answer is known from its event.
    assert standing([made, _cancel(20)], [], [_told(12, "task_restarted")]) is None
    assert standing([made, _cancel(20)], [], [_told(12, "task_driven", action="restart")]) is None
    assert standing([made, _cancel(20)], [], [_told(12, "task_driven", action="review")]) is made


# The three the spec names: none brings an old stop back.


def test_no_old_stop_comes_back():
    over = Stop(**{**_parked(10, "fix_rounds_used").__dict__, "answered_by": "start_over"})
    assert standing([over, _cancel(30)], [_ran(30, 12)]) is None, "a review stop, start over, cancel"

    money = _parked(10, "fix_spend_used", answered_by="spend_more")
    assert standing([money, _cancel(30, pr_url=PR)], [], [_fix(20)]) is None, "a money stop, a pushed fix, cancel"

    turns = _stop(10, "max_turns", answered_by="stronger")
    opened = _told(25, "pull_request_opened", pr_url=PR)
    first, second = _cancel(30, pr_url=PR, answered_by="review_again"), _cancel(50, pr_url=PR)
    assert standing([turns, first], [_ran(30, 40)], [opened]) is None, "a turn stop, a run that opens a pull request"
    assert standing([turns, first, second], [_ran(30, 40), _ran(50, 3)], [opened]) is None, "run again, cancel"


def test_a_stronger_run_canceled_after_more_turns_leaves_the_turn_stop_standing():
    turns = _stop(10, "max_turns", answered_by="stronger")
    assert standing([turns, _cancel(120)], [_ran(120, 152)]) is turns
