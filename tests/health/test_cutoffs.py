"""A settled reader position is not proof that every lower event was visible."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness import db, errors, migrations
from meta_harness.edge import slow
from meta_harness.events import following, problem, store as events
from meta_harness.health import (
    comparison,
    continuity,
    cutoffs,
    decision_store,
    decisions,
    deploys,
    edge_collection,
    edge_logs,
    edge_minutes,
    event_checks,
    evidence,
    filing,
    impact_feed,
    policy,
    preview,
    reading,
    report_feed,
    scheduled,
    service,
    settings,
    store,
    switch,
    trial,
)
from meta_harness.tasks import store as tasks

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 23, tzinfo=UTC)
END = NOW - reading.SETTLED
START = END - timedelta(hours=2)
SETTLED = NOW - edge_logs.RECONCILE


class Local:
    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def read(self, after: int, limit: int, **filters: str) -> dict:
        return {"events": events.read(self.conn, filters, after, limit)}


@pytest.fixture
def source(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:
    migrations.apply(conn)
    events.sync_registry(conn)
    tables = (
        "TRUNCATE events.event, planner.health_problem, planner.health_observation, planner.health_deploy, "
        "planner.health_report, planner.health_report_interval, planner.health_edge_cursor, planner.health_edge_record, "
        "planner.health_edge_probe, planner.health_edge_minute, planner.health_edge_pending, planner.health_owner_snapshot, "
        "planner.health_check, planner.health_check_run, planner.health_setup, tasks.task CASCADE"
    )
    legacy = "UPDATE planner.health_cursor SET position=0, deploy_position=0, read_through=NULL"
    reader = "UPDATE planner.health_report_reader SET position=0, revisit=0, checked_at=NULL, caught_up=false"
    conn.execute(tables)
    conn.execute(legacy)
    conn.execute(reader)
    monkeypatch.setattr(store, "PAGE", 2)
    try:
        yield conn
    finally:
        conn.execute(tables)
        conn.execute(legacy)
        conn.execute(reader)


def _interval(source: str, observations: tuple[str, ...] = ()) -> events.NewEvent:
    payload = {
        "source_id": source,
        "process_id": str(uuid4()),
        "since": (START - policy.SignalPolicy().window).isoformat(),
        "through": END.isoformat(),
        "observations": list(observations),
        "incomplete": False,
        "stopped": False,
    }
    return events.NewEvent(uuid4(), problem.INTERVAL, 1, END, source, payload=payload)


def _deploy(key: str) -> events.NewEvent:
    payload = {"state": "started", "commit": "abc", "deploy_id": key, "since": (START - reading.SETTLED).isoformat()}
    return events.NewEvent(uuid4(), deploys.EVENT, 1, START, "deploy", payload=payload)


def _minute(route: str) -> events.NewEvent:
    payload = dict(edge_minutes._totals([(START, 100, False)]), minute=START.isoformat(), route=route, revision=1)
    return events.NewEvent(uuid4(), "health_edge_minute", 1, END, "planner", payload=payload)


def _old() -> events.NewEvent:
    payload = {"service": "planner", "level": "ERROR", "signature": "old", "message": "Failed.", "count": 1}
    return events.NewEvent(uuid4(), problem.EVENT, 1, END, "planner", payload=payload)


def _settings(source: str, at: datetime) -> events.NewEvent:
    return events.NewEvent(uuid4(), "settings_checked", 1, at, source, payload={"service": source, "defaulted": []})


def _seed(conn: psycopg.Connection, *, legacy: bool = True) -> service.Inputs:
    identity = str(uuid4())
    payload = {
        **_old().payload,
        "signature": "a" * 24,
        "template_signature": "b" * 16,
        "source_id": "planner",
        "observation_id": identity,
        "first_at": END.isoformat(),
        "last_at": END.isoformat(),
        "logger": "planner",
        "path": "plan.py",
        "line": 1,
        "named": [],
        "earlier_named": [],
        "last_named": [],
    }
    events.append(
        conn,
        [
            _deploy("current"),
            *([_old()] if legacy else []),
            events.NewEvent(uuid4(), problem.EVENT, problem.VERSION, END, "planner", payload=payload),
            events.NewEvent(uuid4(), problem.EVENT, problem.VERSION, END, "planner", payload=payload),
            _interval("planner", (identity,)),
            _interval("tasks"),
            _interval("scheduler"),
            _interval("worker"),
            *[_settings(source, END) for source in report_feed.SOURCES],
        ],
    )
    conn.execute(
        "INSERT INTO planner.health_setup (source, checked_at, position, received_at, facts) "
        "SELECT source, time_utc, position, %s, '[]' FROM events.event WHERE event_type='settings_checked'",
        (NOW,),
    )
    local = Local(conn)
    deploys.ingest(conn, local, NOW)
    store.ingest(conn, local, NOW)
    report_feed._collect(local, NOW)
    decision_store.snapshot(conn, impact_feed.SOURCE, NOW, [])
    probe = scheduled.Check("planner", following.CHECK_NAME, 60, 60)
    probe.finish(probe.start(END), NOW, True)
    conn.execute(
        "INSERT INTO planner.health_edge_probe (slot, sent_at, observation) "
        "SELECT stamp - interval '1 minute', stamp, stamp::text FROM generate_series(%s, %s, interval '2 minutes') stamp",
        (START, END),
    )
    conn.execute(
        "INSERT INTO planner.health_edge_record (measured, identity, revision, trace, occurred_at, received_at, facts, matched) "
        "SELECT true, observation, 'r', observation, sent_at, sent_at, %s, true FROM planner.health_edge_probe",
        (Jsonb({"probe": True, "status": 200}),),
    )
    boundary = edge_collection._boundary(conn, NOW, None)
    conn.execute(
        "INSERT INTO planner.health_edge_cursor (started, checked, boundary, windows) VALUES (%s,%s,%s,%s)",
        (START, NOW, Jsonb(boundary), Jsonb(edge_minutes.windows(conn, NOW - store.WEEK))),
    )
    conn.execute(
        "INSERT INTO planner.health_edge_minute (minute, route, totals) VALUES (%s, '/test', %s)",
        (START, Jsonb(edge_minutes._totals([(START, 100, False)]))),
    )
    events.append(
        conn, [_minute("/test"), events.NewEvent(uuid4(), "health_edge_coverage", 1, NOW, "planner", payload=boundary)]
    )
    inputs = evidence.gather(conn, NOW, {}, {})
    continuity.save(conn, inputs.source_spans)
    return inputs


@pytest.fixture
def reviewed(source: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """Four weeks of unchanged comparison facts followed by a real replay of the retained sources."""
    source.execute(
        "TRUNCATE planner.health_comparison, planner.health_decision, planner.health_switch, planner.health_transition, "
        "planner.health_ask_audit, planner.health_ask_attempt, planner.health_followup, "
        "planner.health_notice, planner.health_repair_issue, planner.health_repair_task, planner.health_tracker_step, "
        "planner.health_repair_review, planner.filing, planner.goal, tasks.task CASCADE"
    )
    config = settings.snapshot(source, lock=False)
    version = trial.version(config.lines, filing.mode(config))
    first = NOW - trial.TRIAL
    source.execute(
        "INSERT INTO planner.health_comparison (generation, started_at, sampled_at, complete, facts) "
        "SELECT %s, t, least(t+interval '23 hours 59 minutes 30 seconds', %s), true, %s "
        "FROM generate_series(%s, %s, interval '24 hours') t",
        (decisions.GENERATION, NOW, Jsonb({"current": [], "proposed": [], "blocks": {}, "requests": []}), first, NOW),
    )
    source.execute(
        "UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL, completed_at=%s, "
        "delivery_ok=true, complete_since=%s, trial_policy=%s",
        (NOW, first, version),
    )
    try:
        yield source
    finally:
        source.execute(
            "UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL, completed_at=NULL, "
            "complete_since=NULL, trial_policy=NULL, trial_sources=NULL, delivery_ok=false"
        )
        source.execute(
            "TRUNCATE planner.health_comparison, planner.health_decision, planner.health_switch, "
            "planner.health_transition, planner.health_notice CASCADE"
        )


def test_the_switch_records_the_rechecked_clocks_and_replays_without_sending(reviewed: psycopg.Connection) -> None:
    _seed(reviewed, legacy=False)
    plan = switch.inspect(reviewed, now=NOW)
    assert [(row["id"], row["reason"]) for _, _, row in plan.rows() if row["blocked"]] == []
    run = uuid4()
    preview.prepare(reviewed, plan, run, plan.digest(), "pat", NOW)
    switch.apply(reviewed, run, "pat", now=NOW)
    assert decision_store.generation(reviewed).run_id == run
    assert reviewed.execute("SELECT applied_cutoffs FROM planner.health_switch WHERE id=%s", (run,)).fetchone() == (
        plan.cutoffs,
    )
    assert not reviewed.execute("SELECT 1 FROM planner.health_transition WHERE pending").fetchall()


def test_a_summary_without_individual_logs_tracks_each_route_without_inventing_reads(
    reviewed: psycopg.Connection,
) -> None:
    _seed(reviewed, legacy=False)
    message = "Reads of 3 pages ran over 0.5s in the last hour. The slowest: /a 2.00s, /b 1.20s, /c 0.90s"
    reviewed.execute(
        "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, first_seen, last_seen) "
        "VALUES ('summary','console',%s,'WARNING',%s,'defect',%s,%s)",
        (slow.MANY, message, END, END),
    )
    plan = switch.inspect(reviewed, now=NOW)
    rows = {row["id"]: row for row in plan.sources["problems"]}
    assert rows["problem:summary"]["scopes"] == ["GET /a", "GET /b", "GET /c"]
    assert rows["problem:summary"]["reason"] == "superseded"
    assert rows["decision:GET /a"]["status"] == "unknown"
    assert rows["decision:GET /a"]["blocked"]
    with pytest.raises(errors.NotNow):
        plan.require(plan.digest())


def test_a_check_warning_maps_to_the_later_real_probe(reviewed: psycopg.Connection) -> None:
    _seed(reviewed, legacy=False)
    reviewed.execute(
        "INSERT INTO planner.health_problem (signature, service, path, level, message, kind, first_seen, last_seen) "
        "VALUES ('arrival','planner',%s,'WARNING','Late','defect',%s,%s)",
        (event_checks.ARRIVAL, START, START),
    )
    plan = switch.inspect(reviewed, now=NOW)
    rows = {row["id"]: row for row in plan.sources["problems"]}
    key = f"check:planner:{following.CHECK_NAME}"
    assert rows["problem:arrival"]["key"] == key
    assert rows[f"decision:{key}"]["reason"] == "recovered"
    plan.require(plan.digest())


def test_a_deploy_only_log_must_still_match_the_reviewed_window(reviewed: psycopg.Connection) -> None:
    _seed(reviewed, legacy=False)
    reviewed.execute(
        "INSERT INTO planner.health_problem (signature, service, level, message, kind, first_seen, last_seen) "
        "VALUES ('restart','planner','WARNING','Restart','deploy',%s,%s)",
        (START, START),
    )
    reviewed.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
        "VALUES ('restart', 0, %s, 'planner', 'WARNING', 1)",
        (START,),
    )
    plan = switch.inspect(reviewed, now=NOW)
    [restart] = [row for row in plan.sources["problems"] if row["id"] == "problem:restart"]
    assert restart["reason"] == "deploy"
    plan.require(plan.digest())
    reviewed.execute("UPDATE planner.health_sighting SET at=%s WHERE signature='restart'", (END,))
    changed = switch.inspect(reviewed, now=NOW)
    assert changed.counts()["blocked"] == 1


def test_a_late_lower_event_after_approval_stops_the_real_switch(reviewed: psycopg.Connection) -> None:
    with db.session(autocommit=True) as other, other.transaction():
        events.append(other, [_deploy("late")])
        _seed(reviewed, legacy=False)
        plan = switch.inspect(reviewed, now=NOW)
        run = uuid4()
        preview.prepare(reviewed, plan, run, plan.digest(), "pat", NOW)
    with pytest.raises(errors.NotNow, match="deploy"):
        switch.apply(reviewed, run, "pat", now=NOW)
    assert decision_store.generation(reviewed).run_id is None
    assert not reviewed.execute("SELECT 1 FROM planner.health_switch WHERE applied_at IS NOT NULL").fetchall()


def _block(conn: psycopg.Connection) -> str:
    task, _ = tasks.create(
        conn, "ops", tasks.NewTask("jira:VL-4", "test/blocked", "bug", 0, "Fix it", "Repair", ["Test"])
    )
    tasks.set_status(conn, task["id"], "running")
    tasks.set_status(conn, task["id"], "failed", "It broke.", reason_kind="sandbox_broke")
    return task["id"]


def test_a_new_block_after_approval_stops_apply_before_the_next_collection(reviewed: psycopg.Connection) -> None:
    _seed(reviewed, legacy=False)
    plan = switch.inspect(reviewed, now=NOW)
    run = uuid4()
    preview.prepare(reviewed, plan, run, plan.digest(), "pat", NOW)
    _block(reviewed)
    with pytest.raises(errors.NotNow, match="task service"):
        switch.apply(reviewed, run, "pat", now=NOW)
    assert decision_store.generation(reviewed).run_id is None


def test_a_block_missing_from_the_snapshot_still_counts_as_missed(reviewed: psycopg.Connection) -> None:
    inputs = _seed(reviewed, legacy=False)
    task = _block(reviewed)
    reviewed.execute(
        "UPDATE tasks.health_impact SET blocked_at=%s WHERE task_id=%s", (NOW + timedelta(seconds=1), task)
    )
    comparison.observe(reviewed, inputs, [], {}, NOW + decisions.MINUTE, True, mode="off")
    assert comparison.report(reviewed)["daily"][NOW.date()]["missed_blockers"] == 1


def test_a_block_released_between_samples_still_counts_as_missed(reviewed: psycopg.Connection) -> None:
    inputs = _seed(reviewed, legacy=False)
    task = _block(reviewed)
    reviewed.execute("UPDATE tasks.task SET status='canceled' WHERE id=%s", (task,))
    reviewed.execute(
        "UPDATE tasks.health_impact SET blocked_at=%s, released_at=%s WHERE task_id=%s",
        (NOW + timedelta(seconds=1), NOW + timedelta(seconds=2), task),
    )
    comparison.observe(reviewed, inputs, [], {}, NOW + decisions.MINUTE, True, mode="off")
    assert comparison.report(reviewed)["daily"][NOW.date()]["missed_blockers"] == 1


def test_a_new_settings_report_stops_apply_until_the_collector_reads_it(reviewed: psycopg.Connection) -> None:
    _seed(reviewed, legacy=False)
    plan = switch.inspect(reviewed, now=NOW)
    run = uuid4()
    preview.prepare(reviewed, plan, run, plan.digest(), "pat", NOW)
    events.append(reviewed, [_settings("worker", NOW)])
    with pytest.raises(errors.NotNow, match="settings reports"):
        switch.apply(reviewed, run, "pat", now=NOW)
    assert decision_store.generation(reviewed).run_id is None


def test_read_only_replay_records_each_service_and_the_settled_edge_clock(source: psycopg.Connection) -> None:
    inputs = _seed(source)
    assert inputs.complete and inputs.delivery_ok
    with source.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        result, refusal = cutoffs.check(source, inputs, NOW)
    assert not refusal
    assert result["services"].keys() == set(report_feed.SOURCES)
    assert result["services"]["worker"]["position"] == result["positions"][2]
    assert result["services"]["planner"]["position"] < result["positions"][2]
    assert datetime.fromisoformat(result["reports"]) == END
    assert datetime.fromisoformat(result["edge"]["settled"]) == SETTLED
    assert 0 < result["edge"]["settled_minute_position"] < result["edge"]["position"]
    assert datetime.fromisoformat(result["impact"]["at"]) == NOW
    assert result["checks"]["planner:events check"] > 0


@pytest.mark.parametrize(
    ("late", "reason"),
    [
        (_old(), "old Health"),
        (_deploy("late"), "deploy"),
        (_interval("planner"), "service reports"),
        (_minute("/late"), "edge"),
    ],
)
def test_a_late_lower_position_blocks_the_next_replay(
    source: psycopg.Connection, late: events.NewEvent, reason: str
) -> None:
    with db.session(autocommit=True) as other, other.transaction():
        events.append(other, [late])
        inputs = _seed(source)
        assert not cutoffs.check(source, inputs, NOW)[1]
    assert reason in cutoffs.check(source, inputs, NOW)[1]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("UPDATE planner.health_cursor SET read_through=NULL", "old Health"),
        ("UPDATE planner.health_cursor SET deploy_position=position", "deploy"),
        ("DELETE FROM planner.health_observation", "old Health"),
        ("UPDATE planner.health_report_reader SET checked_at=checked_at+interval '1 second'", "service reports"),
        ("UPDATE planner.health_report SET received_at=received_at+interval '1 second'", "service reports"),
        (
            "UPDATE planner.health_report SET position=(SELECT deploy_position FROM planner.health_cursor)",
            "service reports",
        ),
        ("UPDATE planner.health_edge_minute SET revision=2", "edge"),
        ("DELETE FROM planner.health_edge_probe WHERE slot=(SELECT max(slot) FROM planner.health_edge_probe)", "edge"),
        ("INSERT INTO planner.health_edge_pending (event) VALUES ('{}')", "edge"),
        ("UPDATE planner.health_owner_snapshot SET failed_at=checked_at", "task service"),
        ("UPDATE planner.health_setup SET facts='[\"MISSING\"]' WHERE source='planner'", "settings reports"),
    ],
)
def test_local_gaps_block_a_switch_even_with_a_current_decision(
    source: psycopg.Connection, change: str, reason: str
) -> None:
    inputs = _seed(source)
    source.execute(change)
    assert reason in cutoffs.check(source, inputs, NOW)[1]
