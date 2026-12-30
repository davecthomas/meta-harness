"""The servers added and removed, for the Scale and cost page's list (docs/technical-design.md, Scale and cost): each ask
(`costs.size_ask`) and each change of the servers (`costs.machine_size`), with who asked and how it went. A row from
before added servers is of the main server's machine type, which it keeps."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness.costs import machine, restart
from meta_harness.run_service.shared import server_said

DAYS = 90

Change = tuple[datetime, machine.Size, machine.Size | None]


def recent(conn: psycopg.Connection, now: datetime) -> list[dict[str, Any]]:
    """Each ask and each change in the last DAYS days, newest first. An ask and the change it led to are one entry, at the
    time of the change. asked_by is None for a change nobody asked for on the page, as a deploy run by hand makes, or a
    server deleted on Google Cloud. An ask that would change nothing is left out."""
    since = now - timedelta(days=DAYS)
    changes = machine.history(conn)
    asks = [
        restart.Ask(*row)
        for row in conn.execute(
            f"SELECT {restart.COLUMNS} FROM costs.size_ask WHERE asked_at >= %s ORDER BY asked_at DESC", (since,)
        ).fetchall()
    ]
    found, matched = [], set()
    for ask in asks:
        change = _made(ask, changes)
        if change:
            matched.add(change[0])
            found.append(_entry(*change, ask))
            continue
        before = next((size for at, size, _ in reversed(changes) if at <= ask.asked_at), None)
        if ask.servers is None:
            found.append(_entry(ask.asked_at, machine.Size(ask.machine_type, None), before, ask))
        elif before is None or before.machine_types != ask.wanted:
            asked = {name: machine.added(machine_type, 0) for name, machine_type in ask.wanted.items()}
            size = machine.Size(ask.machine_type, None, asked)
            found.append(_entry(ask.asked_at, size, before or machine.Size(ask.machine_type, None), ask))
    for at, size, before in changes:
        # The first size ever recorded changed nothing.
        if before and at >= since and at not in matched:
            found.append(_entry(at, size, before, None))
    found.sort(key=lambda entry: entry["at"], reverse=True)
    return [{**entry, "at": entry["at"].astimezone(UTC).isoformat()} for entry in found]


def unnamed(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries for a viewer who reads no other user (access_levels.USERS). Who asked for a server is a person, so
    an entry a person asked for comes without `asked_by`. One Muxxy asked for by itself names no person and keeps it,
    and one nobody asked for keeps its None, so the page still tells the three apart."""
    return [
        {name: value for name, value in entry.items() if name != "asked_by"}
        if entry["asked_by"] not in (None, restart.AUTO)
        else entry
        for entry in entries
    ]


def _made(ask: restart.Ask, changes: list[Change]) -> Change | None:
    """The change a done ask led to. The pass records the servers as it settles their ask. A machine type was recorded
    before its ask was settled: the last change to it."""
    if ask.outcome != restart.DONE or ask.settled_at is None:
        return None
    for change in reversed(changes):
        at, size, _ = change
        if ask.servers is not None:
            if at == ask.settled_at:
                return change
        elif size.machine_type == ask.machine_type and ask.asked_at <= at <= ask.settled_at:
            return change
    return None


def _entry(at: datetime, size: machine.Size, before: machine.Size | None, ask: restart.Ask | None) -> dict[str, Any]:
    had: Mapping[str, Any] = before.servers if before else {}
    return {
        "at": at,
        "added": [server_said(name) for name in size.servers if name not in had],
        "removed": [server_said(name) for name in had if name not in size.servers],
        "machine_type": size.machine_type,
        "from_machine_type": before.machine_type if before else None,
        # What the servers run together from then on, None for an ask that is not done.
        "slots": size.slots,
        "asked_by": ask.asked_by if ask else None,
        # None while the ask is open.
        "outcome": ask.outcome if ask else restart.DONE,
        "tries": ask.tries if ask else None,
    }
