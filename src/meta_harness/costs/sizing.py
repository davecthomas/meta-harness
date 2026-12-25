"""How many task sandboxes the work needs, worked out from the ones it wanted each minute, and how many added servers
that takes (docs/technical-design.md, Scale and cost).

The rule, from the scheduler's record (`scheduler.demand_minute`), where wanted is the sandboxes alive and the work
waiting for one:

- A day's demand is the most sandboxes wanted for `autoscale_minutes` minutes in a row: the lowest minute of each run
  of that many minutes, and the highest of those. A minute with no row wanted none. A day is a UTC day, as on every
  page of costs.
- The slots needed are the highest level the demand reached on `autoscale_repeat_days` of the last `autoscale_days`
  days, today included, no two of them next to each other. Any day boundary can cut one burst in two, so of the days
  in a row that reached a level, the first, the third and so on count (`counted`). A day with no record joins none.
- The servers hold the slots needed and `autoscale_spare_percent` more, rounded up to a whole sandbox (`with_spare`),
  so Muxxy adds a server before work has to wait.
- The work needs as many added servers as hold that beside the main one, which never changes size (fleet.py). It needs
  fewer than there are only once each of those days has a record.

Only a minute whose slots were sandboxes is read (`by_sandbox`), since a task in flight is no sandbox.

`work_out` applies the rule. The planner keeps what it finds in `costs.size_plan` (autoscale.py), and the Scale and cost
page shows both the days and the plan (`demand`, `served`).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness.config import advanced
from meta_harness.costs import machine
from meta_harness.costs.fleet import Fleet
from meta_harness.scheduler import slots as sandbox_slots


@dataclass(frozen=True)
class Rule:
    """The Advanced settings the rule takes: how demand is counted, whether Muxxy adds and removes servers by itself, and
    the spare room it keeps, as a percent."""

    minutes: int
    repeat_days: int
    days: int
    on: bool = False
    spare_percent: int = 0


# The settings the rule takes, read together (rule).
RULE_SETTINGS = (
    "autoscale_minutes",
    "autoscale_repeat_days",
    "autoscale_days",
    "autoscale",
    "autoscale_spare_percent",
)


def rule() -> Rule:
    """The rule's settings in force, from one read of them (advanced.values). A bad stored value reads as its default.
    When the settings cannot be read, each is its default, so auto-scaling is off for that read."""
    found, _ = advanced.values(*RULE_SETTINGS)
    return Rule(
        minutes=int(found["autoscale_minutes"]),
        repeat_days=int(found["autoscale_repeat_days"]),
        days=int(found["autoscale_days"]),
        on=bool(found["autoscale"]),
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
    """The slots the servers should hold: a level of demand and that percent more, rounded up to a whole sandbox. It
    counts in whole numbers, since a fraction such as 0.15 is not exact and could add a sandbox."""
    return (level * (100 + percent) + 99) // 100


@dataclass(frozen=True)
class Plan:
    """What the demand calls for, as the planner keeps it (`costs.size_plan`, whose columns these are). machine_type: the
    main server's. slots_needed: the level of demand, with no spare. days: the days it came from, each {"day",
    "demand"}. days_above: the days that wanted more than the slots needed, and counted_above, how many of them count
    (`counted`): fewer when some are next to each other. spare_percent: the spare room it was worked out with.
    servers_wanted: how many added servers hold that, None when Machine prices has no type for one. servers_allowed: the
    most the limit on their cost allows, None when that cannot be read."""

    machine_type: str
    slots_needed: int
    days: list[dict[str, Any]]
    days_above: int
    counted_above: int
    days_read: int
    days_recorded: int
    minutes: int
    repeat_days: int
    worked_out_at: datetime
    # What the pass adds (autoscale.py): where adding and removing servers stands, as the last event said it.
    waits: str = ""
    spare_percent: int = 0
    servers_wanted: int | None = None
    servers_allowed: int | None = None

    @property
    def slots_with_spare(self) -> int:
        """The slots the servers should hold: the ones needed and the spare."""
        return with_spare(self.slots_needed, self.spare_percent)

    @property
    def every_day(self) -> bool:
        """Whether each day the rule reads has a record, without which no server goes."""
        return self.days_recorded == self.days_read


COLUMNS = (
    "machine_type, slots_needed, days, days_above, counted_above, days_read, days_recorded, minutes, repeat_days, "
    "worked_out_at, waits, spare_percent, servers_wanted, servers_allowed"
)


def read_days(conn: psycopg.Connection, by: Rule, today: date) -> list[Day]:
    """Each of the last days the rule reads, oldest first, today the last. Just after midnight, until the scheduler
    has recorded today's first minute, yesterday is the last: today would read as a day with no record, and a smaller
    size would be put off for those seconds each day."""
    first = today - timedelta(days=by.days)
    rows = sandbox_slots.demand_by_day(conn, _start(first), _start(today + timedelta(days=1)))
    found = {}
    for day, recorded, slots, waited, at, alive, waiting in rows:
        level = held_level(map(Minute, at or [], alive or [], waiting or []), by.minutes)
        found[day] = Day(day, recorded, level.alive if level else 0, level.waiting if level else 0, slots, waited)
    days = [found.get(day, Day(day)) for day in (first + timedelta(days=n) for n in range(by.days + 1))]
    return days[:-1] if days[-2].recorded and not days[-1].recorded else days[1:]


def _start(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def work_out(conn: psycopg.Connection, fleet: Fleet, by: Rule) -> Plan | None:
    """What the demand calls for now. No plan while no day has a record. by: the rule's settings."""
    days = read_days(conn, by, fleet.now.date())
    recorded = sum(day.recorded for day in days)
    if not recorded:
        return None
    needed, came_from = slots_needed(days, by.repeat_days)
    there = fleet.standing
    asks = fleet.demand(there, with_spare(needed, by.spare_percent))
    fewer = len(asks.spare) if recorded == len(days) else 0
    return Plan(
        machine_type=fleet.main.machine_type,
        slots_needed=needed,
        days=[{"day": day.day.isoformat(), "demand": day.demand} for day in came_from],
        days_above=sum(day.recorded and day.demand > needed for day in days),
        counted_above=len(counted(days, needed + 1)),
        days_read=len(days),
        days_recorded=recorded,
        minutes=by.minutes,
        repeat_days=by.repeat_days,
        worked_out_at=fleet.now,
        spare_percent=by.spare_percent,
        servers_wanted=len(there) + asks.more - fewer if asks.listed else None,
        servers_allowed=None
        if fleet.budget.limit is None
        else len(fits := fleet.within_limit(there)) + fleet.budget.more(fits),
    )


