"""`mh stop-steps`: what the table of a stopped task's steps offers beside today's rules, and how the past starts of a
stopped task ended (stop_steps/past.py, stop_steps/compare.py)."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
import starts
from click.testing import CliRunner

from meta_harness import cli, clients
from meta_harness.stop_steps import compare, facts, past, steps, stops, table
from meta_harness.stop_steps.compare import Report, Tally
from meta_harness.stop_steps.decide import Next
from meta_harness.stop_steps.past import Kind, Start
from meta_harness.stop_steps.stops import Ran, Stop, Story, Told
from meta_harness.supervisor import failures
from meta_harness.tasks import store
from meta_harness.work import Work

from . import test_stops
from .cases import AT, PR
from .cases import stopped as _stopped
from .test_stops import _event, _Events, _new, _run, _since, migrated  # noqa: F401

pytestmark = pytest.mark.db

ROW = {"id": "t-1", "status": "closed", "goal_id": "g-1", "repo": "o/r", "task_type": "bug", "words": "w0"}


@pytest.fixture(autouse=True)
def asked_by_the_deployment():
    with Work.for_deployment("a test").run():
        yield


def _at(minute: float) -> Any:
    return AT + timedelta(minutes=minute)


def _told(minute: float, what: str, **says: Any) -> Told:
    return Told(what, _at(minute), says)


def _moved(minute: float, to: str, **says: Any) -> Told:
    return _told(minute, "task_status_changed", **{"from": "running", "to": to, **says})


def stopped(reading: str, has_pull: bool, minute: int = 0, **fields: Any) -> Stop:
    """A stop whose record has this as its cause, since a past one is read by the table again."""
    return _stopped(reading, has_pull, minute, **{"cause": reading, "reason_kind": reading, "words": "w0", **fields})


def _answered(minute: float, reading: str, step: str, who: str = "pat", has_pull: bool = False, **fields: Any) -> Stop:
    """A stop with a row, that this step answered five minutes later."""
    answer = {"answered_by": step, "answered_who": who, "answered_at": _at(minute + 5)}
    return stopped(reading, has_pull, int(minute), **{**answer, **fields})


def _canceled(minute: float, **fields: Any) -> Stop:
    return Stop("t-1", _at(minute), "canceled", id=90, ended_by="person", **fields)


def _ran(minute: float, usd: str | None = "1", run_id: str = "r-1") -> Ran:
    return Ran(run_id, _at(minute), 40, "stop", "standard", None if usd is None else Decimal(usd))


def _starts(*stops_then: Stop, told: tuple[Told, ...] = (), runs: tuple[Ran, ...] = (), **row: Any) -> list[Start]:
    task = ROW | row
    return past.starts(facts.known(task, Story(list(stops_then), list(runs), list(told))))


# What was asked for, and by whom.


@pytest.mark.parametrize(
    "step, who, asked",
    (
        (steps.RUN_AGAIN, "pat", steps.RETRY),
        (steps.STRONGER, stops.MUXXY, steps.HIGH),
        (steps.SPEND_MORE, "pat", steps.MORE),
        (steps.MERGE, "pat", steps.MERGES),
        (steps.START_OVER, "pat", steps.RESTART),
        (steps.REVIEW_AGAIN, stops.MUXXY, steps.REVIEW),
        (None, None, past.UNSAID),
    ),
)
def test_a_start_with_a_row_says_what_was_asked_for_and_by_whom(step, who, asked):
    [start] = _starts(_answered(0, "max_turns", step, who, has_pull=True))
    who = {stops.MUXXY: stops.MUXXY, "pat": stops.PERSON}.get(who, past.UNKNOWN)
    assert start.kind == Kind("max_turns", True, asked, who)


@pytest.mark.parametrize(
    "step, asked",
    (
        (steps.MERGE, steps.MERGES),
        (steps.START_OVER, steps.RESTART),
        (steps.RUN_FROM_START, past.AGAIN),
        (steps.REVIEW_AGAIN, past.AGAIN),
    ),
)
def test_a_start_that_only_an_event_told_names_no_kind_of_retry(step, asked):
    # The event is the same for a stronger model, a higher limit and a plain retry.
    [start] = _starts(replace(_answered(0, "max_turns", step, has_pull=True), id=None))
    assert start.kind.request == asked


def test_a_retry_of_muxxys_that_went_on_from_its_work_is_a_plain_one():
    # One on a stronger model begins from the base, and Muxxy raises no limit with a retry.
    def asked(step: str, who: str) -> str:
        [start] = _starts(replace(_answered(0, "WorkerShutdown", step, who), id=None))
        return start.kind.request

    assert asked(steps.RUN_AGAIN, stops.MUXXY) == steps.RETRY
    assert asked(steps.RUN_AGAIN, stops.PERSON) == past.AGAIN == asked(steps.RUN_FROM_START, stops.MUXXY)


def test_a_start_that_answered_a_cancel_and_the_failure_before_it_is_one_start_after_the_failure():
    parked = _answered(0, "fix_rounds_used", steps.START_OVER, has_pull=True, answered_at=_at(9))
    canceled = _canceled(5, pr_url=PR, answered_by=steps.START_OVER, answered_who="pat", answered_at=_at(9))
    [start] = _starts(parked, canceled)
    assert start.kind == Kind("fix_rounds_used", True, steps.RESTART, stops.PERSON) and start.at == _at(9)


def test_what_the_cancel_has_a_row_for_is_believed_over_the_event_of_the_failure_before_it():
    told = replace(_answered(0, "max_turns", steps.RUN_FROM_START, answered_at=_at(9)), id=None)
    canceled = _canceled(5, answered_by=steps.STRONGER, answered_who="pat", answered_at=_at(9), was_offered=True)
    [start] = _starts(told, canceled)
    assert (start.kind.request, start.was_offered) == (steps.HIGH, True)


def test_a_task_that_was_canceled_while_healthy_had_nothing_in_its_way():
    [start] = _starts(_canceled(5, pr_url=PR, answered_by=steps.RUN_AGAIN, answered_who="pat", answered_at=_at(9)))
    assert start.kind == Kind("", False, steps.RETRY, stops.PERSON)


def test_who_started_it_on_the_same_thing_before_is_counted_and_a_person_goes_before_muxxy():
    def again(minute: float, who: str = stops.MUXXY, reading: str = "sandbox_broke") -> Stop:
        return _answered(minute, reading, steps.RUN_AGAIN, who)

    found = _starts(again(0), again(10), again(20, "pat"), again(30), again(40, reading="NoModelKey"))
    assert [start.kind.before for start in found] == ["", stops.MUXXY, stops.MUXXY, stops.PERSON, ""]

    # What nothing tells of a start before is that nobody knows whose it was, and with no start at all there was no try.
    def after(**answer: Any) -> str:
        first = replace(_answered(0, "sandbox_broke", steps.RUN_AGAIN), **answer)
        return _starts(first, again(10))[-1].kind.before

    assert after(answered_by=None, answered_who=None) == past.UNKNOWN
    assert after(answered_by=None, answered_who=None, answered_at=None) == ""


def test_a_start_that_was_canceled_counts_as_a_try_once_it_used_as_much_as_the_run_before_it():
    def second(usd: str) -> Kind:
        runs = [{"id": "r-1", "turns": 40, "usd": "2"}]
        parked = _answered(0, "fix_spend_used", steps.RUN_AGAIN, has_pull=True, runs=runs)
        canceled = _canceled(9, pr_url=PR, runs=[{"id": "r-2", "turns": 40, "usd": usd}])
        canceled = replace(canceled, answered_by=steps.RUN_AGAIN, answered_who="pat", answered_at=_at(12))
        return _starts(parked, canceled)[-1].kind

    assert (second("2").before, second("1").before) == (stops.PERSON, "")
    # A push since is reviewed first, which a retry asks for.
    assert (past.says(second("2")), past.says(second("1"))) == (past.AFTER, past.OFFERED)


def test_a_try_at_other_work_of_the_pull_request_is_none_at_this():
    def before(work: str) -> str:
        first = _answered(0, "merge_conflict", steps.RUN_AGAIN, stops.MUXXY, has_pull=True, work_sha=work)
        return _starts(first, _answered(10, "merge_conflict", steps.RUN_AGAIN, stops.MUXXY, has_pull=True))[-1].kind[4]

    assert (before("w"), before("other")) == (stops.MUXXY, "")


def test_a_closed_issue_that_was_opened_again_is_no_start_of_the_stopped_task():
    stop = _answered(0, "max_turns", steps.RUN_AGAIN)
    reopened = _moved(6, "queued", **{"from": "closed"})
    assert _starts(stop, told=(reopened,)) == []
    [start] = _starts(stop, told=(_told(5.1, "task_retried"), reopened))
    assert start.kind.request == steps.RETRY, "it was started, and only later closed and opened again"


def test_an_issue_that_was_taken_in_again_is_counted_apart_since_its_words_may_have_changed():
    stop = _answered(0, "max_turns", steps.RUN_AGAIN, stops.MUXXY)
    renewed = _told(5.1, "task_retried", renewed=True)
    assert [start.kind.request for start in _starts(stop, told=(renewed,))] == [past.TAKEN_IN]
    later = _told(12, "task_retried", renewed=True)
    found = _starts(stop, _answered(10, "max_turns", steps.RUN_AGAIN, answered_at=_at(12)), told=(later,))
    assert [start.kind.request for start in found] == [steps.RETRY, past.TAKEN_IN], "a later start's event is its own"


# How a start ended, and what it cost.


def test_how_a_start_ended_is_the_first_thing_that_came_after_it():
    stop = _answered(0, "max_turns", steps.STRONGER)
    closed, passed = _moved(8, "closed"), _moved(7, "ready", reason_kind="ready_for_merge")
    ends = {
        "same": _starts(stop, stopped("max_turns", False, 10)),
        "other": _starts(stop, stopped("NoModelKey", False, 10)),
        "canceled": _starts(stop, _canceled(10), told=(_moved(20, "ready"),)),
        "passed": _starts(stop, _canceled(10), told=(passed,)),
        "waits": _starts(stop, _canceled(10), told=(_moved(7, "ready"),)),
        "closed": _starts(stop, told=(closed,)),
        "going": _starts(stop, status="running"),
    }
    assert {name: start.ended for name, [start] in ends.items()} == {name: name for name in ends}


@pytest.mark.parametrize(
    "status, why, ended",
    (
        ("ready", "ready_for_merge", past.PASSED),
        ("ready", "ready_no_goal", past.PASSED),
        ("ready", "held_for_approval", past.PASSED),
        ("ready", "unreviewed", past.WAITS),
        ("ready", "security_refused", past.WAITS),
        ("ready", "merge_refused_by_github", past.WAITS),
        ("ready", None, past.WAITS),
        ("closed", "merged", past.PASSED),
        ("closed", "merged_before", past.CLOSED),
        ("closed", "needs_person", past.CLOSED),
        ("closed", "already_done", past.CLOSED),
    ),
)
def test_a_start_passed_only_when_a_review_passed_or_its_run_merged_it(status: str, why: str | None, ended: str):
    stop = _answered(0, "fix_rounds_used", steps.RUN_AGAIN, has_pull=True)
    [told] = _starts(stop, told=(_moved(8, status, reason_kind=why),))
    [by_its_row] = _starts(stop, status=status, reason_kind=why)
    assert (told.ended, by_its_row.ended) == (ended, ended)


@pytest.mark.parametrize("why", ("base_failing", "merge_waits_for_review", "merge_changes_requested"))
def test_a_merge_that_waits_passed_a_start_only_when_its_review_did(why: str):
    """A person may ask for a merge past the findings, and GitHub may want one more approval of what passed."""
    stop = _answered(0, "fix_rounds_used", steps.MERGE, has_pull=True)

    def ended(*reviews: tuple[int, str]) -> str:
        told = [_told(minute, "pull_request_reviewed", verdict=verdict, round=1) for minute, verdict in reviews]
        [start] = _starts(stop, told=(*told, _moved(8, "ready", reason_kind=why)))
        return start.ended

    assert ended((-5, "changes")) == past.WAITS == ended()
    assert ended((-5, "clean")) == past.PASSED, "the review from before the start still stands"
    assert ended((-5, "clean"), (7, "changes")) == past.WAITS
    assert ended((7, "clean"), (9, "changes")) == past.PASSED, "the later one is of what came after"


def test_a_review_of_the_pull_request_before_this_one_passed_nothing_here():
    """A repair of a merge that broke the base opens a pull request of its own."""
    stop = _answered(0, "merge_checks_failed", steps.RUN_AGAIN, has_pull=True)
    first, second = (f"https://github.com/o/r/pull/{number}" for number in (1, 2))

    def ended(*told: Told) -> str:
        [start] = _starts(stop, told=(*told, _moved(9, "ready", reason_kind="base_failing")))
        return start.ended

    def opened(minute: int, url: str) -> Told:
        return _told(minute, "pull_request_opened", pr_url=url)

    def clean(minute: int) -> Told:
        return _told(minute, "pull_request_reviewed", verdict="clean", round=1)

    before = opened(-9, first), clean(-5)
    assert ended(*before, opened(5, second)) == past.WAITS
    assert ended(*before, opened(5, second), clean(7)) == past.PASSED
    assert ended(*before, opened(5, first)) == past.PASSED, "a start that goes on at a pull request tells of it again"


def test_an_older_close_passed_only_when_the_run_told_of_its_merge_before_it():
    def ended(minute: int, source: str) -> str:
        told = (_told(minute, "pull_request_merged", source=source), _moved(8, "closed"), _moved(9, "queued"))
        [start] = _starts(_answered(0, "merge_conflict", steps.MERGE, has_pull=True), told=told)
        return start.ended

    assert ended(7, "run") == past.PASSED
    assert ended(7, "planner") == past.CLOSED, "the planner only found it"
    assert ended(12, "run") == past.CLOSED, "that one is of the work after it was opened again"


def test_a_task_that_got_past_a_stop_did_not_stop_the_same_way_again():
    stop = _answered(0, "max_turns", steps.STRONGER)
    assert [start.ended for start in _starts(stop, stopped("max_turns", True, 10))] == [past.OTHER]
    opened = _told(7, "pull_request_opened", pr_url=PR)
    assert [start.ended for start in _starts(stop, stopped("max_turns", False, 10), told=(opened,))] == [past.OTHER]


def test_a_start_costs_what_its_own_runs_did():
    first, second = _answered(0, "max_turns", steps.STRONGER), _answered(20, "max_turns", steps.STRONGER)
    runs = (_ran(4, "10"), _ran(8, "1.25"), _ran(9, None), _ran(20, "2"), _ran(29, "5"))
    assert [start.usd for start in _starts(first, second, runs=runs)] == [Decimal("3.25"), Decimal(5)]


# What the table says of such a start.


@pytest.mark.parametrize(
    "kind, says",
    (
        # Work too big for a run is no matter for a second one like it. A stronger model is.
        (Kind("max_turns", False, steps.RETRY, stops.PERSON), past.AFTER),
        (Kind("max_turns", False, steps.HIGH, stops.PERSON), past.OFFERED),
        (Kind("max_turns", False, past.AGAIN, stops.PERSON), past.EITHER),
        # A one-off is worth a try, and a person's comes once.
        (Kind("sandbox_broke", False, steps.RETRY, stops.MUXXY), past.OFFERED),
        (Kind("sandbox_broke", False, steps.RETRY, stops.MUXXY, stops.MUXXY), past.OFFERED),
        (Kind("sandbox_broke", False, steps.RETRY, stops.PERSON, stops.MUXXY), past.OFFERED),
        (Kind("sandbox_broke", False, steps.RETRY, stops.MUXXY, stops.PERSON), past.AFTER),
        # A failure nobody knows is a person's to try, never Muxxy's.
        (Kind(table.UNKNOWN, False, steps.RETRY, stops.PERSON), past.OFFERED),
        (Kind(table.UNKNOWN, False, steps.RETRY, stops.MUXXY), past.NEVER),
        # An outage, a key and a setting have to end first.
        (Kind("GatewayUnavailable", False, steps.RETRY, stops.MUXXY), past.AFTER),
        (Kind("NoModelKey", False, steps.RETRY, stops.PERSON), past.AFTER),
        (Kind("NoModelKey", False, steps.HIGH, stops.PERSON), past.NEVER),
        (Kind("goal_budget_ended", False, steps.RETRY, stops.MUXXY), past.AFTER),
        (Kind("RepoNotInstalled", False, steps.RETRY, stops.PERSON), past.AFTER),
        (Kind("RepoNotInstalled", False, steps.HIGH, stops.PERSON), past.NEVER),
        # Money: the same limit once more, or a higher one.
        (Kind("spend_limit_used", False, steps.RETRY, stops.PERSON), past.OFFERED),
        (Kind("spend_limit_used", False, steps.RETRY, stops.PERSON, stops.PERSON), past.NEVER),
        (Kind("spend_limit_used", False, steps.MORE, stops.PERSON, stops.PERSON), past.OFFERED),
        # A failure nothing had read has no step until something has.
        (Kind(table.UNREAD, False, steps.RETRY, stops.PERSON), past.AFTER),
        # A pull request.
        (Kind("fix_rounds_used", True, steps.HIGH, stops.MUXXY), past.OFFERED),
        (Kind("fix_rounds_used", True, steps.RESTART, stops.PERSON), past.OFFERED),
        (Kind("pull_left_closed", True, steps.RETRY, stops.PERSON), past.AFTER),
        # A person may close the pull request, and Muxxy may have a later step left and not the one before it.
        (Kind("check_stopped", True, steps.RESTART, stops.PERSON), past.AFTER),
        (Kind("pull_left_closed", True, steps.RESTART, stops.PERSON), past.OFFERED),
        (Kind("conflict_unresolved", True, steps.RESTART, stops.MUXXY), past.OFFERED),
        # A task that is held keeps the steps of today's rules.
        (Kind("sent_back", True, steps.MORE, stops.PERSON), past.KEEPS),
        # What no record says may be anything, unless that comes to one answer.
        (Kind("sandbox_broke", False, steps.RETRY, past.UNKNOWN), past.OFFERED),
        (Kind("sandbox_broke", False, steps.RETRY, stops.MUXXY, past.UNKNOWN), past.EITHER),
        (Kind(table.UNKNOWN, False, steps.RETRY, past.UNKNOWN), past.EITHER),
        (Kind("fix_rounds_used", True, past.AGAIN, stops.MUXXY), past.EITHER),
        # Work that was pushed since is reviewed, also after a person's one try.
        (Kind("fix_spend_used", True, steps.RETRY, stops.PERSON, stops.PERSON), past.AFTER),
    ),
)
def test_the_table_says_of_each_kind_of_start_what_its_own_rules_do(kind: Kind, says: str):
    assert past.says(kind) == says


# Stops that only events told.


def _history(conn: psycopg.Connection, task_id: str, *events: dict[str, Any]) -> Story:
    return stops.history(conn, _Events(*events).read, [task_id], also=past.ALSO)[task_id]


def test_stops_from_before_the_table_are_read_from_their_events_with_the_start_after_each(conn):
    task_id = _new(conn)
    changed = "task_status_changed"
    story = _history(
        conn,
        task_id,
        _event(task_id, changed, 1, **{"from": "running", "to": "failed", "reason_kind": "max_turns"}),
        _event(task_id, "task_driven", 2, action="retry", resume=None, why="it can", drives=1),
        _event(task_id, changed, 5, **{"from": "running", "to": "failed", "reason_kind": "sandbox_broke"}),
        _event(task_id, changed, 6, **{"from": "failed", "to": "canceled"}),
        _event(task_id, "task_retried", 7, action="retry", resume="go_on", retries=1),
        _event(task_id, "pull_request_opened", 8, pr_url=PR),
        _event(task_id, changed, 9, **{"from": "running", "to": "review_unresolved", "reason_kind": "fix_rounds_used"}),
        _event(
            task_id, changed, 10, **{"from": "review_unresolved", "to": "review_unresolved", "reason_kind": "sent_back"}
        ),
        _event(task_id, "task_restarted", 11, retries=2),
    )
    assert [(stop.status, stop.cause, stop.answered_by, stop.answered_who, stop.pr_url) for stop in story.stops] == [
        ("failed", "max_turns", steps.RUN_FROM_START, stops.MUXXY, None),
        ("failed", "sandbox_broke", steps.RUN_AGAIN, stops.PERSON, None),
        ("canceled", None, steps.RUN_AGAIN, stops.PERSON, None),
        ("review_unresolved", "fix_rounds_used", steps.START_OVER, stops.PERSON, PR),
    ]


def test_a_start_that_no_event_told_is_known_by_the_task_leaving_its_stop(conn):
    """The Task Manager's retry from the base told of itself with a null that the event service refused, until today."""
    task_id = _new(conn)
    changed = "task_status_changed"
    failed = _event(task_id, changed, 1, **{"from": "running", "to": "failed", "reason_kind": "max_turns"})
    queued = _event(task_id, changed, 2, **{"from": "failed", "to": "queued"})
    ran = _event(task_id, changed, 3, **{"from": "queued", "to": "running"})
    ready = _event(task_id, changed, 4, **{"from": "running", "to": "ready"})
    merge = _event(task_id, "task_retried", 5, action="merge", resume="merge", retries=1)

    def answered(*events: dict[str, Any]) -> tuple[Any, ...]:
        [stop] = _history(conn, task_id, *events).stops
        return stop.answered_by, stop.answered_who, stop.answered_at is not None

    assert answered(failed, queued, ran, ready, merge) == (None, None, True)
    assert answered(failed, ran, ready, merge) == (None, None, False), "and that merge was asked of a later one"
    assert answered(failed, queued, _event(task_id, "task_driven", 2.1, action="retry", why="w", drives=1)) == (
        steps.RUN_FROM_START,
        stops.MUXXY,
        True,
    )


