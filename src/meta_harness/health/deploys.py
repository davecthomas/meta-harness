"""The deploys System health knows of (docs/technical-design.md, "Deploys").

A deploy restarts the services one at a time, and a service that calls another while it restarts may log a
problem: a refused connection, a cut request. The VM sends a deploy_window event as an update starts and as it ends
(`mh deploy window`, from deploy/vm/services.sh), both carrying the update's id. The sweep reads them into
planner.health_deploy, and a problem whose sightings of the week all fall inside a window belongs to the deploy:
its kind is rules.DEPLOY, which is never a defect, never filed and never asks the sysadmin. A sighting outside every
window counts as before, so a problem a deploy started and that goes on after it is judged by what came after. A
fix's check and a closed issue's follow-up leave the windows out too (store.seen_after).
"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness.health import reading, rules

EVENT = "deploy_window"
STARTED, ENDED = "started", "ended"
# How long after a deploy ends its restarts still echo: a held record, a sweep that started on the old code.
AFTER = timedelta(minutes=5)
# How long a deploy whose end was never sent counts for, and the longest any window lasts: the update's own limit
# (deploy.yml, timeout 1500 seconds), with a margin.
LONGEST = timedelta(minutes=30)
# How many events one read takes, and how many reads a sweep makes at most.
PAGE = 200
PAGES = 5


@dataclass(frozen=True)
class Window:
    """When a deploy's restarts may have caused a problem: from its start to a little after its end."""

    start: datetime
    end: datetime


def covered_since(end: datetime, duration: timedelta, excluded: tuple[Window, ...]) -> datetime:
    """Start of the last duration of covered time. Overlapping restarts pause the clock only once."""
    start = end - duration
    through = end
    for window in sorted(excluded, key=lambda item: item.end, reverse=True):
        stop = min(through, window.end)
        if stop <= start:
            break
        if window.start < stop:
            start -= stop - window.start
            through = window.start
    return start


def ingest(conn: psycopg.Connection, events: Any, now: datetime | None = None) -> int:
    """Reads the deploy_window events after the last one read, each once, and records each deploy's start and end,
    paired by the deploy's id. Returns how many it read. It stops at the first event too new to have settled
    (reading.settled), which the next sweep reads. A read that fails raises, and the next sweep goes on from where
    this one stopped."""
    now = now or datetime.now(UTC)
    read = 0
    for _ in range(PAGES):
        row = conn.execute("SELECT deploy_position FROM planner.health_cursor WHERE id = 1").fetchone()
        after = int(row[0]) if row else 0
        settled = reading.settled(events.read(after, PAGE, event_type=EVENT).get("events") or [], now)
        with conn.transaction():
            for event, at in settled:
                if at is not None:
                    _record(conn, event, at)
            if settled:
                conn.execute(
                    "UPDATE planner.health_cursor SET deploy_position = %s WHERE id = 1",
                    (reading.position(settled[-1][0]),),
                )
        read += len(settled)
        if len(settled) < PAGE:
            break
    return read


def started(payload: dict[str, Any], at: datetime) -> datetime:
    """A boot reports its start only after the services answer."""
    since = reading.at({"time_utc": payload.get("since")})
    return min(since, at) if since else at


def _record(conn: psycopg.Connection, event: dict[str, Any], at: datetime) -> None:
    payload = event.get("payload") or {}
    deploy_id = str(payload.get("deploy_id") or "")
    if not deploy_id:
        return
    commit, outcome = str(payload.get("commit") or ""), str(payload.get("outcome") or "")
    if payload.get("state") == STARTED:
        conn.execute(
            "INSERT INTO planner.health_deploy (deploy_id, commit, started_at) VALUES (%s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (deploy_id, commit, started(payload, at)),
        )
    elif payload.get("state") == ENDED:
        # Only the deploy that sent it: an end whose start never arrived closes nothing.
        conn.execute(
            "UPDATE planner.health_deploy SET ended_at = %s, outcome = %s WHERE deploy_id = %s AND ended_at IS NULL",
            (at, outcome, deploy_id),
        )


def forget(conn: psycopg.Connection, before: datetime) -> None:
    """Forgets the deploys that can no longer have caused a sighting kept since then."""
    conn.execute("DELETE FROM planner.health_deploy WHERE started_at < %s", (before - LONGEST,))


def windows(conn: psycopg.Connection, since: datetime) -> list[Window]:
    """The windows of the deploys that may have caused a problem seen since then. A window lasts no longer than
    an update may run, whenever its end came."""
    rows = conn.execute(
        "SELECT started_at, ended_at FROM planner.health_deploy WHERE started_at + %s >= %s",
        (LONGEST + AFTER, since),
    ).fetchall()
    return [Window(start, min(end + AFTER, start + LONGEST + AFTER) if end else start + LONGEST) for start, end in rows]


def inside(sighting: rules.Sighting, found: list[Window]) -> bool:
    """Whether the sighting overlaps a restart. Earlier records in a batch cannot be split across a window,
    so exclude their whole interval. The final record has its own sighting and is judged at its own time."""
    last = sighting.until or sighting.at
    return any(sighting.at <= w.end and last >= w.start for w in found)


def outside(sightings: list[rules.Sighting], found: list[Window]) -> list[rules.Sighting]:
    """The sightings no deploy may have caused."""
    return [s for s in sightings if not inside(s, found)]


def bridged(sightings: list[rules.Sighting], found: list[Window]) -> list[rules.Sighting]:
    """The sightings a problem's priority is judged on: those inside a window count nothing and name nothing, but
    keep their time, so a problem that goes on for hours across a deploy still goes on (rules.hours_on_end)."""
    return [replace(s, count=0, named=()) if inside(s, found) else s for s in sightings]


def send(events: Any, state: str, deploy_id: str, commit: str, outcome: str = "", since: str = "") -> None:
    """Sends one deploy_window event, as the VM's update starts (STARTED) or ends (ENDED, with how it ended), and
    returns once the event service holds it. A boot's start says when the boot began (since). Raises what its
    write raises, after its retries."""
    from meta_harness.events.client import new_event

    payload = {"state": state, "deploy_id": deploy_id, "commit": commit, "outcome": outcome}
    events.append([new_event(EVENT, "deploy", {**payload, **({"since": since} if since else {})})])
