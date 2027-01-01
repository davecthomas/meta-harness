"""Replay System Health decisions without a service, database or running clock."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import TypeAdapter

from meta_harness import errors
from meta_harness.health import deploys, policy, rules
from meta_harness.health.policy import Occurrence, SignalEvidence, decide

END = datetime(2026, 1, 9, 2, tzinfo=UTC)
SECOND = timedelta(seconds=1)
MINUTE = 60 * SECOND
HOUR = 60 * MINUTE
DAY = 24 * HOUR
LINES = rules.Lines()
FIRST = Occurrence(END - MINUTE, "a")
LAST = Occurrence(END, "b")
DEFECT = SignalEvidence("defect", END, END - 8 * DAY, END + MINUTE, (FIRST, LAST))
SETUP = replace(DEFECT, kind="setup", failures=(LAST,))
CHECK = SignalEvidence("scheduled", END, END - DAY, END + 7 * DAY, checked_at=END, passed=False, streak=1)


def test_every_signal_declares_its_contract() -> None:
    assert set(policy.SIGNALS) == {
        "latency",
        "defect",
        "work",
        "setup",
        "outage",
        "scheduled",
        "event",
        "repair",
        "monitoring",
        "impact",
    }
    with pytest.raises(errors.Fault):
        replace(policy.SIGNALS["scheduled"], interval=timedelta())
    with pytest.raises(errors.Fault):
        replace(policy.SIGNALS["defect"], owner="")
    with pytest.raises(errors.Fault):
        decide(replace(DEFECT, kind="unregistered"), None, LINES, END)


@pytest.mark.parametrize(
    ("failures", "expected"),
    [
        ((LAST,), "watching"),
        ((FIRST, replace(LAST, operation="a")), "watching"),
        ((Occurrence(END), Occurrence(END - SECOND)), "watching"),
        ((Occurrence(END - 4 * HOUR), Occurrence(END - 2 * HOUR), Occurrence(END)), "active"),
        ((Occurrence(END - 4 * HOUR), Occurrence(END - 2 * HOUR), Occurrence(END - HOUR)), "watching"),
        ((FIRST, Occurrence(END)), "watching"),
        ((FIRST, LAST), "active"),
        ((replace(FIRST, at=END - HOUR), LAST), "watching"),
        ((replace(FIRST, at=END - HOUR + SECOND), LAST), "active"),
        ((Occurrence(END - 6 * HOUR, "c"), Occurrence(END - 2 * HOUR, "a"), LAST), "watching"),
        ((Occurrence(END - 6 * HOUR + SECOND, "c"), Occurrence(END - 2 * HOUR, "a"), LAST), "active"),
        ((Occurrence(END - 4 * HOUR, "c"), Occurrence(END - 2 * HOUR, "a"), Occurrence(END - HOUR, "b")), "watching"),
    ],
)
def test_independent_final_failures_and_half_open_utc_hours(failures: tuple[Occurrence, ...], expected: str) -> None:
    answer = decide(replace(DEFECT, failures=failures), None, LINES, END)
    assert answer.status == expected
    assert answer.priority == (rules.NORMAL if expected == "active" else None)


def test_two_reports_of_one_operation_combine_confirmed_units_but_never_double_count() -> None:
    reports = (replace(FIRST, units=("t1",)), replace(FIRST, units=("t2", "t1")), replace(LAST, units=("t3",)))
    evidence = replace(DEFECT, failures=reports)
    assert decide(evidence, None, LINES, END).priority == "high"
    strict = rules.Lines(per_day=3, spread=4)
    assert decide(evidence, None, strict, END).priority == "normal"
    assert decide(replace(evidence, blocked=("t1", "t2", "t3")), None, strict, END).priority == "critical"


def test_a_new_setting_cannot_promote_old_counts_and_high_has_no_extra_day() -> None:
    low = decide(DEFECT, None, LINES, END)
    custom = replace(LINES, per_day=2)
    assert decide(DEFECT, low, custom, END).priority == "normal"
    high = decide(DEFECT, None, custom, END)
    assert high.priority == "high"
    assert decide(DEFECT, high, LINES, END).priority == "normal"
    assert decide(DEFECT, None, policy.SignalPolicy(custom, version=2), END).version == 2
    assert decide(DEFECT, None, custom, END) == high


def test_rewound_coverage_holds_the_last_answer_and_does_not_join_failures_across_a_gap() -> None:
    active = decide(DEFECT, None, LINES, END)
    earlier = replace(DEFECT, end=END - MINUTE)
    gap = decide(earlier, active, LINES, END)
    assert gap.status == "unknown" and gap.last_known == active
    lost = replace(DEFECT, since=END - SECOND)
    assert decide(lost, gap, LINES, END).status == "unknown"
    assert decide(DEFECT, gap, LINES, END) == active


def test_a_retry_resets_older_failures_but_not_a_later_instance() -> None:
    evidence = replace(DEFECT, checked_at=END - SECOND, passed=True)
    watching = decide(evidence, None, LINES, END)
    assert watching.status == "watching" and watching.last_failure == END
    again = replace(evidence, end=END + SECOND, failures=(FIRST, LAST, Occurrence(END + SECOND, "c")))
    assert decide(again, watching, LINES, again.end).status == "active"


def test_the_daily_line_drops_at_24_hours_and_does_not_count_a_restart() -> None:
    oldest = Occurrence(END - DAY + SECOND, "c")
    evidence = replace(DEFECT, failures=(oldest, FIRST, LAST))
    custom = replace(LINES, per_day=3)
    high = decide(evidence, None, custom, END)
    assert high.priority == "high"
    later = replace(evidence, end=END + SECOND)
    assert decide(later, high, custom, later.end).priority == "normal"
    deploy = replace(evidence, excluded=(deploys.Window(oldest.at, oldest.at + MINUTE),))
    assert decide(deploy, None, custom, END).priority == "normal"


def test_latest_run_uses_elapsed_failure_time_with_no_gap_over_two_hours() -> None:
    old = Occurrence(END - 6 * HOUR, "old")
    middle = Occurrence(END - 4 * HOUR, "middle")
    recent = Occurrence(END - 2 * HOUR, "recent")
    evidence = replace(DEFECT, failures=(old, middle, recent, LAST))
    assert decide(evidence, None, LINES, END).priority == "high"
    broken = replace(evidence, failures=(old, replace(middle, at=middle.at + SECOND), recent, LAST))
    assert decide(broken, None, LINES, END).priority == "normal"
    shorter = replace(evidence, failures=(replace(old, at=old.at + SECOND), middle, recent, LAST))
    later = replace(shorter, end=END + SECOND)
    assert decide(later, None, LINES, later.end).priority == "normal"


def test_batches_can_prove_hours_of_failure_but_not_a_daily_count() -> None:
    batches = (Occurrence(END - 4 * HOUR), Occurrence(END - 2 * HOUR), Occurrence(END))
    evidence = replace(DEFECT, failures=batches)
    assert decide(evidence, None, replace(LINES, per_day=3), END).priority == "normal"
    sustained = replace(evidence, failures=(Occurrence(END - 6 * HOUR), *batches))
    assert decide(sustained, None, LINES, END).priority == "high"


def test_work_needs_ten_confirmed_units_across_episodes_and_a_current_defect() -> None:
    nine = Occurrence(END - 6 * DAY, "prior", ("a", "b", "c", "d", "e", "f", "g", "h", "i"))
    prior = policy.Decision(1, "expired", "quiet", END - HOUR, reset=END - HOUR)
    own = replace(DEFECT, kind="work", failures=(nine, FIRST, replace(LAST, units=("i",))))
    assert decide(own, prior, LINES, END).status == "watching"
    tenth = replace(LAST, units=("j",))
    assert decide(replace(own, failures=(nine, tenth)), prior, LINES, END).status == "watching"
    shared = replace(own, failures=(nine, FIRST, tenth))
    assert decide(shared, prior, LINES, END).priority == "normal"
    outside = replace(own, failures=(replace(nine, at=END - 7 * DAY), FIRST, tenth))
    assert decide(outside, prior, LINES, END).status == "watching"


def test_weekly_investigation_survives_success_and_quiet_until_the_oldest_failure_leaves() -> None:
    first = Occurrence(END - 2 * DAY, "first")
    prior = Occurrence(END - DAY, "prior")
    day_two = replace(DEFECT, failures=(first, prior), end=prior.at)
    watching = decide(day_two, None, LINES, day_two.end)
    assert watching.status == "watching"
    passed = replace(day_two, end=END - HOUR, checked_at=END - HOUR, passed=True)
    recovered = decide(passed, watching, LINES, passed.end)
    assert recovered.reason == "recovered"
    third = replace(DEFECT, failures=(first, prior, LAST))
    high = decide(third, recovered, LINES, END)
    assert (high.reason, high.repeat, high.priority, high.signal_priority) == ("repeat", END, "high", None)
    morning = replace(third, end=END + 7 * HOUR, valid_until=END + 6 * DAY, checked_at=END + HOUR, passed=True)
    held = decide(morning, high, LINES, morning.end)
    assert held.repeat == END and held.priority == "high"
    later = replace(morning, end=END + 5 * DAY)
    assert decide(later, held, LINES, later.end).status == "expired"
    fixed = replace(third, fixed_at=END - DAY)
    assert decide(fixed, recovered, LINES, END).status == "watching"


def test_missing_weekly_history_cannot_end_a_repeat_or_prevent_a_short_test() -> None:
    evidence = replace(DEFECT, failures=(Occurrence(END - 2 * DAY, "c"), Occurrence(END - DAY, "a"), LAST))
    high = decide(evidence, None, LINES, END)
    gap = replace(evidence, since=END - DAY, failures=(LAST,))
    unknown = decide(gap, high, LINES, END)
    assert unknown.status == "unknown" and unknown.last_known == high
    assert decide(evidence, unknown, LINES, END) == high
    assert decide(replace(DEFECT, since=END - HOUR), None, LINES, END).status == "active"


def test_a_failure_every_four_hours_opens_only_on_the_third_day() -> None:
    history = tuple(Occurrence(END - 4 * n * HOUR, str(n)) for n in range(13))
    before = replace(DEFECT, end=END - 4 * HOUR, failures=history)
    watching = decide(before, None, LINES, before.end)
    assert watching.status == "watching"
    third = replace(before, end=END)
    high = decide(third, watching, LINES, END)
    assert high.priority == "high" and high.reason == "repeat" and high.signal_priority is None
    deploy = replace(third, excluded=(deploys.Window(END - 2 * DAY, END - 2 * DAY + MINUTE),))
    assert decide(deploy, watching, LINES, END).status == "watching"


def test_setup_rechecks_expire_immediately_and_cannot_revive_from_a_late_report() -> None:
    active = decide(SETUP, None, LINES, END)
    assert active.priority == "normal" and active.reason == "setup_unchecked"
    check = END + 10 * MINUTE
    passed = replace(SETUP, end=check, valid_until=check + HOUR, checked_at=check, passed=True)
    expired = decide(passed, active, LINES, check)
    assert (expired.status, expired.reason, expired.reset) == ("expired", "recovered", check)
    late = replace(passed, failures=(Occurrence(check - MINUTE),))
    assert decide(late, expired, LINES, check) == expired
    tied = replace(passed, failures=(Occurrence(check),))
    assert decide(tied, active, LINES, check).status == "active"
    newer = replace(passed, end=check + SECOND, failures=(Occurrence(check + SECOND),))
    assert decide(newer, expired, LINES, newer.end).status == "active"


def test_a_setting_that_recovered_stays_so_when_its_check_goes_out_of_date_with_no_new_failure() -> None:
    """Its check may run only while the problem is open (setup_feed), so it goes out of date once it is over."""
    check = END + 10 * MINUTE
    passed = replace(SETUP, end=check, valid_until=check + 6 * MINUTE, checked_at=check, passed=True)
    expired = decide(passed, decide(SETUP, None, LINES, END), LINES, check)
    later = check + HOUR
    assert decide(replace(passed, end=later), expired, LINES, later) == expired

    failed = Occurrence(later + MINUTE)
    failing = replace(passed, end=failed.at, failures=(LAST, failed))
    reopened = decide(failing, expired, LINES, failed.at)
    assert reopened.status == "unknown" and reopened.last_known == expired
    # The next check answers that failure too, so it does not count as new again once this check is out of date.
    check = failed.at + MINUTE
    again = replace(failing, end=check, valid_until=check + 6 * MINUTE, checked_at=check)
    recovered = decide(again, reopened, LINES, check)
    assert (recovered.status, recovered.reason, recovered.reset) == ("expired", "recovered", check)
    later = check + HOUR
    assert decide(replace(again, end=later), recovered, LINES, later) == recovered


def test_eight_day_setup_fails_even_during_a_deploy_but_a_stopped_check_is_unknown() -> None:
    restart = deploys.Window(END - MINUTE, END)
    old = replace(SETUP, failures=(Occurrence(END - 8 * DAY),), excluded=(restart,), checked_at=END, passed=False)
    current = decide(old, None, LINES, END)
    assert current.status == "active" and current.priority == "normal"
    unknown = decide(old, current, LINES, old.valid_until)
    assert unknown.status == "unknown" and unknown.priority is None and unknown.last_known == current
    assert decide(old, unknown, LINES, old.valid_until) == unknown
    assert decide(replace(old, passed=None), current, LINES, END).status == "unknown"
    assert (
        decide(
            replace(old, checked_at=END + SECOND, passed=True, end=END + SECOND), current, LINES, END + SECOND
        ).status
        == "expired"
    )


@pytest.mark.parametrize("kind", ["setup", "defect"])
def test_overlapping_deploys_pause_quiet_expiry_only_once(kind: str) -> None:
    restart = (deploys.Window(END + HOUR, END + 3 * HOUR), deploys.Window(END + 2 * HOUR, END + 4 * HOUR))
    evidence = replace(SETUP, kind=kind, excluded=restart, valid_until=END + 2 * DAY)
    active = decide(evidence, None, LINES, END)
    later = replace(evidence, end=END + DAY + 3 * HOUR - SECOND)
    assert decide(later, active, LINES, later.end).status != "expired"
    enough = replace(later, end=later.end + SECOND)
    expired = decide(enough, active, LINES, enough.end)
    assert (expired.status, expired.reason, expired.priority) == ("expired", "quiet", None)
    assert decide(replace(enough, since=END + SECOND), active, LINES, enough.end).status == "unknown"


def test_provisional_time_cannot_expire_an_availability_failure() -> None:
    failure = Occurrence(END - DAY, "request")
    pending = replace(DEFECT, failures=(failure,), quiet_through=END - MINUTE)
    watching = decide(pending, None, LINES, END)
    assert watching.status == "watching"
    settled = replace(pending, quiet_through=END)
    expired = decide(settled, watching, LINES, END)
    assert expired.status == "expired" and expired.reset == END


def test_outage_needs_three_recent_final_failures_then_five_quiet_minutes_to_demote() -> None:
    two = replace(DEFECT, kind="outage", valid_until=END + DAY)
    assert decide(two, None, LINES, END).status == "watching"
    outside = replace(two, failures=(Occurrence(END - 5 * MINUTE, "c"), FIRST, LAST))
    assert decide(outside, None, LINES, END).status == "watching"
    three = replace(two, failures=(Occurrence(END - 5 * MINUTE + SECOND, "c"), FIRST, LAST))
    active = decide(three, None, LINES, END)
    assert active.priority == "normal"
    later = replace(three, end=END + 5 * MINUTE - SECOND)
    assert decide(later, active, LINES, later.end).status == "active"
    quiet = replace(three, end=END + 5 * MINUTE)
    assert decide(quiet, active, LINES, quiet.end).status == "watching"
    end = replace(three, end=END + HOUR)
    assert decide(end, active, LINES, end.end).reason == "quiet"


def test_matching_outage_or_successful_retry_decides_before_counting_failures() -> None:
    outage = replace(DEFECT, kind="outage", checked_at=END, passed=False)
    active = decide(outage, None, LINES, END)
    assert active.status == "active"
    retry = replace(outage, end=END + SECOND, checked_at=END + SECOND, passed=True)
    assert decide(retry, active, LINES, retry.end).reason == "recovered"
    earlier = replace(retry, checked_at=END - 2 * SECOND)
    assert decide(earlier, None, LINES, retry.end).status == "watching"


def test_scheduled_check_streak_outlives_a_week_and_a_miss_is_never_a_result() -> None:
    first = decide(CHECK, None, LINES, END)
    assert first.status == "watching"
    second = replace(CHECK, end=END + 7 * DAY, checked_at=END + 7 * DAY, valid_until=END + 14 * DAY, streak=2)
    active = decide(second, first, LINES, second.end)
    assert active.priority == "normal"
    assert decide(second, active, LINES, END + 13 * DAY).status == "active"
    assert decide(second, active, LINES, second.valid_until).status == "unknown"
    assert decide(replace(second, missed=1), active, LINES, second.end).status == "unknown"
    passed = replace(second, checked_at=END + 13 * DAY, end=END + 13 * DAY, passed=True, streak=0)
    assert decide(passed, active, LINES, passed.end).status == "expired"


def test_the_first_success_clears_a_missed_first_run_without_opening_a_new_problem() -> None:
    missed = replace(CHECK, checked_at=None, streak=0, passed=None, missed=1)
    unknown = decide(missed, None, LINES, END)
    assert unknown.status == "unknown" and unknown.last_known is None
    passed = replace(CHECK, passed=True, streak=0)
    assert decide(passed, None, LINES, END) is None
    assert decide(passed, unknown, LINES, END).status == "expired"


@pytest.mark.parametrize(("missed", "level"), [(0, "high"), (1, "normal"), (2, "high")])
def test_monitoring_reads_coverage_even_when_the_source_is_down(missed: int, level: str) -> None:
    gap = SignalEvidence("monitoring", END, END, END, passed=False, missed=missed)
    answer = decide(gap, None, LINES, END)
    assert answer.priority == level
    restored = replace(gap, passed=True, missed=0, end=END + MINUTE)
    assert decide(restored, answer, LINES, restored.end).reason == "recovered"


def test_event_loss_stays_critical_during_a_deploy_until_reconciled_and_retested() -> None:
    event = replace(CHECK, kind="event", excluded=(deploys.Window(END - MINUTE, END),))
    assert decide(event, None, LINES, END).priority == "normal"
    lost = replace(event, loss=True, passed=True)
    critical = decide(lost, None, LINES, END)
    assert critical.priority == "critical"
    assert decide(lost, critical, LINES, lost.valid_until).priority == "critical"
    reconciled = replace(lost, loss=False)
    assert decide(reconciled, critical, LINES, END).priority == "critical"
    passed = replace(reconciled, checked_at=END + MINUTE, end=END + MINUTE)
    assert decide(passed, critical, LINES, passed.end).status == "expired"


def test_failed_repair_is_separate_from_the_symptom_and_ends_when_withdrawn() -> None:
    repair = replace(CHECK, kind="repair")
    active = decide(repair, None, LINES, END)
    assert active.reason == "repair" and active.priority == "normal"
    withdrawn = replace(repair, end=END + MINUTE, checked_at=END + MINUTE, passed=True)
    assert decide(withdrawn, active, LINES, withdrawn.end).status == "expired"
    assert decide(replace(DEFECT, failures=(), regression=True), None, LINES, END) is None
    assert decide(replace(DEFECT, failures=(LAST,), regression=True), None, LINES, END).status == "watching"
    assert decide(replace(DEFECT, regression=True), None, LINES, END).priority == "high"


def test_owner_blocks_survive_a_passing_setup_check_until_the_owner_releases_them() -> None:
    pending = replace(SETUP, blocked=("a", "a"))
    high = decide(pending, None, LINES, END)
    assert high.priority == "high"
    passed = replace(pending, checked_at=END + SECOND, passed=True, end=END + SECOND, blocked=("a", "b", "c"))
    critical = decide(passed, high, LINES, passed.end)
    assert critical.priority == "critical" and critical.reason == "blocked"
    one = decide(replace(passed, blocked=("a",)), critical, LINES, passed.end)
    assert one.priority == "high"
    released = decide(replace(passed, blocked=()), one, LINES, passed.end)
    assert released.status == "expired" and released.priority is None


def test_current_impact_precedes_the_log_and_overrides_missing_coverage() -> None:
    impact = SignalEvidence("impact", END, END, END, blocked=("a",))
    high = decide(impact, None, LINES, END)
    assert high.priority == "high"
    assert decide(replace(impact, deployment_block=True), high, LINES, END).priority == "critical"
    missing = decide(replace(impact, blocked=()), high, LINES, END)
    assert missing.status == "unknown" and missing.last_known == high
    adapter = TypeAdapter(policy.Decision)
    assert adapter.validate_json(adapter.dump_json(missing)) == missing
    released = replace(impact, blocked=(), valid_until=END + MINUTE)
    assert decide(released, missing, LINES, END).status == "expired"