def test_a_start_that_was_canceled_in_the_queue_is_one_and_the_start_after_that_another(conn):
    task_id, changed = _new(conn), "task_status_changed"
    story = _history(
        conn,
        task_id,
        _event(task_id, changed, 1, **{"from": "running", "to": "failed", "reason_kind": "max_turns"}),
        _event(task_id, changed, 2, **{"from": "failed", "to": "queued"}),
        _event(task_id, changed, 3, **{"from": "queued", "to": "canceled"}),
        _event(task_id, changed, 4, **{"from": "canceled", "to": "queued"}),
        _event(task_id, "task_retried", 4.1, action="retry", retries=1),
    )
    assert [stop.answered_who for stop in story.stops] == [None, stops.PERSON]
    assert [stop.answered_at for stop in story.stops] == [
        test_stops.NOW + timedelta(minutes=2),
        test_stops.NOW + timedelta(minutes=4.1),
    ]


def test_a_cancels_answer_is_not_given_to_a_failure_the_task_had_left_before_it(conn):
    task_id = _new(conn)
    store.set_status(conn, task_id, "canceled", "stopped by hand")
    starts.requeue(conn, task_id, "retry", None, "pat")
    changed = "task_status_changed"
    failed = _event(task_id, changed, -9, **{"from": "running", "to": "failed", "reason_kind": "max_turns"})
    queued = _event(task_id, changed, -8, **{"from": "failed", "to": "queued"})
    assert [stop.answered_by for stop in _history(conn, task_id, failed, queued).stops] == [None, steps.RUN_FROM_START]


