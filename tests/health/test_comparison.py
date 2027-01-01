"""A comparison can observe a change but never deliver it or claim unobserved time."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import (
    comparison,
    decision_store,
    decisions,
    deploys,
    impact_feed,
    latency,
    policy,
    rules,
    service,
)

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 10, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
EMPTY = service.Inputs({}, {}, NOW, True, True)
FIRST = decisions.result(
    "private-key",
    "planner",
    "defect",
    policy.Decision(1, "active", "defect", NOW, "high"),
    None,
    NOW,
    NOW + MINUTE,
    row={},
    filing="ask",
)
ROW = {
    "state": "suggested",
    "kind": "defect",
    "service": "planner",
    "priority": "high",
    "signature": "private-signature",
    "message": "private log line",
    "buttons": ["file_issue"],
    "check": {
        "at": NOW.isoformat(),
        "verdict": "bug",
        "generation": decisions.GENERATION,
        "key": FIRST.key,
        "episode": str(FIRST.episode),
    },
}
FOUND = replace(EMPTY, rows={ROW["signature"]: ROW})
ITEM = decisions.result(
    "private-key",
    "planner",
    "defect",
    FIRST.decision,
    FIRST,
    NOW,
    NOW + MINUTE,
    row=ROW,
    filing="ask",
    signature=ROW["signature"],
    confirmed=True,
)
EXPIRED = replace(ITEM, decision=policy.Decision(1, "expired", "quiet", NOW), step=decisions.Step())


@pytest.fixture
def trial(conn: psycopg.Connection) -> psycopg.Connection:
    """No comparison yet, and no task: a comparison also reads every blocked task there is, so one that another test
    left in this worker's database would count as a blocker Health missed."""
    migrations.apply(conn)
    conn.execute(
        "TRUNCATE planner.health_comparison, planner.health_followup, planner.health_owner_snapshot, "
        "planner.health_decision, planner.health_transition, planner.health_notice, planner.health_check_run, "
        "tasks.task CASCADE"
    )
    return conn


def test_a_removed_ask_is_audited_even_without_a_decision(trial: psycopg.Connection) -> None:
    comparison.observe(trial, FOUND, [], {}, NOW, True, mode="ask")
    with trial.transaction():
        trial.execute("SET TRANSACTION READ ONLY")
        report = comparison.report(trial)
    day = report["daily"][NOW.date()]
    assert (day["current_asks"], day["proposed_asks"], day["removed_asks"]) == (1, 0, 1)
    assert (day["current_attention"], day["proposed_attention"]) == (1, 0)
    [difference] = day["differences"]
    assert difference["current"] == "file" and difference["proposed"] is None
    assert difference["reason"] == "no_decision" and difference["version"] is None
    assert report["resolved_before_action"] is report["required_authority"] is report["avoidable"] is None
    assert "private" not in str(report)
    assert trial.execute("SELECT * FROM planner.health_notice").fetchall() == []


def test_same_pass_mode_and_episode_reason_are_used_without_rereading_settings(trial: psycopg.Connection) -> None:
    decision_store.save(trial, EXPIRED, {"filing": "ask"}, ITEM, live=False)
    comparison.observe(trial, FOUND, [EXPIRED], {ITEM.key: ITEM}, NOW, True)
    [change] = comparison.report(trial)["daily"][NOW.date()]["differences"]
    assert (change["signal"], change["service"], change["reason"], change["version"]) == (
        "defect",
        "planner",
        "quiet",
        1,
    )
    assert (change["current"], change["proposed"]) == ("file", None)


def test_no_saved_mode_is_unknown_not_zero_requests(trial: psycopg.Connection) -> None:
    comparison.observe(trial, FOUND, [], {}, NOW, True)
    day = comparison.report(trial)["daily"][NOW.date()]
    assert day["missing_mode"] and day["current_asks"] is None and day["removed_asks"] is None


