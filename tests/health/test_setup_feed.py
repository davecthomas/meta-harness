"""Setup checks must be fresh, answer for the right service and keep their actual time."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import (
    checks,
    decision_store,
    decisions,
    evidence,
    policy,
    presentation,
    report_feed,
    rules,
    service,
    setup_feed,
)

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
ENV = setup_feed.Target("worker", "env", "environment:MH_WAIT")
CONFIG = setup_feed.Target("planner", "config", "config:system_health.project")
APP = setup_feed.Target("planner", "app", "github_app:actions=write")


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
    assert set(results) == {ENV, CONFIG, APP}
    assert results[APP].passed is None and results[APP].valid_until <= NOW
    assert results[ENV].passed is None and results[ENV].valid_until <= NOW


async def test_reading_the_same_report_never_renews_its_deadline(conn: psycopg.Connection, clock: Mock) -> None:
    events = Mock()
    events.read.return_value = {"events": [_event("worker", 1, NOW)]}
    await setup_feed.collect(events, None)
    clock.now.return_value = NOW + 5 * MINUTE
    await setup_feed.collect(events, None)
    deadline = NOW + 6 * MINUTE
    assert setup_feed.read(conn, deadline - timedelta(microseconds=1))[ENV] == setup_feed.Result(NOW, True, deadline)
    assert setup_feed.read(conn, deadline)[ENV] == setup_feed.Result(NOW, None, deadline)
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
    assert results[ENV].passed is False
    assert results[CONFIG].passed is True
    assert conn.execute("SELECT facts FROM planner.health_setup WHERE source = 'worker'").fetchone() == (["MH_WAIT"],)


@pytest.mark.parametrize("bad", [{"schema_version": 2}, {"time_utc": "bad"}, {"payload": {"service": "worker"}}])
async def test_an_unreadable_report_cannot_mean_a_setting_was_fixed(conn: psycopg.Connection, bad: dict) -> None:
    events = Mock()
    events.read.return_value = {"events": [_event("worker", 1, NOW - MINUTE), _event("worker", 2, NOW) | bad]}
    await setup_feed.collect(events, None)
    result = setup_feed.read(conn, NOW)[ENV]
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
    assert setup_feed.read(conn, NOW)[ENV].passed is True
    clock.now.return_value = NOW + MINUTE
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW + MINUTE)[ENV].passed is None
    clock.now.return_value = NOW + 2 * MINUTE
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW + 2 * MINUTE)[ENV].passed is None
    clock.now.return_value = NOW + 3 * MINUTE
    await setup_feed.collect(events, None)
    assert setup_feed.read(conn, NOW + 3 * MINUTE)[ENV].passed is True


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
    assert setup_feed.read(conn, NOW)[APP] == setup_feed.Result(NOW, False, NOW + 6 * MINUTE)
    clock.now.return_value = NOW + MINUTE
    await setup_feed.collect(events, apps)
    assert setup_feed.read(conn, NOW + MINUTE)[APP] == setup_feed.Result(NOW + MINUTE, True, NOW + 7 * MINUTE)
    clock.now.return_value = NOW + 2 * MINUTE
    await setup_feed.collect(events, apps)
    result = setup_feed.read(conn, NOW + 2 * MINUTE)[APP]
    assert result.passed is None and result.valid_until <= NOW + 2 * MINUTE
    assert apps.granted.await_count == 3


async def test_a_different_installation_cannot_answer_for_an_unreadable_one(conn: psycopg.Connection) -> None:
    apps = SimpleNamespace(apps={"acme": {}, "me": {}}, granted=AsyncMock(return_value={"me": {"actions": "write"}}))
    events = Mock()
    events.read.return_value = {"events": [_event("planner", 1, NOW, "system_health.project")]}
    await setup_feed.collect(events, apps)
    results = setup_feed.read(conn, NOW)
    assert results[APP].passed is None
    assert results[CONFIG].passed is False


async def test_a_passing_check_only_clears_its_own_setting_and_service(conn: psycopg.Connection, clock: Mock) -> None:
    conn.execute("DELETE FROM planner.health_problem WHERE signature <> 'env'")
    conn.execute("UPDATE planner.health_problem SET signature=%s", (setup_feed.FALLBACK,))
    events = Mock()
    events.read.return_value = {
        "events": [_event("worker", 1, NOW, "MH_FIRST", "MH_MIDDLE", "MH_WAIT"), _event("tasks", 2, NOW, "MH_WAIT")]
    }
    await setup_feed.collect(events, None)
    # The old reporter kept only the first and last setting in a burst. The snapshot names all three.
    reports = [
        report_feed.Report(
            "worker:environment:MH_FIRST", setup_feed.FALLBACK, "worker", rules.SETUP, NOW, None, "environment:MH_FIRST"
        ),
        report_feed.Report(ENV.key, setup_feed.FALLBACK, "worker", rules.SETUP, NOW, None, ENV.place),
    ]
    latest = {
        "signature": setup_feed.FALLBACK,
        "service": "run service",
        "fix_at": ENV.place,
        "kind": rules.SETUP,
        "message": "The worker defaulted MH_WAIT.",
        "search": "MH_WAIT",
    }
    rows = {setup_feed.FALLBACK: latest}
    signals = evidence._reports(reports, {}, setup_feed.read(conn, NOW, reports), (), NOW, {}, rows)
    inputs = service.Inputs(signals, rows, None, False, False)
    prior = {item.key: item for item in service.evaluate(inputs, {}, rules.Lines(), "off", NOW)}
    assert {key: item.step.action for key, item in prior.items()} == {
        "worker:environment:MH_FIRST": "settings",
        "worker:environment:MH_MIDDLE": "settings",
        "worker:environment:MH_WAIT": "settings",
        "tasks:environment:MH_WAIT": "settings",
    }

    fixed = NOW + MINUTE
    clock.now.return_value = fixed
    events.read.return_value = {
        "events": [_event("worker", 3, fixed, "MH_FIRST", "MH_MIDDLE"), _event("tasks", 4, fixed, "MH_WAIT")]
    }
    await setup_feed.collect(events, None)
    updated = evidence.gather(conn, fixed, prior, rows)
    results = {item.key: item for item in service.evaluate(updated, prior, rules.Lines(), "off", fixed)}
    assert results[ENV.key].decision.status == "expired"
    assert results[ENV.key].decision.reason == "recovered"
    assert results["worker:environment:MH_FIRST"].step.action == "settings"
    assert results["worker:environment:MH_MIDDLE"].step.action == "settings"
    assert results["tasks:environment:MH_WAIT"].step.action == "settings"
    middle = results["worker:environment:MH_MIDDLE"]
    other = results["tasks:environment:MH_WAIT"]
    worker_card = presentation.project(middle, [middle], latest)
    task_card = presentation.project(other, [other], latest)
    assert worker_card["message"] == "Setting: MH_MIDDLE"
    assert worker_card["search"] == "" and "open_logs" not in worker_card["buttons"]
    assert task_card["service"] == "tasks" and task_card["message"] == "Setting: MH_WAIT"
    assert presentation.project(results[ENV.key], [results[ENV.key]], latest)["message"] == latest["message"]

    later = NOW + timedelta(days=8)
    clock.now.return_value = later
    conn.execute("DELETE FROM planner.health_problem")
    events.read.return_value = {"events": [_event("worker", 5, later, "MH_FIRST"), _event("tasks", 6, later)]}
    await setup_feed.collect(events, None)
    updated = evidence.gather(conn, later, results, {})
    final = {item.key: item for item in service.evaluate(updated, results, rules.Lines(), "off", later)}
    assert final["worker:environment:MH_FIRST"].step.action == "settings"
    assert final["worker:environment:MH_MIDDLE"].decision.reason == "recovered"
    assert final["tasks:environment:MH_WAIT"].decision.reason == "recovered"
    first = final["worker:environment:MH_FIRST"]
    assert presentation.project(first, [first], None)["message"] == "Setting: MH_FIRST"


async def test_a_config_check_matches_the_report_place_even_if_the_legacy_row_moved(conn: psycopg.Connection) -> None:
    events = Mock()
    events.read.return_value = {"events": [_event("planner", 1, NOW, "system_health.assignee")]}
    await setup_feed.collect(events, None)
    target = setup_feed.Target("planner", "config", "config:system_health.assignee")
    report = report_feed.Report(target.key, "config", "planner", rules.SETUP, NOW - MINUTE, None, target.place)
    results = setup_feed.read(conn, NOW, [report])
    assert results[CONFIG].passed is True
    assert results[target].passed is False


def test_only_the_live_generation_owns_the_exact_setting_in_needs(conn: psycopg.Connection) -> None:
    reports = [
        _event("worker", 1, NOW, "MH_FIRST", "MH_WAIT", "trackers.jira.projects.VL.pickup_status")["payload"],
        _event("tasks", 2, NOW, "MH_FIRST")["payload"],
    ]
    item = decisions.result(
        "worker:environment:MH_FIRST",
        "worker",
        rules.SETUP,
        policy.Decision(1, "active", "setup", NOW, rules.NORMAL),
        None,
        NOW,
        NOW + MINUTE,
        row={},
        filing="off",
        signature="env",
        fix_at="environment:MH_FIRST",
        confirmed=True,
    )
    with conn.transaction(force_rollback=True):
        conn.execute("TRUNCATE planner.health_decision, planner.health_transition")
        conn.execute("UPDATE planner.health_generation SET live='legacy'")
        decision_store.save(conn, item, {}, None, live=False)
        assert presentation.unrelated_settings(conn, reports) == reports
        conn.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
        worker, tasks = presentation.unrelated_settings(conn, reports)
        assert worker["defaulted"] == reports[0]["defaulted"][1:]
        assert tasks == reports[1]
