"""What the planner has read of the event log says how far each service is known to be quiet."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from meta_harness import migrations, passes, problems
from meta_harness.events import following, problem
from meta_harness.health import (
    event_checks,
    evidence,
    feeds,
    policy,
    reading,
    report_feed as feed,
    rules,
    store,
)

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 31, 15, tzinfo=UTC)
END = NOW - reading.SETTLED
MINUTE = timedelta(minutes=1)
START = END - MINUTE
PROCESS = str(UUID(int=500))
SIGNATURE = "a" * 24


@pytest.fixture(autouse=True)
def fresh(conn: psycopg.Connection) -> None:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_report, planner.health_deploy")
    conn.execute(
        "UPDATE planner.health_report_reader SET position = 0, revisit = 0, checked_at = NULL, caught_up = false, "
        "left_at = NULL"
    )


class Events:
    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows = list(rows)
        self.told: list[dict[str, Any]] = []

    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        assert kind == feeds.CHANGED
        self.told.append(payload)

    def read(self, after: int, limit: int, *, event_type: str, since: str) -> dict[str, Any]:
        assert event_type == problem.EVENT
        return {"events": [r for r in self.rows if r["position"] > after and r["time_utc"] >= since][:limit]}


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


class Clock(datetime):
    at = NOW

    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return cls.at


async def test_quiet_services_are_covered_by_the_last_read_while_the_event_stream_is_heard(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not any(span.complete for span in feed.coverage(conn, NOW).values()), "nothing is read yet"
    monkeypatch.setattr(feed, "datetime", Clock)
    await feed.collect(Events())
    found = feed.coverage(conn, NOW)
    assert found.keys() == {"planner", "tasks", "scheduler", "worker"}
    [span] = set(found.values())
    # A service may hold a record for a minute, and the newest minute of the log has not settled.
    assert span.complete and span.end == NOW - 2 * MINUTE and span.since == span.end - store.WEEK
    assert span.checked_at == NOW
    later = feed.coverage(conn, NOW + rules.DAY)["worker"]
    assert later.complete and later.end == span.end + rules.DAY, "no report woke the reader, so there was no problem"
    monkeypatch.setattr(following, "hears", lambda: False)
    unheard = feed.coverage(conn, NOW + rules.DAY)["worker"]
    assert not unheard.complete and unheard.end == span.end
    assert feed.reports(conn, NOW) == []


def test_the_reader_looks_again_once_the_event_it_left_has_settled(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(feed, "datetime", Clock)
    monkeypatch.setattr(Clock, "at", NOW)
    new = {**report(1, NOW - 20 * timedelta(seconds=1)), "time_utc": (NOW - 10 * timedelta(seconds=1)).isoformat()}
    events = Events(new)
    feed._collect(events, NOW)
    assert feed.reports(conn, NOW) == [] and feed.until_settled() == 50
    # Nothing says what the event it left holds, so what is read stops before it.
    assert feed.coverage(conn, NOW + rules.DAY)["planner"].end == NOW - 10 * timedelta(seconds=1) - MINUTE
    Clock.at = NOW + 50 * timedelta(seconds=1)
    assert feed.until_settled() == 0
    feed._collect(events, Clock.at)
    assert len(feed.reports(conn, Clock.at)) == 1 and feed.until_settled() is None


def test_a_read_says_that_the_evidence_changed_only_when_it_did(conn: psycopg.Connection) -> None:
    events = Events(report(1))
    feed._collect(events, NOW)
    assert events.told == [{"feed": feeds.REPORTS}]
    feed._collect(events, NOW + MINUTE)
    assert len(events.told) == 1, "the same report was read again"
    events.rows.append(report(2))
    feed._collect(events, NOW + 2 * MINUTE)
    assert len(events.told) == 2


def test_a_report_that_commits_late_at_a_lower_position_is_still_read(conn: psycopg.Connection) -> None:
    events = Events(report(2, source="tasks"))
    feed._collect(events, NOW)
    events.rows.insert(0, report(1))
    feed._collect(events, NOW)
    assert {kept.source for kept in feed.reports(conn, NOW)} == {"planner", "tasks"}


@pytest.mark.parametrize(
    "bad",
    [
        {**report(1), "schema_version": 8},
        report(1, count=True),
        report(1, service="tasks"),
        report(1, last_at=NOW.isoformat()),
    ],
)
def test_an_event_that_is_no_report_this_version_knows_counts_as_none(
    conn: psycopg.Connection, bad: dict[str, Any]
) -> None:
    feed._collect(Events(bad), NOW)
    assert feed.reports(conn, NOW) == []
    assert feed.coverage(conn, NOW)["planner"].complete


def test_a_failed_read_revokes_coverage_until_the_next_complete_read(conn: psycopg.Connection) -> None:
    class Down(Events):
        def read(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise ConnectionError

    events, down = Events(), Down()
    feed._collect(events, NOW)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            feed._collect(down, NOW)
        assert not feed.coverage(conn, NOW)["planner"].complete
    assert down.told == [{"feed": feeds.REPORTS}], "the decisions hear of the first failure"
    assert feed.until_settled() is None, "the pass tries a failed turn again by itself"
    feed._collect(events, NOW)
    assert feed.coverage(conn, NOW)["planner"].complete
    assert len(events.told) == 2


def test_one_read_goes_on_to_the_end_of_the_log(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "PAGE", 1)
    feed._collect(Events(report(1), report(2), report(3)), NOW)
    assert feed.coverage(conn, NOW)["planner"].complete
    assert len(feed.reports(conn, NOW)) == 3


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
    events = Events(batch, {**batch, "position": 2})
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
    coverage = {source: feed.Coverage(START, END, True)}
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


def test_console_errors_are_kept_but_its_coverage_comes_from_the_request_log(conn: psycopg.Connection) -> None:
    feed._collect(Events(report(1, source="console")), NOW)
    [kept] = feed.reports(conn, NOW)
    assert kept.key == f"console:{SIGNATURE}"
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
        report(6, mark="setup", fix_at="github_app:actions=read"),
    )
    feed._collect(events, NOW)
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at) VALUES ('restart', 'abc', %s)", (START,)
    )
    first, loss, setup = feed.reports(conn, NOW)
    assert first.at == before and loss.at == END and setup.kind == "setup"