def test_count_confirmed_live_approvals_once_per_episode(trial: psycopg.Connection) -> None:
    comparison.observe(trial, FOUND, [ITEM], {}, NOW, True, mode="ask")
    comparison.observe(trial, FOUND, [ITEM], {}, NOW + MINUTE, True, mode="ask")
    comparison.observe(trial, EMPTY, [EXPIRED], {ITEM.key: ITEM}, NOW + 2 * MINUTE, True, mode="ask")
    report = comparison.report(trial)
    assert report["required_authority"] == 1
    assert report["resolved_before_action"] is report["avoidable"] is None
    assert report["overdue_recovery"] is None
    assert "private" not in str(report)


def test_an_automatic_step_is_not_proof_that_an_ask_was_avoidable(trial: psycopg.Connection) -> None:
    attempted = replace(FOUND, rows={ITEM.signature: {**ROW, "filing_error": "private failure"}})
    automatic = replace(ITEM, step=decisions.Step("muxxy", "file", "confirmed"))
    comparison.observe(trial, attempted, [automatic], {}, NOW, True, mode="automatic")
    report = comparison.report(trial)
    assert report["daily"][NOW.date()]["removed_asks"] == 1
    assert report["required_authority"] is report["avoidable"] is None


def test_overdue_rechecks_count_failed_runs_not_missed_healthy_checks_or_samples(trial: psycopg.Connection) -> None:
    check = policy.SignalEvidence("scheduled", NOW, NOW, NOW + MINUTE, checked_at=NOW, passed=False)
    key = "check:planner:private-job"
    inputs = replace(EMPTY, signals={key: service.Signal("planner", check)})
    comparison.observe(trial, inputs, [], {}, NOW, True, mode="off")
    assert comparison.report(trial)["overdue_recovery"] == 0
    late = replace(check, end=NOW + MINUTE, missed=1)
    overdue = replace(
        EMPTY,
        signals={
            key: service.Signal("planner", late),
            "other": service.Signal("planner", replace(late, passed=True)),
            "no-result": service.Signal("planner", replace(late, passed=None, checked_at=None)),
        },
    )
    comparison.observe(trial, overdue, [], {}, NOW + MINUTE, False, mode="off")
    comparison.observe(trial, overdue, [], {}, NOW + 2 * MINUTE, False, mode="off")
    comparison.observe(trial, EMPTY, [], {}, NOW + 3 * MINUTE, True, mode="off")
    report = comparison.report(trial)
    assert report["overdue_recovery"] == 1
    assert "private" not in str(report)


def test_replays_do_not_inflate_waits_and_an_incomplete_pass_adds_no_time(trial: psycopg.Connection) -> None:
    comparison.observe(trial, FOUND, [ITEM], {}, NOW, True, mode="ask")
    comparison.observe(trial, FOUND, [ITEM], {}, NOW + MINUTE, True, mode="ask")
    comparison.observe(trial, EMPTY, [], {}, NOW + MINUTE, True, mode="off")
    comparison.observe(trial, FOUND, [ITEM], {}, NOW + 3 * MINUTE, True, mode="ask")
    comparison.observe(trial, EMPTY, [], {}, NOW + 4 * MINUTE, False, mode="off")
    report = comparison.report(trial)
    assert len(report["audit"]) == 2
    day = report["daily"][NOW.date()]
    assert day["current_wait_seconds"] == day["proposed_wait_seconds"] == day["complete_seconds"] == 180
    assert day["current_asks"] == day["proposed_asks"] == 1
    assert day["differences"] == []
    assert day["missing_owner"] and day["missed_blockers"] is None


def test_split_observed_wait_at_utc_midnight(trial: psycopg.Connection) -> None:
    before = NOW - timedelta(seconds=20)
    comparison.observe(trial, FOUND, [], {}, before, True, mode="ask")
    comparison.observe(trial, FOUND, [], {}, NOW + timedelta(seconds=40), True, mode="ask")
    daily = comparison.report(trial)["daily"]
    assert daily[before.date()]["current_wait_seconds"] == 20
    assert daily[NOW.date()]["current_wait_seconds"] == 40