def test_the_turns_of_an_older_run_are_read_from_its_events_for_a_past_stop_too(conn):
    task_id = _new(conn)
    run_id = _run(conn, task_id, 1, 2, turns=None)
    turns = [_event(task_id, "turn_finished", 1 + n / 10, run_id) for n in range(3)]
    assert [run.turns for run in _history(conn, task_id, *turns).runs] == [3]


def test_a_saved_stop_lacks_no_turns_that_its_runs_events_tell(conn):
    task_id = _new(conn)
    store.set_status(conn, task_id, "running")
    _since(conn, task_id, -60)
    run_id = _run(conn, task_id, -20, -10, turns=None, started_at=None, stopped_at=None, base_sha=None, limits=None)
    said = {"reason_kind": "max_turns", "reason_facts": {"run": 1}}
    store.set_status(conn, task_id, "failed", "run 1 stopped at 81 turns", **said)
    turns = [_event(task_id, "turn_finished", -20 + n, run_id) for n in range(4)]
    now = stops.read(conn, _Events(*turns).read, [task_id])[task_id]
    then = _history(conn, task_id, *turns)
    assert [run["turns"] for stop in then.stops for run in stop.runs] == [4]
    assert [stop.runs for stop in then.stops] == [stop.runs for stop in now.stops]


