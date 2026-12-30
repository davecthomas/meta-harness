"""The Scale and cost page's model: what Muxxy would cost per month and per task with each number of added servers, and
how many runs they all hold (docs/technical-design.md, Scale and cost).

    GET /v1/costs/scale       each number of added servers with its run slots and cost, from the last 7 days' costs, how
                              many servers the work needs (sizing.py), how much room the busiest of the last days
                              left free (headroom.py), where adding and removing servers stands (autoscale.py), the
                              memory the runs used (vm_use.memory) and the servers added and removed (resizes.py)
    GET /v1/costs/scale/now   what fills the VM now (vm_use.now), apart from the rest because it changes with every
                              task, and the rest is slow to work out
    GET /v1/costs/scale/servers  each server, its task sandboxes in use and what waits for one (server_use.py)

The numbers go from none to the most the limit on added servers allows. A number's servers, their run slots and what they
cost are the ones the rest of the page reads (fleet.Fleet), so the model and the page agree. The machine types and their
hourly prices are a Configuration kind (config/machine_prices.json), so an admin keeps the prices true and adds a type.

Everything but the servers is taken as it was in the last 7 full days the bill covers: the AI calls and the Google Cloud
bill apart from Compute Engine, as a daily average. The bill's Compute Engine cost is the servers there were each day,
after any discount Google gave, so the price list prices every number alike and a server added inside the 7 days moves
nothing.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import access_levels, capacity, db, inbound, owners, spoken
from meta_harness.costs import compare, machine
from meta_harness.work import Work

if TYPE_CHECKING:
    from meta_harness.costs.fleet import Fleet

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


def listed_slots(machine_type: str) -> int | None:
    """The run slots of the main server at a machine type, None for one Machine prices lacks."""
    memory = next((entry["memory_gib"] for entry in machines() if entry["machine_type"] == machine_type), None)
    return None if memory is None else capacity.slots(memory * capacity.KERNEL_SHARE, sandbox_gb())


def _sum(conn: psycopg.Connection, source: str, first: date, last: date, item: str | None = None) -> Decimal:
    found = conn.execute(
        "SELECT coalesce(sum(usd), 0) FROM costs.daily_cost WHERE source = %s AND day BETWEEN %s AND %s"
        + (" AND item = %s" if item else ""),
        (source, first, last, *([item] if item else [])),
    ).fetchone()
    return Decimal(found[0]) if found else Decimal(0)


def model(
    conn: psycopg.Connection,
    today: date,
    delivered: Callable[[date, date], int | None],
    there: Fleet | None = None,
    wanted: int | None = None,
) -> dict[str, Any]:
    """What each number of added servers costs and runs (`_by_servers`), from the last DAYS full days the bill covers, and
    what that is made of. delivered gives how many tasks' pull requests merged among the tasks with costs in some days, or
    None when that cannot be read. there: the servers now, None while what the main server runs is not known. wanted: how
    many added servers the work needs, None when that is not known."""
    through = compare.cloud_through(conn)
    last = min(today - timedelta(days=1), through) if through else today - timedelta(days=1)
    first = last - timedelta(days=DAYS - 1)
    from meta_harness.config import store as config
    from meta_harness.costs import restart

    ai, cloud = _sum(conn, "model", first, last), _sum(conn, "cloud", first, last)
    compute = _sum(conn, "cloud", first, last, COMPUTE_ENGINE)
    # Everything but the servers, per day: the AI calls and the bill apart from Compute Engine.
    other = (ai + cloud - compute) / DAYS
    tasks = delivered(first, last)
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "cloud_connected": through is not None,
        "ai_usd": round(float(ai), 2),
        "cloud_usd": round(float(cloud), 2),
        "compute_engine_usd": round(float(compute), 2),
        "delivered": tasks,
        "region": str(config.current_document(KIND).get("region") or ""),
        "deploys_url": restart.deploys_url(restart.own_repo()[0]),
        "by_servers": _by_servers(there, other, tasks, wanted) if there else None,
        # Read by a console from before added servers alone, which stops when it is missing. An open one reads this until
        # it loads the new page.
        "sizes": [],
    }


def _by_servers(there: Fleet, other: Decimal, tasks: int | None, wanted: int | None) -> dict[str, Any]:
    """What Muxxy costs and how many runs it holds with each number of added servers, from none to the most the limit
    allows (Fleet.most). other: what everything but the servers costs per day. tasks: how many were delivered in the DAYS
    days. wanted: how many added servers the work needs.

    now: the same for the servers there are, which may be more than the limit allows until the next deploy. pick: the
    number Muxxy would have, None while nothing says what the work needs. unpriced: a machine type among the servers that
    Machine prices has no price for, without which nothing is priced, "" when each has one."""
    others = other * DAYS_A_MONTH

    def at(count: int) -> dict[str, Any]:
        servers = there.at(count)
        cost = Decimal(str(there.usd_per_month(servers)))
        return {
            "servers": count,
            "slots": there.room(servers),
            "servers_per_month": round(float(cost), 2),
            "per_month": round(float(cost + others), 2),
            "per_task": round(float((cost + others) / DAYS_A_MONTH * DAYS / tasks), 2) if tasks else None,
        }

    unpriced = there.unpriced
    return {
        "rows": [] if unpriced else [at(count) for count in range(there.most + 1)],
        "now": None if unpriced else at(len(there.standing)),
        "pick": None if wanted is None else min(wanted, there.most),
        "other_per_month": round(float(others), 2),
        "unpriced": unpriced,
    }


def answer(conn: psycopg.Connection, now: datetime, delivered: Callable[[date, date], int | None]) -> dict[str, Any]:
    """What GET /v1/costs/scale serves: the model of each number of added servers, each day's demand and how many servers
    it calls for (sizing.py), how much room the busiest of the last days left free (headroom.py), where adding and
    removing servers stands, the memory the runs used over those days, and the servers added and removed."""
    from meta_harness.costs import autoscale, fleet, headroom, resizes, sizing, vm_use

    by = sizing.rule()
    days = sizing.read_days(conn, by, now.date())
    plan = sizing.served(conn)
    return {
        **model(conn, now.date(), delivered, fleet.read(conn, now), plan["servers_wanted"] if plan else None),
        "demand": sizing.demand(conn, by, days),
        # Against the limit the page's count of the sandboxes in use reads, so both say the same room.
        "headroom": headroom.of(days, vm_use.limit(), by.spare_percent),
        "plan": plan,
        "autoscale": autoscale.served(conn, now),
        "memory": vm_use.memory(conn, days[0].day),
        "resizes": resizes.recent(conn, now),
    }


SCALE_SPOKEN = spoken.Spoken(
    "Tells what Muxxy would cost per month and per task with each number of added servers.",
    ("how many servers do we need", "what would more servers cost", "show the scale model"),
)
SCALE_NOW_SPOKEN = spoken.Spoken(
    "Tells what fills the main server right now.",
    ("what is using the server now", "how busy is the server", "what fills the VM"),
)
SCALE_SERVERS_SPOKEN = spoken.Spoken(
    "Lists each server, how it stands and how many of its task sandboxes are in use.",
    ("list the servers", "how are the servers doing", "how many sandboxes are in use"),
)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    delivered: Callable[[date, date], int | None],
    tasks: Any = None,
) -> None:
    """Adds the routes above, which only whoever reads Scale and cost reaches (access_levels.SCALE, held by every
    service's app: auth.held_to_table). delivered counts the merged tasks among those with costs in some days. tasks: the
    task service's client, which the tasks on the servers are read from."""

    @app.get("/v1/costs/scale", openapi_extra=spoken.route(SCALE_SPOKEN))
    def scale(who: str = Depends(operator)) -> dict:
        """Each number of added servers the limit allows: how many runs they hold with the main server, and what Muxxy
        would cost per month and per task with them, from the last 7 days' costs. With them, how many servers the work
        needs and the ones added and removed (answer). It counts every user's work and the cloud bill, in totals alone.
        Who asked for a server is a person, so only a reader of the users is told (resizes.unnamed)."""
        from meta_harness.costs import resizes

        names_people = owners.reads_area(access_levels.USERS)
        with Work.for_deployment("the model of each number of servers").run(), db.session(autocommit=True) as conn:
            found = answer(conn, datetime.now(UTC), delivered)
        return found if names_people else {**found, "resizes": resizes.unnamed(found["resizes"])}

    @app.get("/v1/costs/scale/now", openapi_extra=spoken.route(SCALE_NOW_SPOKEN))
    def scale_now(who: str = Depends(operator)) -> dict:
        """What fills the VM now (vm_use.now), in totals alone. A drain names who set it, as the kill switch's banner
        already does for everyone (access_levels.KILL_SWITCH)."""
        from meta_harness.costs import vm_use

        with Work.for_deployment("what fills the VM now").run(), db.session(autocommit=True) as conn:
            return vm_use.now(conn)

    @app.get("/v1/costs/scale/servers", openapi_extra=spoken.route(SCALE_SERVERS_SPOKEN))
    @inbound.lists_every_goal
    def scale_servers(who: str = Depends(operator)) -> dict:
        """Each server, how it stands and how many of its task sandboxes are in use (server_use.servers). Which task is
        in each one, and which wait, show other people's work, so only a reader of the users is told
        (server_use.with_tasks). A sysadmin's read is a wide one, so it holds every user's tasks."""
        from meta_harness.costs import server_use

        return server_use.with_tasks(tasks) if owners.reads_area(access_levels.USERS) else server_use.servers()