def test_an_ask_counts_on_each_day_between_two_passes(trial: psycopg.Connection) -> None:
    comparison.observe(trial, FOUND, [ITEM], {}, NOW + 12 * HOUR, True, mode="ask")
    comparison.observe(trial, EMPTY, [], {}, NOW + 60 * HOUR, True, mode="off")
    daily = comparison.report(trial)["daily"]
    days = [daily[(NOW + n * 24 * HOUR).date()] for n in range(3)]
    assert [day["current_asks"] for day in days] == [1, 1, 1]
    assert [day["current_wait_seconds"] for day in days] == [12 * 3600, 24 * 3600, 12 * 3600]


def test_one_permission_asks_once_after_grouping(trial: psycopg.Connection) -> None:
    item = replace(
        ITEM, kind="setup", signature="", fix_at="github_app:actions=write", step=decisions.Step("person", "settings")
    )
    group = decisions.grouped({item.key: item, "other": replace(item, key="other")}, {})
    comparison.observe(trial, EMPTY, group, {}, NOW, True, mode="off")
    day = comparison.report(trial)["daily"][NOW.date()]
    assert day["proposed_asks"] == day["proposed_attention"] == 1
    assert day["proposed_duplicates"] == 0


def test_missed_unlinked_task_and_first_detection_use_the_owner_snapshot(trial: psycopg.Connection) -> None:
    block = impact_feed.Block(
        task_id="private-task", attempt=2, revision=3, cause="private-cause", blocked_at=NOW - MINUTE
    )
    decision_store.snapshot(trial, impact_feed.SOURCE, NOW, [block.model_dump(mode="json")])
    comparison.observe(trial, EMPTY, [], {}, NOW, True, mode="off")
    found = replace(ITEM, key=block.key, kind="impact", blocked=(block.task_id,), step=decisions.Step())
    comparison.observe(trial, EMPTY, [found], {}, NOW + MINUTE, True, mode="off")
    report = comparison.report(trial)
    day = report["daily"][NOW.date()]
    assert day["missed_blockers"] == 1
    assert day["detected_after_seconds"] == [120]
    assert "private" not in str(report)


@pytest.mark.parametrize("hours", [1, 6, 24])
def test_a_return_requires_the_whole_window_even_if_already_seen(trial: psycopg.Connection, hours: int) -> None:
    comparison.observe(trial, EMPTY, [EXPIRED], {ITEM.key: ITEM}, NOW, True, mode="off")
    end = NOW + hours * HOUR
    returned = decisions.result(
        ITEM.key,
        "planner",
        "defect",
        replace(ITEM.decision, last_failure=end),
        EXPIRED,
        end,
        end + MINUTE,
        row={},
        filing="off",
    )
    # Seed the unchanged, complete interval up to the last minute of this horizon.
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (end - MINUTE,))
    evidence = policy.SignalEvidence("defect", end - MINUTE, NOW, end + MINUTE)
    inputs = replace(EMPTY, signals={ITEM.key: service.Signal("planner", evidence)})
    comparison.observe(trial, inputs, [returned], {ITEM.key: EXPIRED}, end, True, mode="off")
    assert comparison.report(trial)["returns"][f"{hours}h"] == {"complete": 0, "returned": 0}
    inputs = replace(EMPTY, signals={ITEM.key: service.Signal("planner", replace(evidence, end=end))})
    comparison.observe(trial, inputs, [returned], {ITEM.key: returned}, end + timedelta(seconds=30), True, mode="off")
    assert comparison.report(trial)["returns"][f"{hours}h"] == {"complete": 1, "returned": 1}


