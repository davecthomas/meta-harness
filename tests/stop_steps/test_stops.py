"""Each time a task stops is one row of tasks.stop, written with the status it goes with (stop_steps/stops.py)."""

import ast
import logging
import re
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
import starts
from psycopg.types.json import Jsonb

from meta_harness import db, migrations
from meta_harness.run_service import base_activities
from meta_harness.stop_steps import stops
from meta_harness.stop_steps.checked import NotOffered
from meta_harness.stop_steps.stops import Commits, Ended, Stop
from meta_harness.supervisor import pulls
from meta_harness.tasks import health_impact, store

pytestmark = pytest.mark.db

PR = "https://github.com/o/r/pull/7"
NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
def migrated(conn: psycopg.Connection) -> None:
    migrations.apply(conn)


def _new(conn: psycopg.Connection, **fields: Any) -> str:
    """A queued task, and its id."""
    ref = f"ref-{uuid.uuid4().hex[:10]}"
    task = store.NewTask(
        external_ref=ref,
        repo="o/r",
        task_type="bug",
        priority=2,
        title="Fix the thing",
        description="It is broken.",
        acceptance_checks=["make test"],
        **fields,
    )
    return store.create(conn, "planner", task, internal=True)[0]["id"]


def _running(conn: psycopg.Connection, **fields: Any) -> str:
    task_id = _new(conn, **fields)
    store.set_status(conn, task_id, "running")
    return task_id


def _failed(conn: psycopg.Connection, kind: str = "max_turns", **fields: Any) -> str:
    task_id = _running(conn, **fields)
    store.set_status(conn, task_id, "failed", "run 1 stopped at 81 turns", reason_kind=kind, reason_facts={"run": 1})
    return task_id


def _broke(conn: psycopg.Connection) -> str:
    """A task that a broken sandbox stopped, so a retry goes on from its run's work."""
    return _failed(conn, "sandbox_broke")


def _starting_over(conn: psycopg.Connection) -> str:
    """A task that was started over and failed before its run opened the new pull request."""
    task_id = _waiting(conn)
    starts.requeue(conn, task_id, "restart", None, "pat")
    store.set_status(conn, task_id, "running")
    store.set_status(conn, task_id, "failed", "the sandbox broke", reason_kind="sandbox_broke")
    return task_id


def _by_old_code(conn: psycopg.Connection, task_id: str, status: str, kind: str | None = None) -> None:
    """Moves the task as code from before the table does while a deploy runs both: with no stop, and no answer."""
    conn.execute(
        "UPDATE tasks.task SET status = %s, status_reason = %s, reason_kind = %s, reason_facts = NULL, "
        "status_changed_at = now() WHERE id = %s",
        (status, f"it met {kind}", kind, task_id),
    )


def _waiting(conn: psycopg.Connection) -> str:
    """A task left at its pull request with its findings not fixed."""
    task_id = _running(conn)
    store.set_status(conn, task_id, "running", pr_url=PR, head_sha="opened")
    store.set_status(
        conn,
        task_id,
        "review_unresolved",
        "its fix rounds are used up",
        reason_kind="fix_rounds_used",
        pull=Commits("head", "work"),
    )
    return task_id


def _run(conn: psycopg.Connection, task_id: str, began: float, ended: float, **columns: Any) -> str:
    """A run of the task's that began and ended this many minutes from now."""
    values: dict[str, Any] = {
        "id": f"r-{uuid.uuid4().hex[:10]}",
        "task_id": task_id,
        "attempt_no": conn.execute(
            "SELECT count(*) + 1 FROM run_service.run WHERE task_id = %s", (task_id,)
        ).fetchone()[0],
        "route_tier": "standard",
        "candidate": "p/m",
        "harness_profile": "p",
        "model": "m",
        "decision": "final",
        "detail": "",
        "turns": 81,
        "spent_usd": Decimal("1.50"),
        "started_at": NOW + timedelta(minutes=began),
        "stopped_at": NOW + timedelta(minutes=ended),
        "ended_at": NOW + timedelta(minutes=ended),
        "base_sha": "base",
        "limits": Jsonb({"turns": 80, "minutes": 60, "usd": "3", "disk_gb": 10}),
        **columns,
    }
    names = ", ".join(values)
    slots = ", ".join(["%s"] * len(values))
    conn.execute(f"INSERT INTO run_service.run ({names}) VALUES ({slots})", list(values.values()))  # type: ignore[arg-type]
    return values["id"]


def _stops(conn: psycopg.Connection, task_id: str) -> list[Stop]:
    return stops.saved(conn, [task_id]).get(task_id, [])


# Each move to a stopped status writes one row.


def test_a_failure_writes_its_stop_with_why_and_the_words_it_ran_from(conn):
    task_id = _failed(conn, words="w0")

    [stop] = _stops(conn, task_id)
    assert (stop.status, stop.cause, stop.reason_kind, stop.reason_facts, stop.reason, stop.words) == (
        "failed",
        "max_turns",
        "max_turns",
        {"run": 1},
        "run 1 stopped at 81 turns",
        "w0",
    )
    task = conn.execute("SELECT status_changed_at FROM tasks.task WHERE id = %s", (task_id,)).fetchone()
    assert stop.at == task[0], "the stop is of the moment the task stopped"
    assert stop.reads_as == "max_turns", "the row of the table it falls in"
    assert (stop.ended_by, stop.answered_at, stop.was_offered, stop.pr_url, stop.work_sha) == (None,) * 5


def test_a_task_left_at_its_pull_request_says_where_that_stands(conn):
    [stop] = _stops(conn, _waiting(conn))
    assert (stop.status, stop.pr_url, stop.head_sha, stop.work_sha) == ("review_unresolved", PR, "head", "work")


def _stands(conn: psycopg.Connection, task_id: str) -> list[tuple[str | None, str | None]]:
    return [(stop.head_sha, stop.work_sha) for stop in _stops(conn, task_id)]


def test_a_cancel_says_where_the_pull_request_stood_at_the_last_status_whatever_that_was(conn):
    task_id = _waiting(conn)
    starts.requeue(conn, task_id, "review", None, "pat")
    store.set_status(conn, task_id, "running")
    # Its fix was pushed, a clean review passed it, and it waits for a person to merge it. No stop is written.
    store.set_status(conn, task_id, "ready", "a person merges it", pull=Commits("head2", "work2"))
    store.request_cancel(conn, task_id, "it was cleared", ended=Ended("person", "pat"))
    assert _stands(conn, task_id) == [("head", "work"), ("head2", "work2")]


