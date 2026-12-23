"""The VM's size over time: each machine type and run-slot count the deployment has run at, so the cost charts
draw a line at each change (docs/technical-design.md, Costs).

A resize always stops and starts the VM, so the planner looks once as it starts (`record`). It reads the
machine type from the metadata server and the run slots from MH_MAX_SANDBOXES, and records a change, with a
`machine_size_changed` event, when either differs from the last size recorded. The event also says who asked for the
machine type and what the VM costs per month at the old and the new one (`Facts`). Off the VM the metadata server
does not answer, and nothing is recorded. An admin gives a change from before this record began through
POST /v1/costs/sizes (`add`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import httpx
import psycopg

from meta_harness import display, remote, retrying
from meta_harness.config import kinds
from meta_harness.events.client import stable_event_id

log = logging.getLogger("meta_harness.costs")

METADATA_MACHINE_TYPE = "http://metadata.google.internal/computeMetadata/v1/instance/machine-type"
EVENT = "machine_size_changed"
# Version 2 says who asked for the machine type and what the VM costs per month (events/types.py).
EVENT_VERSION = 2
# Who asked, for a size auto-scaling asked for (restart.py): Muxxy by itself, or a sysadmin who pressed Move now or
# Try again for the size it picked. It is here because the event says it too, and what reads the event needs none of
# the asks.
AUTO = "auto-scaling"
# A Compute Engine machine type's name, such as e2-highmem-16 or n2-standard-48.
MACHINE_TYPE = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)+")


def task_sandboxes(count: int) -> str:
    """A number of run slots as people read it: "12 task sandboxes"."""
    return f"{display.number(count)} task sandbox{'' if count == 1 else 'es'}"


def server_said(machine_type: str, slots: int | None) -> str:
    """A size in a sentence: "a server for 28 task sandboxes (n2-highmem-32)", or its machine type alone when its run
    slots are not known."""
    return machine_type if slots is None else f"a server for {task_sandboxes(slots)} ({machine_type})"


@dataclass(frozen=True)
class Size:
    """A machine type and its run slots, None when the machine sets no ceiling."""

    machine_type: str
    slots: int | None

    def said(self) -> str:
        """The size as a chart's line names it: "e2-highmem-16, 12 task sandboxes"."""
        if self.slots is None:
            return self.machine_type
        return f"{self.machine_type}, {task_sandboxes(self.slots)}"


@dataclass(frozen=True)
class Facts:
    """What the event of a change of size says beside the two sizes. asked_by: who asked for the new machine type, AUTO
    for an ask of auto-scaling's, "" when no ask brought the change. usd_per_month, from_usd_per_month: what the VM
    alone costs per month at the new and the old machine type, None when it is not known."""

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
    """The size recorded last, the one the VM runs at as far as the record knows; None before any."""
    row = conn.execute("SELECT machine_type, slots FROM costs.machine_size ORDER BY changed_at DESC LIMIT 1").fetchone()
    return Size(row[0], row[1]) if row else None


def add(
    conn: psycopg.Connection,
    events: Any,
    size: Size,
    at: datetime,
    before: Size | None,
    by: str,
    facts: Facts = Facts(),
) -> bool:
    """Records that the VM took a size at a time, after the size before it, and announces a change of size with the
    facts of it. Returns False, changing nothing, when a size is already recorded at that time."""
    with conn.transaction():
        added = conn.execute(
            "INSERT INTO costs.machine_size (changed_at, machine_type, slots, from_machine_type, from_slots, "
            "recorded_by) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (changed_at) DO NOTHING",
            (
                at,
                size.machine_type,
                size.slots,
                before.machine_type if before else None,
                before.slots if before else None,
                by,
            ),
        ).rowcount
    if not added:
        return False
    if before is not None:
        events.emit(
            EVENT,
            {
                "changed_at": at.isoformat(),
                "machine_type": size.machine_type,
                "slots": size.slots,
                "from_machine_type": before.machine_type,
                "from_slots": before.slots,
                "asked_by": facts.asked_by,
                "usd_per_month": facts.usd_per_month,
                "from_usd_per_month": facts.from_usd_per_month,
            },
            actor=by,
            schema_version=EVENT_VERSION,
            event_id=stable_event_id(EVENT, at.isoformat()),
        )
    return True


def record(
    conn: psycopg.Connection,
    events: Any,
    now: datetime,
    transport: httpx.BaseTransport | None = None,
    facts: Callable[[Size, Size], Facts] | None = None,
) -> Size | None:
    """Records the VM's size when it differs from the last recorded, as the planner starts. Returns the size
    recorded, or None when it is the same, or when this is not the VM.

    facts: gives the facts of a change from the new size and the old one, which only this finds. It is asked before
    the change is recorded, so when it fails the next start records the change."""
    size = current(transport)
    if size is None:
        return None
    before = last(conn)
    if before == size:
        return None
    found = facts(size, before) if facts and before else Facts()
    if add(conn, events, size, now, before, "planner", found):
        log.info("the VM's size is %s, recorded", size.said())
    return size


def marks(conn: psycopg.Connection, first: date, last_day: date) -> list[dict[str, Any]]:
    """Each change of size from the start of one day to the end of another, oldest first: when it took effect,
    the new size, its label for a chart's line, and the change in words for the line's hover."""
    start = datetime.combine(first, time(), UTC)
    end = datetime.combine(last_day + timedelta(days=1), time(), UTC)
    rows = conn.execute(
        "SELECT changed_at, machine_type, slots, from_machine_type, from_slots FROM costs.machine_size "
        "WHERE from_machine_type IS NOT NULL AND changed_at >= %s AND changed_at < %s ORDER BY changed_at",
        (start, end),
    ).fetchall()
    found = []
    for at, machine_type, slots, from_machine_type, from_slots in rows:
        size, before = Size(machine_type, slots), Size(from_machine_type, from_slots)
        found.append(
            {
                "at": at.astimezone(UTC).isoformat(),
                "machine_type": machine_type,
                "slots": slots,
                "label": size.said(),
                "change": f"{before.said()} to {size.said()}",
            }
        )
    return found