@pytest.mark.parametrize(("minutes", "count"), [(-1, 0), (0, 0), (59, 1), (60, 1), (61, 0)])
def test_late_batch_uses_first_new_occurrence_and_settled_time(
    trial: psycopg.Connection, minutes: int, count: int
) -> None:
    # The expiry pass ran a minute behind its evidence. Both clocks start at the saved expiry.
    expired = replace(EXPIRED, decision=replace(EXPIRED.decision, reset=NOW))
    comparison.observe(trial, EMPTY, [expired], {ITEM.key: ITEM}, NOW + MINUTE, True, mode="off")
    received = NOW + 61 * MINUTE
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (received - MINUTE,))
    evidence = policy.SignalEvidence(
        "defect",
        received,
        NOW - 24 * HOUR,
        received + HOUR,
        failures=(
            policy.Occurrence(NOW - MINUTE, "old"),
            policy.Occurrence(NOW + MINUTE, "old"),
            policy.Occurrence(NOW + 2 * MINUTE, "deploy"),
            policy.Occurrence(NOW + minutes * MINUTE, "first"),
            policy.Occurrence(received, "latest"),
        ),
        excluded=(deploys.Window(NOW + 2 * MINUTE, NOW + 3 * MINUTE),),
        quiet_through=NOW + 59 * MINUTE,
    )
    inputs = replace(EMPTY, signals={ITEM.key: service.Signal("planner", evidence)})
    previous = {ITEM.key: expired}
    [returned] = service.evaluate(inputs, previous, rules.Lines(), "off", received)
    assert returned.episode != expired.episode and returned.decision.last_failure == received
    comparison.observe(trial, inputs, [returned], previous, received, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 0, "returned": 0}
    settled = replace(evidence, quiet_through=received)
    inputs = replace(inputs, signals={ITEM.key: service.Signal("planner", settled)})
    comparison.observe(trial, inputs, [returned], {ITEM.key: returned}, received + MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 1, "returned": count}


def test_episode_change_alone_cannot_date_a_return(trial: psycopg.Connection) -> None:
    comparison.observe(trial, EMPTY, [EXPIRED], {ITEM.key: ITEM}, NOW, True, mode="off")
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (NOW + HOUR - MINUTE,))
    evidence = policy.SignalEvidence("defect", NOW + HOUR, NOW - HOUR, NOW + 2 * HOUR)
    inputs = replace(EMPTY, signals={ITEM.key: service.Signal("planner", evidence)})
    returned = decisions.result(
        ITEM.key, "planner", "defect", ITEM.decision, EXPIRED, NOW + HOUR, NOW + 2 * HOUR, row={}, filing="off"
    )
    comparison.observe(trial, inputs, [returned], {ITEM.key: EXPIRED}, NOW + HOUR, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 1, "returned": 0}


@pytest.mark.parametrize(("minutes", "count"), [(0, 0), (59, 1), (61, 0)])
def test_impact_uses_the_owner_block_time_not_snapshot_time(
    trial: psycopg.Connection, minutes: int, count: int
) -> None:
    block = impact_feed.Block(
        task_id="private-task", attempt=2, revision=3, cause="private-cause", blocked_at=NOW + minutes * MINUTE
    )
    expired = replace(EXPIRED, kind="impact", key=block.key)
    comparison.observe(trial, EMPTY, [expired], {block.key: ITEM}, NOW, True, mode="off")
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (NOW + HOUR,))
    observed = NOW + 61 * MINUTE
    decision_store.snapshot(trial, impact_feed.SOURCE, observed, [block.model_dump(mode="json")])
    impact = policy.SignalEvidence(
        "impact", observed, observed, observed + MINUTE, checked_at=observed, passed=False, blocked=(block.task_id,)
    )
    inputs = replace(EMPTY, signals={block.key: service.Signal(impact_feed.SOURCE, impact)})
    previous = {block.key: expired}
    records = service.evaluate(inputs, previous, rules.Lines(), "off", observed)
    comparison.observe(trial, inputs, records, previous, observed, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 1, "returned": count}