def test_a_pull_request_that_has_just_opened_stands_at_its_first_commit(conn):
    task_id = _running(conn)
    store.set_status(conn, task_id, "running", pr_url=PR, head_sha="opened")
    store.set_status(conn, task_id, "review_unresolved", "a workflow from before it said")
    assert _stands(conn, task_id) == [("opened", "opened")]


def test_a_stop_says_nothing_of_the_pull_request_that_the_work_left(conn):
    # Started over: the row still names the old one, and the run that failed had opened none.
    over = _starting_over(conn)
    assert [(stop.pr_url, stop.head_sha) for stop in _stops(conn, over)] == [(PR, "head"), (None, None)]

    # Opened again as another one, by a writer that says no commit: the old one's are not its.
    another = _waiting(conn)
    starts.requeue(conn, another, "review", None, "pat")
    store.set_status(conn, another, "running", pr_url=PR + "1")
    store.request_cancel(conn, another, "stop")
    store.set_status(conn, another, "canceled", "the task was canceled", reason_kind="run_canceled")
    assert _stops(conn, another)[-1].pr_url == PR + "1" and _stands(conn, another)[-1] == (None, None)


def test_a_repeated_status_adds_no_stop_and_puts_its_new_reason_on_the_one_the_task_is_in(conn):
    task_id = _waiting(conn)
    [before] = _stops(conn, task_id)
    store.set_status(conn, task_id, "review_unresolved", "a person asked for a change", reason_kind="sent_back")

    [after] = _stops(conn, task_id)
    assert (after.id, after.at, after.work_sha) == (before.id, before.at, "work")
    assert (after.reason_kind, after.reason) == ("sent_back", "a person asked for a change")
    assert after.error_key != before.error_key, "the key names the error the stop has now"


@pytest.mark.parametrize("status", ("ready", "closed", "queued"))
def test_a_move_to_any_other_status_writes_no_stop(conn, status):
    task_id = _running(conn)
    store.set_status(conn, task_id, status, "done with it")
    assert _stops(conn, task_id) == []


def test_a_task_with_no_workflow_left_records_the_stop_that_ends_its_wait(conn):
    gone = "its workflow is gone"
    asked, switched, spent = _running(conn), _running(conn), _running(conn)
    store.request_cancel(conn, asked, "stop", ended=Ended("person", "pat"))
    store.recover(conn, asked, gone, Decimal(0))
    assert store.mark_stopped_by_switch(conn, switched, 0)
    store.recover(conn, switched, gone, Decimal(0))
    conn.execute("UPDATE tasks.task SET recoveries = %s WHERE id = %s", (store.MAX_RECOVERIES, spent))
    store.recover(conn, spent, gone, Decimal(0))
    back = _running(conn)
    store.recover(conn, back, gone, Decimal(0))

    found = {task_id: [(stop.status, stop.ended_by) for stop in _stops(conn, task_id)] for task_id in (asked, switched)}
    assert found == {asked: [("canceled", "person")], switched: [("canceled", "switch")]}
    assert [stop.status for stop in _stops(conn, spent)] == ["failed"]
    assert _stops(conn, back) == [], "it went back to the queue, so it did not stop"


# What ended a canceled task.


def test_a_cancel_says_who_and_why(conn):
    by_person, by_goal, by_muxxy = _new(conn), _new(conn), _new(conn)
    store.request_cancel(conn, by_person, "stop", ended=Ended("person", "pat"))
    store.request_cancel(conn, by_goal, "its goal was canceled", "canceled")
    store.request_cancel(conn, by_muxxy, "another review started first")
    assert [
        (stop.ended_by, stop.ended_who) for task in (by_person, by_goal, by_muxxy) for stop in _stops(conn, task)
    ] == [
        ("person", "pat"),
        ("goal", None),
        ("muxxy", None),
    ]
    assert all(stop.error_key is None for stop in _stops(conn, by_person)), "a cancel is no error"


def test_a_running_task_keeps_who_asked_until_its_run_has_ended(conn):
    task_id = _running(conn)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    assert _stops(conn, task_id) == [], "its run has not ended"
    store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")

    [stop] = _stops(conn, task_id)
    assert (stop.ended_by, stop.ended_who, stop.reason_kind) == ("person", "pat", "run_canceled")


def test_the_first_to_ask_is_kept_and_a_person_takes_the_place_of_muxxy_and_a_goal(conn):
    def asked(*asks: Ended) -> tuple[str | None, str | None]:
        task_id = _running(conn)
        for ended in asks:
            store.request_cancel(conn, task_id, "stop", ended=ended)
        store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
        [stop] = _stops(conn, task_id)
        return stop.ended_by, stop.ended_who

    pat, sam, goal, closed = Ended("person", "pat"), Ended("person", "sam"), Ended("goal"), Ended("issue_closed")
    assert asked(pat, sam) == ("person", "pat") and asked(pat, goal) == ("person", "pat")
    assert asked(goal, pat) == ("person", "pat") and asked(closed, goal) == ("issue_closed", None)


def test_a_cancel_nobody_asks_for_any_more_names_nobody_at_the_next_one(conn):
    task_id = _running(conn)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
    starts.requeue(conn, task_id, "retry", None, "pat")
    store.set_status(conn, task_id, "running")
    store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
    assert [stop.ended_by for stop in _stops(conn, task_id)] == ["person", "muxxy"]


def test_the_switch_is_named_whether_it_is_marked_before_or_after_the_run_ended(conn):
    before, after = _running(conn), _running(conn)
    assert store.mark_stopped_by_switch(conn, before, 0)
    for task_id in (before, after):
        store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
    assert [stop.ended_by for stop in _stops(conn, after)] == ["muxxy"]
    assert store.mark_stopped_by_switch(conn, after, 0)
    assert [stop.ended_by for task_id in (before, after) for stop in _stops(conn, task_id)] == ["switch", "switch"]


