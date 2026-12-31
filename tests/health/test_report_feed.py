"""Only an unbroken chain of process receipts can show a quiet service."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from meta_harness import migrations, passes, problems
from meta_harness.events import problem
from meta_harness.health import (
    decision_store,
    edge_collection,
    event_checks,
    evidence,
    impact_feed,
    policy,
    reading,
    report_feed as feed,
    rules,
    scheduled,
    service,
    setup_feed,
    store,
)

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 31, 15, tzinfo=UTC)
END = NOW - reading.SETTLED
MINUTE = timedelta(minutes=1)
START = END - MINUTE
PROCESS = str(UUID(int=500))
SECOND = str(UUID(int=501))
SIGNATURE = "a" * 24


@pytest.fixture(autouse=True)
def fresh(conn: psycopg.Connection) -> None:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_report, planner.health_report_interval, planner.health_deploy")
    conn.execute(
        "UPDATE planner.health_report_reader SET position = 0, revisit = 0, checked_at = NULL, caught_up = false"
    )


class Events:
    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows = list(rows)

    def read(self, after: int, limit: int, *, event_type: str, since: str) -> dict[str, Any]:
        assert set(event_type.split(",")) == {problem.EVENT, problem.INTERVAL}
        return {"events": [r for r in self.rows if r["position"] > after and r["time_utc"] >= since][:limit]}


def interval(
    position: int,
    since: datetime = START,
    through: datetime = END,
    source: str = "planner",
    **fields: Any,
) -> dict[str, Any]:
    return {
        "event_type": problem.INTERVAL,
        "schema_version": 1,
        "source": source,
        "position": position,
        "time_utc": through.isoformat(),
        "payload": {
            "source_id": source,
            "process_id": PROCESS,
            "since": since.isoformat(),
            "through": through.isoformat(),
            "observations": [],
            "incomplete": False,
            "stopped": False,
            **fields,
        },
    }


def report(position: int, at: datetime = END, source: str = "planner", **fields: Any) -> dict[str, Any]:
    return {
        "event_type": problem.EVENT,
        "schema_version": problem.VERSION,
        "source": source,
        "position": position,
        "time_utc": END.isoformat(),
        "payload": {
            "source_id": source,
            "observation_id": str(UUID(int=position)),
            "service": source,
            "level": "ERROR",
            "logger": "planner",
            "path": "plan.py",
            "line": 1,
            "message": "The check failed.",
            "count": 1,
            "signature": SIGNATURE,
            "template_signature": "b" * 16,
            "first_at": at.isoformat(),
            "last_at": at.isoformat(),
            "named": [],
            "earlier_named": [],
            "last_named": [],
            **fields,
        },
    }


async def test_idle_coverage_and_expiry_need_no_new_event(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW

    monkeypatch.setattr(feed, "datetime", Clock)
    await feed.collect(Events(interval(1), interval(2, END, NOW)))
    found = feed.coverage(conn, NOW)
    assert found["planner"].complete and found["planner"].since == START and found["planner"].end == END
    assert not found["tasks"].complete and not found["scheduler"].complete and not found["worker"].complete
    assert feed.coverage(conn, END + 5 * MINUTE)["planner"].complete
    assert not feed.coverage(conn, END + 5 * MINUTE + timedelta.resolution)["planner"].complete
    assert feed.reports(conn, NOW) == []


def test_a_late_lower_position_restores_only_its_own_receipt(conn: psycopg.Connection) -> None:
    wanted = str(UUID(int=1))
    events = Events(interval(2, observations=[wanted]), interval(3, source="tasks", observations=[wanted]))
    feed._collect(events, NOW)
    assert not feed.coverage(conn, NOW)["planner"].complete
    events.rows.insert(0, report(1))
    feed._collect(events, NOW)
    found = feed.coverage(conn, NOW)
    assert found["planner"].complete and not found["tasks"].complete
    assert feed.reports(conn, NOW) == [
        feed.Report(f"planner:{SIGNATURE}", SIGNATURE, "planner", "defect", END, None, None)
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {**interval(1), "schema_version": 2},
        {**report(1), "schema_version": 8},
        interval(1, incomplete=True),
        interval(1, source_id="scheduler"),
        report(1, count=True),
        report(1, service="tasks"),
        report(1, last_at=NOW.isoformat()),
    ],
)
def test_a_bad_event_breaks_only_its_source(conn: psycopg.Connection, bad: dict[str, Any]) -> None:
    feed._collect(Events(bad, interval(2), interval(3, source="tasks")), NOW)
    found = feed.coverage(conn, NOW)
    assert not found["planner"].complete and found["tasks"].complete
    assert not feed.reports(conn, NOW)


def test_a_new_copy_cannot_cover_a_dead_one_until_its_final_receipt_arrives(conn: psycopg.Connection) -> None:
    before = START - 6 * MINUTE
    events = Events(interval(1, before - MINUTE, before), interval(3, before, END, process_id=SECOND))
    feed._collect(events, NOW)
    stale = feed.coverage(conn, NOW)["planner"]
    assert stale.end == before and not stale.complete
    events.rows.insert(1, interval(2, before, START, stopped=True))
    feed._collect(events, NOW)
    joined = feed.coverage(conn, NOW)["planner"]
    assert joined.complete and joined.since == before - MINUTE and joined.end == END


def test_a_hole_resets_covered_time_until_replayed_even_when_a_copy_is_healthy(conn: psycopg.Connection) -> None:
    before = START - 2 * MINUTE
    events = Events(interval(1, before, before + MINUTE), interval(3), interval(4, before, END, process_id=SECOND))
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].since == START
    events.rows.insert(1, interval(2, before + MINUTE, START))
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].since == before


@pytest.mark.parametrize("sent", [END - timedelta(seconds=1), END + timedelta(seconds=1)])
def test_expiring_one_side_of_a_match_does_not_create_a_gap(conn: psycopg.Connection, sent: datetime) -> None:
    events = Events(
        {**report(1, START), "time_utc": sent.isoformat()},
        {**interval(2, observations=[str(UUID(int=1))]), "time_utc": max(sent, END).isoformat()},
    )
    feed._collect(events, NOW + MINUTE)
    floor = min(sent, END)
    later = floor + store.WEEK
    events.rows.append(interval(3, END, later - reading.SETTLED))
    feed._collect(events, later)
    span = feed.coverage(conn, later)["planner"]
    assert span.complete and span.since == floor


def test_a_missing_receipt_on_the_oldest_retained_interval_still_breaks_coverage(conn: psycopg.Connection) -> None:
    floor = NOW - store.WEEK
    after = floor + timedelta.resolution
    events = Events(interval(1, floor - MINUTE, after, observations=[str(UUID(int=2))]), interval(3, after, END))
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].since == after


def test_a_restart_straddling_the_retention_floor_is_not_a_hole(conn: psycopg.Connection) -> None:
    floor = NOW - store.WEEK
    feed._collect(Events(interval(1, floor + MINUTE, END)), NOW)
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at) VALUES ('restart', 'abc', %s, %s)",
        (floor - MINUTE, floor),
    )
    assert feed.coverage(conn, NOW)["planner"].since == floor


def test_a_gap_and_recovery_in_one_collection_break_the_trial_without_a_problem(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = Events(
        interval(1), interval(2, source="tasks"), interval(3, source="worker"), interval(4, source="scheduler")
    )
    feed._collect(events, NOW)
    monkeypatch.setattr(scheduled, "coverage", Mock(return_value=[]))
    monkeypatch.setattr(setup_feed, "read", Mock(return_value={}))
    monkeypatch.setattr(evidence, "_checks", Mock(return_value=({}, True)))
    monkeypatch.setattr(edge_collection, "coverage", Mock(return_value=True))
    edge = feed.Coverage(START, END, NOW + 2 * MINUTE, True, END)
    monkeypatch.setattr(edge_collection, "console", Mock(return_value=(edge, [])))
    monkeypatch.setattr(edge_collection, "read", Mock(return_value={}))
    monkeypatch.setattr(edge_collection, "availability", Mock(return_value={}))
    with conn.transaction(force_rollback=True):
        conn.execute("TRUNCATE planner.health_comparison, planner.health_owner_snapshot")
        conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, complete_since=NULL")
        decision_store.snapshot(conn, impact_feed.SOURCE, NOW, [])
        first = evidence.gather(conn, NOW, {}, {})
        service.commit(conn, decision_store.generation(conn), first, {}, rules.Lines(), "ask", NOW)
        prior = decision_store.generation(conn)
        assert prior.complete_since == NOW

        events.rows.extend([interval(5, END, END + MINUTE / 2, incomplete=True), interval(6, END + MINUTE / 2, NOW)])
        later = NOW + MINUTE
        feed._collect(events, later)
        assert feed.coverage(conn, later)["planner"].complete
        current = evidence.gather(conn, later, {}, {})
        assert current.complete
        assert service.evaluate(current, {}, rules.Lines(), "ask", later) == []
        assert not service.covered(current, [], later)
        service.commit(conn, prior, current, {}, rules.Lines(), "ask", later)
        assert decision_store.generation(conn).complete_since is None
        assert conn.execute(
            "SELECT complete FROM planner.health_comparison WHERE started_at=%s", (later,)
        ).fetchone() == (False,)
        restart = later + MINUTE / 2
        clean = evidence.gather(conn, restart, {}, {})
        service.commit(conn, decision_store.generation(conn), clean, {}, rules.Lines(), "ask", restart)
        assert decision_store.generation(conn).complete_since == restart


def test_a_failed_read_revokes_coverage_until_the_next_complete_read(conn: psycopg.Connection) -> None:
    class Down:
        def read(self, *args: Any, **kwargs: Any) -> None:
            raise ConnectionError

    events = Events(interval(1))
    feed._collect(events, NOW)
    with pytest.raises(ConnectionError):
        feed._collect(Down(), NOW)
    assert not feed.coverage(conn, NOW)["planner"].complete
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].complete


def test_a_full_page_proves_nothing_until_the_reader_catches_up(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "PAGE", 1)
    monkeypatch.setattr(store, "PAGES", 1)
    events = Events(interval(1, observations=[str(UUID(int=2))]), report(2))
    feed._collect(events, NOW)
    assert not feed.coverage(conn, NOW)["planner"].complete
    feed._collect(events, NOW)
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].complete
    assert len(feed.reports(conn, NOW)) == 1


def test_a_quiet_receipt_cannot_hide_a_batch_missing_from_the_list(conn: psycopg.Connection) -> None:
    events = Events(report(1), interval(2))
    feed._collect(events, NOW)
    assert not feed.coverage(conn, NOW)["planner"].complete
    events.rows.append(interval(3, END, NOW, observations=[str(UUID(int=1))]))
    feed._collect(events, NOW + MINUTE)
    assert feed.coverage(conn, NOW + MINUTE)["planner"].complete


def test_pages_from_a_failed_read_do_not_advance_the_snapshot(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Interrupted(Events):
        def read(self, after: int, limit: int, **filters: str) -> dict[str, Any]:
            if after:
                raise ConnectionError
            return super().read(after, limit, **filters)

    monkeypatch.setattr(store, "PAGE", 1)
    with pytest.raises(ConnectionError):
        feed._collect(Interrupted(report(1)), NOW)
    assert feed.reports(conn, NOW) == []
    feed._collect(Events(report(1)), NOW + MINUTE)
    assert len(feed.reports(conn, NOW + MINUTE)) == 1


def test_a_held_batch_names_no_operations_and_never_moves_to_delivery_time(conn: psycopg.Connection) -> None:
    last = END - timedelta(days=3)
    named = ["t-111111111111", "g-222222222222"]
    batch = report(1, last, count=100, first_at=(last - MINUTE).isoformat(), named=named, earlier_named=named)
    events = Events(batch, {**batch, "position": 2}, interval(3, observations=[str(UUID(int=1))]))
    feed._collect(events, NOW)
    feed._collect(events, NOW + MINUTE)
    [kept] = feed.reports(conn, NOW)
    assert kept.at == last and kept.operation is None
    assert conn.execute("SELECT occurrences, reported_at, received_at FROM planner.health_report").fetchone() == (
        100,
        END,
        NOW,
    )
    assert feed.reports(conn, last + store.WEEK) == []
    feed._collect(events, NOW + store.WEEK)
    assert conn.execute("SELECT count(*) FROM planner.health_report").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM planner.health_report_interval").fetchone() == (0,)


@pytest.mark.parametrize("source", ["planner", "tasks", "scheduler"])
async def test_two_turns_open_a_defect_but_duplicate_lines_in_one_turn_count_once(
    conn: psycopg.Connection, source: str
) -> None:
    events = Events()

    def emit(kind: str, payload: dict[str, Any], **fields: Any) -> None:
        events.rows.append(
            {**report(len(events.rows) + 1, source=source), **fields, "event_type": kind, "payload": payload}
        )

    reporter = problems.Reporter(source, emit, wall=END.timestamp)

    async def fail() -> None:
        reporter.emit(logging.LogRecord(source, logging.ERROR, "work.py", 1, "Failed to save.", (), None))

    async def turn() -> None:
        await fail()
        await passes.part("nested", fail)

    await passes.run("first turn", turn)
    await passes.run("second turn", fail)
    assert problem.current.get() is None
    assert len(events.rows) == 1
    reporter.close()
    assert [event["payload"]["count"] for event in events.rows] == [1, 2]
    feed._collect(events, NOW)
    first, duplicate, second = feed.reports(conn, NOW)
    assert first.operation and first.operation == duplicate.operation != second.operation
    coverage = {source: feed.Coverage(START, END, NOW + MINUTE, True)}
    signals = evidence._reports([first, duplicate, second], coverage, {}, (), NOW, {}, {})
    facts = signals[first.key].evidence
    assert len(policy._history(facts)) == 2
    assert policy.decide(facts, None, rules.Lines(), NOW).status == "active"


def test_a_batch_preserves_operation_times_on_both_sides_of_a_restart(conn: psycopg.Connection) -> None:
    restart = END - 7 * MINUTE
    before = restart - MINUTE
    ids = [
        "a3826733-afc7-498e-9907-a885096322cb",
        "b3826733-afc7-498e-9907-a885096322cb",
        "c3826733-afc7-498e-9907-a885096322cb",
    ]
    event = report(1, count=3, first_at=before.isoformat())
    event["tags"] = {
        "health_operations": [[END.isoformat(), ids[2]], [before.isoformat(), ids[0]], [restart.isoformat(), ids[1]]]
    }
    feed._collect(Events(event), NOW)
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at) VALUES ('restart', 'abc', %s, %s)",
        (restart, restart + timedelta(seconds=10)),
    )
    first, last = feed.reports(conn, NOW)
    assert (first.operation, first.at) == (ids[0], before)
    assert (last.operation, last.at) == (ids[2], END)


@pytest.mark.parametrize(
    "bad", [[], [None], [["invalid", None]], [[END.isoformat(), "invalid"]], [[START.isoformat(), None]]]
)
def test_an_invalid_operation_list_cannot_prove_independent_failures(conn: psycopg.Connection, bad: list) -> None:
    event = report(1, count=2)
    event["tags"] = {"health_operations": [[END.isoformat(), "d3826733-afc7-498e-9907-a885096322cb"], *bad]}
    feed._collect(Events(event), NOW)
    [kept] = feed.reports(conn, NOW)
    assert kept.operation is None


def test_console_errors_do_not_require_a_continuous_service_heartbeat(conn: psycopg.Connection) -> None:
    feed._collect(Events(report(1, source="console"), interval(2)), NOW)
    [kept] = feed.reports(conn, NOW)
    assert kept.key == f"console:{SIGNATURE}"
    assert feed.coverage(conn, NOW)["planner"].complete
    assert "console" not in feed.coverage(conn, NOW)


@pytest.mark.parametrize(
    ("tag", "count"),
    [("invalid", 1), (PROCESS, 1), (123, 1), ("d3826733-afc7-498e-9907-a885096322cb", 2)],
)
def test_a_bad_operation_id_or_shared_batch_proves_only_timing(
    conn: psycopg.Connection, tag: object, count: int
) -> None:
    event = {**report(1, count=count), "tags": {"health_operation": tag}}
    feed._collect(Events(event), NOW)
    [kept] = feed.reports(conn, NOW)
    assert kept.operation is None


def test_only_structured_operations_prove_independent_repeats(conn: psycopg.Connection) -> None:
    key = f"worker:{PROCESS}"
    failure = {"scoped_key": key, "cause": "Fault", "failure_id": str(UUID(int=1)), "final_attempt": 3}
    first = report(1, START, "worker", service="run service", failure=failure)
    first["tags"] = {"health_operation": "d3826733-afc7-498e-9907-a885096322cb"}
    again = report(3, END, "worker", failure={**failure, "failure_id": str(UUID(int=3))})
    feed._collect(Events(first, {**first, "position": 2}, again), NOW)
    assert feed.reports(conn, NOW) == [
        feed.Report(key, SIGNATURE, "worker", "defect", START, failure["failure_id"], None),
        feed.Report(key, SIGNATURE, "worker", "defect", END, str(UUID(int=3)), None),
    ]


def test_only_reportable_records_enter_the_comparison(conn: psycopg.Connection) -> None:
    events = Events(
        report(1, logger="meta_harness.edge.slow_reads.v1/tasks"),
        report(2, logger="meta_harness.edge.slow_pages"),
        report(3, level="WARNING", message="It will retry."),
        report(4, logger="temporalio.activity", message="Completing activity as failed"),
        {**report(5), "schema_version": 6},
        report(6, level="WARNING", mark="work"),
        report(7, mark="outside"),
        report(8, mark="setup", fix_at="environment:MH_KEY"),
    )
    feed._collect(events, NOW)
    work, outage, setup = feed.reports(conn, NOW)
    assert work.kind == "work" and outage.kind == "outage"
    assert setup.fix_at == "environment:MH_KEY" and setup.key == "planner:environment:MH_KEY"


def test_a_late_deploy_excludes_noise_but_not_loss_or_separately_timed_failures(conn: psycopg.Connection) -> None:
    before = START - 2 * MINUTE
    events = Events(
        report(1),
        report(2, path=event_checks.LOSS),
        report(3, count=4, first_at=before.isoformat()),
        interval(4, before, START, stopped=True),
        interval(
            5,
            START + timedelta(seconds=20),
            END,
            process_id=SECOND,
            observations=[
                str(UUID(int=1)),
                str(UUID(int=2)),
                str(UUID(int=3)),
                str(UUID(int=6)),
            ],
        ),
        report(6, mark="setup", fix_at="github_app:actions=read"),
    )
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].since > START
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at) VALUES ('restart', 'abc', %s)", (START,)
    )
    assert feed.coverage(conn, NOW)["planner"].since == before
    first, loss, setup = feed.reports(conn, NOW)
    assert first.at == before and loss.at == END and setup.kind == "setup"
