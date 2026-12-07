"""The deploys System health knows of (docs/specs/deploys-disrupt-no-work.md, step 6).

A deploy restarts the services one at a time, and a service that calls another while it restarts may log a
problem: a refused connection, a cut request. The VM sends a deploy_window event as an update starts and as it ends
(`mh deploy window`, from deploy/vm/services.sh). The sweep reads them into planner.health_deploy, and a problem
whose sightings of the week all fall inside a window belongs to the deploy: its kind is rules.DEPLOY, which is never
a defect, never filed and never asks the sysadmin. A sighting outside every window counts as before, so a problem a
deploy started and that goes on after it is judged by what came after.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness.health import rules

EVENT = "deploy_window"
STARTED, ENDED = "started", "ended"
# How long after a deploy ends its restarts still echo: a held record, a sweep that started on the old code.
AFTER = timedelta(minutes=5)
# How long a deploy whose end was never sent counts for: the update's own limit (deploy.yml, timeout 1500 seconds),
# with a margin.
LONGEST = timedelta(minutes=30)
# How many events one read takes, and how many reads a sweep makes at most.
PAGE = 200
PAGES = 5


@dataclass(frozen=True)
class Window:
    """When a deploy's restarts may have caused a problem: from its start to a little after its end."""

    start: datetime
    end: datetime


def _at(event: dict[str, Any]) -> datetime | None:
    text = str(event.get("time_utc") or event.get("created_at") or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def ingest(conn: psycopg.Connection, events: Any) -> int:
    """Reads the deploy_window events after the last one read, each once, and records each deploy's start and end.
    An end belongs to the newest deploy started before it that has none. Returns how many it read. A read that
    fails raises, and the next sweep goes on from where this one stopped."""
    read = 0
    for _ in range(PAGES):
        row = conn.execute("SELECT deploy_position FROM planner.health_cursor WHERE id = 1").fetchone()
        after = int(row[0]) if row else 0
        page = sorted(events.read(after, PAGE, event_type=EVENT).get("events") or [], key=lambda e: int(e["position"]))
        with conn.transaction():
            for event in page:
                _record(conn, event)
            if page:
                conn.execute(
                    "UPDATE planner.health_cursor SET deploy_position = %s WHERE id = 1", (int(page[-1]["position"]),)
                )
        read += len(page)
        if len(page) < PAGE:
            break
    return read


def _record(conn: psycopg.Connection, event: dict[str, Any]) -> None:
    payload = event.get("payload") or {}
    at = _at(event)
    if at is None:
        return
    commit, outcome = str(payload.get("commit") or ""), str(payload.get("outcome") or "")
    if payload.get("state") == STARTED:
        conn.execute(
            "INSERT INTO planner.health_deploy (position, commit, started_at) VALUES (%s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (int(event["position"]), commit, at),
        )
    elif payload.get("state") == ENDED:
        conn.execute(
            "UPDATE planner.health_deploy SET ended_at = %s, outcome = %s WHERE position = (SELECT position FROM "
            "planner.health_deploy WHERE ended_at IS NULL AND started_at <= %s ORDER BY started_at DESC LIMIT 1)",
            (at, outcome, at),
        )


def windows(conn: psycopg.Connection, since: datetime) -> list[Window]:
    """The windows of the deploys that may have caused a problem seen since then. Forgets the deploys older than
    that, as the sweep forgets sightings."""
    conn.execute("DELETE FROM planner.health_deploy WHERE started_at < %s", (since - LONGEST,))
    rows = conn.execute(
        "SELECT started_at, ended_at FROM planner.health_deploy WHERE COALESCE(ended_at, started_at + %s) >= %s",
        (LONGEST, since - AFTER),
    ).fetchall()
    return [Window(start, (end + AFTER) if end else start + LONGEST) for start, end in rows]


def inside(at: datetime, found: list[Window]) -> bool:
    """Whether a sighting at that time falls inside a deploy's window."""
    return any(w.start <= at <= w.end for w in found)


def outside(sightings: list[rules.Sighting], found: list[Window]) -> list[rules.Sighting]:
    """The sightings no deploy may have caused."""
    return [s for s in sightings if not inside(s.at, found)]


def send(events: Any, state: str, commit: str, outcome: str = "") -> None:
    """Sends one deploy_window event, as the VM's update starts (STARTED) or ends (ENDED, with how it ended), and
    returns once the event service holds it. Raises what its write raises, after its retries."""
    from meta_harness.events.client import new_event

    events.append([new_event(EVENT, "deploy", {"state": state, "commit": commit, "outcome": outcome})])