def test_a_late_report_of_the_switch_takes_no_persons_cancel_away(conn):
    recovered, ended = _running(conn), _running(conn)
    for task_id in (recovered, ended):
        store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    # Its workflow was gone: the recovery ends it and clears the request, before the scheduler's report comes.
    store.recover(conn, recovered, "its workflow is gone", Decimal(0))
    store.set_status(conn, ended, "canceled", "the task was canceled", ended=Ended("person", "pat"))
    conn.execute("UPDATE tasks.task SET cancel_requested = false, cancel_by = NULL WHERE id = %s", (ended,))

    assert not store.mark_stopped_by_switch(conn, recovered, 0), "its row says who asked"
    assert not store.mark_stopped_by_switch(conn, ended, 0), "and its stop does when the row does not"
    for task_id in (recovered, ended):
        stops.switched(conn, task_id)
        assert [(stop.ended_by, stop.ended_who) for stop in _stops(conn, task_id)] == [("person", "pat")]
    marked = conn.execute(
        "SELECT count(*) FROM tasks.task WHERE id = ANY(%s) AND stopped_by_switch", ([recovered, ended],)
    ).fetchone()
    assert marked == (0,)


@pytest.mark.parametrize(
    "why",
    ({"reason_kind": "pull_closed_outside"}, {"reason_kind": "pull_closed_before"}, {"reason": pulls.CLOSED_REASON}),
)
def test_a_pull_request_somebody_closed_ended_the_task_whoever_had_asked_for_a_cancel(conn, why):
    task_id = _running(conn)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, task_id, "canceled", **{"reason": "it was closed", **why})
    assert [stop.ended_by for stop in _stops(conn, task_id)] == ["pull_request"]


# What answered it.


def _answers(conn: psycopg.Connection, task_id: str) -> list[tuple[str | None, str | None]]:
    return [(stop.answered_by, stop.answered_who) for stop in _stops(conn, task_id)]


@pytest.mark.parametrize(
    ("make", "start", "step", "who"),
    [
        (_broke, lambda c, t: starts.requeue(c, t, "retry", None, "pat"), "run_again", "pat"),
        # The work's own failure: its retry starts from the base again, whatever it was called.
        (_failed, lambda c, t: starts.requeue(c, t, "retry", None, "pat"), "run_from_start", "pat"),
        (_failed, lambda c, t: starts.requeue(c, t, "retry", None, "pat", "high"), "stronger", "pat"),
        (_waiting, lambda c, t: starts.requeue(c, t, "retry", None, "pat"), "review_again", "pat"),
        (_waiting, lambda c, t: starts.requeue(c, t, "retry", None, "pat", "high"), "fix_stronger", "pat"),
        (_waiting, lambda c, t: starts.requeue(c, t, "merge", None, "pat"), "merge", "pat"),
        (_waiting, lambda c, t: starts.requeue(c, t, "restart", None, "pat"), "start_over", "pat"),
        (_waiting, lambda c, t: starts.drive(c, t, "merge", "it is ready", Decimal(0)), "merge", "muxxy"),
        (
            _waiting,
            lambda c, t: starts.drive(c, t, "review", "again", Decimal(0), complexity="high"),
            "fix_stronger",
            "muxxy",
        ),
        (_broke, lambda c, t: starts.drive(c, t, "retry", "it passed", Decimal(0)), "run_again", "muxxy"),
        (_failed, lambda c, t: starts.drive(c, t, "retry", "try once more", Decimal(0)), "run_from_start", "muxxy"),
    ],
)
def test_what_starts_a_task_again_answers_its_stop(
    conn: psycopg.Connection,
    make: Callable[[psycopg.Connection], str],
    start: Callable[[psycopg.Connection, str], Any],
    step: str,
    who: str,
) -> None:
    task_id = make(conn)
    start(conn, task_id)
    assert _answers(conn, task_id) == [(step, who)]
    assert _stops(conn, task_id)[0].answered_at is not None


@pytest.mark.parametrize(
    "start",
    [
        lambda c, t: starts.requeue(c, t, "retry", None, "pat"),
        lambda c, t: starts.drive(c, t, "retry", "it passed", Decimal(0)),
        lambda c, t: store.renew_decided(c, t, _again(c, t), "planner"),
    ],
    ids=["requeue", "drive", "renew"],
)
def test_a_start_of_a_task_that_was_starting_over_starts_it_over(
    conn: psycopg.Connection, start: Callable[[psycopg.Connection, str], Any]
) -> None:
    task_id = _starting_over(conn)
    assert start(conn, task_id)
    resume = conn.execute("SELECT resume FROM tasks.task WHERE id = %s", (task_id,)).fetchone()
    assert resume == ("restart",) and [step for step, _ in _answers(conn, task_id)] == ["start_over"] * 2


def test_a_task_canceled_while_it_was_starting_over_still_starts_over(conn):
    task_id = _waiting(conn)
    starts.requeue(conn, task_id, "restart", None, "pat")
    store.set_status(conn, task_id, "running")
    store.request_cancel(conn, task_id, "stop")
    store.recover(conn, task_id, "its workflow is gone", Decimal(0))
    assert [stop.pr_url for stop in _stops(conn, task_id)] == [PR, None], "no run opened the new one"
    starts.requeue(conn, task_id, "retry", None, "pat")
    assert _answers(conn, task_id)[-1] == ("start_over", "pat")


def test_a_higher_spend_limit_is_what_answers_a_stop_and_the_same_limit_is_not(conn):
    more, same = _failed(conn, max_usd=Decimal(3)), _failed(conn, max_usd=Decimal(3))
    starts.requeue(conn, more, "retry", Decimal(5), "pat")
    starts.requeue(conn, same, "retry", Decimal(3), "pat")
    assert _answers(conn, more) == [("spend_more", "pat")] and _answers(conn, same) == [("run_from_start", "pat")]


def _again(conn: psycopg.Connection, task_id: str, **fields: Any) -> store.NewTask:
    ref = conn.execute("SELECT external_ref FROM tasks.task WHERE id = %s", (task_id,)).fetchone()
    return store.NewTask(
        external_ref=ref[0],
        repo="o/r",
        task_type="bug",
        priority=2,
        title="Fix it",
        description="As the issue is now.",
        acceptance_checks=["make test"],
        **fields,
    )


def test_a_task_made_over_from_its_issue_answers_its_stop_and_keeps_the_new_words(conn):
    muxxys, pats, waits = _failed(conn, words="w0"), _failed(conn, words="w0"), _waiting(conn)
    store.request_cancel(conn, waits, "stop")
    assert store.renew_decided(conn, muxxys, _again(conn, muxxys, words="w1"), "planner")
    assert store.renew_decided(conn, pats, _again(conn, pats, words="w1"), "planner", person="pat")
    assert store.renew_decided(conn, waits, _again(conn, waits), "planner")
    assert _answers(conn, muxxys) == [("run_from_start", "muxxy")] and _answers(conn, pats) == [
        ("run_from_start", "pat")
    ]
    assert _answers(conn, waits) == [("review_again", "muxxy")] * 2, "a start answers the cancel and the stop before it"
    assert conn.execute("SELECT words FROM tasks.task WHERE id = %s", (muxxys,)).fetchone()[0] == "w1"
    assert _stops(conn, muxxys)[0].words == "w0", "the stop keeps the words its run had"


