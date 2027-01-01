"""Identify the measurements behind legacy warnings without treating a summary as another failure."""

import re
from datetime import datetime

from meta_harness.edge import slow
from meta_harness.events import problem
from meta_harness.health import event_checks, reading, scheduled


def pages(row: dict) -> tuple[str, ...]:
    """A summary that omitted routes cannot vouch for its full membership."""
    if row.get("logger") != slow.MANY:
        return ()
    match = re.fullmatch(r"Reads of (\d+) pages ran over [\d.]+s in the last hour\. The slowest: (.+)", row["message"])
    if not match:
        return ()
    parts = match[2].split(", ")
    names = {part.rsplit(" ", 1)[0] for part in parts if re.fullmatch(r"/\S+ \d+\.\d+s", part)}
    if len(names) != len(parts) or str(len(names)) != match[1] or len(names) < slow.MANY_PAGES or slow.OTHER in names:
        return ()
    return tuple(sorted(names))


def warnings(rows: dict[str, dict]) -> dict[str, datetime]:
    """Retain a route even when its individual log has gone. No warning supplies a request count."""
    latest: dict[str, datetime] = {}
    for row in rows.values():
        if at := reading.at({"time_utc": row.get("last_seen")}):
            for route in pages(row):
                latest[route] = max(at, latest.get(route, at))
    return latest


def check(row: dict) -> str | None:
    """A check of the events owns the warning its file logged. No service runs either now, but a problem that one
    logged is kept for a week."""
    path = row.get("path") or ""
    name = {event_checks.ARRIVAL: scheduled.EVENTS_CHECK, event_checks.CHANGES: event_checks.WATCH}.get(path)
    if not name:
        return None
    return f"check:{problem.source_id(row['service'])}:{name}"
