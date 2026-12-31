"""Synthetic traffic for the offline trial. No warning count is a substitute for request counts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import errors
from meta_harness.health import decisions, deploys, latency, policy, route_decisions, rules, service

END = datetime(2026, 12, 24, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
DEFAULTS = policy.LatencyPolicy()
FIRST = END - MINUTE
SLOW = latency.Minute(FIRST, 1, 1, FIRST, FIRST, timedelta(seconds=1))
EARLIER = replace(SLOW, start=FIRST - 5 * MINUTE, first_slow=FIRST - 5 * MINUTE, last_slow=FIRST - 5 * MINUTE)
FAST = latency.Minute(FIRST - 2 * MINUTE, 10, slowest=timedelta(milliseconds=500))
ROUTE = policy.RouteEvidence((SLOW,), END - 8 * DAY, END, END + MINUTE, settled=True, available=True)


def test_fast_reads_do_not_start_an_episode_and_an_extreme_read_alone_cannot_escalate() -> None:
    assert policy.decide(replace(ROUTE, minutes=(FAST,)), None, DEFAULTS, END) is None
    one = policy.decide(replace(ROUTE, minutes=(replace(SLOW, slowest=HOUR),)), None, DEFAULTS, END)
    assert one.status == "watching" and one.priority is None
    with pytest.raises(errors.Fault, match="time limit"):
        policy.decide(replace(ROUTE, minutes=(replace(SLOW, slowest=DEFAULTS.slow_after),)), None, DEFAULTS, END)


def test_sustained_reads_start_normal_but_seconds_across_a_bucket_boundary_do_not() -> None:
    earlier = replace(EARLIER, reads=4)
    active = policy.decide(replace(ROUTE, minutes=(earlier, SLOW)), None, DEFAULTS, END)
    assert active.status == "active" and active.priority == rules.NORMAL
    almost = replace(
        earlier, last_slow=earlier.start + timedelta(seconds=1), first_slow=earlier.start + timedelta(seconds=1)
    )
    assert policy.decide(replace(ROUTE, minutes=(almost, SLOW)), None, DEFAULTS, END).status == "watching"
    edge = FIRST.replace(minute=55)
    before = replace(EARLIER, reads=9, first_slow=edge - timedelta(seconds=1), last_slow=edge - timedelta(seconds=1))
    after = replace(SLOW, start=edge, first_slow=edge, last_slow=edge)
    route = replace(ROUTE, minutes=(before, after), end=edge + MINUTE)
    assert policy.decide(route, None, DEFAULTS, END).status == "watching"


def test_edge_gap_warns_once_and_replays_slow_minutes_received_during_the_gap() -> None:
    gap = replace(ROUTE, minutes=(FAST,), valid_until=END, available=None)
    assert route_decisions.evaluate(gap, gap, None, END) == (None, None, False)
    delayed = replace(gap, minutes=(replace(EARLIER, reads=4), SLOW))
    unknown, settled, _ = route_decisions.evaluate(delayed, delayed, None, END)
    assert unknown is not None and unknown.status == "unknown"
    prior = decisions.result(
        "GET /v1/needs", "edge", "latency", unknown, None, END, END, row={}, filing="off", settled=settled
    )
    recovered = replace(delayed, end=END + MINUTE, valid_until=END + 2 * MINUTE, available=True)
    active, _, _ = route_decisions.evaluate(recovered, recovered, prior, END + MINUTE)
    assert active is not None and active.status == "active" and active.priority == rules.NORMAL


@pytest.mark.parametrize(
    ("age", "minutes", "reason"),
    [(MINUTE, (FAST,), "coverage"), (6 * HOUR, (FAST,), "recovered"), (DAY, (), "no_traffic")],
)
def test_an_old_warning_needs_measurements_after_it_before_it_can_expire(
    age: timedelta, minutes: tuple[latency.Minute, ...], reason: str
) -> None:
    settled = replace(ROUTE, minutes=minutes)
    row = {"kind": "defect", "state": "seen", "priority": "high", "last_seen": (END - age).isoformat()}
    inputs = service.Inputs(
        {},
        {"sig": row},
        END,
        True,
        True,
        {"/v1/needs": (replace(settled, settled=False), settled)},
        {"/v1/needs": "sig"},
    )
    [item] = service.evaluate(inputs, {}, rules.Lines(), "automatic", END)
    assert item.decision.reason == reason
    assert item.decision.status == ("unknown" if reason == "coverage" else "expired")
    assert item.step == decisions.Step()
    [again] = service.evaluate(inputs, {item.key: item}, rules.Lines(), "automatic", END)
    assert again.decision == item.decision


def test_fast_traffic_clears_a_first_gap_instead_of_recreating_unknown_forever() -> None:
    gap = policy.Decision(1, "unknown", "coverage", END - MINUTE)
    prior = decisions.result("GET /v1/needs", "edge", "latency", gap, None, END, END, row={}, filing="off")
    healthy = replace(ROUTE, minutes=(FAST,))
    inputs = service.Inputs({}, {}, END, True, True, {"/v1/needs": (replace(healthy, settled=False), healthy)})
    [current] = service.evaluate(inputs, {prior.key: prior}, rules.Lines(), "off", END)
    assert (current.decision.status, current.decision.reason) == ("expired", "recovered")
    assert current.step == decisions.Step()


@pytest.mark.parametrize(("available", "status"), [(False, "watching"), (None, "unknown")])
def test_newer_availability_failure_vetoes_settled_recovery_without_a_slow_read(
    available: bool | None, status: str
) -> None:
    watching = policy.decide(ROUTE, None, DEFAULTS, END)
    prior = decisions.result(
        "GET /v1/needs", "edge", "latency", watching, None, END, END + MINUTE, row={}, filing="off", settled=watching
    )
    end = END + 6 * HOUR
    fast = latency.Minute(end - MINUTE, 10)
    settled = replace(ROUTE, minutes=(fast,), end=end, valid_until=end + 2 * MINUTE)
    recent = replace(
        settled,
        minutes=(fast, latency.Minute(end, 0, failures=50)),
        end=end + MINUTE,
        settled=False,
        available=available,
    )
    current, confirmed, eligible = route_decisions.evaluate(recent, settled, prior, recent.end)
    assert confirmed and confirmed.status == "expired"
    assert current and current.status == status and current.priority is None and not eligible
    assert policy.decide(recent, confirmed, DEFAULTS, recent.end).status == status


def test_ten_percent_is_inclusive_and_aging_fast_reads_cannot_promote() -> None:
    two = (replace(EARLIER, reads=10), replace(SLOW, reads=10))
    enough = policy.decide(replace(ROUTE, minutes=two), None, DEFAULTS, END)
    assert enough.priority == rules.NORMAL and enough.sample.share == pytest.approx(0.1)
    traffic = (latency.Minute(END - DEFAULTS.window, 9000), *two)
    watching = policy.decide(replace(ROUTE, minutes=traffic), None, DEFAULTS, END)
    assert watching.status == "watching"
    later = replace(ROUTE, minutes=traffic, end=END + MINUTE, valid_until=END + 2 * MINUTE)
    still = policy.decide(later, watching, DEFAULTS, later.end)
    assert still.status == "watching" and still.sample.share == pytest.approx(0.1)


def test_a_sustained_burst_after_fast_traffic_reaches_high_then_demotes() -> None:
    traffic = (latency.Minute(END - HOUR, 9000), replace(EARLIER, reads=6), replace(SLOW, reads=4, slow=4))
    route = replace(ROUTE, minutes=traffic)
    high = policy.decide(route, None, DEFAULTS, END)
    assert high.priority == rules.HIGH and high.short.slow == 5 and high.sample.share < 0.01
    later = replace(route, end=END + HOUR, valid_until=END + 2 * HOUR)
    assert policy.decide(later, high, DEFAULTS, later.end).status == "watching"


@pytest.mark.parametrize("row", [{"goal_id": "g-1"}, {"state": rules.FIXING}, {"state": rules.FIX_MERGED}])
def test_an_existing_repair_needs_both_clocks_to_authorize_more_work(row: dict[str, str]) -> None:
    recent = replace(ROUTE, minutes=(replace(EARLIER, reads=6), replace(SLOW, reads=4, slow=4)), settled=False)
    route = "/v1/needs"
    inputs = service.Inputs({}, {"sig": row}, END, True, True, {route: (recent, ROUTE)}, {route: "sig"})
    [pending] = service.evaluate(inputs, {}, rules.Lines(), "automatic", END)
    assert pending.decision.priority == rules.HIGH and pending.settled.status == "watching"
    assert pending.step.action == "recheck"
    confirmed = replace(inputs, routes={route: (recent, replace(recent, settled=True))})
    [ready] = service.evaluate(confirmed, {}, rules.Lines(), "automatic", END)
    assert ready.step.action == "follow"


def test_three_intervals_raise_priority_without_a_short_burst() -> None:
    at = FIRST - 20 * MINUTE
    earlier = replace(SLOW, start=at, first_slow=at, last_slow=at)
    route = replace(ROUTE, minutes=(earlier, EARLIER, replace(SLOW, reads=8)))
    high = policy.decide(route, None, DEFAULTS, END)
    assert high.priority == rules.HIGH and high.short.reads == 9
    stricter = replace(DEFAULTS, version=2, high_share=0.4)
    replay = policy.decide(route, None, stricter, END)
    assert replay.priority == rules.NORMAL and replay.version == 2
    assert policy.decide(route, None, DEFAULTS, END) == high


@pytest.mark.parametrize(
    ("hours", "reads", "status", "reason"),
    [
        (6, 10, "expired", "recovered"),
        (6, 9, "watching", "insufficient"),
        (23, 0, "watching", "insufficient"),
        (24, 0, "expired", "no_traffic"),
        (24, 1, "expired", "quiet"),
    ],
)
def test_expiry_distinguishes_recovery_from_quiet(hours: int, reads: int, status: str, reason: str) -> None:
    previous = policy.decide(ROUTE, None, DEFAULTS, END)
    end = END + hours * HOUR
    later = replace(ROUTE, minutes=(SLOW, latency.Minute(end - MINUTE, reads)), end=end, valid_until=end + MINUTE)
    result = policy.decide(later, previous, DEFAULTS, end)
    assert (result.status, result.reason, result.priority) == (status, reason, None)


def test_recovery_requires_both_coverage_and_availability() -> None:
    previous = policy.decide(ROUTE, None, DEFAULTS, END)
    end = END + 6 * HOUR
    fast = latency.Minute(end - MINUTE, 10)
    later = replace(ROUTE, minutes=(SLOW, fast), end=end, valid_until=end + MINUTE)
    gap = policy.decide(later, previous, DEFAULTS, end + MINUTE)
    assert gap.status == "unknown" and gap.last_known == previous
    assert policy.decide(replace(later, available=None), previous, DEFAULTS, end).status == "unknown"
    assert policy.decide(replace(later, available=False), previous, DEFAULTS, end).status == "watching"
    assert policy.decide(replace(later, settled=False), previous, DEFAULTS, end).status == "watching"
    broken = replace(later, minutes=(SLOW, replace(fast, failures=990)))
    assert policy.decide(broken, previous, DEFAULTS, end).status == "watching"
    lost = replace(later, since=END + MINUTE)
    assert policy.decide(lost, gap, DEFAULTS, end).status == "unknown"


def test_only_a_fully_covered_window_can_establish_a_slowdown() -> None:
    route = replace(ROUTE, since=EARLIER.start, minutes=(replace(EARLIER, reads=4), SLOW))
    assert policy.decide(route, None, DEFAULTS, END).status == "unknown"
    burst = replace(route, minutes=(replace(EARLIER, reads=9, slow=9), SLOW))
    assert policy.decide(burst, None, DEFAULTS, END).status == "unknown"
    complete = replace(burst, since=END - DEFAULTS.burst)
    assert policy.decide(complete, None, DEFAULTS, END).priority == rules.HIGH


def test_backfill_can_qualify_the_pending_failure_at_the_same_cutoff() -> None:
    traffic = (replace(EARLIER, reads=9, slow=9), SLOW)
    partial = replace(ROUTE, minutes=traffic, since=END - 14 * MINUTE)
    unknown = policy.decide(partial, None, DEFAULTS, END)
    assert unknown.status == "unknown" and unknown.last_known is None and unknown.pending == END
    complete = replace(partial, since=END - DEFAULTS.burst)
    replay = policy.decide(complete, unknown, DEFAULTS, END)
    assert replay == policy.decide(complete, None, DEFAULTS, END)
    assert replay.status == "active" and replay.priority == rules.HIGH
    next_minute = replace(complete, end=END + MINUTE, valid_until=END + 2 * MINUTE)
    assert policy.decide(next_minute, unknown, DEFAULTS, next_minute.end) == policy.decide(
        next_minute, replay, DEFAULTS, next_minute.end
    )


def test_a_slow_read_exactly_an_hour_old_cannot_keep_the_route_active() -> None:
    initial = replace(ROUTE, minutes=(replace(EARLIER, reads=4), SLOW))
    active = policy.decide(initial, None, DEFAULTS, END)
    cutoff = FIRST + HOUR
    later = replace(initial, end=cutoff - MINUTE, valid_until=cutoff + MINUTE)
    assert policy.decide(later, active, DEFAULTS, cutoff).status == "active"
    assert policy.decide(replace(later, end=cutoff), active, DEFAULTS, cutoff).status == "watching"


@pytest.mark.parametrize(("hours", "reads", "reason"), [(6, 10, "recovered"), (24, 0, "no_traffic")])
def test_overlapping_restarts_pause_each_expiry_clock_once(hours: int, reads: int, reason: str) -> None:
    previous = policy.decide(ROUTE, None, DEFAULTS, END)
    end = END + hours * HOUR
    excluded = (
        deploys.Window(END + HOUR, END + HOUR + 20 * MINUTE),
        deploys.Window(END + HOUR + 10 * MINUTE, END + HOUR + 30 * MINUTE),
        deploys.Window(END - 3 * HOUR, END - 2 * HOUR),
    )
    later = replace(
        ROUTE, minutes=(SLOW, latency.Minute(end - MINUTE, reads)), end=end, valid_until=end + HOUR, excluded=excluded
    )
    assert policy.decide(later, previous, DEFAULTS, end).status == "watching"
    enough = replace(later, end=end + 30 * MINUTE)
    expired = policy.decide(enough, previous, DEFAULTS, enough.end)
    assert (expired.status, expired.reason) == ("expired", reason)


def test_a_slow_read_survives_a_missing_availability_answer() -> None:
    gap = policy.decide(replace(ROUTE, available=None), None, DEFAULTS, END)
    assert gap.status == "unknown" and gap.priority is None
    resumed = replace(ROUTE, end=END + MINUTE, valid_until=END + 2 * MINUTE)
    assert policy.decide(resumed, gap, DEFAULTS, resumed.end).status == "watching"


@pytest.mark.parametrize("age", [HOUR, 348 * MINUTE])
def test_unequal_weights_do_not_round_ten_percent_below_the_cutoff(age: timedelta) -> None:
    at = FIRST - age
    first = replace(SLOW, start=at, first_slow=at, last_slow=at, reads=10)
    route = replace(ROUTE, minutes=(first, replace(SLOW, reads=10)))
    assert policy.decide(route, None, DEFAULTS, END).priority == rules.NORMAL
    below = replace(route, minutes=(first, replace(SLOW, reads=11)))
    assert policy.decide(below, None, DEFAULTS, END).status == "watching"


def test_a_past_availability_failure_is_not_a_slow_read_or_a_successful_test() -> None:
    previous = policy.decide(ROUTE, None, DEFAULTS, END)
    end = END + DAY
    route = replace(
        ROUTE, minutes=(SLOW, latency.Minute(END + 12 * HOUR, 0, failures=1)), end=end, valid_until=end + MINUTE
    )
    result = policy.decide(route, previous, DEFAULTS, end)
    assert (result.status, result.reason) == ("expired", "no_traffic")


def test_a_repeat_cannot_keep_the_oldest_read_past_seven_days() -> None:
    at = END - 7 * DAY
    yesterday = FIRST - DAY
    old = replace(SLOW, start=at, first_slow=at, last_slow=at)
    recent = replace(SLOW, start=yesterday, first_slow=yesterday, last_slow=yesterday)
    route = replace(ROUTE, minutes=(old, recent, SLOW))
    high = policy.decide(route, None, DEFAULTS, END)
    assert high.reason == "repeat"
    later = replace(route, end=END + MINUTE, valid_until=END + 2 * MINUTE)
    assert policy.decide(later, high, DEFAULTS, later.end).status == "watching"


def test_a_rolling_week_keeps_the_oldest_qualifying_day_and_a_gap_does_not_prove_recovery() -> None:
    at = END - 6 * DAY - 4 * HOUR
    yesterday = FIRST - DAY
    old = replace(SLOW, start=at, first_slow=at, last_slow=at)
    recent = replace(SLOW, start=yesterday, first_slow=yesterday, last_slow=yesterday)
    route = replace(ROUTE, minutes=(old, recent, SLOW), since=END - 7 * DAY)
    high = policy.decide(route, None, DEFAULTS, END)
    later = replace(route, end=END + MINUTE, since=route.since + MINUTE, valid_until=END + DAY)
    held = policy.decide(later, high, DEFAULTS, later.end)
    assert held.repeat == END and held.priority == rules.HIGH
    end = END + 6 * HOUR
    gap = replace(later, minutes=(latency.Minute(end - MINUTE, 10),), since=END, end=end)
    uncertain = policy.decide(gap, held, DEFAULTS, end)
    assert uncertain.status == "unknown" and uncertain.last_known == held
    restored = replace(gap, since=end - 7 * DAY, minutes=(*route.minutes, *gap.minutes))
    assert policy.decide(restored, uncertain, DEFAULTS, end).repeat == END


def test_weekly_pattern_survives_quiet_expiry_and_fast_traffic_until_it_ages_out() -> None:
    yesterday = FIRST - DAY
    before = FIRST - 2 * DAY
    old = replace(SLOW, start=before, first_slow=before, last_slow=before)
    recent = replace(SLOW, start=yesterday, first_slow=yesterday, last_slow=yesterday)
    route = replace(ROUTE, minutes=(old, recent, SLOW))
    previous = policy.Decision(1, "expired", "quiet", FIRST, reset=FIRST)
    repeat = policy.decide(route, previous, DEFAULTS, END)
    assert repeat.priority == rules.HIGH and repeat.reason == "repeat" and repeat.slow_priority is None
    morning = END + 8 * HOUR
    fast = replace(
        route, minutes=(*route.minutes, latency.Minute(morning - MINUTE, 20)), end=morning, valid_until=morning + MINUTE
    )
    held = policy.decide(fast, repeat, DEFAULTS, morning)
    assert held.priority == rules.HIGH and held.repeat == repeat.repeat
    over = END + 5 * DAY
    quiet = replace(fast, end=over, valid_until=over + MINUTE)
    assert policy.decide(quiet, held, DEFAULTS, over).status == "expired"
    fixed = replace(route, fixed_at=END - DAY)
    assert policy.decide(fixed, previous, DEFAULTS, END).status == "watching"
