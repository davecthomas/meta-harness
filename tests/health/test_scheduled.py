"""A scheduled check answers for its own run only, even if another copy leads by the time it ends."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, call

import psycopg
import pytest

from meta_harness import migrations, passes
from meta_harness.events import following
from meta_harness.health import decisions, evidence, feeds, report_feed, rules, scheduled, service

pytestmark = pytest.mark.db
MONDAY = datetime(2026, 12, 7, tzinfo=UTC)
WEEK = timedelta(days=7)
WAIT = timedelta(minutes=2)


@pytest.fixture(autouse=True)
def fresh(conn: psycopg.Connection) -> None:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_check, planner.health_check_run, planner.health_retired_check")


def test_a_stalled_first_run_and_a_restart_cannot_push_out_the_deadline(conn: psycopg.Connection) -> None:
    check = scheduled.Check("planner", "review", WEEK.total_seconds(), WAIT.total_seconds())
    check.start(MONDAY)
    check.start(MONDAY + WEEK)
    [status] = scheduled.coverage(conn)
    assert status.last_run is status.passed is status.last_good_at is None
    assert status.failures == 0
    assert status.missed(MONDAY + WAIT - timedelta(microseconds=1)) == 0
    assert status.missed(MONDAY + WAIT) == 1
    assert status.missed(MONDAY + WEEK + WAIT) == 2


def test_weekly_failures_survive_raw_retention_and_a_miss_is_no_result(conn: psycopg.Connection) -> None:
    check = scheduled.Check("planner", "review", WEEK.total_seconds(), WAIT.total_seconds())
    first = check.start(MONDAY)
    check.finish(first, MONDAY, False, from_start=True)
    conn.execute("DELETE FROM planner.health_check_run")
    [failed] = scheduled.coverage(conn)
    assert failed.last_run == first and failed.failures == 1
    assert failed.missed(MONDAY + timedelta(days=6)) == 0
    assert failed.missed(MONDAY + WEEK + WAIT) == 1

    restarted = scheduled.Check("planner", "review", WEEK.total_seconds(), WAIT.total_seconds())
    second = restarted.start(MONDAY + 2 * WEEK)
    restarted.finish(second, MONDAY + 2 * WEEK + timedelta(seconds=30), False, from_start=True)
    [again] = scheduled.coverage(conn)
    assert again.failures == 2 and again.passed is False
    assert again.expected_at == MONDAY + 3 * WEEK
    assert conn.execute("SELECT deadline, missed FROM planner.health_check_run").fetchone() == (failed.deadline, 1)

    third = restarted.start(MONDAY + 3 * WEEK)
    restarted.finish(third, MONDAY + 3 * WEEK, True)
    [passed] = scheduled.coverage(conn)
    assert passed.failures == 0 and passed.passed is True and passed.last_good_at == MONDAY + 3 * WEEK


def test_overlapping_runs_keep_both_answers_but_a_late_pass_cannot_clear_a_new_failure(
    conn: psycopg.Connection,
) -> None:
    check = scheduled.Check("planner", "ping", 60, 30)
    older = check.start(MONDAY)
    newer = check.start(MONDAY)
    check.finish(newer, MONDAY + timedelta(seconds=5), False)
    check.finish(newer, MONDAY + timedelta(seconds=6), False)
    check.finish(older, MONDAY + timedelta(seconds=7), True)
    [kept] = scheduled.coverage(conn)
    assert kept.last_run == newer and kept.failures == 1 and kept.last_good_at is None
    assert kept.expected_at == MONDAY + timedelta(seconds=65)
    assert conn.execute("SELECT id, passed FROM planner.health_check_run ORDER BY id").fetchall() == [
        (older, True),
        (newer, False),
    ]


def test_a_removed_schedule_keeps_its_history_but_cannot_answer_for_its_replacement(conn: psycopg.Connection) -> None:
    check = scheduled.Check("planner", "sign-in", 3600, 30)
    old = check.start(MONDAY)
    check.retire()
    assert scheduled.coverage(conn) == []
    assert "check:planner:sign-in" in scheduled.retired(conn, MONDAY)
    new = check.start(MONDAY + WAIT)
    assert "check:planner:sign-in" not in scheduled.retired(conn, MONDAY)
    check.finish(old, MONDAY + 2 * WAIT, False)
    [fresh] = scheduled.coverage(conn)
    assert fresh.first_run == new and fresh.last_run is None and fresh.failures == 0
    assert conn.execute("SELECT passed FROM planner.health_check_run WHERE id = %s", (old,)).fetchone() == (False,)


def test_only_an_explicit_retirement_expires_a_missed_check_and_its_warning(conn: psycopg.Connection) -> None:
    now = datetime.now(UTC)
    check = scheduled.Check("planner", "sign-in", 30, 15)
    check.start(now - WAIT)
    inputs = evidence.gather(conn, now, {}, {})
    prior = {r.key: r for r in service.evaluate(inputs, {}, rules.Lines(), "off", now)}
    key = "check:planner:sign-in"
    assert prior[key].decision.status == "unknown"
    assert prior[f"monitor:{key}"].decision.priority == rules.HIGH
    check.retire()
    after = datetime.now(UTC)
    current = evidence.gather(conn, after, prior, {})
    results: dict[str, decisions.Record] = {
        r.key: r for r in service.evaluate(current, prior, rules.Lines(), "off", after)
    }
    assert results[key].decision.status == "expired"
    assert results[f"monitor:{key}"].decision.reason == "retired"


def test_a_future_probe_cannot_clear_a_problem_or_stop_the_other_checks(conn: psycopg.Connection) -> None:
    planner = scheduled.Check("planner", "sign-in", 60, 30)
    planner.finish(planner.start(MONDAY + WAIT), MONDAY + WAIT, True)
    task = scheduled.Check("task service", "sign-in", 60, 30)
    task.finish(task.start(MONDAY), MONDAY, False)
    signals = evidence._checks(scheduled.coverage(conn), MONDAY, {})
    results = service.evaluate(service.Inputs(signals, {}, MONDAY, True, True), {}, rules.Lines(), "off", MONDAY)
    assert {r.source: r.decision.status for r in results} == {"planner": "unknown", "task service": "watching"}


@pytest.mark.parametrize("heard", [True, False])
def test_event_delivery_is_what_the_stream_says_whatever_is_left_of_the_old_events_check(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, heard: bool
) -> None:
    monkeypatch.setattr(following, "hears", lambda: heard)
    now = datetime.now(UTC)
    for check in scheduled.EVENTS_CHECKS:
        check.finish(check.start(now - WAIT), now - WAIT, not heard)
    inputs = evidence.gather(conn, now, {}, {})
    assert inputs.delivery_ok is heard
    assert not [key for key in inputs.signals if scheduled.EVENTS_CHECK in key]


@pytest.mark.parametrize("source", ["tasks", "worker", "console"])
@pytest.mark.parametrize(
    ("delay", "complete", "expected"), [(1, True, "recovered"), (0, True, "loss"), (1, False, "loss")]
)
def test_a_lost_event_is_over_once_the_planner_has_read_the_log_after_it(
    source: str, delay: int, complete: bool, expected: str
) -> None:
    now = MONDAY + timedelta(seconds=2)
    span = report_feed.Coverage(MONDAY - WEEK, MONDAY, complete, checked_at=MONDAY + timedelta(seconds=delay))
    report = report_feed.Report(f"{source}:sig", "sig", source, "defect", MONDAY, None, None)
    rows = {"sig": {"logger": "meta_harness.events.lost"}}
    signals = evidence._losses([report], dict.fromkeys(report_feed.SOURCES, span), rows, {}, now)
    [result] = service.evaluate(service.Inputs(signals, {}, now, True, True), {}, rules.Lines(), "off", now)
    assert (result.key, result.decision.reason) == (f"loss:{source}", expected)


async def test_two_services_run_the_same_check_and_a_cancellation_is_no_pass(conn: psycopg.Connection) -> None:
    planner = scheduled.Check("planner", "ping", 60, 30)
    task = scheduled.Check("task service", "ping", 60, 30)
    events = Mock()
    with pytest.raises(RuntimeError, match="lost"):
        async with planner.observe(events):
            raise RuntimeError("lost")
    async with task.observe(events):
        pass
    with pytest.raises(asyncio.CancelledError):
        async with planner.observe(events):
            raise asyncio.CancelledError
    failed, passed = scheduled.coverage(conn)
    assert failed.service == "planner" and failed.failures == 1 and failed.passed is False
    assert passed.service == "task service" and passed.failures == 0 and passed.passed is True
    assert passed.started_at <= passed.ended_at == passed.last_good_at
    told = [call(feeds.CHANGED, {"feed": feeds.CHECKS})]
    assert events.emit.call_args_list == told * 2, "a canceled check has no answer"
    async with task.observe(events):
        pass
    assert events.emit.call_args_list == told * 2, "a check that goes on passing on time changes nothing"


async def test_a_second_turn_before_the_check_is_due_records_nothing(conn: psycopg.Connection) -> None:
    check = scheduled.Check("planner", "weekly review", WEEK.total_seconds(), 30)
    conn.execute("DELETE FROM planner.pass_due WHERE name = %s", (check.name,))

    async def review() -> None:
        async with check.observe(Mock(), from_start=True):
            raise RuntimeError("the review failed")

    await passes.when_due(check.name, check.seconds, review)
    await passes.when_due(check.name, check.seconds, review)
    [status] = scheduled.coverage(conn)
    assert status.failures == 1 and status.expected_at == status.started_at + WEEK
    assert conn.execute("SELECT count(*) FROM planner.health_check_run").fetchone() == (1,)


async def test_a_failed_receipt_leaves_the_old_deadline_and_the_pass_goes_on(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = scheduled.Check("planner", "receipt", 60, 30)

    def down(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("database offline")

    async def turn() -> str:
        async with check.observe(Mock()):
            return "done"

    monkeypatch.setattr(scheduled.Check, "finish", down)
    assert await passes.part(check.name, turn) == "done"
    [status] = scheduled.coverage(conn)
    assert status.passed is None
    monkeypatch.setattr(scheduled.Check, "start", down)
    assert await passes.part(check.name, turn) == "done"
    assert scheduled.coverage(conn) == [status]