@pytest.mark.parametrize(("complete", "counted"), [(False, 0), (True, 1)])
def test_only_an_incomplete_pass_permanently_censors_an_expiry(
    trial: psycopg.Connection, complete: bool, counted: int
) -> None:
    after = 30 * MINUTE
    comparison.observe(trial, EMPTY, [EXPIRED], {ITEM.key: ITEM}, NOW, True, mode="off")
    signal = service.Signal("planner", policy.SignalEvidence("defect", NOW + HOUR, NOW, NOW + 2 * HOUR))
    inputs = replace(EMPTY, signals={ITEM.key: signal})
    comparison.observe(trial, inputs, [EXPIRED], {ITEM.key: EXPIRED}, NOW + after, complete, mode="off")
    trial.execute(
        "UPDATE planner.health_comparison SET sampled_at=%s WHERE started_at=%s", (NOW + HOUR - MINUTE, NOW + after)
    )
    comparison.observe(trial, inputs, [EXPIRED], {ITEM.key: EXPIRED}, NOW + HOUR, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": counted, "returned": 0}


def test_a_new_complete_suffix_cannot_cover_earlier_lost_reports(trial: psycopg.Connection) -> None:
    comparison.observe(trial, EMPTY, [EXPIRED], {ITEM.key: ITEM}, NOW, True, mode="off")
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (NOW + HOUR - MINUTE,))
    signal = service.Signal("planner", policy.SignalEvidence("defect", NOW + HOUR, NOW + MINUTE, NOW + 2 * HOUR))
    inputs = replace(EMPTY, signals={ITEM.key: signal})
    comparison.observe(trial, inputs, [EXPIRED], {ITEM.key: EXPIRED}, NOW + HOUR, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 0, "returned": 0}


def test_next_scheduled_run_is_not_the_latest_result(trial: psycopg.Connection) -> None:
    job = replace(EXPIRED, kind="scheduled", key="check:planner:private-job")
    comparison.observe(trial, EMPTY, [job], {job.key: ITEM}, NOW, True, mode="off")
    trial.execute(
        "INSERT INTO planner.health_check_run(service,name,interval_seconds,timeout_seconds,started_at,ended_at,passed,missed) "
        "VALUES ('planner','private-job',10,5,%s,%s,false,0), ('planner','private-job',10,5,%s,%s,true,0)",
        (
            NOW + timedelta(seconds=5),
            NOW + timedelta(seconds=6),
            NOW + timedelta(seconds=15),
            NOW + timedelta(seconds=16),
        ),
    )
    check = policy.SignalEvidence(
        "scheduled", NOW + MINUTE, NOW, NOW + HOUR, checked_at=NOW + timedelta(seconds=16), passed=True
    )
    inputs = replace(EMPTY, signals={job.key: service.Signal("planner", check)})
    comparison.observe(trial, inputs, [job], {job.key: job}, NOW + MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["next_run"] == {"complete": 1, "failed": 1}


def test_first_failed_run_can_precede_the_latest_check_by_a_horizon(trial: psycopg.Connection) -> None:
    job = replace(EXPIRED, kind="scheduled", key="check:planner:private-job")
    comparison.observe(trial, EMPTY, [job], {job.key: ITEM}, NOW, True, mode="off")
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (NOW + HOUR,))
    received = NOW + 61 * MINUTE
    trial.execute(
        "INSERT INTO planner.health_check_run(service,name,interval_seconds,timeout_seconds,started_at,ended_at,passed,missed) "
        "VALUES ('planner','private-job',120,5,%s,%s,false,0), ('planner','private-job',120,5,%s,%s,false,0)",
        (NOW + 58 * MINUTE, NOW + 59 * MINUTE, NOW + HOUR, received),
    )
    check = policy.SignalEvidence(
        "scheduled", received, NOW + HOUR, received + HOUR, checked_at=received, passed=False, streak=2
    )
    inputs = replace(EMPTY, signals={job.key: service.Signal("planner", check)})
    previous = {job.key: job}
    records = service.evaluate(inputs, previous, rules.Lines(), "off", received)
    comparison.observe(trial, inputs, records, previous, received, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 1, "returned": 1}


