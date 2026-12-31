"""A comparison can observe a change but never deliver it or claim unobserved time."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import comparison, decision_store, decisions, impact_feed, latency, policy, service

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
    migrations.apply(conn)
    conn.execute(
        "TRUNCATE planner.health_comparison, planner.health_followup, planner.health_owner_snapshot, "
        "planner.health_decision, planner.health_transition, planner.health_notice, planner.health_check_run"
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


def test_replays_do_not_inflate_waits_and_a_stall_adds_no_time(trial: psycopg.Connection) -> None:
    comparison.observe(trial, FOUND, [ITEM], {}, NOW, True, mode="ask")
    comparison.observe(trial, FOUND, [ITEM], {}, NOW + MINUTE, True, mode="ask")
    comparison.observe(trial, EMPTY, [], {}, NOW + MINUTE, True, mode="off")
    comparison.observe(trial, FOUND, [ITEM], {}, NOW + 3 * MINUTE, True, mode="ask")
    comparison.observe(trial, EMPTY, [], {}, NOW + 4 * MINUTE, False, mode="off")
    report = comparison.report(trial)
    assert len(report["audit"]) == 3
    day = report["daily"][NOW.date()]
    assert day["current_wait_seconds"] == day["proposed_wait_seconds"] == day["complete_seconds"] == 60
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
        ITEM.key, "planner", "defect", ITEM.decision, EXPIRED, end, end + MINUTE, row={}, filing="off"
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


@pytest.mark.parametrize(("after", "complete"), [(MINUTE, False), (2 * MINUTE, True)])
def test_a_gap_permanently_censors_an_expiry(trial: psycopg.Connection, after: timedelta, complete: bool) -> None:
    comparison.observe(trial, EMPTY, [EXPIRED], {ITEM.key: ITEM}, NOW, True, mode="off")
    signal = service.Signal("planner", policy.SignalEvidence("defect", NOW + HOUR, NOW, NOW + 2 * HOUR))
    inputs = replace(EMPTY, signals={ITEM.key: signal})
    comparison.observe(trial, inputs, [EXPIRED], {ITEM.key: EXPIRED}, NOW + after, complete, mode="off")
    trial.execute(
        "UPDATE planner.health_comparison SET sampled_at=%s WHERE started_at=%s", (NOW + HOUR - MINUTE, NOW + after)
    )
    comparison.observe(trial, inputs, [EXPIRED], {ITEM.key: EXPIRED}, NOW + HOUR, True, mode="off")
    assert comparison.report(trial)["returns"]["1h"] == {"complete": 0, "returned": 0}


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


@pytest.mark.parametrize(("seconds", "count"), [(1, 0), (2, 1)])
def test_edge_followup_waits_for_settled_requests(trial: psycopg.Connection, seconds: int, count: int) -> None:
    route = replace(EXPIRED, kind="latency", key="GET /private")
    expired = NOW + timedelta(seconds=1)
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