def test_a_failure_with_no_start_told_before_it_is_never_given_the_next_ones(conn):
    task_id = _new(conn)
    story = _history(
        conn,
        task_id,
        _event(task_id, "task_status_changed", 1, **{"from": "running", "to": "failed", "reason_kind": "max_turns"}),
        _event(task_id, "task_status_changed", 5, **{"from": "running", "to": "failed", "reason_kind": "max_turns"}),
        _event(task_id, "task_retried", 7, action="retry", resume="go_on", retries=1),
    )
    assert [stop.answered_by for stop in story.stops] == [None, steps.RUN_AGAIN]


def test_a_stop_with_a_row_is_not_read_from_its_event_too(conn):
    task_id = _new(conn)
    store.set_status(conn, task_id, "running")
    store.set_status(conn, task_id, "failed", "it broke", reason_kind="max_turns")
    told = _event(task_id, "task_status_changed", 1, **{"from": "running", "to": "failed", "reason_kind": "max_turns"})
    assert [stop.id is not None for stop in _history(conn, task_id, told).stops] == [True]


def test_a_cancels_row_and_the_event_of_the_failure_before_it_tell_one_start(conn):
    task_id = _new(conn)
    store.set_status(conn, task_id, "canceled", "stopped by hand")
    starts.requeue(conn, task_id, "retry", None, "pat")
    failed = _event(
        task_id, "task_status_changed", -5, **{"from": "running", "to": "failed", "reason_kind": "max_turns"}
    )
    story = _history(conn, task_id, failed, _event(task_id, "task_retried", 1, action="retry", retries=1))
    assert [stop.status for stop in story.stops] == ["failed", "canceled"]
    [start] = past.starts(facts.known(ROW | {"id": task_id}, story))
    assert start.kind == Kind("max_turns", False, steps.RETRY, stops.PERSON)