def test_a_closed_task_made_over_leaves_the_stop_it_had_before_it_closed_behind(conn):
    task_id = _waiting(conn)
    store.set_status(conn, task_id, "closed", "its pull request merged")
    assert _answers(conn, task_id) == [(None, None)], "closing is no answer: nothing started it again"
    store.reopen(conn, task_id, _again(conn, task_id), "planner")
    store.request_cancel(conn, task_id, "stop")
    assert _answers(conn, task_id) == [("start_over", "muxxy"), (None, None)]
    assert stops.standing(_stops(conn, task_id)) is None


# What the runs it ended used, and were allowed.


def _since(conn: psycopg.Connection, task_id: str, minutes: float) -> None:
    """Sets when the task began to run, this many minutes from now."""
    conn.execute(
        "UPDATE tasks.task SET status_changed_at = %s WHERE id = %s", (NOW + timedelta(minutes=minutes), task_id)
    )


def test_a_stop_keeps_what_the_run_it_ended_used_and_was_allowed(conn):
    task_id = _running(conn)
    _since(conn, task_id, -60)
    _run(conn, task_id, -200, -100, turns=5)
    coding = _run(conn, task_id, -50, -30, turns=40)
    # It was recorded a while after its agent stopped, which is no time that it worked.
    recorded = NOW - timedelta(minutes=2)
    last = _run(conn, task_id, -20.5, -8, route_tier="strong", turns=152, end_reason="max_turns", ended_at=recorded)
    store.set_status(conn, task_id, "failed", "run 2 stopped at 152 turns", reason_kind="max_turns")

    [stop] = _stops(conn, task_id)
    assert stop.runs == [
        {
            "id": last,
            "tier": "strong",
            "model": "m",
            "turns": 152,
            "minutes": 12.5,
            "usd": "1.500000",
            "base_sha": "base",
            "end_reason": "max_turns",
        }
    ], "the run before it did its work and stopped nothing"
    assert coding not in stop.limits
    assert stop.limits == {last: {"turns": 80, "minutes": 60, "usd": "3", "disk_gb": 10}}


def test_a_cancel_of_parallel_attempts_keeps_each_of_them(conn):
    task_id = _running(conn)
    _since(conn, task_id, -60)
    before = _run(conn, task_id, -50, -40)
    both = [_run(conn, task_id, -30, -20, model=f"m{n}") for n in (2, 3)]
    store.set_status(conn, task_id, "canceled", "stop", reason_kind="run_canceled")

    [stop] = _stops(conn, task_id)
    assert {run["id"] for run in stop.runs} == set(both) == set(stop.limits) and before not in stop.limits


def test_a_stop_ended_the_runs_its_failure_names(conn):
    # One of the attempts never got its grant, so nothing says when it began.
    attempts = _running(conn)
    _since(conn, attempts, -60)
    first = _run(conn, attempts, -30, -20, end_reason="max_turns")
    second = _run(conn, attempts, -30, -20, started_at=None, stopped_at=None, ended_on="GatewayUnavailable")
    facts = {"count": 2, "attempts": [1, 2]}
    for _ in ("the first report", "the same again"):
        store.set_status(conn, attempts, "failed", "none", reason_kind="no_attempt_finished", reason_facts=facts)
        [stop] = _stops(conn, attempts)
        assert [(run["id"], run["end_reason"]) for run in stop.runs] == [
            (first, "max_turns"),
            (second, "GatewayUnavailable"),
        ]
        assert (stop.cause, stop.reason_kind) == ("max_turns", "no_attempt_finished"), "what the attempts ended on"

    # A review of the base ran after the run that changed nothing, and found the work is not there.
    empty = _running(conn)
    _since(conn, empty, -60)
    coding = _run(conn, empty, -30, -20)
    _run(conn, empty, -10, -5, route_tier="review")
    store.set_status(conn, empty, "failed", "nothing", reason_kind="nothing_changed", reason_facts={"run": 1})
    assert [run["id"] for run in _stops(conn, empty)[0].runs] == [coding]


def test_a_shared_infrastructure_failure_blocks_parallel_work_even_without_a_link(conn: psycopg.Connection) -> None:
    task_id = _running(conn)
    _since(conn, task_id, -60)
    _run(conn, task_id, -30, -20, end_reason="harness_error")
    _run(conn, task_id, -30, -19, end_reason="harness_error")
    store.set_status(
        conn,
        task_id,
        "failed",
        "none",
        reason_kind="no_attempt_finished",
        reason_facts={"count": 2, "attempts": [1, 2]},
    )
    [stop] = _stops(conn, task_id)
    [block] = health_impact.current(conn, [task_id])
    assert block["cause"] == stop.cause == "harness_error" and block["stop_id"] is not None
    conn.execute("DELETE FROM tasks.health_impact WHERE task_id = %s", (task_id,))
    [unlinked] = [row for row in health_impact.current(conn, None) if row["task_id"] == task_id]
    assert unlinked["cause"] == "harness_error" and unlinked["failure_id"] is None


def test_older_parallel_attempts_are_the_last_that_many_and_share_a_cause(conn):
    """Their stop is from before it named them, and so are its runs, which do not say when they began."""
    task_id = _running(conn)
    before = {"turns": 81, "started_at": None, "stopped_at": None, "limits": None}
    _run(conn, task_id, -90, -80, end_reason="model_error", **before)
    both = [_run(conn, task_id, -30, -20 + n, end_reason="max_turns", **before) for n in range(2)]
    said = {"reason_kind": "no_attempt_finished", "reason_facts": {"count": 2}}
    store.set_status(conn, task_id, "failed", "none of the 2 attempts finished", **said)
    _unrecorded(conn, task_id)

    [stop] = stops.read(conn, _Events().read, [task_id])[task_id].stops
    assert ([run["id"] for run in stop.runs], stop.cause) == (both, "max_turns")

    # Canceled since, so that only an event tells of it.
    _by_old_code(conn, task_id, "canceled")
    log = _Events(_moved(task_id, -10, "running", "failed", reason="none of the 2 attempts finished", **said))
    failed, _ = stops.read(conn, log.read, [task_id])[task_id].stops
    assert failed.cause == "max_turns"


