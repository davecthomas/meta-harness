"""The size of VM the work needs, worked out from the sandboxes it wanted each minute (docs/technical-design.md,
Scale and cost).

The rule, from the scheduler's record (`scheduler.demand_minute`), where wanted is the sandboxes alive and the work
waiting for one:

- A day's demand is the most sandboxes wanted for `autoscale_minutes` minutes in a row: the lowest minute of each run
  of that many minutes, and the highest of those. A minute with no row wanted none. A day is a UTC day, as on every
  page of costs.
- The slots needed are the highest level the demand reached on `autoscale_repeat_days` of the last `autoscale_days`
  days, today included, no two of them next to each other. Any day boundary can cut one burst in two, so of the days
  in a row that reached a level, the first, the third and so on count (`counted`). A day with no record joins none.
- The VM is sized for the slots needed and `autoscale_spare_percent` more, rounded up to a whole sandbox
  (`with_spare`), so it grows before work has to wait.
- The size picked is the cheapest machine type in Machine prices with that many run slots, or the one with the most
  when none has. A size that holds no run is never picked.
- It holds at least as many as the smallest size a sysadmin set (`autoscale_floor`), and at most as many as the
  largest (`autoscale_ceiling`). With one not set, Machine prices alone limits the pick at that end. A saved size that
  has left Machine prices stands for the VM's own: while the largest has, Muxxy does not grow the VM, and while the
  smallest has, it does not shrink it (`bounds`).
- It picks fewer slots than the VM runs only once each of those days has a record.

Only a minute whose slots were sandboxes is read (`by_sandbox`), since a task in flight is no sandbox.

`work_out` applies the rule. The planner keeps what it finds in `costs.size_plan` (autoscale.py), which the need for
another size reads (`due`), and the Scale and cost page shows both the days and the plan (`demand`, `served`).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness.config import advanced
from meta_harness.costs import machine, scale

# What a plan says of the size it picks, beside the one the VM runs (Plan.case).
KEEP, LARGER, SMALLER, LATER = "keep", "larger", "smaller", "later"


@dataclass(frozen=True)
class Rule:
    """The Advanced settings the rule takes: how demand is counted, whether Muxxy resizes the VM by itself, the largest
    and the smallest size it may pick, None when none is set, and the spare room it adds, as a percent."""

    minutes: int
    repeat_days: int
    days: int
    on: bool = False
    ceiling: str | None = None
    floor: str | None = None
    spare_percent: int = 0


# The settings the rule takes, read together (rule).
RULE_SETTINGS = (
    "autoscale_minutes",
    "autoscale_repeat_days",
    "autoscale_days",
    "autoscale",
    "autoscale_ceiling",
    "autoscale_floor",
    "autoscale_spare_percent",
)


def rule() -> Rule:
    """The rule's settings in force, from one read of them (advanced.values). A bad stored value reads as its default.
    When the settings cannot be read, each is its default, so auto-scaling is off for that read: a read that failed
    for the largest size alone would leave auto-scaling on with no limit. A largest or smallest size that is stored is
    kept as its text even when a save would refuse it, so it stands for the VM's own size, as one that has left
    Machine prices does (`bounds`), and never reads as none set."""
    found, document = advanced.values(*RULE_SETTINGS)
    stored = document if isinstance(document, dict) else {}

    def size(key: str) -> str | None:
        return str(stored[key]) if stored.get(key) not in (None, "") else found[key]

    return Rule(
        minutes=int(found["autoscale_minutes"]),
        repeat_days=int(found["autoscale_repeat_days"]),
        days=int(found["autoscale_days"]),
        on=bool(found["autoscale"]),
        ceiling=size("autoscale_ceiling"),
        floor=size("autoscale_floor"),
        spare_percent=int(found["autoscale_spare_percent"]),
    )


@dataclass(frozen=True)
class Minute:
    """A minute in which work wanted a sandbox. at: the minutes since 1970, so two in a row differ by 1."""

    at: int
    alive: int
    waiting: int

    @property
    def wanted(self) -> int:
        return self.alive + self.waiting


@dataclass(frozen=True)
class Day:
    """One day's demand. alive and waiting: its two parts, at the lowest minute of the run it was reached in. slots:
    the most sandboxes that could run at once that day, None when that was not recorded. waited_minutes: the minutes
    any work waited for a sandbox. A day with no record has no demand to read."""

    day: date
    recorded: bool = False
    alive: int = 0
    waiting: int = 0
    slots: int | None = None
    waited_minutes: int = 0

    @property
    def demand(self) -> int:
        return self.alive + self.waiting


def held_level(busy: Iterable[Minute], minutes: int) -> Minute | None:
    """The lowest minute of the run of `minutes` minutes in a row whose lowest minute is the highest, or None when no
    run is that long. busy: the minutes in which anything was wanted, in order. A minute left out wanted none, so it
    ends a run."""
    best: Minute | None = None
    # The minutes that may be the lowest of the run that ends now, the lowest first.
    lowest: deque[Minute] = deque()
    length = 0
    last: Minute | None = None
    for now in busy:
        if last is None or now.at != last.at + 1:
            lowest.clear()
            length = 0
        length += 1
        while lowest and lowest[-1].wanted > now.wanted:
            lowest.pop()
        lowest.append(now)
        while lowest[0].at <= now.at - minutes:
            lowest.popleft()
        if length >= minutes and (best is None or lowest[0].wanted > best.wanted):
            best = lowest[0]
        last = now
    return best


def counted(days: Iterable[Day], level: int) -> list[Day]:
    """The days that count as having reached a level: in each unbroken stretch of days that wanted at least that many
    sandboxes, the first and every second one after it, so one burst that runs past midnight counts once. A stretch of
    k days counts as half of k, rounded up. days: oldest first, as the answer is."""
    found: list[Day] = []
    for day in days:
        if day.recorded and day.demand >= level and (not found or (day.day - found[-1].day).days > 1):
            found.append(day)
    return found


def slots_needed(days: Sequence[Day], repeat_days: int) -> tuple[int, list[Day]]:
    """The highest demand that counts on repeat_days of the days, and those days, oldest first: of the ones that count
    (`counted`), those with the most demand, the latest when two are alike. 0 and none when no level counts on that
    many."""
    for level in sorted({day.demand for day in days if day.recorded and day.demand}, reverse=True):
        reached = counted(days, level)
        if len(reached) >= repeat_days:
            most = sorted(reached, key=lambda day: (day.demand, day.day), reverse=True)[:repeat_days]
            return level, sorted(most, key=lambda day: day.day)
    return 0, []


def with_spare(level: int, percent: int) -> int:
    """The slots the VM is sized for: a level of demand and that percent more, rounded up to a whole sandbox. It
    counts in whole numbers, since a fraction such as 0.15 is not exact and could add a sandbox."""
    return (level * (100 + percent) + 99) // 100


@dataclass(frozen=True)
class Priced:
    """A machine type in Machine prices, with its run slots."""

    machine_type: str
    slots: int
    usd_per_hour: Decimal

    def said(self) -> dict[str, Any]:
        """What the console says of the size: its slots, and what the VM alone costs per month at it."""
        return {
            "machine_type": self.machine_type,
            "slots": self.slots,
            "usd_per_month": per_month(self.usd_per_hour),
        }


def per_month(usd_per_hour: Decimal) -> float:
    """An hourly price as a cost per month, to the cent."""
    return round(float(scale.a_month(usd_per_hour)), 2)


def priced(prices: dict[str, Any] | None = None, sandbox: float | None = None) -> list[Priced]:
    """Every machine type in Machine prices. prices: that kind's document, and sandbox: the memory a run's sandbox may
    use, each as saved when it is None."""
    memory = scale.sandbox_gb() if sandbox is None else sandbox
    return [Priced(m["machine_type"], scale.slots_of(m, memory), m["usd_per_hour"]) for m in scale.machines(prices)]


@dataclass(frozen=True)
class Bounds:
    """The fewest and the most run slots a size picked may hold. most: None when nothing limits it."""

    least: int = 0
    most: int | None = None


def bounds(by: Rule, sizes: Sequence[Priced], runs: machine.Size | None) -> Bounds:
    """What the smallest and largest sizes a sysadmin set allow. One that is not set limits nothing. One that has left
    Machine prices stands for the size the VM runs, so Muxxy does not move past it."""
    vm = (runs.slots or 0) if runs else None
    ceiling, floor = _of(sizes, by.ceiling), _of(sizes, by.floor)
    most = ceiling.slots if ceiling else vm if by.ceiling else None
    return Bounds(least=floor.slots if floor else (vm or 0) if by.floor else 0, most=most)


def _choose(
    needed: int, sizes: Sequence[Priced], runs: machine.Size | None, within: Bounds
) -> tuple[Priced, bool] | None:
    """The size the rule chooses for the slots needed, before it looks at whether the VM may shrink yet, and whether it
    holds those slots, or as many as the limits allow. A size that holds no run is left out, even with no slot needed.
    None when no size fits the limits."""
    allowed = [size for size in sizes if size.slots and (within.most is None or size.slots <= within.most)]
    if not allowed:
        return None
    wanted = max(needed, within.least, 1)
    wanted = wanted if within.most is None else min(wanted, within.most)
    holds = [size for size in allowed if size.slots >= wanted]
    most = max(size.slots for size in allowed)
    vm = runs.machine_type if runs else None
    choice = min(
        holds or [size for size in allowed if size.slots == most],
        # For the same price the VM keeps its size: a move that saves nothing would stop Muxxy for nothing.
        key=lambda size: (size.usd_per_hour, size.machine_type != vm, -size.slots, size.machine_type),
    )
    return choice, bool(holds)


def pick(
    needed: int, sizes: Sequence[Priced], runs: machine.Size | None, recorded: bool, within: Bounds = Bounds()
) -> tuple[str, str | None] | None:
    """The machine type picked, and the smaller one that waits until every day is recorded, None when none waits.
    needed: the slots the VM is sized for, its spare among them. sizes: what it is picked from. runs: the size the VM
    runs, None when it is not known. recorded: whether every day read has a record. within: the slots a size may hold.
    No size at all fits them: the VM's own, or None when that is not known."""
    chosen = _choose(needed, sizes, runs, within)
    if chosen is None:
        return (runs.machine_type, None) if runs else None
    choice, holds = chosen
    if runs is None or runs.machine_type == choice.machine_type:
        return choice.machine_type, None
    if runs.slots is not None and choice.slots >= runs.slots:
        return choice.machine_type, None
    if not holds:
        # The VM holds more than any size in the list, and the work wants more still.
        return runs.machine_type, None
    return (choice.machine_type, None) if recorded else (runs.machine_type, choice.machine_type)


