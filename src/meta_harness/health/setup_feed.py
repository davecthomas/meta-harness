"""Direct setup evidence for the comparison pass. Only collection talks to another service.

An absent result means there is no direct check. A result with no answer means the check
exists but cannot vouch for this problem. Reading a settings report again never changes its date.

A service sends its settings as it starts and when they change (fallback.py), so its newest report
stands until it sends another. Nothing tells Muxxy when GitHub grants the App a permission, so GitHub
is asked every few minutes, but only while a problem that names a missing permission is open.
"""

import asyncio
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, fallback, problems
from meta_harness.events import problem
from meta_harness.events.client import newest_from_each
from meta_harness.health import checks, decision_store, reading, report_feed, rules, store
from meta_harness.health.decisions import Record
from meta_harness.health.destination import ENVIRONMENT

log = logging.getLogger(__name__)
# How often GitHub is asked for the App's permissions while a missing one is open, and how long an answer counts.
SECONDS = 300.0
# Allow a minute for the next answer to arrive.
TIMEOUT = timedelta(minutes=1)
_GITHUB = "github"
# A registered check without any receipt must not use the reader's clock as a check time.
_NEVER = datetime.min.replace(tzinfo=UTC)
# The settings report can outlive the log row, or name a setting an older writer batched away.
FALLBACK = problems.with_path(problems.hashed(fallback.log.name, fallback.DEFAULTED_MESSAGE), checks.SETTINGS_CHECK)


@dataclass(frozen=True)
class Target:
    source: str
    signature: str
    place: str

    @property
    def key(self) -> str:
        return report_feed.scope({"source_id": self.source, "signature": self.signature}, rules.SETUP, self.place)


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


def _sender(event: dict[str, Any]) -> str | None:
    source = event.get("source") or (event.get("payload") or {}).get("service")
    return source if source in report_feed.SOURCES else None


def _names(event: dict[str, Any], source: str) -> list[str] | None:
    """The settings a report lists, or None for one this code cannot read."""
    payload = event.get("payload") or {}
    entries = payload.get("defaulted")
    if (
        event.get("schema_version", 1) == 1
        and source == payload.get("service")
        and isinstance(entries, list)
        and all(
            isinstance(entry, dict) and isinstance(entry.get("setting"), str) and entry["setting"] for entry in entries
        )
    ):
        return [entry["setting"] for entry in entries]
    return None


def _settings(events: Any) -> dict[str, _Report]:
    """Keep only setting names, never their values. Order late arrivals by the producer's clock."""
    now = datetime.now(UTC)
    found: dict[str, _Report] = {}
    for source, sent in newest_from_each(events, "settings_checked", store.PAGE, _sender).items():
        for event in sent:
            stamp = event.get("time_utc")
            at = reading.at(event) if isinstance(stamp, str) and stamp.endswith(("Z", "+00:00")) else None
            position = reading.position(event)
            previous = found.get(source)
            if at is None or at > now:
                # A malformed time cannot outrank a later report every time we reread this page.
                if previous is None:
                    found[source] = _Report(now, position, None)
            elif previous is None or previous.at < at:
                found[source] = _Report(at, position, _names(event, source))
    return found


def _save(reports: dict[str, _Report]) -> None:
    """Store each observation once, even if the collector saw the same report on several turns. A source's newest
    stays however old it is, since it stands until the source sends another."""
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
        conn.execute(
            "DELETE FROM planner.health_setup s WHERE checked_at <= %s AND EXISTS "
            "(SELECT FROM planner.health_setup n WHERE n.source = s.source "
            "AND (n.checked_at, n.position) > (s.checked_at, s.position))",
            (received - store.WEEK,),
        )


def _missing_permission_open() -> bool:
    """Whether System health holds a missing permission that GitHub's answer could close: one whose decision has not
    expired, or one seen since GitHub last answered, whatever was decided of it before."""
    with db.session() as conn:
        if any(
            record.kind == rules.SETUP
            and checks.permissions(record.fix_at or "")
            and record.decision.status != "expired"
            for record in decision_store.load(conn).values()
        ):
            return True
        row = conn.execute(
            "SELECT max(checked_at) FROM planner.health_setup WHERE source = %s AND facts IS NOT NULL", (_GITHUB,)
        ).fetchone()
        answered = row[0] if row and row[0] else _NEVER
        return any(
            checks.permissions(target.place) and problem_row["last_seen"] > answered
            for target, problem_row in _problems(conn)
        )


def until_asked_again() -> float | None:
    """The seconds until GitHub is asked again, or None while no missing permission is open."""
    return SECONDS if _missing_permission_open() else None


async def _ask_github(apps: Any) -> None:
    """Store what each App installation grants now, or that GitHub could not say."""
    grants = None
    try:
        # GitHubApps.granted omits unreadable installations. Do not let the one that did
        # answer look like the only configured App.
        found = await apps.granted()
        configured = getattr(apps, "apps", None)
        grants = {owner: found.get(owner) for owner in configured} if isinstance(configured, dict) else found
    except Exception:  # noqa: BLE001 - an unavailable installation is not a failed permission check
        log.debug("Could not read GitHub App grants", exc_info=True)
    await asyncio.to_thread(_save, {_GITHUB: _Report(datetime.now(UTC), 0, grants)})