def test_a_close_that_only_an_event_told_ends_what_a_later_start_can_answer(conn):
    task_id = _new(conn)
    changed = "task_status_changed"
    story = _history(
        conn,
        task_id,
        _event(task_id, changed, 1, **{"from": "running", "to": "failed", "reason_kind": "max_turns"}),
        _event(task_id, changed, 2, **{"from": "failed", "to": "closed"}),
        _event(task_id, "task_retried", 7, action="retry", retries=1),
    )
    assert [stop.answered_by for stop in story.stops] == [None]


# What is counted, and the command.


def _start(ended: str, usd: str = "2", **fields: Any) -> Start:
    kind = Kind("max_turns", False, **{"request": steps.RETRY, "who": stops.PERSON, **fields})
    return Start(kind, AT, ended, Decimal(usd))


def _printed(*starts: Start) -> str:
    counted: dict[Kind, Tally] = {}
    for start in starts:
        counted.setdefault(start.kind, Tally()).add(start)
    return "\n".join(compare.lines(Report([], counted, Counter(), Counter())))


def test_each_kind_of_start_is_printed_with_how_it_ended_and_what_the_table_says():
    printed = _printed(
        _start(past.SAME),
        _start(past.SAME, "0.50"),
        replace(_start(past.PASSED), was_offered=False),
        _start(past.OTHER, who=stops.MUXXY, before=stops.MUXXY, request=steps.HIGH),
    )
    assert (
        "max_turns, with no pull request: 4\n"
        "  a person asked for a retry, the first: 3. "
        "The table offers it only after a change, such as the end of what stopped the task\n"
        "    stopped the same way: 2, which cost $2.50\n"
        "    passed: 1\n"
        "    noted as not offered, and it passed: 1\n"
        "  Muxxy asked for a stronger model, after a try of Muxxy's own: 1. The table offers it\n"
        "    stopped on something else, or further on: 1\n"
    ) in printed