def kept(conn: psycopg.Connection) -> Plan | None:
    """The plan as the planner last kept it, None before the first."""
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(f"SELECT {COLUMNS} FROM costs.size_plan").fetchone()
    return Plan(**row) if row else None


def keep(conn: psycopg.Connection, plan: Plan | None) -> None:
    """Keeps the plan in place of the one before it, or keeps none. The one row is written over, never deleted first:
    during a deploy two planners may run the pass at the same moment, and the later one's plan is kept.

    Two columns only the code from before added servers reads: the smaller size it kept for later, and since when it
    wanted a larger one. They are written empty, so that code, back after a deploy that failed, starts from nothing."""
    if plan is None:
        conn.execute("DELETE FROM costs.size_plan")
        return
    row = {**vars(plan), "days": Jsonb(plan.days)}
    names = COLUMNS.split(", ")
    conn.execute(
        f"INSERT INTO costs.size_plan ({COLUMNS}) VALUES ({', '.join(f'%({name})s' for name in names)}) "
        f"ON CONFLICT (id) DO UPDATE SET {', '.join(f'{name} = EXCLUDED.{name}' for name in names)}, "
        "later_machine_type = NULL, grow_since = NULL",
        row,
    )


def demand(conn: psycopg.Connection, by: Rule, days: Sequence[Day]) -> dict[str, Any]:
    """The days as the Scale and cost page draws them, with the slots they need, without and with the spare, the days
    those came from, the rule's settings and each change of the servers in those days (machine.marks)."""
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
    """The kept plan as the Scale and cost page says it. None before the first."""
    plan = kept(conn)
    if plan is None:
        return None
    return {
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
        "servers_wanted": plan.servers_wanted,
        "servers_allowed": plan.servers_allowed,
    }
