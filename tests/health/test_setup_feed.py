"""Setup checks must be fresh, answer for the right service and keep their actual time."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import checks, setup_feed

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def clock(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Mock:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_setup, planner.health_problem, planner.health_sighting")
    conn.execute(
        "INSERT INTO planner.health_problem "
        "(signature, service, kind, level, message, path, fix_at, first_seen, last_seen) VALUES "
        "('env', 'run service', 'setup', 'ERROR', 'bad timeout', %s, 'environment:MH_WAIT', %s, %s), "
        "('config', 'planner', 'setup', 'ERROR', 'bad setting', '', 'config:system_health.project', %s, %s), "
        "('app', 'planner', 'setup', 'ERROR', 'acme/repo', '', 'github_app:actions=write', %s, %s), "
        "('other', 'scheduler', 'setup', 'ERROR', 'missing key', 'other.py', 'environment:MH_WAIT', %s, %s)",
        (checks.SETTINGS_CHECK, *((NOW - timedelta(days=8),) * 8)),
    )
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(setup_feed, "datetime", clock)
    return clock


def _event(source: str, position: int, at: datetime, *names: str) -> dict:
    return {
        "source": source,
        "schema_version": 1,
        "position": position,
        "time_utc": at.isoformat(),
        "payload": {"service": source, "defaulted": [{"setting": name, "value": "private"} for name in names]},
    }


def test_no_check_and_a_check_that_never_answered_are_distinct(conn: psycopg.Connection) -> None:
    results = setup_feed.read(conn, NOW)
    assert set(results) == {"env", "config", "app"}
    assert results["app"].passed is None and results["app"].valid_until <= NOW
    assert results["env"].passed is None and results["env"].valid_until <= NOW


async def test_reading_the_same_report_never_renews_its_deadline(conn: psycopg.Connection, clock: Mock) -> None:
    events = Mock()
    events.read.return_value = {"events": [_event("worker", 1, NOW)]}
    await setup_feed.collect(events, None)
    clock.now.return_value = NOW + 5 * MINUTE
    await setup_feed.collect(events, None)
    deadline = NOW + 6 * MINUTE
    assert setup_feed.read(conn, deadline - timedelta(microseconds=1))["env"] == setup_feed.Result(NOW, True, deadline)
    assert setup_feed.read(conn, deadline)["env"] == setup_feed.Result(NOW, None, deadline)
    assert conn.execute("SELECT count(*) FROM planner.health_setup WHERE source = 'worker'").fetchone() == (1,)


async def test_only_the_latest_report_from_the_right_service_counts(conn: psycopg.Connection) -> None:
    events = Mock()
    events.read.return_value = {
        "events": [
            _event("worker", 1, NOW, "MH_WAIT"),
            _event("planner", 2, NOW, "MH_WAIT"),
            _event("worker", 3, NOW - MINUTE),
        ]
    }
    await setup_feed.collect(events, None)
    results = setup_feed.read(conn, NOW)
    assert results["env"].passed is False
    assert results["config"].passed is True
    assert conn.execute("SELECT facts FROM planner.health_setup WHERE source = 'worker'").fetchone() == (["MH_WAIT"],)


@pytest.mark.parametrize("bad", [{"schema_version": 2}, {"time_utc": "bad"}, {"payload": {"service": "worker"}}])
async def test_an_unreadable_report_cannot_mean_a_setting_was_fixed(conn: psycopg.Connection, bad: dict) -> None:
    events = Mock()
    events.read.return_value = {"events": [_event("worker", 1, NOW - MINUTE), _event("worker", 2, NOW) | bad]}
    await setup_feed.collect(events, None)
    result = setup_feed.read(conn, NOW)["env"]
    assert result.passed is None and result.valid_until <= NOW


async def test_a_failed_poll_breaks_coverage_until_a_new_report_arrives(conn: psycopg.Connection, clock: Mock) -> None:
    events = Mock()
    old = _event("worker", 1, NOW)
    events.read.side_effect = [
        {"events": [old]},
        ConnectionError(),
        {"events": [old]},
        {"events": [old, _event("worker", 2, NOW + 3 * MINUTE)]},
    ]
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW)["env"].passed is True
    clock.now.return_value = NOW + MINUTE
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW + MINUTE)["env"].passed is None
    clock.now.return_value = NOW + 2 * MINUTE
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW + 2 * MINUTE)["env"].passed is None
    clock.now.return_value = NOW + 3 * MINUTE
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW + 3 * MINUTE)["env"].passed is True


async def test_permission_reads_are_fresh_and_independent_of_the_event_service(
    conn: psycopg.Connection, clock: Mock
) -> None:
    events = Mock()
    events.read.side_effect = ConnectionError()
    apps = SimpleNamespace(
        granted=AsyncMock(
            side_effect=[
                {"acme": {"actions": "read"}},
                {"acme": {"actions": "write"}},
                ConnectionError(),
            ]
        )
    )
    await setup_feed.collect(events, apps)
    assert setup_feed.read(conn, NOW)["app"] == setup_feed.Result(NOW, False, NOW + 6 * MINUTE)
    clock.now.return_value = NOW + MINUTE
    await setup_feed.collect(events, apps)
    assert setup_feed.read(conn, NOW + MINUTE)["app"] == setup_feed.Result(NOW + MINUTE, True, NOW + 7 * MINUTE)
    clock.now.return_value = NOW + 2 * MINUTE
    await setup_feed.collect(events, apps)
    result = setup_feed.read(conn, NOW + 2 * MINUTE)["app"]
    assert result.passed is None and result.valid_until <= NOW + 2 * MINUTE
    assert apps.granted.await_count == 3


async def test_a_different_installation_cannot_answer_for_an_unreadable_one(conn: psycopg.Connection) -> None:
    apps = SimpleNamespace(apps={"acme": {}, "me": {}}, granted=AsyncMock(return_value={"me": {"actions": "write"}}))
    events = Mock()
    events.read.return_value = {"events": [_event("planner", 1, NOW, "system_health.project")]}
    await setup_feed.collect(events, apps)
    results = setup_feed.read(conn, NOW)
    assert results["app"].passed is None
    assert results["config"].passed is False
