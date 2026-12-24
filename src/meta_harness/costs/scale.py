"""The Scale and cost page's model: what Muxxy would cost per month and per task on each machine type it may
run on, and how many runs each holds (docs/technical-design.md, Scale and cost).

    GET /v1/costs/scale       each machine type's run slots and cost, from the last 7 days' costs, with the size the
                              VM's demand calls for (sizing.py), where Muxxy's move to it stands (autoscale.py),
                              the memory its runs used (vm_use.memory) and its resizes (resizes.py)
    GET /v1/costs/scale/now   what fills the VM now (vm_use.now), apart from the rest because it changes with every
                              task, and the rest is slow to work out
    GET /v1/costs/scale/servers  each server, its task sandboxes in use and what waits for one (server_use.py)

The machine types and their hourly prices are a Configuration kind (config/machine_prices.json), so an admin
keeps the prices true and adds a type. Everything but the VM is taken as it was in the last 7 full days the bill
covers: the AI calls and the Google Cloud bill apart from Compute Engine, as a daily average. A size's cost per day
is that average and its own machine's price for a day. The bill's Compute Engine cost is the VM at the size it ran
each day, after any discount Google gave, so the price list prices every size alike and a resize inside the 7 days
moves nothing.

A size's run slots come from the one rule, capacity.slots, at the memory the kernel gives of the machine's. Every
task runs in them, a sysadmin goal's as any other. The busiest moment of the 7 days, the most tasks that ran at
once, says how many would have waited at each size.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import access_levels, capacity, db, inbound, owners
from meta_harness.costs import compare, machine
from meta_harness.work import Work

KIND = "machine_prices"
# Machine prices' own field for the disk, beside its list of machines.
DISK_KEY = "disk_usd_per_gb_month"
PATH = Path(__file__).resolve().parents[3] / "config" / "machine_prices.json"
DAYS = 7
# A month's days, for a cost per month from a cost per day.
DAYS_A_MONTH = Decimal("30.4")
MAX_MACHINES = 20
MAX_USD_PER_HOUR = Decimal("1000")
MAX_GIB = 12_000
MAX_VCPUS = 1_000
# The one disk of a server that holds only task sandboxes (deploy/terraform/release/main.tf), and what a GB of that kind
# of disk costs per month when Machine prices does not say: its list price.
ADDED_DISK_GB = 150
DISK_USD = Decimal("0.10")
MAX_DISK_USD = Decimal("10")
GIB = 1024**3
# The bill's item for the VM, as Google Cloud's export names the service.
COMPUTE_ENGINE = "Compute Engine"


def seed() -> dict[str, Any]:
    """The kind's first version, as shipped: the machine types Muxxy's VM can run on, with hourly prices."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def _price(value: Any, most: Decimal = MAX_USD_PER_HOUR) -> Decimal | None:
    """A price above 0 and at most `most`, by default an hourly one's, or None."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and 0 < amount <= most else None


def _whole(value: Any, most: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        return None
    return int(value) if 1 <= value <= most else None


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """The save's check: each machine that is missing a known name, its CPUs, its memory or its price, named by its
    place, such as `machines.2.usd_per_hour`."""
    reasons = []
    if not isinstance(document.get("region"), str) or not document["region"].strip():
        reasons.append("region needs the Google Cloud region the prices are for, such as us-central1")
    if document.get(DISK_KEY) is not None and _price(document[DISK_KEY], MAX_DISK_USD) is None:
        reasons.append(
            f"{DISK_KEY} needs the price of a GB of disk per month in dollars, above 0 and at most {MAX_DISK_USD}, "
            f"such as {DISK_USD}"
        )
    listed = document.get("machines")
    if not isinstance(listed, list) or not 1 <= len(listed) <= MAX_MACHINES:
        return [*reasons, f"machines needs 1 to {MAX_MACHINES} machine types"]
    seen: set[str] = set()
    for at, entry in enumerate(listed, start=1):
        place = f"machines.{at}"
        if not isinstance(entry, dict):
            reasons.append(f"{place} needs a machine type, its CPUs, its memory and its price per hour")
            continue
        name = str(entry.get("machine_type") or "").strip()
        if not machine.MACHINE_TYPE.fullmatch(name):
            reasons.append(f"{place}.machine_type needs a Compute Engine machine type, such as e2-highmem-16")
        elif name in seen:
            reasons.append(f"{place}.machine_type needs a machine type no other entry has")
        seen.add(name)
        if _whole(entry.get("vcpus"), MAX_VCPUS) is None:
            reasons.append(f"{place}.vcpus needs the machine's CPUs, a whole number from 1 to {MAX_VCPUS}")
        if _whole(entry.get("memory_gib"), MAX_GIB) is None:
            reasons.append(f"{place}.memory_gib needs the machine's memory in GiB, a whole number from 1 to {MAX_GIB}")
        if _price(entry.get("usd_per_hour")) is None:
            reasons.append(f"{place}.usd_per_hour needs the machine's price per hour in dollars, above 0")
    return reasons


def machines(document: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The machine types and their prices, as saved. The save's check keeps a saved list valid, so an entry that is
    not is left out."""
    found = []
    for entry in _document(document).get("machines") or []:
        if not isinstance(entry, dict):
            continue
        price, memory = _price(entry.get("usd_per_hour")), _whole(entry.get("memory_gib"), MAX_GIB)
        vcpus, name = _whole(entry.get("vcpus"), MAX_VCPUS), str(entry.get("machine_type") or "").strip()
        if price is not None and memory is not None and vcpus is not None and machine.MACHINE_TYPE.fullmatch(name):
            found.append({"machine_type": name, "vcpus": vcpus, "memory_gib": memory, "usd_per_hour": price})
    return found


