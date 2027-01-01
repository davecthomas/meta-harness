"""A GitHub permission check outlives the report that identified its installation."""

import itertools
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.health import decision_store, evidence, policy, report_feed, rules, service, setup_feed, store

from . import test_report_feed as reports
from .test_setup_feed import decided
from .test_store import NOW, Events, problem

pytestmark = pytest.mark.db
APP = setup_feed.Target("planner", "c" * 24, "github_app:actions=write")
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
    # It is still open, and the log that named its installation is gone.
    decided(conn, "active", APP)
    await setup_feed.collect(events, apps)
    apps.granted.assert_awaited_once()
    report = report_feed.Report(APP.key, APP.signature, APP.source, rules.SETUP, NOW, None, APP.place)
    assert setup_feed.read(conn, NOW, [report])[APP] == setup_feed.Result(NOW, None, NOW)


async def test_github_is_left_alone_once_a_permission_is_granted_until_it_is_missing_again(
    conn: psycopg.Connection, fresh: Mock
) -> None:
    """GitHub is asked only while the problem is open, so its last answer goes out of date once it is granted. That
    alone must not open the problem again, or GitHub is asked every few minutes for good."""
    settings = Mock(read=Mock(return_value={"events": []}))
    apps = SimpleNamespace(granted=AsyncMock(return_value={"acme": {"actions": "read"}}))
    position, log, unlisted = itertools.count(1), [], []
    heard = [NOW - timedelta(days=2)]

    def missing(at: datetime) -> None:
        """The planner logs the missing permission, as both readers of the log see it."""
        said = {"message": "Acme/private-repo", "mark": rules.SETUP, "fix_at": APP.place}
        place = next(position)
        hours = (NOW - at) / timedelta(hours=1)
        store.sweep(Events([problem(place, hours, APP.signature, **said)]), now=at + timedelta(minutes=2))
        log.append({**reports.report(place, at, signature=APP.signature, **said), "time_utc": at.isoformat()})
        unlisted.append(log[-1]["payload"]["observation_id"])

    async def turn(at: datetime) -> policy.Decision:
        """What the passes do when they look: the event log, GitHub while it is open, and the decision."""
        fresh.now.return_value = at
        through = at - store.SETTLED
        log.append(reports.interval(next(position), heard.pop(), through, observations=unlisted[:]))
        heard.append(through)
        unlisted.clear()
        report_feed._collect(reports.Events(*log), at)
        await setup_feed.collect(settings, apps)
        prior = decision_store.load(conn)
        inputs = evidence.gather(conn, at, prior, store.candidates(conn, at))
        for record in service.evaluate(inputs, prior, rules.Lines(), "off", at):
            decision_store.save(conn, record, {}, prior.get(record.key), live=False)
        return decision_store.load(conn)[APP.key].decision

    minute, hour = timedelta(minutes=1), timedelta(hours=1)
    missing(NOW)
    assert setup_feed.until_asked_again() == setup_feed.SECONDS
    assert (await turn(NOW + 3 * minute)).status == "active"
    assert setup_feed.until_asked_again() == setup_feed.SECONDS, "it is asked again while the permission is missing"
    apps.granted.return_value = {"acme": {"actions": "write"}}
    asked = 2
    # The second time, GitHub grants it again before it is asked, so its first answer closes the problem.
    for granted in (NOW + 8 * minute, NOW + 3 * hour):
        if asked == 3:
            missing(granted - 3 * minute)
            assert setup_feed.until_asked_again() == setup_feed.SECONDS
        for at in (granted, granted + 20 * minute, granted + hour):
            decided = await turn(at)
            assert (decided.status, decided.reason, decided.reset) == ("expired", "recovered", granted)
            assert setup_feed.until_asked_again() is None
            assert apps.granted.await_count == asked
        asked += 1
