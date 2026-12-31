"""Direct setup evidence for the comparison pass. Only collection talks to another service.

An absent result means there is no direct check. A result with no answer means the check
exists but cannot vouch for this problem. Neither a poll nor a retry dates a settings report.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, fallback
from meta_harness.events import problem
from meta_harness.health import checks, reading, report_feed, rules, store

log = logging.getLogger(__name__)
SECONDS = fallback.REPORT_SECONDS
# Allow a minute for the next scheduled report to arrive.
TIMEOUT = timedelta(minutes=1)
_GITHUB = "github"
# A registered check without any receipt must not use the reader's clock as a check time.
_NEVER = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Result:
    checked_at: datetime
    passed: bool | None
    valid_until: datetime


@dataclass(frozen=True)
class _Report:
    at: datetime
    position: int
    facts: list[str] | dict[str, dict[str, str] | None] | None


def _settings(events: Any) -> dict[str, _Report]:
    """Keep only setting names, never their values. Order late arrivals by the producer's clock."""
    page = events.read(0, store.PAGE, before_position=2**62, event_type="settings_checked")["events"]
    now = datetime.now(UTC)
    found: dict[str, _Report] = {}
    for event in sorted(page, key=reading.position, reverse=True):
        payload = event.get("payload") or {}
        source = event.get("source") or payload.get("service")
        if source not in report_feed.SOURCES:
            continue
        stamp = event.get("time_utc")
        at = reading.at(event) if isinstance(stamp, str) and stamp.endswith(("Z", "+00:00")) else None
        position = reading.position(event)
        previous = found.get(source)
        if at is None or at > now:
            # A malformed time cannot outrank a later report every time we reread this page.
            if previous is None:
                found[source] = _Report(now, position, None)
            continue
        if previous is not None and previous.at >= at:
            continue
        entries = payload.get("defaulted")
        names = None
        if (
            event.get("schema_version", 1) == 1
            and source == payload.get("service")
            and isinstance(entries, list)
            and all(
                isinstance(entry, dict) and isinstance(entry.get("setting"), str) and entry["setting"]
                for entry in entries
            )
        ):
            names = [entry["setting"] for entry in entries]
        found[source] = _Report(at, position, names)
    return found


def _save(reports: dict[str, _Report]) -> None:
    """Store each observation once, even if the collector saw the same report on several turns."""
    received = datetime.now(UTC)
    with db.session() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO planner.health_setup (source, checked_at, position, received_at, facts) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [
                    (
                        source,
                        report.at,
                        report.position,
                        received,
                        Jsonb(report.facts) if report.facts is not None else None,
                    )
                    for source, report in reports.items()
                ],
            )
        conn.execute("DELETE FROM planner.health_setup WHERE checked_at <= %s", (received - store.WEEK,))


async def collect(events: Any, apps: Any) -> None:
    """Read effective settings and uncached grants independently. One failed read cannot clear the other."""
    try:
        reports = await asyncio.to_thread(_settings, events)
    except Exception:  # noqa: BLE001 - the service client logs failed reads; record the gap
        log.debug("Could not read settings reports", exc_info=True)
        reports = {}
    for source in report_feed.SOURCES:
        reports.setdefault(source, _Report(datetime.now(UTC), 0, None))
    await asyncio.to_thread(_save, reports)

    grants = None
    if apps is not None:
        try:
            # GitHubApps.granted omits unreadable installations. Do not let the one that did
            # answer look like the only configured App.
            found = await apps.granted()
            configured = getattr(apps, "apps", None)
            grants = {owner: found.get(owner) for owner in configured} if isinstance(configured, dict) else found
        except Exception:  # noqa: BLE001 - an unavailable installation is not a failed permission check
            log.debug("Could not read GitHub App grants", exc_info=True)
    await asyncio.to_thread(_save, {_GITHUB: _Report(datetime.now(UTC), 0, grants)})


def read(conn: psycopg.Connection, now: datetime) -> dict[str, Result]:
    """Match only the reporting service's setting or the installation and levels named by the problem."""
    rows = conn.execute(
        "SELECT DISTINCT ON (source) source, checked_at, facts FROM planner.health_setup "
        "WHERE checked_at <= %s ORDER BY source, checked_at DESC, position DESC",
        (now,),
    )
    latest = {source: (at, facts) for source, at, facts in rows}
    results: dict[str, Result] = {}
    with conn.cursor(row_factory=dict_row) as cur:
        for row in cur.execute(
            "SELECT signature, service, message, path, fix_at FROM planner.health_problem "
            "WHERE (kind = %s OR mark = %s) AND fix_at IS NOT NULL",
            (rules.SETUP, rules.SETUP),
        ):
            wanted = checks.permissions(row["fix_at"])
            setting = checks.setting(row)
            if not wanted and not setting:
                continue
            source = _GITHUB if wanted else problem.source_id(row["service"])
            at, facts = latest.get(source, (_NEVER, None))
            until = at + timedelta(seconds=SECONDS) + TIMEOUT
            if facts is not None and wanted:
                facts = checks.owner_grants(facts, row["message"])
            if facts is None:
                result = Result(at, None, at)
            elif now >= until:
                result = Result(at, None, until)
            else:
                passed = not checks.lacks(wanted, facts) if wanted else setting not in facts
                result = Result(at, passed, until)
            results[row["signature"]] = result
    return results
