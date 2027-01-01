"""Facts from scheduled checks.

Only an actual check opens a run. A wake, a cached answer or a skipped turn says nothing about its outcome.
Keep the deadline until a result arrives, even across restarts. Missing a deadline never changes a failure streak.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import class_row

from meta_harness import db
from meta_harness.health import feeds

log = logging.getLogger(__name__)

# A lock on the evidence tables must not hold up a service's own work.
_LIMIT = "SET LOCAL statement_timeout = '1s'"
# The name of a check that no service runs: an earlier release sent an event each minute and waited for it to come
# back. A copy a deploy is replacing can still write a result of it, so `coverage` and `retired` go by the name.
EVENTS_CHECK = "events check"
_COVERAGE = (
    "SELECT service, name, interval_seconds, timeout_seconds, expected_at, first_run, last_run, started_at, ended_at, "
    "passed, last_good_at, failures FROM planner.health_check"
)


@dataclass(frozen=True)
class Coverage:
    """The last answer and the schedule the source promised, independent of the raw history."""

    service: str
    name: str
    interval_seconds: float
    timeout_seconds: float
    expected_at: datetime
    first_run: int
    last_run: int | None
    started_at: datetime | None
    ended_at: datetime | None
    passed: bool | None
    last_good_at: datetime | None
    failures: int

    @property
    def deadline(self) -> datetime:
        return self.expected_at + timedelta(seconds=self.timeout_seconds)

    def missed(self, as_of: datetime) -> int:
        """Count deadlines reached without an answer, even if the source never runs again."""
        if as_of < self.deadline:
            return 0
        return 1 + (as_of - self.deadline) // timedelta(seconds=self.interval_seconds)

    def next_missed(self, as_of: datetime) -> datetime:
        """When the next deadline passes, unless an answer arrives first."""
        return self.deadline + self.missed(as_of) * timedelta(seconds=self.interval_seconds)


def coverage(conn: psycopg.Connection) -> list[Coverage]:
    """Read all schedules, including a first run that has not answered, without EVENTS_CHECK."""
    with conn.cursor(row_factory=class_row(Coverage)) as cur:
        return cur.execute(_COVERAGE + " WHERE name <> %s ORDER BY service, name", (EVENTS_CHECK,)).fetchall()


def retired(conn: psycopg.Connection, now: datetime) -> dict[str, datetime]:
    """Only a recorded withdrawal can expire a missing schedule and its missed-deadline warning. EVENTS_CHECK is
    withdrawn whatever its rows say."""
    return {f"check:{check.service}:{check.name}": now for check in EVENTS_CHECKS} | {
        f"check:{service}:{name}": at
        for service, name, at in conn.execute(
            "SELECT service, name, retired_at FROM planner.health_retired_check r "
            "WHERE NOT EXISTS (SELECT 1 FROM planner.health_check c WHERE (c.service,c.name)=(r.service,r.name))"
        )
    }


@dataclass
class Result:
    """A check that handles its own failure marks it here. None means it took no measurement."""

    passed: bool | None = True


@dataclass(frozen=True)
class Check:
    """One source. The timeout is a reporting allowance, never a reason to stop the work."""

    service: str
    name: str
    seconds: float
    timeout: float

    def start(self, at: datetime) -> int:
        """Register the first deadline before the work can stall. A restart cannot move it."""
        with db.session() as conn:
            conn.execute(_LIMIT)
            values = (self.service, self.name, self.seconds, self.timeout, at)
            row = conn.execute(
                "INSERT INTO planner.health_check_run (service, name, interval_seconds, timeout_seconds, started_at) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                values,
            ).fetchone()
            assert row is not None
            conn.execute(
                "WITH added AS (INSERT INTO planner.health_check "
                "(service, name, interval_seconds, timeout_seconds, expected_at, first_run) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING service, name) "
                "DELETE FROM planner.health_retired_check r USING added WHERE (r.service,r.name)=(added.service,added.name)",
                (*values, row[0]),
            )
            return row[0]

    def retire(self) -> None:
        """Stop expecting a check its owner removed. Keep the past runs for replay."""
        try:
            with db.session() as conn:
                conn.execute(_LIMIT)
                conn.execute(
                    "WITH removed AS (DELETE FROM planner.health_check WHERE service = %s AND name = %s "
                    "RETURNING service, name) "
                    "INSERT INTO planner.health_retired_check (service, name) SELECT service, name FROM removed "
                    "ON CONFLICT (service, name) DO UPDATE SET retired_at = excluded.retired_at",
                    (self.service, self.name),
                )
        except Exception:  # noqa: BLE001 - the next configuration check tries again
            log.debug("could not retire the schedule for %s", self.name, exc_info=True)

    def finish(self, run: int, at: datetime, passed: bool, *, from_start: bool = False) -> bool:
        """Keep each answer once. A late answer from an older run goes only into history. Returns whether the answer
        tells the decisions something: a failure, or a pass after anything else than a pass on time."""
        with db.session() as conn, conn.cursor(row_factory=class_row(Coverage)) as cur:
            conn.execute(_LIMIT)
            previous = cur.execute(
                _COVERAGE + " WHERE service = %s AND name = %s FOR UPDATE",
                (self.service, self.name),
            ).fetchone()
            if previous is not None and (run < previous.first_run or run <= (previous.last_run or 0)):
                previous = None  # This result belongs only in history.
            row = conn.execute(
                "UPDATE planner.health_check_run SET ended_at = %s, received_at = clock_timestamp(), passed = %s, "
                "deadline = %s, missed = %s WHERE id = %s AND service = %s AND name = %s AND ended_at IS NULL "
                "RETURNING started_at",
                (
                    at,
                    passed,
                    previous.deadline if previous is not None else None,
                    previous.missed(at) if previous is not None else None,
                    run,
                    self.service,
                    self.name,
                ),
            ).fetchone()
            if row is None or previous is None:
                return False
            started = row[0]
            expected = (started if from_start else at) + timedelta(seconds=self.seconds)
            conn.execute(
                "UPDATE planner.health_check SET interval_seconds = %s, timeout_seconds = %s, expected_at = %s, "
                "last_run = %s, started_at = %s, ended_at = %s, passed = %s, last_good_at = %s, failures = %s "
                "WHERE service = %s AND name = %s",
                (
                    self.seconds,
                    self.timeout,
                    expected,
                    run,
                    started,
                    at,
                    passed,
                    at if passed else previous.last_good_at,
                    0 if passed else previous.failures + 1,
                    self.service,
                    self.name,
                ),
            )
            conn.execute("DELETE FROM planner.health_check_run WHERE started_at < %s", (at - timedelta(days=7),))
            return not (passed and previous.passed and not previous.missed(at))

    @asynccontextmanager
    async def observe(self, events: Any, *, from_start: bool = False) -> AsyncIterator[Result]:
        """Measure a check without changing its return, cancellation, retry or error handling.

        `passes.every` waits after completion. A check claimed by `passes.due` counts from its start. An answer that
        tells the decisions something is said on `events` (feeds.changed), if any are given.
        """
        result = Result()
        try:
            run = await asyncio.to_thread(self.start, datetime.now(UTC))
        except Exception:  # noqa: BLE001 - a missing receipt leaves a gap, never a second problem or a failed job
            log.debug("could not record the start of %s", self.name, exc_info=True)
            yield result
            return
        try:
            yield result
        except asyncio.CancelledError:
            result.passed = None
            raise
        except BaseException:
            result.passed = False
            raise
        finally:
            if result.passed is not None:
                try:
                    now = datetime.now(UTC)
                    told = await asyncio.to_thread(self.finish, run, now, result.passed, from_start=from_start)
                    if told and events is not None:
                        feeds.changed(events, feeds.CHECKS)
                except Exception:  # noqa: BLE001 - the previous deadline still stands
                    log.debug("could not record the result of %s", self.name, exc_info=True)


# EVENTS_CHECK in each service that ran it, for the planner to retire as it starts.
EVENTS_CHECKS = tuple(Check(service, EVENTS_CHECK, 60.0, 60.0) for service in ("planner", "task service"))
