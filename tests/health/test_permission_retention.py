"""A GitHub permission check outlives the report that identified its installation."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import decision_store, evidence, report_feed, rules, service, setup_feed, store

from . import test_report_feed as reports
from .test_store import NOW, Events, problem

pytestmark = pytest.mark.db
APP = setup_feed.Target("planner", "permission", "github_app:actions=write")
DAY_EIGHT = NOW + timedelta(days=8)


@pytest.fixture(autouse=True)
def fresh(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Mock:
    migrations.apply(conn)
    conn.execute(
        "TRUNCATE planner.health_setup, planner.health_permission, planner.health_problem, planner.health_sighting, "
        "planner.health_decision, planner.health_transition, planner.health_report, planner.health_report_interval, "
        "planner.health_deploy, planner.health_owner_snapshot"
    )
    conn.execute("UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL")
    conn.execute("UPDATE planner.health_cursor SET position=0, deploy_position=0")
    conn.execute("UPDATE planner.health_report_reader SET position=0, revisit=0, checked_at=NULL, caught_up=false")
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(setup_feed, "datetime", clock)
    return clock


@pytest.mark.parametrize(
    ("grants", "status", "reason", "action"),
    [
        ({"acme": {"actions": "read"}, "other": {"actions": "write"}}, "active", "setup", "settings"),
        (ConnectionError(), "unknown", "coverage", None),
        ({"other": {"actions": "write"}}, "unknown", "coverage", None),
        ({"acme": {"actions": "write"}, "other": {}}, "expired", "recovered", None),
    ],
)
async def test_day_eight_after_the_legacy_sweep(
    conn: psycopg.Connection,
    fresh: Mock,
    grants: dict[str, dict[str, str]] | ConnectionError,
    status: str,
    reason: str,
    action: str | None,
) -> None:
    event = problem(1, 1, APP.signature, message="Acme/private-repo", mark=rules.SETUP, fix_at=APP.place)
    store.sweep(Events([event]), now=NOW)
    events = Mock()
    events.read.return_value = {"events": []}
    apps = SimpleNamespace(granted=AsyncMock(side_effect=[{"acme": {}}, grants]))
    await setup_feed.collect(events, apps)
    initial = evidence.gather(conn, NOW, {}, store.candidates(conn, NOW))
    first = {item.key: item for item in service.evaluate(initial, {}, rules.Lines(), "off", NOW)}[APP.key]
    assert first.step.action == "settings"
    decision_store.save(conn, first, {}, None, live=False)

    fresh.now.return_value = DAY_EIGHT
    store.sweep(Events([]), now=DAY_EIGHT)
    assert conn.execute("SELECT count(*) FROM planner.health_problem").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM planner.health_sighting").fetchone() == (0,)
    assert conn.execute("SELECT scoped_key, owner FROM planner.health_permission").fetchall() == [(APP.key, "acme")]
    await setup_feed.collect(events, apps)
    # The log stream alone has enough quiet time for expiry. Only the direct check can decide this problem.
    interval = reports.interval(2, DAY_EIGHT - 2 * rules.DAY, DAY_EIGHT - store.SETTLED)
    report_feed._collect(reports.Events(interval), DAY_EIGHT)
    assert report_feed.coverage(conn, DAY_EIGHT)["planner"].complete
    prior = decision_store.load(conn)
    inputs = evidence.gather(conn, DAY_EIGHT, prior, {})
    current = {item.key: item for item in service.evaluate(inputs, prior, rules.Lines(), "off", DAY_EIGHT)}[APP.key]
    assert current.episode == first.episode
    assert (current.decision.status, current.decision.reason, current.step.action) == (status, reason, action)


async def test_a_lost_owner_cannot_default_to_the_only_remaining_installation(conn: psycopg.Connection) -> None:
    events = Mock()
    events.read.return_value = {"events": []}
    apps = SimpleNamespace(granted=AsyncMock(return_value={"other": {"actions": "write"}}))
    await setup_feed.collect(events, apps)
    report = report_feed.Report(APP.key, APP.signature, APP.source, rules.SETUP, NOW, None, APP.place)
    assert setup_feed.read(conn, NOW, [report])[APP] == setup_feed.Result(NOW, None, NOW)