async def collect(events: Any, apps: Any) -> None:
    """Read uncached grants while a missing permission is open, then the services' settings reports. One failed read
    cannot clear the other.

    Raises:
        remote.Unreachable, remote.Refused: The event log could not be read. What is stored stands, and the pass
            tries again.
    """
    if apps is not None and await asyncio.to_thread(_missing_permission_open):
        await _ask_github(apps)
    await asyncio.to_thread(_save, await asyncio.to_thread(_settings, events))


def _problems(conn: psycopg.Connection) -> Iterator[tuple[Target, dict[str, Any]]]:
    with conn.cursor(row_factory=dict_row) as cur:
        for row in cur.execute(
            "SELECT signature, service, message, path, fix_at, last_seen FROM planner.health_problem "
            "WHERE (kind = %s OR mark = %s) AND fix_at IS NOT NULL",
            (rules.SETUP, rules.SETUP),
        ):
            yield Target(problem.source_id(row["service"]), row["signature"], row["fix_at"]), row


def retain_permissions(conn: psycopg.Connection, now: datetime) -> None:
    """Bind a permission to its installation before the sweep forgets the message naming it."""
    conn.execute(
        "DELETE FROM planner.health_permission p WHERE last_seen < %s AND NOT EXISTS "
        "(SELECT FROM planner.health_decision d WHERE d.scoped_key = p.scoped_key)",
        (now - store.WEEK,),
    )
    pending = [(target, row) for target, row in _problems(conn) if checks.permissions(target.place)]
    if not pending:
        return
    apps = conn.execute(
        "SELECT facts FROM planner.health_setup WHERE source = %s AND checked_at <= %s "
        "AND facts IS NOT NULL ORDER BY checked_at DESC LIMIT 1",
        (_GITHUB, now),
    ).fetchone()
    configured = apps[0] if apps else {}
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO planner.health_permission AS p (scoped_key, owner, last_seen) VALUES (%s, %s, %s) "
            "ON CONFLICT (scoped_key) DO UPDATE SET owner = EXCLUDED.owner, last_seen = EXCLUDED.last_seen "
            "WHERE p.last_seen < EXCLUDED.last_seen OR "
            "(p.last_seen = EXCLUDED.last_seen AND p.owner IS NULL AND EXCLUDED.owner IS NOT NULL)",
            [(target.key, checks.app_owner(configured, row["message"]), row["last_seen"]) for target, row in pending],
        )


def _targets(
    conn: psycopg.Connection, known: Iterable[report_feed.Report | Record], latest: dict[str, tuple[datetime, Any]]
) -> dict[Target, str | None]:
    """Match each target to its setting or installation. A lost identity is still a registered check."""
    targets: dict[Target, str | None] = {}
    paths = {FALLBACK: checks.SETTINGS_CHECK}
    owners = {
        key: (owner, seen)
        for key, owner, seen in conn.execute("SELECT scoped_key, owner, last_seen FROM planner.health_permission")
    }
    grants = latest.get(_GITHUB, (_NEVER, None))[1] or {}
    for target, row in _problems(conn):
        paths[target.signature] = row["path"]
        if checks.permissions(target.place):
            owner, seen = owners.get(target.key, (None, None))
            targets[target] = owner if owner and seen == row["last_seen"] else checks.app_owner(grants, row["message"])
        elif setting := checks.setting(row):
            targets[target] = setting
    # The legacy row has only the most recent service and setting for a log signature.
    # Use each report's own place, and retain it for recovery after the raw report ages out.
    for item in known:
        if item.kind != rules.SETUP or not item.fix_at:
            continue
        target = Target(item.source, item.signature, item.fix_at)
        if checks.permissions(target.place):
            targets.setdefault(target, owners.get(target.key, (None, None))[0])
        elif setting := checks.setting({"path": paths.get(item.signature), "fix_at": item.fix_at}):
            targets[target] = setting
    # Only environment defaults identify the fallback log call without a matching report.
    # Other entries, such as a tracker's pick-up status, can have their own settings action.
    matched = {(target.source, target.place) for target in targets}
    for source, (_, names) in latest.items():
        if source == _GITHUB or not names:
            continue
        for name in names:
            place = ENVIRONMENT + name
            if (source, place) not in matched and problems.FIX_AT.fullmatch(place):
                targets[Target(source, FALLBACK, place)] = name
    return targets


def read(
    conn: psycopg.Connection, now: datetime, known: Iterable[report_feed.Report | Record] = ()
) -> dict[Target, Result]:
    """Match only the reporting service's setting or the installation and levels named by the problem.

    A service's newest settings report answers however old it is. GitHub's answer counts for a few minutes, since
    nothing tells Muxxy of a permission that changes."""
    rows = conn.execute(
        "SELECT DISTINCT ON (source) source, checked_at, facts FROM planner.health_setup "
        "WHERE checked_at <= %s ORDER BY source, checked_at DESC, position DESC",
        (now,),
    )
    latest = {source: (at, facts) for source, at, facts in rows}
    results: dict[Target, Result] = {}
    for target, name in _targets(conn, known, latest).items():
        wanted = checks.permissions(target.place)
        at, facts = latest.get(_GITHUB if wanted else target.source, (_NEVER, None))
        until = (at if wanted else now) + timedelta(seconds=SECONDS) + TIMEOUT
        if facts is not None and wanted:
            facts = checks.grants_for(facts, name)
        if facts is None:
            result = Result(at, None, at)
        elif now >= until:
            result = Result(at, None, until)
        else:
            passed = not checks.lacks(wanted, facts) if wanted else name not in facts
            result = Result(at, passed, until)
        results[target] = result
    return results