def test_the_table_is_not_asked_about_a_start_it_has_no_row_or_no_step_for():
    healthy = replace(_start(past.PASSED), kind=Kind("", False, steps.RETRY, stops.PERSON))
    printed = _printed(_start(past.PASSED, request=past.TAKEN_IN), _start(past.OTHER, request=past.UNSAID), healthy)
    assert "The table" not in printed
    assert "  a person asked for the issue again, the first: 1\n" in printed
    assert "  a person asked for a start with no record of what it was, the first: 1\n" in printed
    assert "nothing in the way: 1\n  a person asked for a retry: 1\n    passed: 1" in printed


def test_a_checklist_is_counted_for_the_run_that_ran_out_of_turns():
    done, left = {"step": "a", "status": "done"}, {"step": "b", "status": "pending"}

    def kept(minute: int, run_id: str, *checklist: dict[str, str]) -> Told:
        return _told(minute, "plan_updated", run_id=run_id, steps=list(checklist))

    def ran(*runs: tuple[str, str]) -> Stop:
        return stopped("max_turns", False, 10, runs=[{"id": run_id, "end_reason": end} for run_id, end in runs])

    beside = [kept(5, "r-1", done, left), kept(6, "r-2", done), kept(7, "r-3", done), kept(12, "r-1", left)]
    out, crashed = ("r-1", "max_turns"), ("r-2", "error")
    assert compare._mostly_done(Story([], [], beside), ran(out, crashed)) == compare.HALF, "the run beside it did more"
    assert compare._mostly_done(Story([], [], beside), ran(("r-3", ""))) == compare.MOST, "the only run it can be"
    assert compare._mostly_done(Story([], [], beside), ran(("r-9", "max_turns"))) == compare.NO_LIST
    assert compare._mostly_done(Story([], [], beside), ran(crashed, ("r-3", ""))) == compare.NO_RUN
    assert compare._mostly_done(Story([], [], beside), ran()) == compare.NO_RUN, "only an event told this stop"


