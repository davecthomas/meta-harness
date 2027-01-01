"""System health's jobs as the planner starts them: each runs when an event or a time in its records says so."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, tzinfo
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest

from meta_harness import migrations, passes
from meta_harness.events import following
from meta_harness.health import (
    decision_store,
    decisions,
    feeds,
    impact_feed,
    report_feed,
    scheduled,
    service,
    setup_feed,
    store,
    telemetry,
)

from test_passes import WHY

from .test_report_feed import SIGNATURE, report

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 10, 15, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
KEY = f"planner:{SIGNATURE}"
DECISIONS, RELEASES, IMPACT = "health decisions", "health release check", "health task impact"
PERMISSIONS, REPORTS = "health permissions", "health reports"
JOBS = {DECISIONS, RELEASES, IMPACT, PERMISSIONS, REPORTS}


class Now(datetime):
    """The one clock of the jobs and of what runs them. Only a test moves it, and each event a little."""

    at = NOW

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return cls.at

    @classmethod
    def seconds(cls) -> float:
        return cls.at.timestamp()


class Log:
    """The event service. The planner hears each event as it is recorded."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.reads_fail = self.sends_fail = False

    def keep(self, event: dict[str, Any]) -> int:
        Now.at += timedelta(milliseconds=1)
        stored = {"goal_id": None, **event, "position": len(self.rows) + 1, "time_utc": Now.at.isoformat()}
        self.rows.append({"event_id": str(uuid4()), **stored})
        passes.hear(self.rows[-1])
        return len(self.rows)

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> None:
        event = {"event_id": str(uuid4()), "event_type": event_type, "payload": payload or {}, **fields}
        passes.recorded(event)
        self.keep(event)

    def append(self, batch: list[dict[str, Any]]) -> list[int]:
        if self.sends_fail:
            raise ConnectionError("the event service is down")
        return [self.keep(event) for event in batch]

    def read(self, after: int = 0, limit: int = 500, *, event_type: str, **_: str) -> dict[str, Any]:
        if self.reads_fail:
            raise ConnectionError("the event service is down")
        return {"events": [r for r in self.rows if r["event_type"] == event_type and r["position"] > after][:limit]}

    def sent(self, event_type: str) -> list[dict[str, Any]]:
        return [row["payload"] for row in self.rows if row["event_type"] == event_type]

    def problem(self, *ages: timedelta) -> None:
        """The planner reports one problem that it logged this long ago, each time in a turn of its own."""
        times = sorted(Now.at - age for age in ages)
        found = report(0, times[-1], count=len(times), first_at=times[0].isoformat(), observation_id=str(uuid4()))
        found["tags"] = {"health_operations": [[at.isoformat(), str(uuid4())] for at in reversed(times)]}
        self.keep(found)


class Jobs:
    """The jobs, with when each looks again by itself once it has nothing to do."""

    def __init__(self, conn: psycopg.Connection, log: Log, monkeypatch: pytest.MonkeyPatch) -> None:
        self.conn, self.log = conn, log
        # None for a job that only an event can wake.
        self.due: dict[str, datetime | None] = {}
        self._idle = {name: asyncio.Event() for name in JOBS}
        self.blocks: list[dict[str, Any]] = []
        stirred = passes._Wakes.stirred

        async def waiting(wakes: passes._Wakes, seconds: float | None) -> None:
            if wakes.pending and seconds:
                # Only the gap between two turns that events start holds it back.
                Now.at += timedelta(seconds=seconds)
                return
            self.due[wakes.name] = None if seconds is None else Now.at + timedelta(seconds=seconds)
            self._idle[wakes.name].set()
            await stirred(wakes, None)
            self._idle[wakes.name].clear()

        monkeypatch.setattr(passes._Wakes, "stirred", waiting)

    def health_impact(self) -> list[dict[str, Any]]:
        """What the task service answers."""
        return self.blocks

    async def idle(self) -> None:
        """Waits until no job has anything left to do."""
        for _ in range(3):
            await passes.settled()
            for idle in self._idle.values():
                await idle.wait()

    async def at(self, moment: datetime) -> None:
        """Moves the clock on to this moment, before which nothing else happens."""
        Now.at = max(Now.at, moment)
        for wakes in passes._waking:
            self._idle[wakes.name].clear()
            wakes.stir()
        await self.idle()

    async def until_due(self, name: str = DECISIONS) -> None:
        """Moves the clock on to when this job looks again by itself."""
        due = self.due[name]
        assert due is not None, f"the {name} pass waits for an event"
        await self.at(due)

    def runs(self) -> dict[str, int]:
        return {name: passes.status(name).runs for name in JOBS}

    def decided(self, key: str = KEY) -> decisions.Record:
        """A decision as a page reads it."""
        return decision_store.load(self.conn)[key].current(Now.at)

    def told(self) -> list[str]:
        """Each state of the problem that the event service was told."""
        return [p["state"] for p in self.log.sent("health_problem_changed") if p["signature"] == SIGNATURE]

    async def active(self) -> None:
        """Opens the problem: two turns of the planner failed, and the log has settled since."""
        self.log.problem(MINUTE, timedelta())
        await self.idle()
        await self.until_due(REPORTS)
        await self.until_due()
        assert self.decided().decision.status == "active"


