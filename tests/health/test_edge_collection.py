"""Synthetic responses from both Cloud Logging views, the public probe and the event service."""

import json
from datetime import UTC, datetime, timedelta, tzinfo
from functools import partial
from typing import Any

import httpx
import psycopg
import pytest

from meta_harness import errors, migrations, remote
from meta_harness.edge import log_coverage, logs, measurements, slow
from meta_harness.health import edge_collection as edge
from meta_harness.health import edge_logs, evidence, rules, service

pytestmark = pytest.mark.db
START = datetime(2026, 12, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
END = START + 67 * MINUTE
TASKS = "/v1/tasks/{id}"
BUCKET = "projects/test-project/locations/global/buckets/_Default"
KEY = "test-service-key-for-log-coverage"


class Clock(datetime):
    at = START

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return cls.at


def pair(
    number: int, at: datetime, route: str = TASKS, *, ns: int = 0, status: int = 200, revision: str = "mh-edge-a"
) -> tuple[dict[str, Any], dict[str, Any]]:
    trace = f"{number:032x}"
    labels = {"service_name": "mh-edge", "revision_name": revision}
    base = {"resource": {"labels": labels}, "timestamp": at.isoformat()}
    payload = {
        "event": "edge_request",
        "measurement_version": 1,
        "source_id": "c" * 32,
        "source_sequence": number,
        "observation_id": trace,
        "request_id": trace,
        "revision": revision,
        "span_id": "a" * 16,
        "occurred_at": at.isoformat(),
        "method": "GET",
        "route": route,
        "overflow": route == slow.OTHER,
        "probe": route == "/health",
        "status": status,
        "duration_ns": ns,
        "outcome": "failure" if status >= 500 else "response" if status < 400 else "refused",
        "private": "never-store",
    }
    request = {
        **base,
        "trace": f"projects/test-project/traces/{trace}",
        "spanId": "a" * 16,
        "insertId": str(number),
        "httpRequest": {
            "requestUrl": "https://edge.test/health"
            if route == "/health"
            else "https://edge.test/v1/tasks/never-store?ticket=never-store",
            "requestMethod": "GET",
            "status": status,
            "latency": "3550s",
        },
    }
    return {**base, "jsonPayload": payload}, request


class Feeds:
    def __init__(self) -> None:
        self.measurements: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.pages: list[dict[str, Any]] = []
        self.probes = 0
        self.denied = False
        self.lost = False
        self.health: dict[str, Any] = {"status": "ok", "logs_complete": True}
        self.events: list[dict[str, Any]] = []

    def add(self, *pairs: tuple[dict[str, Any], dict[str, Any]]) -> None:
        self.measurements.extend(m for m, _ in pairs)
        self.requests.extend(r for _, r in pairs)

    def answer(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://edge.test/health":
            assert "Authorization" not in request.headers
            assert KEY not in request.headers[log_coverage.HEADER]
            self.probes += 1
            measured, platform = pair(1000 + self.probes, Clock.at, "/health")
            self.add((measured, platform))
            headers = {measurements.PROBE_HEADER: measured["jsonPayload"]["observation_id"]}
            return httpx.Response(200, json=self.health, headers=headers)
        if str(request.url) == logs.METADATA_TOKEN:
            return httpx.Response(200, json={"access_token": "fake"})
        assert request.headers["Authorization"] == "Bearer fake"
        assert str(request.url) == logs.ENTRIES_LIST
        page = json.loads(request.content)
        self.pages.append(page)
        if not page.get("pageToken"):
            return httpx.Response(200, json={"nextPageToken": "empty-first-page"})
        view = page["resourceNames"][0]
        if view == f"{BUCKET}/views/mh-edge-measurements":
            rows = self.measurements
        else:
            assert view == f"{BUCKET}/views/mh-edge-requests"
            if self.denied:
                return httpx.Response(403, text="never-store")
            rows = self.requests
        return httpx.Response(
            200, json={"entries": [r for r in rows if datetime.fromisoformat(r["timestamp"]) < Clock.at]}
        )

    def append(self, events: list[dict[str, Any]]) -> list[int]:
        self.events.extend(events)
        if self.lost:
            raise TimeoutError
        return list(range(1, len(events) + 1))


@pytest.fixture
def feeds(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Feeds:
    migrations.apply(conn)
    conn.execute(
        "TRUNCATE planner.health_edge_record, planner.health_edge_probe, planner.health_edge_cursor, "
        "planner.health_edge_minute, planner.health_edge_pending, planner.health_deploy"
    )
    monkeypatch.setenv("MH_PROJECT", "test-project")
    monkeypatch.setenv("MH_SERVICE_KEY", KEY)
    monkeypatch.setenv("MH_CONSOLE_ORIGIN", "https://edge.test")
    monkeypatch.setattr(edge, "datetime", Clock)
    Clock.at = START
    feeds = Feeds()
    monkeypatch.setattr(remote, "connect", partial(remote.connect, transport=httpx.MockTransport(feeds.answer)))
    return feeds


@pytest.fixture
def history(conn: psycopg.Connection, feeds: Feeds) -> Feeds:
    """Backfill the first hour's receipts. Both sets of logs still have to arrive and match."""
    probes = [pair(i + 1, START + i * MINUTE, "/health") for i in range(0, 68, 2)]
    feeds.add(*probes)
    conn.execute("INSERT INTO planner.health_edge_cursor (started) VALUES (%s)", (START,))
    conn.cursor().executemany(
        "INSERT INTO planner.health_edge_probe (slot, sent_at, observation) VALUES (%s, %s, %s)",
        [(m["timestamp"], m["timestamp"], m["jsonPayload"]["observation_id"]) for m, _ in probes],
    )
    Clock.at = END
    return feeds


async def test_idle_requires_two_matched_probes_and_the_delayed_read(conn: psycopg.Connection, history: Feeds) -> None:
    Clock.at = END - MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is None
    Clock.at = END
    await edge.collect(history)
    assert edge.read(conn, END) == {}
    assert edge.coverage(conn, END) is True
    assert edge.coverage(conn, END + 2 * MINUTE) is False
    assert len(history.pages) == 8
    query = history.pages[-1]["filter"]
    assert (END - 6 * MINUTE).isoformat() in query and "receiveTimestamp" in query
    assert (END - edge_logs.RECONCILE).isoformat() in query and "revision_name" not in query
    boundary = history.events[-1]["payload"]
    assert boundary["provisional"] == (END - MINUTE).isoformat()
    assert boundary["settled"] == (START + 2 * MINUTE).isoformat()


async def test_public_get_cannot_cover_a_missing_probe(conn: psycopg.Connection, feeds: Feeds) -> None:
    await edge.collect(feeds)
    feeds.requests.clear()
    feeds.measurements.clear()
    feeds.add(pair(44, START, "/health"))
    Clock.at += MINUTE
    await edge.collect(feeds)
    assert feeds.probes == 1
    Clock.at += MINUTE
    await edge.collect(feeds)
    assert feeds.probes == 2
    Clock.at += 2 * MINUTE
    await edge.collect(feeds)
    assert edge.coverage(conn, START + edge_logs.ALLOWANCE - timedelta(microseconds=1)) is None
    assert edge.coverage(conn, START + edge_logs.ALLOWANCE) is False
    Clock.at += MINUTE
    await edge.collect(feeds)
    assert edge.coverage(conn, Clock.at) is False


async def test_a_shared_trace_needs_unique_spans_and_late_ambiguity_revokes_coverage(
    conn: psycopg.Connection, history: Feeds
) -> None:
    at = START + MINUTE
    one, first = pair(100, at)
    two, second = pair(101, at)
    two["jsonPayload"].update(request_id=one["jsonPayload"]["request_id"], span_id="b" * 16)
    second.update(trace=first["trace"], spanId="b" * 16)
    history.add((one, first), (two, second))
    await edge.collect(history)
    assert edge.coverage(conn, END) is True
    assert edge.read(conn, END)[TASKS][1].minutes[0].reads == 2
    history.requests.append(dict(first, insertId="another", spanId=None))
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is False
    assert edge.read(conn, Clock.at)[TASKS][0].available is None


async def test_an_unmatched_completed_read_is_not_a_long_stream(conn: psycopg.Connection, history: Feeds) -> None:
    measurement, request = pair(100, END - MINUTE)
    history.requests.append(request)
    await edge.collect(history)
    assert edge.coverage(conn, END) is False
    history.measurements.append(measurement)
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is True


async def test_a_platform_timeout_replaces_the_provisional_success(conn: psycopg.Connection, history: Feeds) -> None:
    measurement, request = pair(100, START + MINUTE, ns=900_000_000)
    history.measurements.append(measurement)
    Clock.at = END - MINUTE
    await edge.collect(history)
    assert edge.read(conn, Clock.at)[TASKS][0].minutes[0].slow == 1
    request["httpRequest"]["status"] = 504
    history.requests.append(request)
    Clock.at = END
    await edge.collect(history)
    _, settled = edge.read(conn, END)[TASKS]
    [minute] = settled.minutes
    assert (minute.reads, minute.slow, minute.failures) == (0, 0, 1)
    assert settled.available is False


async def test_every_revision_counts_once_and_only_the_edge_times_the_read(
    conn: psycopg.Connection, history: Feeds
) -> None:
    at = START + MINUTE
    one = pair(101, at, ns=500_000_000)
    two = pair(102, at, ns=500_000_001, revision="mh-edge-b")
    two[0]["jsonPayload"]["source_id"] = "b" * 32
    two[0]["jsonPayload"]["request_id"] = one[0]["jsonPayload"]["request_id"]
    two[1]["trace"] = one[1]["trace"]
    history.add(one, one, two, pair(103, at, status=403), pair(104, at, slow.OTHER), pair(105, at, status=503))
    history.add(pair(106, END - 2 * MINUTE, status=408))
    await edge.collect(history)
    routes = edge.read(conn, END)
    assert list(routes) == [TASKS]
    recent, settled = routes[TASKS]
    assert recent.available is False and settled.available is False
    assert len(recent.minutes) == 2 and recent.minutes[-1].failures == 1
    [minute] = settled.minutes
    assert (minute.reads, minute.slow, minute.failures) == (2, 1, 1)
    assert minute.slowest == timedelta(microseconds=500001)
    assert minute.first_slow == minute.last_slow == minute.last_failure == at
    assert [failure.operation for failure in edge.availability(conn, END)[TASKS]] == [f"{105:032x}", f"{106:032x}"]
    assert edge.coverage(conn, END) is True
    assert "never-store" not in json.dumps(history.events)
    assert conn.execute(
        "SELECT count(*) FROM planner.health_edge_record WHERE facts::text LIKE '%never-store%'"
    ).fetchone() == (0,)


async def test_distinct_failed_requests_open_a_defect_before_they_can_prove_quiet(
    conn: psycopg.Connection, history: Feeds
) -> None:
    first = pair(100, END - 3 * MINUTE, status=503)
    history.add(first, first, pair(101, END - 2 * MINUTE, status=408))
    await edge.collect(history)
    inputs = evidence.gather(conn, END, {}, {})
    key = f"availability:GET {TASKS}"
    facts = inputs.signals[key].evidence
    assert len(facts.failures) == 2
    assert facts.quiet_through == START + 2 * MINUTE
    results = {item.key: item for item in service.evaluate(inputs, {}, rules.Lines(), "automatic", END)}
    assert results[key].decision.status == "active"
    assert results[key].step.action == "recheck"
    assert f"GET {TASKS}" not in results


async def test_console_errors_survive_a_missing_event_without_counting_a_request_twice(
    conn: psycopg.Connection, history: Feeds
) -> None:
    signature = "a" * 24
    first = pair(100, END - 3 * MINUTE)
    first[0]["jsonPayload"]["errors"] = [signature, signature]
    second = pair(101, END - 2 * MINUTE)
    second[0]["jsonPayload"]["errors"] = [signature]
    history.add(first, first, second)
    await edge.collect(history)
    span, reports = edge.console(conn, END)
    assert span.complete and span.quiet_through == START + 2 * MINUTE - timedelta.resolution
    assert len(reports) == 2 and reports[0].operation != reports[1].operation
    inputs = evidence.gather(conn, END, {}, {})
    results = {item.key: item for item in service.evaluate(inputs, {}, rules.Lines(), "automatic", END)}
    problem = results[f"console:{signature}"]
    assert problem.decision.status == "active" and problem.step.action == "recheck"
    assert problem.settled is None
    pending = pair(102, END - MINUTE)
    pending[0]["jsonPayload"]["errors"] = [signature]
    history.add(pending)
    Clock.at += timedelta(seconds=1)
    await edge.collect(history)
    inputs = evidence.gather(conn, Clock.at, results, {})
    updated = service.evaluate(inputs, results, rules.Lines(), "automatic", Clock.at)
    assert next(item for item in updated if item.key == problem.key).decision.status == "unknown"


@pytest.mark.parametrize("bad", [["private@example.org"], "a" * 24, [None]])
async def test_invalid_error_signatures_cannot_enter_the_request_log(
    conn: psycopg.Connection, history: Feeds, bad: object
) -> None:
    request = pair(100, END - 3 * MINUTE)
    request[0]["jsonPayload"]["errors"] = bad
    history.add(request)
    with pytest.raises(errors.OutsideError) as rejected:
        await edge.collect(history)
    assert "private@example.org" not in str(rejected.value)
    assert edge.coverage(conn, END) is False


async def test_a_failure_after_the_latest_probe_vetoes_recovery(conn: psycopg.Connection, history: Feeds) -> None:
    history.add(pair(100, START + MINUTE), pair(101, END - MINUTE, status=502))
    await edge.collect(history)
    recent, settled = edge.read(conn, END)[TASKS]
    assert settled.available is True and recent.available is None
    assert recent.minutes == settled.minutes


async def test_a_missing_stream_completion_breaks_only_at_reconciliation_and_a_late_match_repairs_it(
    conn: psycopg.Connection, history: Feeds
) -> None:
    measurement, request = pair(101, START + MINUTE, "/v1/events/tail", ns=600_000_000)
    history.measurements.append(measurement)
    Clock.at = END - MINUTE
    await edge.collect(history)
    recent, settled = edge.read(conn, Clock.at)["/v1/events/tail"]
    assert recent.minutes[0].slow == 1 and not settled.minutes and recent.valid_until > Clock.at
    Clock.at = END
    await edge.collect(history)
    assert edge.coverage(conn, END) is False
    assert edge.read(conn, END)["/v1/events/tail"][1].valid_until == END
    history.requests.append(request)
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is True
    assert edge.read(conn, Clock.at)["/v1/events/tail"][1].minutes[0].reads == 1
    assert len([e for e in history.events if e["event_type"] == "health_edge_minute"]) == 1


async def test_a_late_platform_request_exposes_a_dropped_start_and_the_replacement_revises_totals(
    conn: psycopg.Connection, history: Feeds
) -> None:
    at = START + MINUTE
    history.add(pair(100, at))
    await edge.collect(history)
    assert edge.coverage(conn, END) is True
    measurement, request = pair(101, at, ns=900_000_000)
    history.requests.append(request)
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is False
    history.measurements.append(measurement)
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is True
    assert edge.read(conn, Clock.at)[TASKS][1].minutes[0].reads == 2
    first, revised = [e for e in history.events if e["event_type"] == "health_edge_minute"]
    assert first["event_id"] != revised["event_id"]
    assert revised["payload"]["revision"] == 2 and revised["payload"]["slow"] == 1


async def test_a_late_deploy_excludes_only_the_affected_requests(conn: psycopg.Connection, history: Feeds) -> None:
    at = START + MINUTE
    during = at + timedelta(seconds=10)
    history.add(pair(100, at), pair(101, during, ns=700_000_000), pair(102, during), pair(103, during, status=502))
    await edge.collect(history)
    conn.execute("INSERT INTO planner.health_deploy (deploy_id, commit, started_at) VALUES ('d', 'abc', %s)", (during,))
    assert edge.coverage(conn, END) is False
    Clock.at += MINUTE
    await edge.collect(history)
    recent, settled = edge.read(conn, Clock.at)[TASKS]
    assert recent.excluded == settled.excluded and settled.excluded[0].start == during
    [minute] = settled.minutes
    assert minute.reads == 1 and minute.slow == minute.failures == 0
    assert settled.available is True
    assert edge.availability(conn, Clock.at) == {}


async def test_a_read_during_delivery_does_not_break_the_trial(
    conn: psycopg.Connection, history: Feeds, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edge, "_deliver", lambda events: None)
    await edge.collect(history)
    assert conn.execute("SELECT count(*) FROM planner.health_edge_pending").fetchone() == (1,)
    assert edge.coverage(conn, END) is True
    assert edge.coverage(conn, END + 2 * MINUTE) is False


async def test_lost_ack_retries_the_exact_event_before_new_boundaries(conn: psycopg.Connection, history: Feeds) -> None:
    history.add(pair(100, START + MINUTE))
    history.lost = True
    with pytest.raises(TimeoutError):
        await edge.collect(history)
    assert edge.coverage(conn, END) is False
    history.lost = False
    Clock.at += MINUTE
    await edge.collect(history)
    assert history.events[:2] == history.events[2:4]
    assert edge.coverage(conn, Clock.at) is True


async def test_a_failed_second_page_cannot_advance_either_clock(conn: psycopg.Connection, history: Feeds) -> None:
    await edge.collect(history)
    history.denied = True
    Clock.at += MINUTE
    with pytest.raises(errors.OutsideError, match="403") as refused:
        await edge.collect(history)
    assert "never-store" not in str(refused.value)
    assert edge.coverage(conn, Clock.at) is False
    assert conn.execute("SELECT checked FROM planner.health_edge_cursor").fetchone() == (END,)
    history.denied = False
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is True


@pytest.mark.parametrize("answer", [{}, {"logs_complete": False}, {"logs_complete": 1}])
async def test_missing_or_failed_sink_check_breaks_previous_coverage(
    conn: psycopg.Connection, history: Feeds, answer: dict[str, Any]
) -> None:
    await edge.collect(history)
    assert edge.coverage(conn, END) is True
    Clock.at += MINUTE
    history.health = {"status": "ok", **answer}
    with pytest.raises(edge_logs.Excluded):
        await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is False
    Clock.at += MINUTE
    await edge.collect(history)
    assert edge.coverage(conn, Clock.at) is False


@pytest.mark.parametrize(
    "change", [{"measurement_version": 2}, {"route": "/v1/tasks/never-store"}, {"duration_ns": -1}]
)
async def test_bad_measurements_cannot_establish_coverage(
    conn: psycopg.Connection, history: Feeds, change: dict[str, Any]
) -> None:
    measurement, request = pair(100, START + MINUTE)
    measurement["jsonPayload"].update(change)
    history.add((measurement, request))
    with pytest.raises(errors.OutsideError):
        await edge.collect(history)
    assert edge.coverage(conn, END) is False
