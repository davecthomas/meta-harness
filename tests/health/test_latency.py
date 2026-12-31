"""Route measurements use occurrence times and never infer traffic from silence."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from meta_harness.health.latency import Minute, Sample, measure

START = datetime(2026, 12, 30, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HALF = timedelta(hours=2)
SECOND = timedelta(seconds=1)
ONE = Minute(START, 1, 1, START, START, SECOND)


def test_no_traffic_has_no_rate() -> None:
    assert measure((), START, START + MINUTE, HALF) == Sample(0, 0, None, frozenset(), None, None, 0)


def test_failures_alone_have_no_rate_and_use_the_bucket_end_without_an_exact_time() -> None:
    failed = Minute(START, 0, failures=990)
    sample = measure((failed,), START, START + MINUTE, HALF)
    assert sample == Sample(0, 0, None, frozenset(), None, None, 990, START + MINUTE)


def test_availability_failures_do_not_dilute_the_rate_or_count_as_reads() -> None:
    at = START + MINUTE + SECOND
    failed = Minute(START + MINUTE, 0, failures=989, last_failure=at)
    sample = measure((failed, replace(ONE, reads=10, failures=1)), START, START + 2 * MINUTE, HALF)
    assert sample.reads == 10
    assert sample.share == 0.1
    assert sample.failures == 990
    assert sample.last_failure == at


def test_late_minutes_count_by_occurrence_but_not_before_the_window_or_until_complete() -> None:
    end = START + 2 * MINUTE
    before = Minute(START - MINUTE, 12, failures=1)
    newest = Minute(end - MINUTE, 3)
    incomplete = Minute(end, 10, 1, end, end, SECOND, failures=1)
    sample = measure((incomplete, newest, before, ONE), START, end, MINUTE)
    assert sample == Sample(4, 1, 1 / 7, frozenset({START}), START, START, 0)


def test_half_life_weights_both_counts_and_silence_does_not_change_the_share() -> None:
    later = START + HALF
    minutes = (replace(ONE, reads=4), Minute(later, 6, 3, later, later + SECOND, SECOND))
    sample = measure(minutes, START, later + MINUTE, HALF)
    assert (sample.reads, sample.slow) == (10, 4)
    assert sample.share == (0.5 + 3) / (2 + 6)
    assert measure(minutes, START, later + HALF, HALF) == sample


def test_fractional_half_lives_use_exponential_decay() -> None:
    later = START + HALF / 2
    sample = measure((ONE, Minute(later, 1)), START, later + MINUTE, HALF)
    assert sample.share == pytest.approx(1 / (1 + 2**0.5))


def test_a_sparse_sample_still_has_a_rate_after_many_half_lives() -> None:
    assert measure((ONE,), START, START + HALF, SECOND).share == 1


def test_fast_history_only_counts_in_windows_that_include_it() -> None:
    recent = START + HALF
    minutes = (Minute(START, 9_000), Minute(recent, 10, 5, recent, recent + SECOND, SECOND))
    full = measure(minutes, START, recent + MINUTE, HALF)
    short = measure(minutes, recent, recent + MINUTE, HALF)
    assert (full.reads, full.slow, full.share) == (9_010, 5, 5 / 4_510)
    assert (short.reads, short.slow, short.share) == (10, 5, 0.5)


def test_fast_reads_alone_have_a_rate_but_no_slow_times() -> None:
    fast = Minute(START, 10, slowest=timedelta(milliseconds=500))
    assert measure((fast,), START, START + MINUTE, HALF) == Sample(10, 0, 0.0, frozenset(), None, None, 0)


def test_reset_keeps_all_reads_and_failures_but_only_new_slow_evidence() -> None:
    reset = START + 5 * MINUTE
    old = replace(ONE, reads=8, failures=2)
    new = Minute(reset, 2, 1, reset, reset, SECOND)
    sample = measure((old, new), START, reset + MINUTE, 5 * MINUTE, reset=reset)
    assert sample == Sample(10, 1, 1 / 6, frozenset({reset}), reset, reset, 2, START + MINUTE)


def test_reset_at_end_leaves_a_measured_zero_share() -> None:
    sample = measure((ONE,), START, START + MINUTE, HALF, reset=START + MINUTE)
    assert sample == Sample(1, 0, 0.0, frozenset(), None, None, 0)


def test_utc_intervals_are_distinct_and_do_not_round_the_slow_times() -> None:
    boundary = START + 5 * MINUTE
    first = boundary - timedelta(microseconds=1)
    last = boundary + MINUTE + SECOND
    local = boundary.astimezone(timezone(timedelta(minutes=31)))
    before = Minute(boundary - MINUTE, 1, 1, first, first, SECOND)
    after = Minute(local, 1, 1, local, local, SECOND)
    same_bin = Minute(boundary + MINUTE, 1, 1, last, last, SECOND)
    sample = measure((same_bin, after, before), START + MINUTE, boundary + 2 * MINUTE, HALF)
    assert sample.intervals == frozenset({START, boundary})
    assert sample.first_slow == first
    assert sample.last_slow == last


def test_duplicate_aggregates_cannot_double_the_counts() -> None:
    with pytest.raises(ValueError, match="one aggregate"):
        measure((ONE, Minute(START, 2)), START, START + MINUTE, HALF)


@pytest.mark.parametrize("other", [Minute(START + MINUTE, 2, version=2), Minute(START + MINUTE, 2, key="other")])
def test_rejects_different_versions_or_routes(other: Minute) -> None:
    with pytest.raises(ValueError, match="version and route"):
        measure((ONE, other), START, START + 2 * MINUTE, HALF)


@pytest.mark.parametrize(
    "fields",
    [
        {"reads": -1},
        {"reads": True},
        {"slow": 1.0},
        {"slow": -1},
        {"slow": 2},
        {"failures": -1},
        {"failures": False},
        {"version": 0},
        {"key": " "},
        {"start": START.replace(tzinfo=None)},
        {"start": START + SECOND},
        {"first_slow": START.replace(tzinfo=None)},
        {"first_slow": START - SECOND},
        {"last_slow": START + MINUTE},
        {"last_slow": None},
        {"last_slow": START + SECOND},
        {"reads": 2, "slow": 2, "first_slow": START + SECOND},
        {"slow": 0},
        {"slowest": -SECOND},
        {"last_failure": START},
        {"failures": 1, "last_failure": START + MINUTE},
    ],
)
def test_rejects_invalid_minute_evidence(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(ONE, **fields)


@pytest.mark.parametrize(
    ("start", "end", "reset"),
    [
        (START + MINUTE, START, None),
        (START + SECOND, START + MINUTE, None),
        (START, START + MINUTE + SECOND, None),
        (START, START + MINUTE, START + timedelta(microseconds=1)),
        (START.replace(tzinfo=None), START + MINUTE, None),
        (START, START.replace(tzinfo=None), None),
        (START, START + MINUTE, START.replace(tzinfo=None)),
    ],
)
def test_rejects_invalid_boundaries(start: datetime, end: datetime, reset: datetime | None) -> None:
    with pytest.raises(ValueError):
        measure((ONE,), start, end, HALF, reset=reset)


@pytest.mark.parametrize("half_life", [timedelta(), -MINUTE])
def test_rejects_nonpositive_half_life(half_life: timedelta) -> None:
    with pytest.raises(ValueError, match="half-life"):
        measure((ONE,), START, START + MINUTE, half_life)