@pytest.fixture
async def jobs(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Jobs]:
    migrations.apply(conn)
    tables = (
        "TRUNCATE planner.health_problem, planner.health_sighting, planner.health_observation, planner.health_deploy, "
        "planner.health_decision, planner.health_transition, planner.health_notice, planner.health_report, "
        "planner.health_setup, planner.health_permission, planner.health_owner_snapshot, planner.health_check, "
        "planner.health_check_run, planner.health_retired_check, planner.health_edge_cursor"
    )
    reader = (
        "UPDATE planner.health_report_reader SET position = 0, revisit = 0, checked_at = NULL, caught_up = false, "
        "left_at = NULL"
    )
    generation = (
        "UPDATE planner.health_generation SET live = %s, completed_at = NULL, complete_since = NULL, next_at = NULL"
    )
    conn.execute(tables)
    conn.execute(reader)
    conn.execute("UPDATE planner.health_cursor SET position = 0, deploy_position = 0")
    conn.execute(generation, (decisions.GENERATION,))
    Now.at = NOW
    monkeypatch.setattr(passes, "time", SimpleNamespace(monotonic=Now.seconds, time=Now.seconds))
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 10.0)
    monkeypatch.setattr(passes, "_statuses", {})
    for module in (service, report_feed, impact_feed, setup_feed):
        monkeypatch.setattr(module, "datetime", Now)

    async def nothing() -> None:
        return None

    follows = passes.every(passes.FOLLOWING, 3600, nothing, everywhere=True, why=WHY)
    # The two that stay on a timer read Cloud Run's logs and write to Cloud Monitoring.
    monkeypatch.setattr(passes, "every", lambda *args, **given: None)
    log = Log()
    found = Jobs(conn, log, monkeypatch)
    started = service.start(found, log, None)
    try:
        await found.idle()
        yield found
    finally:
        await passes.ended(follows, *started)
        conn.execute(generation, ("legacy",))
        conn.execute(tables)
        conn.execute(reader)


async def test_with_no_event_and_no_deadline_no_job_runs(jobs: Jobs) -> None:
    before, decided = jobs.runs(), decision_store.generation(jobs.conn).completed_at
    assert all(before.values()) and jobs.due == dict.fromkeys(JOBS)
    await jobs.at(NOW + 30 * DAY)
    assert jobs.runs() == before
    assert decision_store.generation(jobs.conn).completed_at == decided


async def test_a_new_problem_changes_its_decision_and_quiet_time_alone_ends_it(jobs: Jobs) -> None:
    failed = Now.at
    jobs.log.problem(MINUTE, timedelta())
    await jobs.idle()
    assert KEY not in decision_store.load(jobs.conn), "the newest events are left until they have settled"
    await jobs.until_due(REPORTS)
    await jobs.until_due()
    assert jobs.decided().decision.status == "active" and jobs.due[REPORTS] is None
    before, seen = jobs.runs(), []
    while due := jobs.due[DECISIONS]:
        runs = jobs.runs()
        await jobs.at(due - timedelta(seconds=1))
        assert jobs.runs() == runs, "nothing runs before the time in the records"
        await jobs.until_due()
        seen.append((jobs.decided().decision.status, Now.at - failed))
    # Its first failure leaves the hour, then a day goes by with none. What is read trails the clock by two minutes.
    assert [(status, round(after / MINUTE)) for status, after in seen] == [("watching", 61), ("expired", 24 * 60 + 2)]
    assert jobs.told() == ["watching", "active", "watching", "expired"]
    assert jobs.runs()[REPORTS] == before[REPORTS], "no report had to say that the problem stays away"


async def test_a_dismissed_problem_returns_when_its_dismissal_ends(jobs: Jobs) -> None:
    await jobs.active()
    await asyncio.to_thread(store.sweep, jobs.log, now=Now.at)
    ends = Now.at + DAY
    store.dismiss(jobs.conn, SIGNATURE, "day", "The team knows.", "pat@example.com", now=Now.at)
    jobs.log.emit("health_problem_changed", {"signature": SIGNATURE, "from": "suggested", "state": "dismissed"})
    await jobs.idle()
    assert jobs.decided().dismissed
    await jobs.at(ends - 10 * MINUTE)
    await jobs.active()
    assert jobs.decided().dismissed and jobs.due[DECISIONS] == ends
    await jobs.until_due()
    assert not jobs.decided().dismissed and jobs.decided().decision.status == "active"


