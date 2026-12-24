"""The VM's resizes, for the Scale and cost page's list (docs/technical-design.md, Scale and cost): each size an admin
asked for (`costs.size_ask`) and each change of size (`costs.machine_size`), with who asked, how it went and how long
no sandbox could start."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness.costs import machine, restart

log = logging.getLogger("meta_harness.costs")

DAYS = 90
# The kill switch's newest changes that are read. A resize makes two: its drain on, and off.
SWITCH_CHANGES = 1000
# The planner records a new size as it starts, about when the boot ends the drain: the drain of a resize is still on
# then, or ended at most this long before.
DRAIN_ENDED = timedelta(minutes=15)

Change = tuple[datetime, machine.Size, machine.Size | None]


def recent(conn: psycopg.Connection, events: Any, now: datetime) -> list[dict[str, Any]]:
    """Each ask and each change of size in the last DAYS days, newest first. An ask and the change it led to are one
    entry, at the time of the change. An ask for added servers resizes nothing, so it is left out. asked_by is None for
    a change nobody asked for with the Restart button, as a deploy run by hand makes. events: the event client, None to
    leave out how long no sandbox could start."""
    since = now - timedelta(days=DAYS)
    # Every size ever recorded: there are few, and the one before an ask is the size it would have moved.
    changes: list[Change] = [
        (at, machine.Size(name, slots), machine.Size(before, before_slots) if before else None)
        for at, name, slots, before, before_slots in conn.execute(
            "SELECT changed_at, machine_type, slots, from_machine_type, from_slots FROM costs.machine_size "
            "ORDER BY changed_at DESC"
        ).fetchall()
    ]
    asks = [
        restart.Ask(*row)
        for row in conn.execute(
            f"SELECT {restart.COLUMNS} FROM costs.size_ask WHERE asked_at >= %s AND {restart.FOR_SIZE} "
            "ORDER BY asked_at DESC",
            (since,),
        ).fetchall()
    ]
    found, matched = [], set()
    for ask in asks:
        change = _made(ask, changes)
        if change:
            matched.add(change[0])
            found.append(_entry(change[0], change[1], change[2], ask))
        else:
            before = next((size for at, size, _ in changes if at <= ask.asked_at), None)
            found.append(_entry(ask.asked_at, machine.Size(ask.machine_type, None), before, ask))
    for at, size, before in changes:
        # The first size ever recorded changed nothing.
        if before and at >= since and at not in matched:
            found.append(_entry(at, size, before, None))
    found.sort(key=lambda entry: entry["at"], reverse=True)
    drains = _drains(events, since) if any(entry["outcome"] == restart.DONE for entry in found) else []
    return [
        {**entry, "at": entry["at"].astimezone(UTC).isoformat(), "stopped_seconds": _stopped(entry, drains)}
        for entry in found
    ]


def unnamed(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries for a viewer who reads no other user (access_levels.USERS). Who asked for a resize is a person, so
    an entry a person asked for comes without `asked_by`. One Muxxy asked for by itself names no person and keeps it,
    and one nobody asked for keeps its None, so the page still tells the three apart."""
    return [
        {name: value for name, value in entry.items() if name != "asked_by"}
        if entry["asked_by"] not in (None, restart.AUTO)
        else entry
        for entry in entries
    ]


def _made(ask: restart.Ask, changes: list[Change]) -> Change | None:
    """The change of size a done ask led to: the last to its size before the ask was settled."""
    if ask.outcome != restart.DONE or ask.settled_at is None:
        return None
    for change in changes:
        if change[1].machine_type == ask.machine_type and ask.asked_at <= change[0] <= ask.settled_at:
            return change
    return None


def _entry(at: datetime, size: machine.Size, before: machine.Size | None, ask: restart.Ask | None) -> dict[str, Any]:
    return {
        "at": at,
        "machine_type": size.machine_type,
        "from_machine_type": before.machine_type if before else None,
        "asked_by": ask.asked_by if ask else None,
        # None while the ask is open.
        "outcome": ask.outcome if ask else restart.DONE,
        "tries": ask.tries if ask else None,
        # Whether an open ask waits for a moment with no sandbox alive.
        "when_quiet": ask.when_quiet if ask else False,
    }


def _drains(events: Any, since: datetime) -> list[tuple[datetime, datetime]]:
    """Each drain that began since a time and ended: from the scheduler's `kill_switch_changed` events, one as it goes
    on and one as it goes off. One whose end has no record is left out, and none are read when the event service does
    not answer: the list then says nothing of how long."""
    if events is None:
        return []
    try:
        page = events.read(
            0, SWITCH_CHANGES, before_position=2**62, event_type="kill_switch_changed", since=since.isoformat()
        )["events"]
    except Exception as err:  # noqa: BLE001 - the resizes are still the answer
        log.warning("could not read the drains of the VM's resizes: %s", err, extra={"problem": "outside"})
        return []
    found, began = [], None
    for event in page:
        mode, at = (event.get("payload") or {}).get("mode"), datetime.fromisoformat(event["time_utc"])
        if mode == "drain":
            # The last one before the end, so a drain whose end was never recorded does not lengthen the next.
            began = at
        elif mode == "off" and began:
            found.append((began, at))
            began = None
    return found


def _stopped(entry: dict[str, Any], drains: list[tuple[datetime, datetime]]) -> int | None:
    """How many seconds no sandbox could start for a change of size: its drain, from on to off. None when it has no
    record."""
    if entry["outcome"] != restart.DONE:
        return None
    for began, ended in reversed(drains):
        if began <= entry["at"] <= ended + DRAIN_ENDED:
            return int((ended - began).total_seconds())
    return None
