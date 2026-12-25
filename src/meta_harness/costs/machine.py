"""The servers' size over time: the main server's machine type, the servers added beside it and the task sandboxes they
all run together, so the cost charts draw a line at each change (docs/technical-design.md, Costs).

A main server that takes another machine type always stops and starts, so the planner looks once as it starts
(`record`). It reads the machine type from the metadata server and the run slots from MH_MAX_SANDBOXES, and records a
change, with a `machine_size_changed` event, when either differs from the last size recorded. The pass that adds and
removes servers records each change of those (autoscale.py). The event also says who asked for the change and what all
the servers cost per month before and after it (`Facts`). Off Google Cloud the metadata server does not answer, and
nothing is recorded. An admin gives a change from before this record began through POST /v1/costs/sizes (`add`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import httpx
import psycopg
from psycopg.types.json import Jsonb

from meta_harness import display, remote, retrying
from meta_harness.config import kinds
from meta_harness.events.client import stable_event_id

log = logging.getLogger("meta_harness.costs")

METADATA_MACHINE_TYPE = "http://metadata.google.internal/computeMetadata/v1/instance/machine-type"
EVENT = "machine_size_changed"
# Version 3 names the added servers before and after, and counts them in the slots and the costs (events/types.py).
EVENT_VERSION = 3
# Who asked, for a change Muxxy made by itself (restart.py). It is here because the event says it too, and what reads
# the event needs none of the asks.
AUTO = "auto-scaling"
# A Compute Engine machine type's name, such as e2-highmem-16 or n2-standard-48.
MACHINE_TYPE = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)+")


def task_sandboxes(count: int) -> str:
    """A number of run slots as people read it: "12 task sandboxes"."""
    return f"{display.number(count)} task sandbox{'' if count == 1 else 'es'}"


@dataclass(frozen=True)
class Size:
    """The servers at one time. machine_type: the main server's. servers: each added one by name, with its machine type
    and its task sandboxes (`added`). slots: the task sandboxes all of them run together, None when the main server sets
    no ceiling."""

    machine_type: str
    slots: int | None
    servers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def main(self) -> Size:
        """The main server alone."""
        if self.slots is None:
            return Size(self.machine_type, None)
        return Size(self.machine_type, self.slots - sum(one["slots"] for one in self.servers.values()))

    def with_servers(self, servers: Mapping[str, Mapping[str, Any]]) -> Size:
        """This main server with these added ones."""
        own = self.main.slots
        slots = None if own is None else own + sum(one["slots"] for one in servers.values())
        return Size(self.machine_type, slots, dict(servers))

    @property
    def machine_types(self) -> dict[str, str]:
        """Each added server's machine type, by name."""
        return {name: one["machine_type"] for name, one in self.servers.items()}

    def named(self, counted: bool = False) -> str:
        """The servers in a few words: "e2-highmem-16" for the main server alone, "2 servers" with added ones. counted:
        counts the main server alone too, "1 server", as a line does that says a change from or to more."""
        count = 1 + len(self.servers)
        return (
            f"{display.number(count)} server{'' if count == 1 else 's'}"
            if self.servers or counted
            else self.machine_type
        )

    def said(self, counted: bool = False) -> str:
        """The size as a chart's line names it: "e2-highmem-16, 12 task sandboxes", or "2 servers, 19 task sandboxes"."""
        named = self.named(counted)
        return named if self.slots is None else f"{named}, {task_sandboxes(self.slots)}"


def added(machine_type: str, slots: int) -> dict[str, Any]:
    """An added server as the record holds it."""
    return {"machine_type": machine_type, "slots": slots}


@dataclass(frozen=True)
class Facts:
    """What the event of a change of size says beside the two sizes. asked_by: who asked for the change, AUTO for Muxxy
    itself, "" when nobody did. usd_per_month, from_usd_per_month: what all the servers cost per month after and before
    it, None when it is not known."""

    asked_by: str = ""
    usd_per_month: float | None = None
    from_usd_per_month: float | None = None


def current(transport: httpx.BaseTransport | None = None) -> Size | None:
    """The VM's size now, or None off the VM, where the metadata server does not answer.

    Raises:
        remote.Refused: The metadata server answered with a failure.
        ConfigError: MH_MAX_SANDBOXES is set to something that is not a positive whole number.
    """
    try:
        with remote.connect_sync("google cloud", transport=transport, policy=retrying.QUICK) as cloud:
            path = cloud.get(METADATA_MACHINE_TYPE, headers={"Metadata-Flavor": "Google"})
    except remote.Unreachable:
        return None
    # The answer is the machine type's path: projects/<number>/machineTypes/<name>.
    machine_type = str(path or "").strip().rstrip("/").rpartition("/")[2]
    return Size(machine_type, kinds.sandbox_ceiling()) if machine_type else None