def span(by: Rule, sizes: Sequence[Priced], runs: machine.Size | None) -> tuple[Priced, Priced] | None:
    """The smallest and the largest size the rule may pick within the limits a sysadmin set: the ones chosen when work
    wants no sandbox, and when it wants more than any size holds. None when no size that holds a run is allowed."""
    within = bounds(by, sizes, runs)
    beyond = most_listed(sizes) + 1
    smallest, largest = (_choose(needed, sizes, runs, within) for needed in (0, beyond))
    return (smallest[0], largest[0]) if smallest and largest else None


def most_listed(sizes: Sequence[Priced]) -> int:
    """The most run slots any size in Machine prices holds."""
    return max((size.slots for size in sizes), default=0)


@dataclass(frozen=True)
class Plan:
    """The size the demand calls for, as the planner keeps it (`costs.size_plan`, whose columns these are).
    slots_needed: the level of demand, with no spare. days: the days it came from, each {"day", "demand"}. days_above:
    the days that wanted more than the slots needed, and counted_above, how many of them count (`counted`): fewer when
    some are next to each other. spare_percent: the spare room the size was picked with."""

    machine_type: str
    later_machine_type: str | None
    slots_needed: int
    days: list[dict[str, Any]]
    days_above: int
    counted_above: int
    days_read: int
    days_recorded: int
    minutes: int
    repeat_days: int
    worked_out_at: datetime
    # What the pass adds (autoscale.py): why Muxxy has not moved the VM to the size picked, as the last event said it,
    # and since when the pick has called for a larger VM with auto-scaling on.
    waits: str = ""
    grow_since: datetime | None = None
    spare_percent: int = 0

    @property
    def slots_with_spare(self) -> int:
        """The slots the VM is sized for: the ones needed and the spare."""
        return with_spare(self.slots_needed, self.spare_percent)

    def case(self, runs: machine.Size | None, sizes: Sequence[Priced]) -> str | None:
        """What the plan means for the VM: KEEP its size, a LARGER one, a SMALLER one (or one with as many slots for
        less), or LATER, a smaller one once every day is recorded. None when the VM's size is not known, or when
        Machine prices no longer lists the size picked, until the next pass picks another."""
        picked = _of(sizes, self.machine_type)
        if runs is None:
            return None
        if self.machine_type == runs.machine_type:
            return LATER if self.later_machine_type else KEEP
        if picked is None:
            return None
        return LARGER if picked.slots > (runs.slots or 0) else SMALLER