async def test_a_check_that_is_late_is_noticed_at_its_deadline(jobs: Jobs) -> None:
    check = scheduled.Check("planner", "sign-in", 3600, 300)
    answered = Now.at
    check.finish(check.start(answered), answered, True)
    feeds.changed(jobs.log, feeds.CHECKS)
    await jobs.idle()
    late = "monitor:check:planner:sign-in"
    assert late not in decision_store.load(jobs.conn)
    assert jobs.due[DECISIONS] == answered + timedelta(seconds=3900)
    await jobs.until_due()
    assert jobs.decided(late).decision.status == "active"


async def test_a_read_of_the_log_that_fails_gives_unknown_until_it_is_read_again(jobs: Jobs) -> None:
    await jobs.active()
    jobs.log.reads_fail = True
    jobs.log.problem(timedelta())
    await jobs.idle()
    assert jobs.decided().decision.status == "unknown"
    jobs.log.reads_fail = False
    await jobs.until_due(REPORTS)
    assert jobs.decided().decision.status == "active"


async def test_a_change_that_could_not_be_sent_is_sent_once_by_the_next_turn(jobs: Jobs) -> None:
    jobs.log.sends_fail = True
    jobs.log.problem(MINUTE, timedelta())
    await jobs.idle()
    await jobs.until_due(REPORTS)
    assert jobs.decided().decision.status == "watching", "what was decided is kept"
    assert passes.status("health changes").failing and jobs.told() == []
    jobs.log.sends_fail = False
    await jobs.until_due()
    await jobs.until_due()
    assert jobs.told() == ["watching", "active"]
    assert not jobs.conn.execute("SELECT FROM planner.health_transition WHERE pending").fetchall()
    assert not passes.status("health changes").failing


async def test_while_the_stream_is_not_heard_a_decision_reads_unknown_and_none_is_made(
    jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    await jobs.active()
    decided = decision_store.generation(jobs.conn).completed_at
    monkeypatch.setattr(following, "hears", lambda: False)
    await jobs.until_due()
    shown = jobs.decided().decision
    assert (shown.status, shown.reason) == ("unknown", "not_heard")
    assert decision_store.generation(jobs.conn).completed_at == decided
    monkeypatch.setattr(following, "hears", lambda: True)
    await jobs.until_due()
    assert jobs.decided().decision.status == "watching", "its time came while nothing was heard"


async def test_each_job_runs_for_its_own_events_alone(jobs: Jobs) -> None:
    async def ran(event_type: str, payload: dict[str, Any]) -> set[str]:
        before = jobs.runs()
        jobs.log.emit(event_type, payload)
        await jobs.idle()
        return {name for name, runs in jobs.runs().items() if runs > before[name]}

    assert await ran(feeds.CHANGED, {"feed": feeds.TRAFFIC}) == {DECISIONS}
    assert await ran(feeds.CHANGED, {"feed": feeds.DEPLOYS}) == {DECISIONS, RELEASES}
    assert await ran(feeds.CHANGED, {"feed": feeds.PROBLEMS}) == {DECISIONS, RELEASES}
    block = {"task_id": "t-1", "attempt": 1, "revision": 1, "cause": "TimeoutError", "blocked_at": NOW.isoformat()}
    jobs.blocks = [block]
    # The first look after the change tells the decisions, whose own change also wakes the permission check.
    assert await ran("task_impact_changed", {}) == {IMPACT, DECISIONS, PERMISSIONS}
    assert jobs.decided("unlinked:t-1").blocked == ("t-1",)
    assert await ran("task_impact_changed", {}) == {IMPACT}, "the same answer again tells nobody"


async def test_the_gauges_say_that_the_decisions_are_late_only_when_a_turn_fails_or_does_not_end(
    jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = Mock()
    monkeypatch.setattr(telemetry, "publish", sent)
    await jobs.at(NOW + DAY)
    service._indicators()
    sent.assert_called_once_with(pass_at=Now.at, reader_at=Now.at - report_feed.BEHIND, delivery_ok=True, now=Now.at)
    known = passes.status(DECISIONS)
    known.failing = 1
    assert service._passed_at(NOW, Now.at) == Now.at, "the look that makes up for it comes in half a minute"
    known.failing = 2
    assert service._passed_at(NOW, Now.at) == NOW
    known.failing, known.last_started, known.last_ended = 0, Now.seconds(), NOW.timestamp()
    assert service._passed_at(NOW, Now.at + 3 * MINUTE) == Now.at, "the turn that runs has run for three minutes"
