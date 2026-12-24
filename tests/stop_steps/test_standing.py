"""Which of a task's stops says why it is stopped (stop_steps/stops.py `standing`): the newest, or the one a cancel
came after, unless a run got past that one."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meta_harness.stop_steps.stops import Ran, Stop, Told, standing, streak, tried

PR = "https://github.com/o/r/pull/7"
START = datetime(2027, 1, 4, 9, tzinfo=UTC)


def _at(minute: int) -> datetime:
    return START + timedelta(minutes=minute)


def _stop(minute: int, kind: str | None, status: str = "failed", ends: tuple[str, ...] = (), **fields: Any) -> Stop:
    """A stop on this cause, whose run ended then. ends: what each of its runs ended on, when that is known."""
    fields.setdefault("runs", [{"id": f"r-{minute}", "end_reason": end} for end in ends or (None,)])
    return Stop(task_id="t-1", at=_at(minute), status=status, cause=kind, **{"reason_kind": kind, **fields})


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


def test_a_run_that_met_what_the_stopped_run_met_is_not_past_it():
    # The task's failure has a name of its own, whatever its runs ended on.
    down = _stop(10, "every_candidate_failed", ends=("GatewayUnavailable",))
    after = [down, _cancel(30)]
    assert standing(after, [_ran(30, 3, "model_error")]) is down, "another run that the model provider let down"
    assert standing(after, [_ran(30, 3, "sandbox_broke")]) is None, "a turn past it, and then something else"

    # The run did its work, and what stopped the task came after it. So the next one that does its work repeats nothing.
    after_it = _stop(10, "publish_failed", ends=("completed",))
    assert standing([after_it, _cancel(30)], [_ran(30, 3, "completed")]) is None

    # One that finished by saying what is in the way did no work past it.
    asks = _stop(10, "needs_work", ends=("needs_work",))
    assert standing([asks, _cancel(30)], [_ran(30, 3, "needs_work")]) is asks

    odd = _stop(10, "run_ended_for_good", ends=("OddError",))
    assert standing([odd, _cancel(30)], [_ran(30, 3, "OddError")]) is odd, "an error that nothing here knows by name"


def test_parallel_attempts_that_all_used_their_turns_are_past_only_a_pull_request():
    facts = {"count": 2, "attempts": [1, 2]}
    both = _stop(
        10, "max_turns", reason_kind="no_attempt_finished", reason_facts=facts, ends=("max_turns", "max_turns")
    )
    after = [both, _cancel(30)]
    assert standing(after, [_ran(30, 1)]) is both, "a turn of a retry is no way past work that is too big"
    assert standing(after, [_ran(30, 40)], [_told(25, "pull_request_opened", pr_url=PR)]) is None

    down = _stop(10, "no_attempt_finished", ends=("model_error", "GatewayUnavailable"))
    assert standing([down, _cancel(30)], [_ran(30, 1)]) is None, "each met an outage, and this run got past it"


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


def test_a_stop_from_before_its_commits_were_kept_is_past_only_what_shows_newer_work():
    # A review had named the work before the stop, and the row holds only the commit the pull request opened at.
    opened = _parked(10, "fix_rounds_used", head_sha="w0", work_sha="w0")
    told, later = [_review(5, "w1", "changes")], _cancel(40, pr_url=PR)
    assert standing([opened, later], [], [*told, _review(30, "w1")]) is opened, "it passed the same work"
    assert standing([opened, later], [], [*told, _review(30, "w2")]) is None

    unknown = _parked(10, "fix_rounds_used", head_sha=None, work_sha=None)
    assert standing([unknown, later], [], [_review(30, "w1")]) is unknown, "nothing says that the work changed"
    assert standing([unknown, later], [], [_fix(20), _review(30, "w1")]) is None


@pytest.mark.parametrize("what", ("review", "checks"))
def test_the_base_brought_into_work_named_before_the_stop_is_no_newer_work(what):
    # The row knew only the commit the pull request opened at, w0. The work was at w1 when it stopped, and the retry
    # brought the base in, which made h2 of the same work.
    def said(minute: int, head: str, good: bool) -> Told:
        if what == "review":
            return _review(minute, head, "clean" if good else "changes")
        return _told(minute, "pull_request_checks", head_sha=head, state="passed" if good else "failed")

    kind = "fix_rounds_used" if what == "review" else "checks_still_fail"
    opened = _parked(10, kind, head_sha="w0", work_sha="w0")
    told = [said(5, "w1", False), said(30, "h2", True)]
    same = _cancel(40, pr_url=PR, head_sha="h2", work_sha="w1")
    assert standing([opened, same], [], told) is opened
    pushed = _cancel(40, pr_url=PR, head_sha="h2", work_sha="h2")
    assert standing([opened, pushed], [], told) is None, "a commit that changed the work is newer"


def test_failing_checks_are_past_once_they_pass_on_newer_work():
    stop = _parked(10, "checks_still_fail")
    after = [stop, _cancel(40, pr_url=PR, work_sha="w2")]

    def checks(state: str) -> Told:
        return _told(30, "pull_request_checks", head_sha="w2", state=state)

    assert standing(after, [], [checks("passed")]) is None
    assert standing(after, [], [checks("failed")]) is stop
    assert standing(after, [], [_review(30, "w2")]) is stop, "a review is not its checks"


@pytest.mark.parametrize(
    "stop",
    [
        _parked(10, "conflict_unresolved"),
        # A fix run asked to resolve one that changed nothing left the conflict as it was.
        _parked(10, "fix_changed_nothing", reason_facts={"round": 1, "asked": "conflict"}),
    ],
    ids=["conflict_unresolved", "fix_changed_nothing"],
)
def test_a_conflict_is_past_once_a_fix_resolved_it(stop):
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


def test_a_closed_task_opened_again_is_past_the_stop_it_had_before():
    # It was retried, closed as done and opened again, and the retry is the answer that its stop keeps.
    made = _stop(10, "max_turns", answered_by="run_from_start", answered_at=_at(12))

    def moved(was: str, to: str) -> list[Told]:
        return [_told(20, "task_status_changed", **{"from": was, "to": to})]

    for to in ("queued", "blocked"):
        assert standing([made, _cancel(30)], [], moved("closed", to)) is None
    assert standing([made, _cancel(30)], [], moved("failed", "queued")) is made, "a retry is no new start"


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


# How often it stopped this way, and whether the last start was tried.


def test_a_streak_is_every_stop_on_the_same_condition_since_the_task_last_got_past_it():
    first, second, third = _stop(10, "sandbox_broke"), _stop(20, "sandbox_broke"), _stop(30, "sandbox_broke")
    assert streak([first, second, _cancel(25), third]) == [first, second, third], "a cancel is no stop of its own"
    assert streak([first, second, third], [_ran(20, 0), _ran(25, 12)]) == [third], "a run got past it at 25"
    assert streak([first, _stop(20, "NoModelKey"), third]) == [third], "it stopped on something else between"
    assert streak([_cancel(10)]) == []


def test_an_outage_neither_counts_in_the_streak_of_another_condition_nor_breaks_it():
    first, outage, last = _stop(10, "max_turns"), _stop(20, "GatewayUnavailable"), _stop(30, "max_turns")
    assert streak([first, outage, last]) == [first, last]
    assert streak([outage, _stop(40, "GatewayUnavailable")])[0] is outage, "outages are a streak of their own"
    ran = [_ran(20, 6, "gateway_unreachable")]
    first, last = _stop(10, "spend_limit"), _stop(30, "spend_limit")
    assert streak([first, outage, last], ran) == [first, last], "its run took turns, and then the outage ended it"
    assert streak([first, outage, last], [*ran, _ran(25, 6)]) == [last], "a run that no outage ended got past it"


def test_an_edit_of_the_issue_starts_a_new_streak_only_where_words_can_help():
    before, after = _stop(10, "max_turns", words="w0"), _stop(20, "max_turns", words="w1")
    assert streak([before, after]) == [after]
    assert streak([_stop(10, "max_turns"), after])[-1] is after and len(streak([_stop(10, "max_turns"), after])) == 2
    broke, again = _stop(10, "sandbox_broke", words="w0"), _stop(20, "sandbox_broke", words="w1")
    assert streak([broke, again]) == [broke, again]


@pytest.mark.parametrize(
    "kind, used",
    (("max_turns", "turns"), ("max_minutes", "minutes"), ("spend_limit_used", "usd"), ("sandbox_broke", "turns")),
)
def test_a_canceled_start_was_tried_once_it_used_as_much_of_what_ran_out(kind, used):
    stop = _stop(10, kind, runs=[{"id": "r-10", used: "81"}], reads_as=kind)
    assert not tried(stop, []) and not tried(stop, [{"id": "r-20", used: "80.5"}])
    assert tried(stop, [{"id": "r-20", used: "81"}]) and tried(stop, [{"id": "r-20", used: None}])
    assert not tried(stop, [{"id": "r-20", used: "90"}, {"id": "r-30", used: "3"}]), "the last run says it"