def test_only_a_start_after_the_stop_that_stands_is_shown_beside_it():
    first, second = stopped("max_turns", False), stopped("max_turns", False, 30)
    start = replace(_start(past.SAME), at=_at(5))
    assert compare._after([start], second) is None and compare._after([start], first) is start
    again = replace(start, at=_at(35))
    assert compare._after([start, again], first) is again


def _all(conn: psycopg.Connection) -> dict[str, list[Any]]:
    """Every row of every table a service keeps."""
    tables = conn.execute(
        "SELECT quote_ident(table_schema) || '.' || quote_ident(table_name) FROM information_schema.tables "
        "WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', 'information_schema')"
    ).fetchall()
    return {
        name: conn.execute(f"SELECT to_jsonb(t)::text FROM {name} t ORDER BY 1").fetchall()  # noqa: S608
        for (name,) in tables
    }


def test_the_command_prints_each_stopped_task_and_the_causes_and_writes_nothing(conn, monkeypatch):
    conn.execute("TRUNCATE tasks.task CASCADE")
    task_id, closed = _new(conn, words="w0"), _new(conn, words="w0")
    for each in (task_id, closed):
        store.set_status(conn, each, "running")
        _run(conn, each, 1, 2)
        store.set_status(conn, each, "failed", "it ran out", reason_kind="max_turns")
    starts.requeue(conn, closed, "retry", None, "pat")
    conn.execute("UPDATE tasks.stop SET was_offered = false WHERE task_id = %s", (closed,))
    store.set_status(conn, closed, "running")
    store.set_status(conn, closed, "closed", "merged")
    on_pull = _new(conn)
    store.set_status(conn, on_pull, "running")
    conn.execute("UPDATE tasks.task SET pr_url = %s WHERE id = %s", (PR, on_pull))
    store.set_status(conn, on_pull, "failed", "it ran out", reason_kind="max_turns")
    refused = _new(conn)
    store.set_status(conn, refused, "running")
    store.set_status(
        conn,
        refused,
        "failed",
        "ended ERROR (model_error): HTTP Gateway answered 502 (provider_auth_failed): null",
        reason_kind="model_error",
    )
    plan = [{"step": "a", "status": "done"}, {"step": "b", "status": "done"}, {"step": "c", "status": "pending"}]
    ran_out = [_run_of(conn, task_id), _run_of(conn, closed)]
    _asks_events(
        monkeypatch,
        _event(task_id, "plan_updated", -5, ran_out[0], steps=plan),
        _event(closed, "plan_updated", -5, ran_out[1], steps=[*plan, *plan[2:]]),
    )
    monkeypatch.setattr(compare, "_BATCH", 2)
    before = _all(conn)
    assert len(before["tasks.task"]) == 4 and len(before["tasks.stop"]) == 4
    ran = CliRunner().invoke(cli.main, ["stop-steps"], catch_exceptions=False)
    assert ran.exit_code == 0 and _all(conn) == before
    printed = ran.output
    assert "Stopped tasks: 3" in printed and closed not in printed
    assert f"{task_id}  failed  max_turns\n  today: " in printed and "it was not started since" in printed
    assert "max_turns, with no pull request: 1\n  a person asked for a retry, the first: 1. " in printed
    assert "    closed another way: 1\n    noted as not offered, and it closed another way: 1\n" in printed
    assert "refused the payer's own key or credit: 1\n  model_error: 1" in printed
    assert "Stops that ran out of turns with no pull request: 2" in printed
    assert "most of the run's own checklist was done: 1\n  half of it or less was done: 1" in printed