def a_month(usd_per_hour: Decimal) -> Decimal:
    """An hourly price of the VM, or the difference between two, as a cost per month."""
    return usd_per_hour * 24 * DAYS_A_MONTH


def vm_per_month(machine_type: str) -> float | None:
    """What the VM alone costs per month at a machine type, in dollars and cents, from the price list. None for a
    machine type the list lacks."""
    price = next((m["usd_per_hour"] for m in machines() if m["machine_type"] == machine_type), None)
    return None if price is None else round(float(a_month(price)), 2)


def disk_price(document: dict[str, Any] | None = None) -> Decimal:
    """What a GB of a server's disk costs per month: as saved in Machine prices, else its list price."""
    return _price(_document(document).get(DISK_KEY), MAX_DISK_USD) or DISK_USD


def server_per_month(
    machine_type: str, disk_gb: float = ADDED_DISK_GB, document: dict[str, Any] | None = None
) -> Decimal | None:
    """What one server costs per month, at list price: its machine and its disk. By default the disk is an added
    server's. None for a machine type Machine prices lacks. document: that kind's, as saved when it is None."""
    document = _document(document)
    price = next((m["usd_per_hour"] for m in machines(document) if m["machine_type"] == machine_type), None)
    if price is None:
        return None
    return round(a_month(price) + disk_price(document) * Decimal(str(disk_gb)), 2)


def _document(document: dict[str, Any] | None) -> dict[str, Any]:
    """Machine prices' document: the one given, or the one saved."""
    if document is not None:
        return document
    from meta_harness.config import store as config

    return config.current_document(KIND)


def _profiles() -> dict[str, Any]:
    from meta_harness.run_service import routing

    return routing.profiles()


def sandbox_gb() -> float:
    """The memory a run's sandbox may use, at the largest harness profile's cap."""
    return capacity.largest_sandbox_gb(_profiles())


def slots_of(entry: dict[str, Any], sandbox: float) -> int:
    """The run slots of a machine type in the price list, whose sandboxes may use `sandbox` GB each."""
    return capacity.slots(entry["memory_gib"] * capacity.KERNEL_SHARE, sandbox)


def busiest(conn: psycopg.Connection, first: date, last: date) -> dict[str, Any] | None:
    """The most tasks that ran at once from the start of one day to the end of another, and the hour it happened
    in; None when none ran."""
    start = datetime.combine(first, time(), UTC)
    end = datetime.combine(last + timedelta(days=1), time(), UTC)
    rows = conn.execute(
        "SELECT s.first_at, s.last_at FROM costs.run_span s WHERE s.last_at >= %s AND s.first_at < %s",
        (start, end),
    ).fetchall()
    # Each run's start and end, an end before a start at the same moment, so two runs that meet never count as two.
    moments = sorted([(max(a, start), 1) for a, _ in rows] + [(min(b, end), -1) for _, b in rows])
    running, most, when = 0, 0, None
    for at, step in moments:
        running += step
        if running > most:
            most, when = running, at
    if when is None:
        return None
    return {"at": when.replace(minute=0, second=0, microsecond=0).isoformat(), "tasks": most}


def _sum(conn: psycopg.Connection, source: str, first: date, last: date, item: str | None = None) -> Decimal:
    found = conn.execute(
        "SELECT coalesce(sum(usd), 0) FROM costs.daily_cost WHERE source = %s AND day BETWEEN %s AND %s"
        + (" AND item = %s" if item else ""),
        (source, first, last, *([item] if item else [])),
    ).fetchone()
    return Decimal(found[0]) if found else Decimal(0)