@pytest.mark.parametrize(("seconds", "count"), [(1, 0), (2, 1)])
def test_edge_followup_waits_for_settled_requests(trial: psycopg.Connection, seconds: int, count: int) -> None:
    expired = NOW + timedelta(seconds=1)
    route = replace(EXPIRED, kind="latency", key="GET /private", decision=replace(EXPIRED.decision, end=expired))
    comparison.observe(trial, EMPTY, [route], {route.key: ITEM}, expired, True, mode="off")
    end = NOW + 24 * HOUR + MINUTE
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (end - MINUTE,))
    minute = latency.Minute(NOW, 0, failures=1, last_failure=NOW + timedelta(seconds=seconds))
    recent = policy.RouteEvidence((minute,), NOW, end, end + HOUR, False, True)
    settled = replace(recent, settled=True, end=end - MINUTE)
    inputs = replace(EMPTY, routes={"/private": (recent, settled)})
    comparison.observe(trial, inputs, [route], {route.key: route}, end, True, mode="off")
    assert comparison.report(trial)["returns"]["edge_24h"]["complete"] == 0
    inputs = replace(EMPTY, routes={"/private": (recent, replace(settled, end=end))})
    comparison.observe(trial, inputs, [route], {route.key: route}, end + MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["edge_24h"] == {"complete": 1, "slow_or_failed": count}


def test_slow_read_on_the_hour_needs_its_whole_minute_settled(trial: psycopg.Connection) -> None:
    route = replace(EXPIRED, kind="latency", key="GET /private")
    comparison.observe(trial, EMPTY, [route], {route.key: ITEM}, NOW, True, mode="off")
    at = NOW + HOUR
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (at,))
    minute = latency.Minute(at, 1, 1, at, at, MINUTE)
    recent = policy.RouteEvidence((minute,), NOW, at + MINUTE, at + HOUR, False, True)
    settled = replace(recent, settled=True, minutes=(), end=at)
    returned = decisions.result(
        route.key, "edge", "latency", ITEM.decision, route, at + MINUTE, at + HOUR, row={}, filing="off"
    )
    inputs = replace(EMPTY, routes={"/private": (recent, settled)})
    comparison.observe(trial, inputs, [returned], {route.key: route}, at + MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 0, "returned": 0}
    inputs = replace(EMPTY, routes={"/private": (recent, replace(recent, settled=True))})
    comparison.observe(trial, inputs, [returned], {route.key: returned}, at + 2 * MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 1, "returned": 1}


def test_availability_waits_for_the_reconciled_edge_minute(trial: psycopg.Connection) -> None:
    fault = replace(EXPIRED, source="edge", key="availability:GET /private")
    comparison.observe(trial, EMPTY, [fault], {fault.key: ITEM}, NOW, True, mode="off")
    at = NOW + HOUR
    trial.execute("UPDATE planner.health_comparison SET sampled_at=%s", (at,))
    evidence = policy.SignalEvidence(
        "defect", at + MINUTE, NOW - 24 * HOUR, at + HOUR, failures=(policy.Occurrence(at),), quiet_through=at
    )
    inputs = replace(EMPTY, signals={fault.key: service.Signal("edge", evidence)})
    previous = {fault.key: fault}
    records = service.evaluate(inputs, previous, rules.Lines(), "off", at + MINUTE)
    comparison.observe(trial, inputs, records, previous, at + MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 0, "returned": 0}
    settled = replace(evidence, quiet_through=at + MINUTE)
    inputs = replace(EMPTY, signals={fault.key: service.Signal("edge", settled)})
    comparison.observe(trial, inputs, records, {fault.key: records[0]}, at + 2 * MINUTE, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 1, "returned": 1}