def _run_of(conn: psycopg.Connection, task_id: str) -> str:
    return conn.execute("SELECT id FROM run_service.run WHERE task_id = %s", (task_id,)).fetchone()[0]


def _asks_events(monkeypatch: pytest.MonkeyPatch, *told: dict[str, Any]) -> _Events:
    """The event service that the command reads."""
    events = _Events(*told)
    read = events.read
    events.read = lambda *args, **filters: read(*args, **{"task_id": "", **filters})
    events.emit = _no_event
    monkeypatch.setattr(clients, "events", lambda source="": events)
    return events


def test_a_task_that_moves_while_the_command_reads_hides_no_other(conn, monkeypatch):
    conn.execute("TRUNCATE tasks.task CASCADE")
    tasks = [_new(conn) for _ in range(4)]
    for task_id in tasks:
        store.set_status(conn, task_id, "running")
        store.set_status(conn, task_id, "failed", "it ran out", reason_kind="max_turns")
    monkeypatch.setattr(compare, "_BATCH", 2)
    history, read = stops.history, []

    def moves(*args: Any, **kwargs: Any) -> Any:
        read.append(list(args[2]))
        if len(read) == 1:
            starts.requeue(conn, read[0][0], "retry", None, "pat")
        return history(*args, **kwargs)

    monkeypatch.setattr(stops, "history", moves)
    found = compare.read(conn, _asks_events(monkeypatch))
    assert sorted(each for batch in read for each in batch) == sorted(tasks) and len(read) == 2
    assert {each.task_id for each in found.tasks} == set(tasks) - {read[0][0]}, "that one is stopped no more"


def test_a_task_that_stops_again_while_the_command_reads_is_not_compared(conn, monkeypatch):
    conn.execute("TRUNCATE tasks.task CASCADE")
    task_id = _new(conn)
    store.set_status(conn, task_id, "running")
    store.set_status(conn, task_id, "failed", "it ran out", reason_kind="max_turns")
    events, today = _asks_events(monkeypatch), facts.today
    assert [each.task_id for each in compare.read(conn, events).tasks] == [task_id]

    def moves(rows: Any) -> Any:
        found = today(rows)
        store.set_status(conn, task_id, "canceled", "stopped by hand")
        return found

    monkeypatch.setattr(facts, "today", moves)
    assert compare.read(conn, events).tasks == [], "its steps would be of two stops"


def test_a_read_that_would_write_fails_and_writes_nothing(conn, monkeypatch):
    from meta_harness.run_service import routing

    conn.execute("TRUNCATE tasks.task CASCADE")
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    conn.execute("DELETE FROM config.active WHERE kind = 'ai_models'")
    _asks_events(monkeypatch)
    monkeypatch.setattr(compare, "lines", lambda report: iter([str(routing.tier_names())]))
    before = _all(conn)
    ran = CliRunner().invoke(cli.main, ["stop-steps"])
    assert isinstance(ran.exception, psycopg.errors.ReadOnlySqlTransaction) and _all(conn) == before


def test_what_a_task_waits_for_is_counted_and_never_named():
    waits = Next(None, "needs_change", "change_not_merged", "holds", "needs_change", waits_for=("o/r#7", "g-secret"))
    [said] = [line for line in compare._said(waits) if "waits" in line]
    assert said == "waits for other work (2)"


def _no_event(*_: Any, **__: Any) -> None:
    raise AssertionError("the command tells the services of nothing")


@pytest.mark.parametrize(
    ("reason", "refused"),
    (
        ("the provider answered 402", True),
        ("HTTP Gateway answered 502 (provider_auth_failed): null", True),
        ("Anthropic answered 401: null", True),
        ("insufficient_quota: add credit", True),
        ("OpenAI says to check your plan and billing details", True),
        ("HTTP Gateway answered 402 (run_grant_spend_limit): null", False),
        ("HTTP Gateway answered 403 (model_denied): the policy names no such model", False),
        ("the harness answered 401: no such run", False),
        ("GitHub POST /repos/o/r/git/refs answered 403: Resource not accessible by integration", False),
        ("the test of the billing page failed", False),
        ("the provider answered 529", False),
    ),
)
def test_only_a_model_providers_refusal_counts_as_one_of_the_payers_key(reason: str, refused: bool):
    assert failures.from_words(reason).refused_key is refused