COLUMNS = (
    "machine_type, later_machine_type, slots_needed, days, days_above, counted_above, days_read, days_recorded, "
    "minutes, repeat_days, worked_out_at, waits, grow_since, spare_percent"
)


def _of(sizes: Sequence[Priced], machine_type: str | None) -> Priced | None:
    return next((size for size in sizes if size.machine_type == machine_type), None)


def read_days(conn: psycopg.Connection, by: Rule, today: date) -> list[Day]:
    """Each of the last days the rule reads, oldest first, today the last. Just after midnight, until the scheduler
    has recorded today's first minute, yesterday is the last: today would read as a day with no record, and a smaller
    size would be put off for those seconds each day."""
    first = today - timedelta(days=by.days)
    wanted = "FILTER (WHERE by_sandbox AND alive + waiting > 0)"
    rows = conn.execute(
        "SELECT (minute AT TIME ZONE 'UTC')::date, bool_or(by_sandbox), max(slots), "
        "count(*) FILTER (WHERE by_sandbox AND waiting > 0), "
        f"array_agg((extract(epoch FROM minute) / 60)::integer ORDER BY minute) {wanted}, "
        f"array_agg(alive ORDER BY minute) {wanted}, array_agg(waiting ORDER BY minute) {wanted} "
        "FROM scheduler.demand_minute WHERE minute >= %s AND minute < %s GROUP BY 1",
        (_start(first), _start(today + timedelta(days=1))),
    ).fetchall()
    found = {}
    for day, recorded, slots, waited, at, alive, waiting in rows:
        level = held_level(map(Minute, at or [], alive or [], waiting or []), by.minutes)
        found[day] = Day(day, recorded, level.alive if level else 0, level.waiting if level else 0, slots, waited)
    days = [found.get(day, Day(day)) for day in (first + timedelta(days=n) for n in range(by.days + 1))]
    return days[:-1] if days[-2].recorded and not days[-1].recorded else days[1:]