def last(conn: psycopg.Connection) -> Size | None:
    """The size recorded last, the one the servers are at as far as the record knows; None before any."""
    row = conn.execute(
        "SELECT machine_type, slots, coalesce(servers, '{}') FROM costs.machine_size ORDER BY changed_at DESC LIMIT 1"
    ).fetchone()
    return Size(*row) if row else None


def write(conn: psycopg.Connection, size: Size, at: datetime, before: Size | None, by: str) -> bool:
    """Records that the servers took a size at a time, after the size before it. Returns False, changing nothing, when a
    size is already recorded at that time."""
    written = conn.execute(
        "INSERT INTO costs.machine_size (changed_at, machine_type, slots, from_machine_type, from_slots, "
        "recorded_by, servers) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (changed_at) DO NOTHING",
        (
            at,
            size.machine_type,
            size.slots,
            before.machine_type if before else None,
            before.slots if before else None,
            by,
            Jsonb(dict(size.servers)) if size.servers else None,
        ),
    )
    return written.rowcount > 0


def tell(events: Any, size: Size, at: datetime, before: Size, by: str, facts: Facts = Facts()) -> None:
    """Announces a recorded change of size, with the facts of it."""
    events.emit(
        EVENT,
        {
            "changed_at": at.isoformat(),
            "machine_type": size.machine_type,
            "slots": size.slots,
            "servers": size.servers,
            "from_machine_type": before.machine_type,
            "from_slots": before.slots,
            "from_servers": before.servers,
            "asked_by": facts.asked_by,
            "usd_per_month": facts.usd_per_month,
            "from_usd_per_month": facts.from_usd_per_month,
        },
        actor=by,
        schema_version=EVENT_VERSION,
        event_id=stable_event_id(EVENT, at.isoformat()),
    )


def add(
    conn: psycopg.Connection,
    events: Any,
    size: Size,
    at: datetime,
    before: Size | None,
    by: str,
    facts: Facts = Facts(),
) -> bool:
    """Records that the servers took a size at a time, after the size before it, and announces a change of size with the
    facts of it. Returns False, changing nothing, when a size is already recorded at that time."""
    with conn.transaction():
        written = write(conn, size, at, before, by)
    if written and before is not None:
        tell(events, size, at, before, by, facts)
    return written


def record(
    conn: psycopg.Connection,
    events: Any,
    now: datetime,
    transport: httpx.BaseTransport | None = None,
    facts: Callable[[Size, Size], Facts] | None = None,
) -> Size | None:
    """Records the main server's size when it differs from the last recorded, as the planner starts. The added servers
    are as they were. Returns the size recorded, or None when it is the same, or when this is not the main server.

    facts: gives the facts of a change from the new size and the old one, which only this finds. It is asked before
    the change is recorded, so when it fails the next start records the change."""
    size = current(transport)
    if size is None:
        return None
    before = last(conn)
    if before and before.main == size:
        return None
    size = size.with_servers(before.servers) if before else size
    found = facts(size, before) if facts and before else Facts()
    if add(conn, events, size, now, before, "planner", found):
        log.info("the VM's size is %s, recorded", size.said())
    return size


def history(conn: psycopg.Connection) -> list[tuple[datetime, Size, Size | None]]:
    """Every size ever recorded, oldest first, each with when it took effect and the size before it, None for the first.
    There are few. The added servers before a change are those of the row before it."""
    rows = conn.execute(
        "SELECT changed_at, from_machine_type, from_slots, machine_type, slots, coalesce(servers, '{}') "
        "FROM costs.machine_size ORDER BY changed_at"
    ).fetchall()
    found: list[tuple[datetime, Size, Size | None]] = []
    servers: Mapping[str, Mapping[str, Any]] = {}
    for at, from_machine_type, from_slots, *columns in rows:
        size = Size(*columns)
        before = Size(from_machine_type, from_slots, servers) if from_machine_type else None
        found.append((at, size, before))
        servers = size.servers
    return found


def marks(conn: psycopg.Connection, first: date, last_day: date) -> list[dict[str, Any]]:
    """Each change of size from the start of one day to the end of another, oldest first: when it took effect,
    the new size, its label for a chart's line and the short one for a narrow chart, and the change in words for the
    line's hover. A change of the added servers counts the servers on both sides. One of the main server alone names its
    machine types."""
    start = datetime.combine(first, time(), UTC)
    end = datetime.combine(last_day + timedelta(days=1), time(), UTC)
    found = []
    for at, size, before in history(conn):
        if before is None or not start <= at < end:
            continue
        counted = bool(size.servers or before.servers)
        found.append(
            {
                "at": at.astimezone(UTC).isoformat(),
                "machine_type": size.machine_type,
                "slots": size.slots,
                "label": size.said(counted),
                "short": size.named(counted),
                "change": f"{before.said(counted)} to {size.said(counted)}",
            }
        )
    return found