def model(conn: psycopg.Connection, today: date, delivered: Callable[[date, date], int | None]) -> dict[str, Any]:
    """Each machine type's run slots and cost from the last DAYS full days the bill covers, and what that is made of.
    delivered gives how many tasks' pull requests merged among the tasks with costs in some days, or None when
    that cannot be read."""
    through = compare.cloud_through(conn)
    last = min(today - timedelta(days=1), through) if through else today - timedelta(days=1)
    first = last - timedelta(days=DAYS - 1)
    from meta_harness.config import store as config

    document = config.current_document(KIND)
    listed = machines(document)
    ai, cloud = _sum(conn, "model", first, last), _sum(conn, "cloud", first, last)
    compute = _sum(conn, "cloud", first, last, COMPUTE_ENGINE)
    # Everything but the VM, per day: the AI calls and the bill apart from Compute Engine.
    other = (ai + cloud - compute) / DAYS
    tasks = delivered(first, last)
    peak = busiest(conn, first, last)
    sandbox = sandbox_gb()
    now = machine.last(conn)
    from meta_harness.costs import restart

    asked = restart.latest(conn, datetime.combine(first, time(), UTC))
    repo = restart.own_repo()[0]
    sizes = []
    for entry in listed:
        slots = slots_of(entry, sandbox)
        per_day = other + entry["usd_per_hour"] * 24
        sizes.append(
            {
                "machine_type": entry["machine_type"],
                "vcpus": entry["vcpus"],
                "memory_gib": entry["memory_gib"],
                "usd_per_hour": float(entry["usd_per_hour"]),
                "slots": slots,
                "vm_per_day": round(float(entry["usd_per_hour"] * 24), 2),
                "per_day": round(float(per_day), 2),
                "per_month": round(float(per_day * DAYS_A_MONTH), 2),
                "per_task": round(float(per_day * DAYS / tasks), 2) if tasks else None,
                "waits": max(peak["tasks"] - slots, 0) if peak else 0,
                "current": bool(now and now.machine_type == entry["machine_type"]),
            }
        )
    sizes.sort(key=lambda s: (s["slots"], s["per_month"]))
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "cloud_connected": through is not None,
        "ai_usd": round(float(ai), 2),
        "cloud_usd": round(float(cloud), 2),
        "compute_engine_usd": round(float(compute), 2),
        "other_per_day": round(float(other), 2),
        "delivered": tasks,
        "busiest": peak,
        "current": {"machine_type": now.machine_type, "slots": now.slots} if now else None,
        "region": str(document.get("region") or ""),
        "ask": asked.said() if asked else None,
        "max_tries": restart.MAX_TRIES,
        "deploys_url": restart.deploys_url(repo),
        "sizes": sizes,
    }


def answer(
    conn: psycopg.Connection, now: datetime, delivered: Callable[[date, date], int | None], events: Any = None
) -> dict[str, Any]:
    """What GET /v1/costs/scale serves: the model of each size, each day's demand and the size it calls for
    (sizing.py), where Muxxy's own move to that size stands, the memory the runs used over those days, and the VM's
    resizes."""
    from meta_harness.costs import autoscale, resizes, sizing, vm_use

    by = sizing.rule()
    days = sizing.read_days(conn, by, now.date())
    return {
        **model(conn, now.date(), delivered),
        "demand": sizing.demand(conn, by, days),
        "plan": sizing.served(conn),
        "autoscale": autoscale.served(conn, now),
        "memory": vm_use.memory(conn, days[0].day),
        "resizes": resizes.recent(conn, events, now),
    }


def register(
    app: FastAPI,
    operator: Callable[..., str],
    delivered: Callable[[date, date], int | None],
    events: Any = None,
    tasks: Any = None,
) -> None:
    """Adds the routes above, which only whoever reads Scale and cost reaches (access_levels.SCALE, held by every
    service's app: auth.held_to_table). delivered counts the merged tasks among those with costs in some days. events:
    the event client, which a resize's drain is read from. tasks: the task service's client, which the tasks on the
    servers are read from."""

    @app.get("/v1/costs/scale")
    def scale(who: str = Depends(operator)) -> dict:
        """Each machine type Muxxy may run on: its run slots, and what Muxxy would cost
        per day, per month and per task on it, from the last 7 days' costs. With them, the size its demand calls for
        and its resizes (answer). It counts every user's work and the cloud bill, in totals alone. Who asked for a
        restart or a resize is a person, so only a reader of the users is told (resizes.unnamed)."""
        from meta_harness.costs import resizes

        names_people = owners.reads_area(access_levels.USERS)
        with Work.for_deployment("the model of each machine size").run(), db.session(autocommit=True) as conn:
            found = answer(conn, datetime.now(UTC), delivered, events)
        if names_people:
            return found
        ask = resizes.unnamed([found["ask"]])[0] if found["ask"] else None
        return {**found, "ask": ask, "resizes": resizes.unnamed(found["resizes"])}

    @app.get("/v1/costs/scale/now")
    def scale_now(who: str = Depends(operator)) -> dict:
        """What fills the VM now (vm_use.now), in totals alone. A drain names who set it, as the kill switch's banner
        already does for everyone (access_levels.KILL_SWITCH)."""
        from meta_harness.costs import vm_use

        with Work.for_deployment("what fills the VM now").run(), db.session(autocommit=True) as conn:
            return vm_use.now(conn)

    @app.get("/v1/costs/scale/servers")
    @inbound.lists_every_goal
    def scale_servers(who: str = Depends(operator)) -> dict:
        """Each server, how it stands and how many of its task sandboxes are in use (server_use.servers). Which task is
        in each one, and which wait, show other people's work, so only a reader of the users is told
        (server_use.with_tasks). A sysadmin's read is a wide one, so it holds every user's tasks."""
        from meta_harness.costs import server_use

        return server_use.with_tasks(tasks) if owners.reads_area(access_levels.USERS) else server_use.servers()
