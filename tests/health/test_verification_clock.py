"""Only settled observations of the deployed fix can verify it."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import policy
from meta_harness.health.deploys import Window
from meta_harness.health.latency import Minute
from meta_harness.health.verification_clock import Check, Evidence, Fix, Traffic, advance, record

START = datetime(2026, 12, 8, tzinfo=UTC)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
SECOND = timedelta(seconds=1)
END = START + DAY
FIX = Fix("planner:thing", "deploy-a", START, "defect")
LOG = replace(FIX, registered=False)
PASS = Check(FIX.scoped_key, FIX.deployment, START + HOUR, True)
FAIL = replace(PASS, passed=False, operation="one")
DAY_ONE = Evidence(START - 7 * DAY, END, END + MINUTE)
ROUTE = replace(FIX, kind="latency", scoped_key="GET /v1/people")
FAST = Traffic(FIX.deployment, Minute(END - MINUTE, 10, key=ROUTE.scoped_key))
TRAFFIC = replace(DAY_ONE, minutes=(FAST,), available=True)


def slow(start: datetime, reads: int, count: int) -> Traffic:
    return Traffic(ROUTE.deployment, Minute(start, reads, count, start, start, SECOND, key=ROUTE.scoped_key))


def test_quiet_is_only_proof_for_a_log_without_a_registered_check() -> None:
    early = replace(DAY_ONE, end=END - SECOND)
    assert advance(LOG, early, END).verified_at is None
    quiet = advance(LOG, DAY_ONE, END)
    assert quiet.verified_at == END and quiet.quiet_only and quiet.verified_duration == DAY
    assert advance(FIX, DAY_ONE, END).verified_at is None
    repeated = advance(LOG, replace(DAY_ONE, checks=(PASS,)), END)
    assert repeated.verified_at == END and not repeated.quiet_only


@pytest.mark.parametrize("kind", ["defect", "setup", "scheduled", "outage"])
def test_a_tuesday_deploy_cannot_use_mondays_run_or_another_versions_answer(kind: str) -> None:
    fix = replace(FIX, kind=kind)
    other = (
        replace(PASS, at=START - DAY),
        replace(PASS, at=START),
        replace(PASS, at=END + SECOND),
        replace(PASS, deployment="old"),
        replace(PASS, scoped_key="other"),
        replace(PASS, version=2),
    )
    waiting = advance(fix, replace(DAY_ONE, checks=other), END)
    assert waiting.verified_at is None and waiting.credited == DAY
    monday = START + 6 * DAY
    passed = Evidence(END, monday, monday + MINUTE, checks=(replace(PASS, at=monday),))
    assert advance(fix, passed, monday, waiting).verified_at == monday


def test_hourly_overlapping_deploys_exclude_failures_and_pause_once() -> None:
    windows = tuple(
        Window(START + h * HOUR + offset, START + h * HOUR + offset + 8 * MINUTE)
        for h in range(24)
        for offset in (timedelta(), 2 * MINUTE)
    )
    paused = replace(DAY_ONE, excluded=windows, checks=(FAIL,))
    first = advance(LOG, paused, END)
    assert first.credited == 20 * HOUR and first.reset_at == START and not first.verified_at
    due = END + 4 * HOUR
    result = advance(LOG, replace(paused, end=due, valid_until=due + MINUTE), due, first)
    assert result.credited == DAY and result.verified_at == due


def test_direct_setup_check_still_counts_during_a_restart() -> None:
    facts = replace(DAY_ONE, excluded=(Window(PASS.at - MINUTE, PASS.at + MINUTE),), checks=(FAIL,))
    result = advance(replace(FIX, kind="setup"), facts, END)
    assert result.reset_at == PASS.at and result.credited == 23 * HOUR - MINUTE


def test_coverage_can_resume_after_a_restart_but_one_uncovered_second_still_matters() -> None:
    restart = Window(START, START + MINUTE)
    facts = replace(DAY_ONE, since=restart.end, excluded=(restart,))
    assert advance(LOG, facts, END).credited == DAY - MINUTE
    assert advance(LOG, replace(facts, since=restart.end + SECOND), END).reason == "coverage"


def test_a_gap_pauses_until_the_missing_intervals_are_replayed_once() -> None:
    first = advance(FIX, replace(DAY_ONE, end=START + HOUR, checks=(PASS,)), START + HOUR)
    gap = advance(FIX, replace(DAY_ONE, since=START + 2 * HOUR), END, first)
    assert gap.reason == "coverage" and gap.through == PASS.at and gap.credited == HOUR
    stale = advance(FIX, replace(DAY_ONE, valid_until=END), END, gap)
    assert stale == gap
    recovered = advance(FIX, DAY_ONE, END, stale)
    assert recovered.credited == DAY and recovered.verified_at == END
    assert advance(FIX, DAY_ONE, END, recovered) == recovered
    assert recovered == advance(FIX, replace(DAY_ONE, checks=(PASS,)), END)


def test_a_late_failure_replaces_the_quiet_time_already_credited_after_it() -> None:
    first = advance(LOG, replace(DAY_ONE, end=END - HOUR), END)
    failure = replace(FAIL, at=END - 2 * HOUR)
    later = replace(DAY_ONE, checks=(failure,), end=END + HOUR, valid_until=END + 2 * HOUR)
    replayed = advance(LOG, later, later.end, first)
    assert replayed.reset_at == failure.at and replayed.credited == 3 * HOUR
    assert not replayed.verified and replayed.verified_at is None
    assert replayed == advance(LOG, later, later.end)
    assert advance(LOG, later, later.end, replayed) == replayed


def test_a_late_failure_keeps_a_newer_saved_pass_but_retracts_verification() -> None:
    passed = replace(PASS, at=END - HOUR)
    first = advance(FIX, replace(DAY_ONE, checks=(passed,)), END)
    assert first.verified
    failure = replace(FAIL, at=END - 2 * HOUR)
    facts = replace(DAY_ONE, checks=(failure,), excluded=(Window(failure.at + MINUTE, passed.at - MINUTE),))
    replayed = advance(FIX, facts, END, first)
    assert replayed.passed_at == passed.at and replayed.credited == HOUR + 2 * MINUTE
    assert not replayed.verified and replayed.verified_at is replayed.verified_duration is None
    assert replayed == advance(FIX, replace(facts, checks=(failure, passed)), END)
    assert advance(FIX, facts, END, replayed) == replayed


def test_a_pass_received_after_the_checkpoint_must_follow_the_last_failure() -> None:
    due = FAIL.at + DAY
    failure = replace(FAIL, sequence=1)
    facts = replace(DAY_ONE, checks=(failure,), end=due, valid_until=due + MINUTE)
    waiting = advance(FIX, facts, due)
    assert not advance(FIX, replace(facts, checks=(PASS,)), due, waiting).verified
    passed = replace(PASS, sequence=2)
    tested = advance(FIX, replace(facts, checks=(passed,)), due, waiting)
    assert tested.verified and tested.passed_at == passed.at
    assert advance(FIX, replace(facts, checks=(failure, passed)), due, tested) == tested
    last = replace(FAIL, operation="last", sequence=3)
    assert not advance(FIX, replace(facts, checks=(last,)), due, tested).verified


def test_newer_late_test_can_verify_but_an_older_one_cannot() -> None:
    due = FAIL.at + DAY
    facts = replace(DAY_ONE, checks=(FAIL,), end=due, valid_until=due + MINUTE)
    waiting = advance(FIX, facts, due)
    early = replace(PASS, at=FAIL.at - SECOND)
    assert not advance(FIX, replace(facts, checks=(early,)), due, waiting).verified
    passed = replace(PASS, at=FAIL.at + SECOND)
    complete = replace(facts, checks=(passed, FAIL, early))
    tested = advance(FIX, complete, due, waiting)
    assert tested.verified and tested.passed_at == passed.at
    assert advance(FIX, complete, due, tested) == tested


def test_a_late_failure_outside_the_replayed_coverage_cannot_verify_the_fix() -> None:
    first = advance(LOG, replace(DAY_ONE, end=END - HOUR), END)
    failure = replace(FAIL, at=END - 2 * HOUR)
    partial = replace(DAY_ONE, since=failure.at + MINUTE, checks=(failure,))
    held = advance(LOG, partial, END, first)
    assert held.reason == "coverage" and held.through == first.through
    complete = replace(partial, since=START)
    assert advance(LOG, complete, END, held) == advance(LOG, complete, END)


def test_lost_time_discards_the_old_check_and_a_check_at_the_boundary() -> None:
    first = advance(FIX, replace(DAY_ONE, end=PASS.at, checks=(PASS,)), END)
    lost = START + 2 * HOUR
    later = Evidence(lost, lost + DAY, lost + DAY + MINUTE, checks=(replace(PASS, at=lost),), lost_through=lost)
    answer = advance(FIX, later, later.end, first)
    assert answer.credited == DAY and answer.reset_at == lost
    assert answer.passed_at is answer.verified_at is None


@pytest.mark.parametrize("field", ["loss", "blocked", "provisional_failure"])
def test_owner_or_newer_failure_vetoes_an_earlier_all_clear(field: str) -> None:
    held = advance(LOG, replace(DAY_ONE, **{field: True}), END)
    assert held.verified_at is None
    assert advance(LOG, DAY_ONE, END, held).verified_at == END


def test_failure_clears_earlier_tests_and_only_an_ordered_later_pass_breaks_a_tie() -> None:
    due = FAIL.at + DAY
    tied = replace(DAY_ONE, checks=(FAIL, PASS, replace(PASS, at=PASS.at - SECOND)), end=due, valid_until=due + MINUTE)
    waiting = advance(FIX, tied, due)
    assert waiting.credited == DAY and waiting.verified_at is None and waiting.regressed_at is None
    ordered = replace(tied, checks=(replace(PASS, sequence=2), replace(FAIL, sequence=1)))
    assert advance(FIX, ordered, due).verified_at == due


def test_a_passing_repeat_between_failures_does_not_make_the_second_one_a_regression() -> None:
    passed = replace(PASS, at=FAIL.at + SECOND)
    another = replace(FAIL, at=passed.at + SECOND, operation="another")
    facts = replace(DAY_ONE, checks=(FAIL, passed, another), end=another.at)
    latest = advance(FIX, facts, END)
    assert latest.reset_at == another.at and latest.passed_at is None and latest.regressed_at is None
    first = advance(FIX, replace(facts, end=passed.at), END)
    assert advance(FIX, facts, END, first) == latest
    assert advance(FIX, replace(facts, checks=(FAIL, another)), END, latest) == latest


def test_duplicate_reports_of_one_failed_run_do_not_restart_twice_or_confirm_regression() -> None:
    fix = replace(FIX, kind="scheduled")
    repeated = replace(FAIL, at=FAIL.at + MINUTE)
    one = advance(fix, replace(DAY_ONE, checks=(FAIL, repeated)), END)
    assert one.reset_at == FAIL.at and one.streak == 1 and not one.regression
    failed = replace(FAIL, operation="next", at=END + SECOND)
    two = advance(fix, replace(DAY_ONE, checks=(FAIL, repeated, failed), end=failed.at), failed.at, one)
    assert two.regression and two.regressed_at == failed.at and two.streak == 2


def test_an_earlier_failed_run_can_complete_a_streak_without_moving_the_reset_back() -> None:
    fix = replace(FIX, kind="scheduled")
    second = replace(FAIL, at=FAIL.at + HOUR, operation="two")
    first = advance(fix, replace(DAY_ONE, checks=(second,)), END)
    facts = replace(DAY_ONE, checks=(second, FAIL, replace(FAIL, at=FAIL.at + MINUTE)))
    replayed = advance(fix, facts, END, first)
    assert replayed.streak == 2 and replayed.regressed_at == second.at
    assert replayed.reset_at == second.at and replayed.credited == first.credited
    assert replayed == advance(fix, facts, END)
    assert advance(fix, facts, END, replayed) == replayed


def test_only_post_fix_active_evidence_confirms_a_regression_once() -> None:
    before = replace(FAIL, at=START - SECOND, operation="before")
    first = replace(FAIL, at=START + SECOND)
    checks = (before, first, first, replace(FAIL, deployment="other", operation="other"))
    initial = replace(DAY_ONE, end=first.at, checks=checks)
    watching = advance(LOG, initial, END)
    assert watching.reset_at == first.at and watching.regressed_at is None
    second = replace(FAIL, at=first.at + SECOND, operation="two")
    again = replace(initial, end=second.at, checks=(*checks, second))
    active = advance(LOG, again, END, watching)
    assert active.regression and active.regressed_at == second.at
    third = replace(FAIL, at=second.at + SECOND, operation="three")
    another = advance(LOG, replace(again, checks=(*again.checks, third), end=third.at), END, active)
    assert another.regressed_at == second.at
    quiet = advance(LOG, replace(again, end=END), END, another)
    assert not quiet.regression and quiet.regressed_at == second.at


def test_fast_traffic_must_belong_to_this_route_version_and_deployment_after_the_fix() -> None:
    other = (
        replace(FAST, deployment="old"),
        Traffic(FIX.deployment, replace(FAST.minute, version=2)),
        Traffic(FIX.deployment, replace(FAST.minute, key="other")),
        Traffic(FIX.deployment, replace(FAST.minute, start=START - MINUTE)),
    )
    assert advance(ROUTE, replace(TRAFFIC, minutes=other), END).verified_at is None
    assert advance(ROUTE, replace(TRAFFIC, minutes=(*other, FAST)), END).verified_at == END


@pytest.mark.parametrize("available", [None, False])
def test_ten_fast_reads_cannot_prove_availability(available: bool | None) -> None:
    assert advance(ROUTE, replace(TRAFFIC, available=available), END).verified_at is None


def test_losing_availability_coverage_freezes_the_checkpoint_until_replay() -> None:
    gap = advance(ROUTE, replace(TRAFFIC, available=None), END)
    assert gap.through == START and not gap.verified
    assert advance(ROUTE, TRAFFIC, END, gap) == advance(ROUTE, TRAFFIC, END)


def test_one_slow_read_in_a_busy_minute_does_not_delay_verification() -> None:
    minute = slow(END - MINUTE, 1000, 1)
    result = advance(ROUTE, replace(TRAFFIC, minutes=(minute, minute)), END)
    assert result.verified and result.decision and result.decision.sample
    assert result.decision.sample.reads == 1000 and result.reset_at == START


def test_idle_and_exactly_ten_percent_wait_for_traffic_without_restarting() -> None:
    idle = advance(ROUTE, replace(TRAFFIC, minutes=()), END)
    assert idle.credited == DAY and idle.reason == "traffic"
    at = END + MINUTE
    one = slow(END, 10, 1)
    borderline = replace(TRAFFIC, minutes=(one,), end=at, valid_until=at + MINUTE)
    waiting = advance(ROUTE, borderline, at, idle)
    assert waiting.credited == DAY + MINUTE and waiting.verified_at is None
    due = at + MINUTE
    more = Traffic(FIX.deployment, replace(FAST.minute, start=at, reads=1000))
    result = advance(ROUTE, replace(TRAFFIC, minutes=(one, more), end=due, valid_until=due + MINUTE), due, waiting)
    assert result.verified_at == due and result.reset_at == START
    assert advance(ROUTE, TRAFFIC, END, routes=policy.LatencyPolicy(recovery_reads=11)).verified_at is None


def test_a_burst_between_passes_restarts_the_clock_even_if_the_last_six_hours_are_fast() -> None:
    samples = (slow(START + HOUR, 5, 5), slow(START + HOUR + 5 * MINUTE, 5, 5), FAST)
    result = advance(ROUTE, replace(TRAFFIC, minutes=samples), END)
    assert result.reset_at == START + HOUR + 6 * MINUTE and result.verified_at is None
    assert result.regressed_at == result.reset_at and not result.regression


def test_a_late_slow_minute_can_make_an_already_seen_minute_qualify() -> None:
    second = slow(START + HOUR + 5 * MINUTE, 5, 5)
    first = advance(ROUTE, replace(TRAFFIC, minutes=(second, FAST)), END)
    assert first.verified
    facts = replace(TRAFFIC, minutes=(second, FAST, slow(START + HOUR, 5, 5)))
    replayed = advance(ROUTE, facts, END, first)
    assert replayed.reset_at == second.minute.start + MINUTE and not replayed.verified
    assert replayed == advance(ROUTE, facts, END)
    assert advance(ROUTE, facts, END, replayed) == replayed


def test_a_late_slowdown_needs_its_own_lookback_even_when_the_latest_sample_is_complete() -> None:
    first = advance(ROUTE, TRAFFIC, END)
    samples = (slow(START + 10 * HOUR, 4, 1), slow(START + 11 * HOUR, 1, 1), FAST)
    facts = replace(TRAFFIC, minutes=samples)
    partial = replace(facts, since=START + 9 * HOUR)
    held = advance(ROUTE, partial, END, first)
    assert held.reason == "coverage"
    replayed = advance(ROUTE, facts, END, held)
    assert replayed.reset_at == START + 11 * HOUR + MINUTE and not replayed.verified


def test_a_late_availability_failure_needs_coverage_back_to_its_minute() -> None:
    first = advance(ROUTE, TRAFFIC, END)
    failure = Traffic(ROUTE.deployment, Minute(START + HOUR, 0, failures=1, key=ROUTE.scoped_key))
    facts = replace(TRAFFIC, minutes=(failure, FAST))
    held = advance(ROUTE, replace(facts, since=failure.minute.start + MINUTE), END, first)
    assert held.reason == "coverage"
    replayed = advance(ROUTE, facts, END, held)
    assert replayed.reset_at == failure.minute.start + MINUTE and not replayed.verified
    assert advance(ROUTE, facts, END, replayed) == replayed


def test_six_hour_entry_test_restarts_verification_even_without_a_burst() -> None:
    samples = (slow(END - HOUR, 4, 1), slow(END - MINUTE, 1, 1))
    result = advance(ROUTE, replace(TRAFFIC, minutes=samples), END)
    assert result.reset_at == END and result.regression and not result.verified
    assert result.decision and result.decision.slow_priority == "normal"


def test_weekly_slowdown_holds_verification_after_a_day_of_fast_reads() -> None:
    samples = (slow(END - MINUTE, 1, 1), slow(END + DAY - MINUTE, 1, 1), slow(END + 2 * DAY - MINUTE, 1, 1))
    due = END + 3 * DAY
    fast = Traffic(FIX.deployment, replace(FAST.minute, start=due - MINUTE))
    facts = replace(TRAFFIC, minutes=(*samples, fast), end=due, valid_until=due + MINUTE)
    held = advance(ROUTE, facts, due)
    assert held.credited == DAY and held.regression and held.verified_at is None
    assert held.decision and held.decision.reason == "repeat"


def test_availability_failure_restarts_the_clock_without_proving_a_slowdown() -> None:
    failed = Traffic(ROUTE.deployment, replace(FAST.minute, failures=990))
    result = advance(ROUTE, replace(TRAFFIC, minutes=(failed,)), END)
    assert result.reset_at == END and not result.regression and result.verified_at is None


@pytest.mark.db
def test_checkpoint_keeps_longest_covered_gap_and_check_after_raw_history_expires(conn: psycopg.Connection) -> None:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_verification")
    history = (START - 4 * DAY, START - 2 * DAY + HOUR, START - DAY)
    excluded = (Window(START - 3 * DAY, START - 3 * DAY + HOUR),)
    facts = replace(DAY_ONE, checks=(PASS,), history=history, excluded=excluded)
    first = record(conn, "trial", FIX, facts, END)
    assert first.longest_gap == 2 * DAY and first.credited == DAY and not first.verified_at
    due = END + DAY
    next_day = Evidence(END, due, due + MINUTE)
    exact = record(conn, "trial", FIX, next_day, due)
    assert exact.verified_at is None and exact.passed_at == PASS.at and exact.credited == 2 * DAY
    beyond = replace(next_day, end=due + SECOND)
    tested = record(conn, "trial", FIX, beyond, beyond.end)
    assert tested.verified_at == beyond.end and tested.verified_duration == 2 * DAY + SECOND
    assert record(conn, "trial", FIX, beyond, beyond.end) == tested
    assert record(conn, "other", FIX, beyond, beyond.end).credited == timedelta()
    assert record(conn, "trial", replace(FIX, deployment="next"), beyond, beyond.end).credited == timedelta()
    late = Evidence(due, due + 8 * DAY, due + 9 * DAY)
    assert record(conn, "trial", FIX, late, late.end).verified_at == tested.verified_at
