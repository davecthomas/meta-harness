"""`mh stop-steps`: what the table of a stopped task's steps offers beside today's rules, and how the past starts that
it would have refused ended (stop_steps/past.py, stop_steps/compare.py)."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from click.testing import CliRunner

from meta_harness import cli, clients, outside
from meta_harness.stop_steps import compare, past, steps, stops, table
from meta_harness.stop_steps.compare import Report, Tally
from meta_harness.stop_steps.decide import Next
from meta_harness.stop_steps.past import Seen, Start
from meta_harness.stop_steps.stops import Stop, Story, Told
from meta_harness.supervisor import failures
from meta_harness.tasks import store
from meta_harness.work import Work

from .cases import AT, PR
from .cases import stopped as _stopped
from .test_stops import _event, _Events, _new, _run, migrated  # noqa: F401

pytestmark = pytest.mark.db

ROW = {"id": "t-1", "status": "closed", "goal_id": "g-1", "repo": "o/r", "task_type": "bug", "words": "w0"}


@pytest.fixture(autouse=True)
def asked_by_the_deployment(monkeypatch):
    from meta_harness.run_service import routing

    monkeypatch.setattr(routing, "runs_on", lambda tier, email: True)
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


def _starts(*known: Stop, told: tuple[Told, ...] = (), seen: Seen | None = None, **row: Any) -> list[Start]:
    costs = [(_at(8), Decimal("1.25")), (_at(28), Decimal("2.50"))]
    return past.starts(ROW | row, Story(list(known), [], list(told)), costs, seen or Seen())


# What the record decides.


def test_a_retry_of_work_too_big_was_refused_and_its_cost_is_counted():
    first, second = _answered(0, "max_turns", steps.RUN_FROM_START), stopped("max_turns", False, 10)
    [start] = _starts(first, second)
    assert (start.offered, start.ended, start.usd) == (False, past.SAME, Decimal("1.25"))


def test_a_step_the_table_offers_was_not_refused_and_passed():
    routed = _told(-5, "task_routed", tier="standard")
    [start] = _starts(_answered(0, "max_turns", steps.STRONGER), told=(routed, _moved(20, "ready")))
    assert (start.offered, start.ended, start.usd) == (True, past.PASSED, Decimal("1.25"))


def test_muxxys_own_retries_are_offered_until_a_person_has_used_theirs():
    def again(minute: float, who: str = stops.MUXXY) -> Stop:
        return _answered(minute, "sandbox_broke", steps.RUN_AGAIN, who)

    own = [again(minute) for minute in (10, 20, 30)]
    assert len(own) == store.MAX_DRIVES
    found = _starts(again(0, "pat"), *own, again(40))
    assert [start.offered for start in found] == [True, False, False, False, False], "a person had tried it already"
    found = _starts(*own, again(40, "pat"))
    assert [start.offered for start in found] == [True] * 4, "the person had not used theirs"


def test_a_start_over_after_a_cancel_is_judged_by_the_stop_it_left_behind():
    # Read with this start on it, the stop would be one the task had got past already.
    parked = _answered(0, "fix_rounds_used", steps.START_OVER, has_pull=True, answered_at=_at(9))
    ended = {"answered_by": steps.START_OVER, "answered_who": "pat", "answered_at": _at(9)}
    canceled = Stop("t-1", _at(5), "canceled", id=2, ended_by="person", pr_url=PR, **ended)
    [start] = _starts(parked, canceled)
    assert start.stop.cause == "fix_rounds_used" and start.offered is True


def test_an_outage_is_judged_by_what_was_seen_of_the_system_then():
    stop = _answered(0, "GatewayUnavailable", steps.RUN_AGAIN)

    def seen(*observed: tuple[float, bool]) -> Seen:
        return Seen([outside.Seen("model_gateway", _at(minute).timestamp(), ok) for minute, ok in observed])

    down = [(-4, False), (-3, False), (-2, False), (-1, False), (0, False)]
    assert [start.offered for start in _starts(stop, seen=seen(*down))] == [False]
    assert [start.offered for start in _starts(stop, seen=seen(*down, (3, True)))] == [True]
    [start] = _starts(stop)
    assert (start.offered, start.lacks) == (None, ("systems",)), "nothing was seen of it"


def test_a_stronger_model_is_refused_once_the_strongest_ran_and_undecided_when_no_record_names_the_tier():
    stop = _answered(0, "max_turns", steps.STRONGER)
    [start] = _starts(stop, told=(_told(-5, "task_routed", tier="complex"),))
    assert (start.offered, start.lacks) == (False, ())
    [start] = _starts(stop)
    assert (start.offered, start.lacks) == (None, ("tier",))


# What it does not.


def test_a_retry_after_a_wrong_setting_is_refused_since_it_says_nothing_of_the_setting():
    [start] = _starts(_answered(0, "HarnessConfigError", steps.RUN_AGAIN))
    assert (start.offered, start.lacks) == (False, ())
    fixed = _answered(0, "HarnessConfigError", steps.RUN_AGAIN, fixed_at=_at(3))
    assert [start.offered for start in _starts(fixed)] == [True], "a sysadmin had said that it was"
    later = _answered(0, "HarnessConfigError", steps.RUN_AGAIN, fixed_at=_at(9))
    assert [start.offered for start in _starts(later)] == [False], "and here only after the start"


# The readings that only the words of a failure give.
_SAID = {
    "github_connection": "run 1 ended for good: run_harness failed (CodeHostError): GitHub no longer accepts your connection. Connect GitHub "
    "again in Settings, then retry",
    table.UNREAD: "run 1 ended for good: something nobody has seen",
}


@pytest.mark.parametrize(
    "reading, lacks",
    (
        ("NoModelKey", ("key",)),
        ("github_connection", ("github",)),
        ("NotAMuxxyDev", ("dev",)),
        ("DiskLimit", ("disk",)),
        ("needs_work", ("change",)),
        ("RepoNotInstalled", ("app",)),
        (table.UNREAD, ("model",)),
    ),
)
def test_a_start_that_depends_on_what_no_record_keeps_is_undecided_and_says_what_it_lacks(reading, lacks):
    said = _SAID.get(reading)
    record = {"cause": None, "reason_kind": None, "reason": said} if said else {}
    [start] = _starts(_answered(0, reading, steps.RUN_AGAIN, **record))
    assert start.stop.reads_as == reading
    assert (start.offered, start.lacks) == (None, lacks)


def test_the_words_of_the_issue_decide_a_retry_of_work_too_big():
    def offered(then: str | None, now: str | None) -> tuple[bool | None, tuple[str, ...]]:
        [start] = _starts(_answered(0, "max_turns", steps.RUN_FROM_START, words=then), words=now)
        return start.offered, start.lacks

    assert offered("w0", "w0") == (False, ()) and offered("w0", "w1") == (True, ())
    assert offered(None, "w1") == (None, ("words",)) and offered("w0", None) == (None, ("words",))


def test_a_fact_that_changes_nothing_leaves_the_start_decided():
    # Whatever the words, a retry is no answer for a task out of money, and its tier says nothing about it.
    [start] = _starts(_answered(0, "spend_limit_used", steps.STRONGER, words=None, runs=[]), words=None)
    assert (start.offered, start.lacks) == (False, ())


# How a start ended.


def test_how_a_start_ended_is_the_first_thing_that_came_after_it():
    stop = _answered(0, "max_turns", steps.STRONGER)
    canceled = Stop("t-1", _at(10), "canceled", id=2)
    ends = {
        "same": _starts(stop, stopped("max_turns", False, 10)),
        "other": _starts(stop, stopped("NoModelKey", False, 10)),
        "canceled": _starts(stop, canceled, told=(_moved(20, "ready"),)),
        "passed": _starts(stop, canceled, told=(_moved(7, "ready"),)),
        "going": _starts(stop, status="running"),
    }
    assert {name: start.ended for name, [start] in ends.items()} == {name: name for name in ends}


def test_a_run_whose_cost_no_record_says_leaves_the_cost_unknown():
    stop = _answered(0, "max_turns", steps.RUN_AGAIN)
    [start] = past.starts(ROW, Story([stop], [], []), [(_at(8), Decimal(1)), (_at(9), None)], Seen())
    assert start.usd is None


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


def test_a_retry_told_by_an_event_is_one_on_a_stronger_model_when_its_run_was_routed_higher():
    stop = replace(_answered(0, "max_turns", steps.RUN_FROM_START), id=None, runs=[], words="w0")
    routes = (_told(-5, "task_routed", tier="standard"), _told(6, "task_routed", tier="complex"))
    [start] = _starts(stop, told=routes)
    assert (start.step, start.offered) == (steps.STRONGER, True)
    [start] = _starts(stop, told=(routes[0], _told(6, "task_routed", tier="standard")))
    assert (start.step, start.offered) == (steps.RUN_FROM_START, False)


# What is counted, and the command.


def _start(ended: str, offered: bool | None, usd: str | None = "2", **fields: Any) -> Start:
    amount = None if usd is None else Decimal(usd)
    return Start(stopped("max_turns", False), steps.RUN_AGAIN, "pat", AT, ended, amount, offered, **fields)


def test_undecided_starts_are_counted_apart_and_never_as_agreeing():
    tally = Tally()
    for start in (
        _start(past.SAME, False),
        _start(past.SAME, False, None),
        _start(past.PASSED, False),
        _start(past.PASSED, True, was_offered=True),
        _start(past.OTHER, None, lacks=("words",), was_offered=False),
    ):
        tally.add(start)
    printed = "\n".join(compare.lines(Report([], {"max_turns": tally}, Counter(), Counter())))
    assert "max_turns: 5 starts\n  the table refuses 3 of 4\n" in printed
    assert "refused, and it stopped the same way: 2, which cost $2.00. The cost of 1 is not known" in printed
    assert "refused, and it passed: 1" in printed
    assert "the records do not decide 1. They lack: the issue's words" in printed
    assert "recorded as offered, and it passed: 1" in printed
    assert "recorded as not offered, and it stopped on something else: 1" in printed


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
    start = Start(first, steps.RUN_AGAIN, "pat", _at(5), past.SAME, None, None)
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
    store.requeue(conn, closed, "retry", None, "pat", was_offered=False)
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
    assert "max_turns: 1 start\n  the table refuses 1 of 1\n  refused, and it passed: 1" in printed
    assert "recorded as not offered, and it passed: 1" in printed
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
            store.requeue(conn, read[0][0], "retry", None, "pat")
        return history(*args, **kwargs)

    monkeypatch.setattr(stops, "history", moves)
    found = compare.read(conn, _asks_events(monkeypatch))
    assert sorted(each for batch in read for each in batch) == sorted(tasks) and len(read) == 2
    assert {each.task_id for each in found.tasks} == set(tasks) - {read[0][0]}, "that one is stopped no more"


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