def test_a_stop_that_ended_no_run_names_none(conn):
    task_id = _failed(conn)
    conn.execute("UPDATE run_service.run SET ended_at = now() WHERE task_id = %s", (task_id,))
    waiting = _running(conn)
    _since(conn, waiting, -60)
    _run(conn, waiting, -50, -40)
    store.set_status(conn, waiting, "ready", "its pull request is ready")
    store.request_cancel(conn, waiting, "stop")
    assert [stop.runs for stop in _stops(conn, waiting)] == [[]], "its run ended before it waited"
    assert _stops(conn, task_id)[0].runs == []


# Two writers at once.


def _at_once(*writes: Callable[[psycopg.Connection], Any]) -> list[Any]:
    """Runs each write on a connection of its own, all let go together, and returns what each gave or raised."""
    found: list[Any] = [None] * len(writes)
    ready = threading.Barrier(len(writes))

    def one(n: int, write: Callable[[psycopg.Connection], Any]) -> None:
        with db.connect(autocommit=True) as conn:
            ready.wait(10)
            try:
                found[n] = write(conn)
            except Exception as err:  # noqa: BLE001 - what it raised is the answer
                found[n] = err

    threads = [threading.Thread(target=one, args=(n, write)) for n, write in enumerate(writes)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return found


@pytest.fixture(params=range(5))
def again(request: pytest.FixtureRequest) -> Iterator[int]:
    """The same race several times, since either writer may come first."""
    yield request.param


def test_a_cancel_and_a_failure_that_meet_lose_no_stop_and_write_none_twice(conn, again):
    task_id = _running(conn)
    canceled, failed = _at_once(
        lambda c: store.request_cancel(c, task_id, "stop", ended=Ended("person", "pat")),
        lambda c: store.set_status(c, task_id, "failed", "it broke", reason_kind="sandbox_broke"),
    )
    # Each gives the task and the status it was in before.
    assert failed[1] == "running" and canceled[1] in ("running", "failed"), (canceled, failed)
    status = conn.execute("SELECT status FROM tasks.task WHERE id = %s", (task_id,)).fetchone()[0]
    written = [stop.status for stop in _stops(conn, task_id)]
    # The cancel first: it flags the running task, which then fails. The failure first: the cancel ends a failed task.
    if canceled[1] == "running":
        assert (status, written) == ("failed", ["failed"])
    else:
        assert (status, written) == ("canceled", ["failed", "canceled"])


@pytest.mark.parametrize("old", (False, True), ids=("by this code", "by code from before the table"))
def test_a_cancel_that_waited_for_a_failure_comes_after_it(conn, old):
    # Each write is timed by when it began, and the cancel began first.
    task_id = _running(conn)
    with db.connect(autocommit=False) as waits:
        began = waits.execute("SELECT now()").fetchone()[0]
        store.set_status(conn, task_id, "failed", "it broke", reason_kind="sandbox_broke")
        if old:
            _by_old_code(waits, task_id, "canceled")
        else:
            store.request_cancel(waits, task_id, "stop")
        waits.commit()
    story = stops.read(conn, _Events().read, [task_id])[task_id]
    assert [stop.status for stop in story.stops] == ["failed", "canceled"], "read before anything saves it"
    pressed = stops.press(conn, task_id, "edit_issue")
    failed, canceled = _stops(conn, task_id)
    assert (failed.status, canceled.status) == ("failed", "canceled") and began < failed.at <= canceled.at
    assert pressed == canceled.id, "it is the stop the task is in"


def test_two_reports_of_one_failure_write_one_stop(conn, again):
    task_id = _running(conn)
    found = _at_once(*[lambda c: store.set_status(c, task_id, "failed", "it broke", reason_kind="sandbox_broke")] * 2)
    assert sorted(before for _, before in found) == ["failed", "running"], "both were taken, one as a repeat"
    assert [stop.status for stop in _stops(conn, task_id)] == ["failed"]


def test_two_starts_of_a_stopped_task_answer_its_stop_once(conn, again):
    task_id = _broke(conn)
    pats, muxxys = _at_once(
        lambda c: starts.requeue(c, task_id, "retry", None, "pat"),
        lambda c: starts.drive(c, task_id, "retry", "it passed", Decimal(0)),
    )
    [lost] = [found for found in (pats, muxxys) if isinstance(found, Exception)]
    queued = isinstance(lost, store.TaskError) and "queued" in str(lost)
    assert queued or isinstance(lost, NotOffered), "the other one had started it, before or after this one read it"
    assert conn.execute("SELECT retries FROM tasks.task WHERE id = %s", (task_id,)).fetchone() == (1,)
    assert _answers(conn, task_id) == [("run_again", "muxxy" if lost is pats else "pat")]


def test_one_of_two_splits_begun_at_once_wins(conn, again):
    task_id = _failed(conn)
    found = _at_once(*[lambda c: stops.start_split(c, task_id)] * 2)
    lost = [each for each in found if isinstance(each, stops.SplitUnderWay)]
    [won] = [each for each in found if not isinstance(each, Exception)]
    [stop] = _stops(conn, task_id)
    assert len(lost) == 1 and won == (stop.id, stop.splitting_id)


def test_two_presses_on_a_stop_nobody_recorded_write_its_row_once(conn, again):
    task_id = _running(conn)
    conn.execute("UPDATE tasks.task SET status = 'failed', status_changed_at = now() WHERE id = %s", (task_id,))
    pressed = _at_once(*[lambda c: stops.press(c, task_id, "edit_issue")] * 2)
    assert len(_stops(conn, task_id)) == 1 and pressed == [_stops(conn, task_id)[0].id] * 2


# What names an error.


def test_two_stops_on_one_error_share_a_key_whatever_task_run_and_path_they_name():
    def key(line: str, cause: str = "sandbox_broke") -> str | None:
        return stops.error_key(cause, line)

    one = key("run 3 of t-12ab at /work/t-12ab/repo stopped: disk full after 41 minutes at 4be1f00ddeadbeef")
    assert one == key("run 1 of t-99ff at /work/t-99ff/repo stopped: disk full after 7 minutes at 0123456789abcdef")
    assert one != key("run 3 of t-12ab stopped: no memory left")
    assert one != key(
        "run 3 of t-12ab at /work/t-12ab/repo stopped: disk full after 41 minutes at 4be1f00", "harness_error"
    )
    assert "someone" not in str(key("asked by someone@example.com to stop"))
    assert key("first line\nsecond line") == key("first line\nanother line"), "one line names it"
    assert stops.error_key(None, "") is None and stops.error_key("config", None) == "config"


# A task that stopped with no row: before the table, or under code from before it.


class _Events:
    """The event service: what each task's events say."""

    def __init__(self, *events: dict[str, Any]) -> None:
        self.events = [{"position": n, **event} for n, event in enumerate(events, 1)]

    def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict[str, Any]:
        types, tasks = filters["event_type"].split(","), filters["task_id"].split(",")
        found = [
            event
            for event in self.events
            if event["position"] > from_position and event["event_type"] in types and event["task_id"] in tasks
        ]
        return {"events": found[:limit]}


def _event(task_id: str, what: str, minutes: float, run_id: str | None = None, **payload: Any) -> dict[str, Any]:
    at = (NOW + timedelta(minutes=minutes)).isoformat()
    return {"event_type": what, "task_id": task_id, "run_id": run_id, "time_utc": at, "payload": payload}


def _unrecorded(conn: psycopg.Connection, task_id: str) -> None:
    conn.execute("DELETE FROM tasks.stop WHERE task_id = %s", (task_id,))


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


def test_a_task_that_stopped_before_the_table_has_its_stop_read_from_its_own_row(conn, caplog):
    task_id = _running(conn, words="w0")
    run = _run(conn, task_id, -20, -10, turns=None, started_at=None, stopped_at=None, base_sha=None, limits=None)
    store.set_status(conn, task_id, "failed", "run 1 stopped at 81 turns", reason_kind="max_turns")
    _unrecorded(conn, task_id)
    log = _Events(
        _event(task_id, "run_prompt", -20, run),
        _event(task_id, "run_guidance", -20, run, base="b4se"),
        *(_event(task_id, "turn_finished", -19 + n, run) for n in range(3)),
    )

    story = stops.read(conn, log.read, [task_id])[task_id]
    [stop] = story.stops
    assert (stop.id, stop.status, stop.cause, stop.reason, stop.words) == (
        None,
        "failed",
        "max_turns",
        "run 1 stopped at 81 turns",
        "w0",
    )
    assert [(ran["turns"], ran["minutes"], ran["base_sha"]) for ran in stop.runs] == [(3, 10.0, "b4se")]
    assert stops.standing(*story) == stop
    assert _stops(conn, task_id) == [] and _errors(caplog) == [], "reading saves nothing, and an old task is no error"

    # The first press writes its row, from a run's record that lacks what its events say.
    pressed = stops.press(conn, task_id, "edit_issue")
    [kept] = stops.read(conn, log.read, [task_id])[task_id].stops
    assert (kept.id, kept.runs) == (pressed, stop.runs)


def test_an_older_run_that_ended_by_itself_worked_as_long_as_its_last_event_says(conn):
    # It was recorded an hour after it ended, once the parallel attempt beside it had.
    task_id = _running(conn)
    run = _run(conn, task_id, -90, -10, turns=None, started_at=None, stopped_at=None, base_sha=None, limits=None)
    store.set_status(conn, task_id, "failed", "run 1 stopped at 81 turns", reason_kind="max_turns")
    _unrecorded(conn, task_id)
    log = _Events(
        _event(task_id, "run_prompt", -90, run), _event(task_id, "run_finished", -70, run, elapsed_ms=5 * 60_000)
    )

    [stop] = stops.read(conn, log.read, [task_id])[task_id].stops

    assert [ran["minutes"] for ran in stop.runs] == [5.0]


def test_a_run_that_has_its_limits_is_not_asked_about_again(conn):
    # A run of a repo with nothing to clone has no base commit, and one that was stopped may have no turns.
    task_id = _running(conn)
    _since(conn, task_id, -60)
    _run(conn, task_id, -20, -10, turns=None, base_sha=None)
    store.set_status(conn, task_id, "failed", "it broke", reason_kind="sandbox_broke")

    def read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("no event says more of it")

    [stop] = stops.read(conn, read, [task_id])[task_id].stops
    assert [(run["turns"], run["base_sha"]) for run in stop.runs] == [(None, None)]


def test_a_canceled_task_from_before_the_table_has_the_stop_before_it_from_its_events(conn):
    task_id = _failed(conn)
    store.request_cancel(conn, task_id, "stop")
    _unrecorded(conn, task_id)
    said = {"reason": "run 1 stopped at 81 turns", "reason_kind": "max_turns", "reason_facts": {"run": 1}}
    log = _Events(
        _event(task_id, "task_status_changed", -90, **{"from": "running", "to": "failed"}, reason="an earlier one"),
        _event(task_id, "task_status_changed", -30, **{"from": "running", "to": "failed"}, **said),
        _event(task_id, "task_status_changed", -5, **{"from": "failed", "to": "canceled"}, reason="stop"),
    )

    story = stops.read(conn, log.read, [task_id])[task_id]
    assert [(stop.status, stop.cause) for stop in story.stops] == [("failed", "max_turns"), ("canceled", None)]
    found = stops.standing(*story)
    assert found is not None and found.cause == "max_turns"


def _moved(task_id: str, minutes: float, was: str, to: str, **said: Any) -> dict[str, Any]:
    return _event(task_id, "task_status_changed", minutes, **{"from": was, "to": to}, **said)


def test_the_event_of_a_failure_that_has_its_row_is_no_second_failure(conn):
    # An event is told a moment after its row was written, by a clock that may be ahead of the database's.
    task_id = _failed(conn)
    store.request_cancel(conn, task_id, "stop")
    log = _Events(
        _moved(task_id, 0.01, "queued", "running"),
        _moved(task_id, 0.02, "running", "failed", reason="told late", reason_kind="max_turns"),
    )
    story = stops.read(conn, log.read, [task_id])[task_id]
    assert [stop.status for stop in story.stops] == ["failed", "canceled"]


def test_a_failure_that_only_an_event_tells_comes_before_the_cancel_by_any_clock(conn):
    task_id = _running(conn)
    _by_old_code(conn, task_id, "failed", "sandbox_broke")
    _by_old_code(conn, task_id, "canceled")
    log = _Events(_moved(task_id, 10, "running", "failed", reason="it broke", reason_kind="sandbox_broke"))
    assert stops.fix(conn, log.read, str(stops.error_key("sandbox_broke", "it broke")))
    assert [(stop.status, stop.fixed_at is not None) for stop in _stops(conn, task_id)] == [
        ("failed", True),
        ("canceled", False),
    ]
    assert stops.press(conn, task_id, "edit_issue") == _stops(conn, task_id)[-1].id, "it is in the cancel"


def test_an_older_task_on_a_pull_request_it_never_opened_keeps_it_through_a_cancel(conn):
    task_id = _new(conn, kind="pull_request", pr_url=PR)
    store.set_status(conn, task_id, "running")
    store.set_status(conn, task_id, "review_unresolved", "not fixed", reason_kind="fix_rounds_used")
    store.request_cancel(conn, task_id, "stop")
    _unrecorded(conn, task_id)
    log = _Events(
        _moved(task_id, -30, "running", "review_unresolved", reason="not fixed", reason_kind="fix_rounds_used"),
        _moved(task_id, -5, "review_unresolved", "canceled", reason="stop"),
    )
    story = stops.read(conn, log.read, [task_id])[task_id]
    assert [stop.pr_url for stop in story.stops] == [PR, PR]
    assert stops.standing(*story) == story.stops[0], "its pull request is no new work since the failure"


@pytest.mark.parametrize(
    ("before", "had"),
    [
        pytest.param([(-40, "pull_request_opened", {"pr_url": PR})], PR, id="it had opened one"),
        pytest.param(
            [(-40, "pull_request_opened", {"pr_url": PR}), (-35, "task_restarted", {})], None, id="it had left it"
        ),
        pytest.param([], None, id="it opened its first later"),
    ],
)
def test_a_failure_from_before_the_table_has_the_pull_request_that_was_its_work_then(conn, before, had):
    task_id = _waiting(conn)
    store.request_cancel(conn, task_id, "stop")
    _unrecorded(conn, task_id)
    log = _Events(
        *(_event(task_id, what, minutes, **said) for minutes, what, said in before),
        _moved(task_id, -30, "running", "failed", reason="it broke", reason_kind="sandbox_broke"),
        _event(task_id, "pull_request_opened", -20, pr_url=PR + "1"),
        _moved(task_id, -5, "ready", "canceled", reason="stop"),
    )

    story = stops.read(conn, log.read, [task_id])[task_id]

    assert [(stop.status, stop.pr_url) for stop in story.stops] == [("failed", had), ("canceled", PR)]
    assert stops.standing(*story) is None, "it opened a pull request since"


def test_a_stop_nothing_recorded_on_a_task_with_older_ones_is_read_and_logged_as_a_writer_missed(conn, caplog):
    task_id = _failed(conn)
    starts.requeue(conn, task_id, "retry", None, "pat")
    _by_old_code(conn, task_id, "failed", "sandbox_broke")
    story = stops.read(conn, _Events().read, [task_id])[task_id]
    assert [stop.cause for stop in story.stops] == ["max_turns", "sandbox_broke"]
    [error] = _errors(caplog)
    assert task_id in error and "nothing recorded that stop" in error


def test_a_canceled_task_is_read_from_its_saved_stops_and_from_what_its_runs_did_since(conn, caplog):
    task_id = _failed(conn, "sandbox_broke")
    starts.requeue(conn, task_id, "retry", None, "pat")
    store.set_status(conn, task_id, "running")
    # A canceled run from before its turns were counted: only its events say that it got to work.
    run = _run(conn, task_id, 1, 5, turns=None, ended_on="GatewayUnavailable")
    store.set_status(conn, task_id, "canceled", "stop")
    log = _Events(*(_event(task_id, "turn_finished", 2 + n, run) for n in range(3)))

    worked = stops.read(conn, log.read, [task_id])[task_id]
    unsaid = stops.read(conn, _Events().read, [task_id])[task_id]

    assert unsaid.stops == _stops(conn, task_id) and len(worked.stops) == 2
    assert [(ran.id, ran.turns, ran.end_reason) for ran in worked.runs] == [(run, 3, "GatewayUnavailable")]
    assert [(ran["id"], ran["turns"]) for ran in worked.stops[-1].runs] == [(run, 3)], "and its stop says the same"
    assert stops.standing(*worked) is None, "the run got past the sandbox that broke"
    assert stops.standing(*unsaid) == worked.stops[0], "nothing says that it did"
    assert _errors(caplog) == []


@pytest.mark.parametrize(
    ("kind", "end", "stands"),
    [
        pytest.param("publish_failed", {"status": "FINISHED", "end_reason": "completed"}, False, id="it did its work"),
        pytest.param("publish_failed", {"ended_on": "completed"}, False, id="its cancel met its end"),
        pytest.param("needs_work", {"status": "FINISHED", "end_reason": "needs_work"}, True, id="it named the same"),
    ],
)
def test_a_later_run_that_finished_repeats_the_stop_only_when_it_names_what_is_in_the_way(conn, kind, end, stands):
    task_id = _running(conn)
    _run(conn, task_id, -20, -10, **end)
    store.set_status(conn, task_id, "failed", "it stopped", reason_kind=kind, reason_facts={"run": 1})
    starts.requeue(conn, task_id, "retry", None, "pat")
    _run(conn, task_id, 1, 5, **end)
    store.set_status(conn, task_id, "canceled", "stop")

    story = stops.read(conn, _Events().read, [task_id])[task_id]

    assert (stops.standing(*story) == story.stops[0]) == stands


def test_a_healthy_task_that_was_canceled_has_no_stop_that_stands(conn):
    task_id = _running(conn)
    store.set_status(conn, task_id, "canceled", "stop")
    story = stops.read(conn, _Events().read, [task_id])[task_id]
    assert [stop.status for stop in story.stops] == ["canceled"] and stops.standing(*story) is None


def test_a_task_that_goes_on_has_no_story(conn):
    task_id = _failed(conn)
    starts.requeue(conn, task_id, "retry", None, "pat")
    assert stops.read(conn, _Events().read, [task_id]) == {}


def test_a_press_on_a_stop_nobody_recorded_writes_its_row_once(conn):
    task_id = _failed(conn)
    _unrecorded(conn, task_id)
    first = stops.press(conn, task_id, "edit_issue")
    assert stops.press(conn, task_id, "add_model_key") == first
    [stop] = _stops(conn, task_id)
    assert (stop.id, stop.cause, stop.pressed_step) == (first, "max_turns", "add_model_key")


def test_a_start_by_code_from_before_the_table_is_an_answer_nobody_recorded(conn):
    task_id = _failed(conn)
    _by_old_code(conn, task_id, "queued")
    store.set_status(conn, task_id, "running")
    began = conn.execute("SELECT status_changed_at FROM tasks.task WHERE id = %s", (task_id,)).fetchone()[0]
    store.set_status(conn, task_id, "failed", "again", reason_kind="sandbox_broke")
    starts.requeue(conn, task_id, "retry", None, "pat")

    first, second = _stops(conn, task_id)
    assert (first.cause, first.answered_by, first.answered_who) == ("max_turns", None, None)
    assert first.answered_at is not None and first.at < first.answered_at <= began
    assert (second.cause, second.answered_by, second.answered_who) == ("sandbox_broke", "run_again", "pat")


@pytest.mark.parametrize(
    "move",
    [
        lambda c, t: store.set_status(c, t, "canceled", "stop"),
        lambda c, t: store.request_cancel(c, t, "stop"),
        lambda c, t: starts.requeue(c, t, "retry", None, "pat"),
        lambda c, t: starts.drive(c, t, "retry", "it passed", Decimal(0)),
        lambda c, t: store.renew_decided(c, t, _again(c, t), "planner"),
    ],
    ids=["set_status", "request_cancel", "requeue", "drive", "renew"],
)
def test_the_stop_that_old_code_wrote_no_row_for_gets_it_before_the_task_moves(
    conn: psycopg.Connection, move: Callable[[psycopg.Connection, str], Any]
) -> None:
    task_id = _failed(conn)
    starts.requeue(conn, task_id, "retry", None, "pat")
    _by_old_code(conn, task_id, "failed", "sandbox_broke")
    assert move(conn, task_id)
    causes = [stop.cause for stop in _stops(conn, task_id) if stop.status == "failed"]
    assert causes == ["max_turns", "sandbox_broke"]


# A status as an UPDATE writes it, which no condition of a WHERE is.
_WRITES_STATUS = re.compile(r"^status = %s|SET status = ")


_ON_A_TAKEN_ROW = {"_remake", "_renew"}


def _unsettled(source: str) -> list[str]:
    """The functions that change a task's status and do not take the task through _moving, which gives the stop it is in
    its row first. _remake and _renew change a row that their caller has taken, and a Checked holds one taken so."""
    found = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef) or function.name in _ON_A_TAKEN_ROW:
            continue
        if any(isinstance(arg.annotation, ast.Name) and arg.annotation.id == "Checked" for arg in function.args.args):
            continue
        nodes = list(ast.walk(function))
        said = [node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        called = {node.func.id for node in nodes if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        if (_ON_A_TAKEN_ROW & called or any(_WRITES_STATUS.search(each) for each in said)) and not {
            "_moving",
            "held_to_start",
        } & called:
            found.append(function.name)
    return found


def test_every_writer_of_a_tasks_status_takes_it_through_moving():
    assert _unsettled(Path(store.__file__).read_text()) == []


def test_the_scan_finds_a_writer_that_does_not():
    planted = """
def direct(conn, task_id):
    conn.execute("UPDATE tasks.task SET status = 'queued' WHERE id = %s", (task_id,))
def built(conn, task_id):
    sets = ["status = %s", "updated_at = now()"]
    conn.execute(f"UPDATE tasks.task SET {', '.join(sets)} WHERE id = %s", ("failed", task_id))
def remade(cur, task_id, row):
    _remake(cur, task_id, row)
def renewed(conn, row):
    _renew(conn, row)
def checked(conn, start: Checked):
    conn.execute("UPDATE tasks.task SET status = 'queued' WHERE id = %s", (start.task_id,))
def taken(conn, task_id):
    row = _moving(conn, task_id, "status")
    conn.execute("UPDATE tasks.task SET status = 'queued' WHERE id = %s", (task_id,))
def read(conn, task_id):
    conn.execute("SELECT 1 FROM tasks.task WHERE id = %s AND status = 'failed'", (task_id,))
"""
    assert _unsettled(planted) == ["direct", "built", "remade", "renewed"]


def test_a_cancel_right_after_a_failure_leaves_it_with_no_answer_unless_a_run_ended_between(conn):
    straight, later = _failed(conn), _failed(conn)
    _run(conn, later, 1, 5)
    for task_id in (straight, later):
        _by_old_code(conn, task_id, "canceled")
        stops.settle(conn, task_id)
    assert [stop.answered_at is None for stop in _stops(conn, straight)] == [True, True]
    assert [stop.answered_at is None for stop in _stops(conn, later)] == [False, True], "it had started again"


def test_a_cancel_nobody_recorded_has_no_run_of_the_stop_before_it(conn):
    task_id = _running(conn)
    _since(conn, task_id, -60)
    first = _run(conn, task_id, -20, -10)
    store.set_status(conn, task_id, "failed", "run 1 stopped", reason_kind="max_turns", reason_facts={"run": 1})
    # Retried, and canceled before its next run began.
    _by_old_code(conn, task_id, "queued")
    _by_old_code(conn, task_id, "canceled", "run_canceled")

    story = stops.read(conn, _Events().read, [task_id])[task_id]

    assert [[run["id"] for run in stop.runs] for stop in story.stops] == [[first], []]


def test_deleting_a_task_deletes_its_stops(conn):
    task_id = _failed(conn)
    conn.execute("DELETE FROM tasks.task WHERE id = %s", (task_id,))
    assert _stops(conn, task_id) == []


# The commit a resumed task's work stands at.


def test_a_resume_reads_where_this_pull_request_last_stood(conn):
    task_id = _waiting(conn)
    assert stops.pull_at(conn, task_id, PR) == Commits("head", "work") == base_activities._stood_at(task_id, PR)
    assert stops.pull_at(conn, task_id, PR + "1") is None, "another one's"
    assert stops.pull_at(conn, _new(conn), PR) is None


def test_an_older_pull_request_stands_at_the_commit_it_opened_at(conn):
    task_id = _waiting(conn)
    conn.execute("UPDATE tasks.task SET pull_head = NULL, pull_work = NULL WHERE id = %s", (task_id,))
    _unrecorded(conn, task_id)
    assert stops.pull_at(conn, task_id, PR) == Commits("opened", "opened")
    stops.settle(conn, task_id)
    assert _stands(conn, task_id) == [("opened", "opened")]