def _start(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def with_slots(runs: machine.Size | None, sizes: Sequence[Priced]) -> machine.Size | None:
    """The size the VM runs, as last recorded (machine.last), with the run slots its type has in Machine prices when
    the record has none."""
    if runs is None or runs.slots is not None:
        return runs
    listed = _of(sizes, runs.machine_type)
    return machine.Size(runs.machine_type, listed.slots if listed else None)


def work_out(
    conn: psycopg.Connection, now: datetime, by: Rule | None = None
) -> tuple[Plan | None, machine.Size | None, list[Priced]]:
    """The size the demand calls for now, the size the VM runs, and the sizes it was picked from. No plan while no day
    has a record, or when Machine prices lists no size that holds a run. by: the rule's settings, read when None."""
    by, sizes = by or rule(), priced()
    runs = with_slots(machine.last(conn), sizes)
    days = read_days(conn, by, now.date())
    recorded = sum(day.recorded for day in days)
    if not recorded or not any(size.slots for size in sizes):
        return None, runs, sizes
    needed, came_from = slots_needed(days, by.repeat_days)
    found = pick(with_spare(needed, by.spare_percent), sizes, runs, recorded == len(days), bounds(by, sizes, runs))
    if found is None:
        return None, runs, sizes
    picked, later = found
    return (
        Plan(
            machine_type=picked,
            later_machine_type=later,
            slots_needed=needed,
            days=[{"day": day.day.isoformat(), "demand": day.demand} for day in came_from],
            days_above=sum(day.recorded and day.demand > needed for day in days),
            counted_above=len(counted(days, needed + 1)),
            days_read=len(days),
            days_recorded=recorded,
            minutes=by.minutes,
            repeat_days=by.repeat_days,
            worked_out_at=now,
            spare_percent=by.spare_percent,
        ),
        runs,
        sizes,
    )


def kept(conn: psycopg.Connection) -> Plan | None:
    """The plan as the planner last kept it, None before the first."""
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(f"SELECT {COLUMNS} FROM costs.size_plan").fetchone()
    return Plan(**row) if row else None


def keep(conn: psycopg.Connection, plan: Plan | None) -> None:
    """Keeps the plan in place of the one before it, or keeps none. The one row is written over, never deleted first:
    during a deploy two planners may run the pass at the same moment, and the later one's plan is kept."""
    if plan is None:
        conn.execute("DELETE FROM costs.size_plan")
        return
    row = {**vars(plan), "days": Jsonb(plan.days)}
    names = COLUMNS.split(", ")
    conn.execute(
        f"INSERT INTO costs.size_plan ({COLUMNS}) VALUES ({', '.join(f'%({name})s' for name in names)}) "
        f"ON CONFLICT (id) DO UPDATE SET {', '.join(f'{name} = EXCLUDED.{name}' for name in names)}",
        row,
    )


def due(conn: psycopg.Connection) -> dict[str, Any] | None:
    """What the need for another size says (actions.for_resize), from the kept plan: None when the VM runs the size
    picked, or when either is not known. more_per_month: what the VM would cost more per month at that size, less than
    0 when it costs less, and None when Machine prices has no price for the size the VM runs."""
    plan, runs = kept(conn), machine.last(conn)
    if plan is None or runs is None or plan.machine_type == runs.machine_type:
        return None
    sizes = priced()
    vm = with_slots(runs, sizes) or runs
    picked, now = _of(sizes, plan.machine_type), _of(sizes, runs.machine_type)
    if picked is None:
        # A size taken out of Machine prices since: the next pass picks another.
        return None
    return {
        "machine_type": picked.machine_type,
        "slots": picked.slots,
        "vm_slots": vm.slots,
        "case": plan.case(vm, sizes),
        "slots_needed": plan.slots_needed,
        "spare_percent": plan.spare_percent,
        "slots_with_spare": plan.slots_with_spare,
        "days_above": plan.days_above,
        "counted_above": plan.counted_above,
        "minutes": plan.minutes,
        "repeat_days": plan.repeat_days,
        "more_per_month": scale.a_month(picked.usd_per_hour - now.usd_per_hour) if now else None,
    }


def demand(conn: psycopg.Connection, by: Rule, days: Sequence[Day]) -> dict[str, Any]:
    """The days as the Scale and cost page draws them, with the slots they need, without and with the spare, the days
    those came from, the rule's settings and each change of the VM's size in those days (machine.marks)."""
    needed, came_from = slots_needed(days, by.repeat_days)
    return {
        "days": [
            {
                "day": day.day.isoformat(),
                "recorded": day.recorded,
                "demand": day.demand,
                "alive": day.alive,
                "waiting": day.waiting,
                "slots": day.slots,
                "waited_minutes": day.waited_minutes,
            }
            for day in days
        ],
        "slots_needed": needed,
        "spare_percent": by.spare_percent,
        "slots_with_spare": with_spare(needed, by.spare_percent),
        "came_from": [day.day.isoformat() for day in came_from],
        "minutes": by.minutes,
        "repeat_days": by.repeat_days,
        "days_read": len(days),
        "days_recorded": sum(day.recorded for day in days),
        "marks": machine.marks(conn, days[0].day, days[-1].day),
    }


def served(conn: psycopg.Connection) -> dict[str, Any] | None:
    """The kept plan as the Scale and cost page says it, beside the size the VM runs (`runs`) and what the plan means
    for it (`case`). None before the first."""
    plan = kept(conn)
    if plan is None:
        return None
    sizes = priced()
    runs = with_slots(machine.last(conn), sizes)
    return {
        "machine_type": plan.machine_type,
        "later_machine_type": plan.later_machine_type,
        "slots_needed": plan.slots_needed,
        "spare_percent": plan.spare_percent,
        "slots_with_spare": plan.slots_with_spare,
        "days": plan.days,
        "days_above": plan.days_above,
        "counted_above": plan.counted_above,
        "days_read": plan.days_read,
        "days_recorded": plan.days_recorded,
        "minutes": plan.minutes,
        "repeat_days": plan.repeat_days,
        "worked_out_at": plan.worked_out_at.isoformat(),
        "runs": {"machine_type": runs.machine_type, "slots": runs.slots} if runs else None,
        "case": plan.case(runs, sizes),
    }
