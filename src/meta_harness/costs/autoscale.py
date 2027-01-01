"""The planner's pass over the servers that hold only task sandboxes: how many the work needs (sizing.py), what is asked
of a deploy (restart.py), and where that stands, for the page and for what needs the sysadmins (docs/technical-design.md,
Scale and cost).

Each turn, with auto-scaling on or off:

- Settles the ask whose servers are there and the others gone, and records the servers there are (`_record`).
- Asks for fewer servers when they cost more than the limit, whoever added them.
- Asks for another in the place of one that has not been ready for half an hour (fleet.REPLACE_AFTER), at the same cost.
- Starts the deploy a person's button asked for, once no server it removes holds a run.

With auto-scaling on (the Auto-scaling switch) it also asks for as many servers as the work needs, up to the limit. When
the others would hold the work, and every day the rule reads has a record, it asks for one fewer, one at a time. It
never changes the main server.

Adding a server stops nothing. One that is to go gets no new run, and its deploy starts once it holds none. Muxxy starts
at most one deploy by itself in 24 hours (restart.ONE_START_IN), for whatever it asks. The deploy of a merge applies the
open ask too. An ask no deploy could make true is not made again until a sysadmin presses Try again (by_hand.py).

An open ask changes with what there should be until a deploy takes it.

A turn follows each change of what the task sandboxes hold or wait for, of a server's state and of a saved setting. What
changes with time alone has a time in the records, and `until_due` says when the next comes.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, UTC
from typing import Any

import psycopg

from meta_harness import clients, db
from meta_harness.config import advanced
from meta_harness.config import store as config
from meta_harness.costs import added, fleet as fleets, machine, restart, sizing
from meta_harness.costs.fleet import Fleet
from meta_harness.run_service.shared import server_said
from meta_harness.scheduler import servers, slots

log = logging.getLogger("meta_harness.costs")

# The pass, as passes.on names it.
NAME = "VM size plan"
# How often the pass looks while an ask is open or a deploy runs for one. The deploy makes and deletes servers on Google
# Cloud and says in the records when it takes an ask and when it is over, and neither sends Muxxy an event.
DEPLOY_LOOK_SECONDS = 300.0
EVENT = "vm_size_planned"
# How long a person's ask that failed is told, unless something else is asked for first.
FAILURE_TOLD = timedelta(days=7)

# Where adding and removing servers stands (Standing.case).
# The servers hold the work.
HOLDS = ""
# The work needs more, or fewer, and auto-scaling is off.
OFF_MORE, OFF_LESS = "off_more", "off_less"
# The same with auto-scaling on, until the next turn asks.
MORE, LESS = "more", "less"
# It needs fewer, and some day the rule reads has no record yet.
DAYS = "days"
# A deploy is adding a server, or one that is asked for waits for the next.
ADDING, ADD_WAITS = "adding", "add_waits"
# A server is to go: it still holds runs, or it waits for the next deploy, or a deploy is removing it.
REMOVING, REMOVE_WAITS, REMOVING_NOW = "removing", "remove_waits", "removing_now"
# Another is to take the place of one that has not been ready for half an hour.
REPLACING = "replacing"
# The work needs more than the limit allows, or Machine prices has no type for a new server.
LIMIT, NO_TYPE = "limit", "no_type"
# No deploy could make the ask true, and it waits for Try again.
FAILED = "failed"


@dataclass(frozen=True)
class Standing:
    """Where adding and removing servers stands. more: how many servers the case is about: to add, or beyond the limit.
    goes: the names of those that go, and comes: of those that are new. tasks: the runs those that go still hold. after:
    when Muxxy starts the deploy by itself, None when one is about to start or runs. tries: how many deploys failed."""

    case: str = HOLDS
    more: int = 0
    goes: tuple[str, ...] = ()
    comes: tuple[str, ...] = ()
    tasks: int = 0
    after: datetime | None = None
    tries: int = 0


def target(fleet: Fleet, plan: sizing.Plan | None, rule: sizing.Rule) -> dict[str, str]:
    """The added servers there should be, by name, with each one's machine type. An open ask of a person's is where it
    starts from, and otherwise the servers there are: what Muxxy asked for is worked out again each time."""
    there = _base(fleet)
    names, wanted = fleet.names(there), fleet.within_limit(there)
    kind = fleet.budget.kind
    if rule.on and plan:
        asks = fleet.demand(wanted, plan.slots_with_spare)
        for _ in range(min(asks.more, fleet.budget.more(wanted))):
            if kind:
                wanted[names.new(kind.machine_type)] = kind.machine_type
        # One at a time, and none on top of what the limit took.
        if asks.spare and plan.every_day and wanted == there:
            del wanted[asks.spare[0]]
    return fleet.replacing(wanted, names)


def _base(fleet: Fleet) -> dict[str, str]:
    return fleet.asked.wanted if fleet.asked and not fleet.asked.muxxys else fleet.standing


def _asks_next(fleet: Fleet, plan: sizing.Plan | None, rule: sizing.Rule) -> dict[str, str]:
    """What Muxxy asks for: what there should be (`target`), unless its deploys failed at that change, or the limit or a
    price cannot be read. Then only what the limit takes off."""
    wanted, there = target(fleet, plan, rule), _base(fleet)
    if not _failed_at(fleet, wanted) and fleet.budget.allows(wanted, fleet.there):
        return wanted
    fits = fleet.within_limit(there)
    return there if _failed_at(fleet, fits) else fits


def _failed_at(fleet: Fleet, wanted: dict[str, str]) -> bool:
    """Whether the deploys for the ask that failed tried this change: any that adds, or the removal of the same
    servers."""
    if fleet.failed is None:
        return False
    added_none = not set(fleet.failed.wanted) - set(fleet.recorded)
    if set(wanted) - set(fleet.there):
        return not added_none
    goes = set(fleet.there) - set(wanted)
    return bool(goes) and added_none and goes <= set(fleet.there) - set(fleet.failed.wanted)


def standing(fleet: Fleet, plan: sizing.Plan | None, rule: sizing.Rule) -> Standing:
    """Where it stands, from the servers, the open ask, the plan and the switch: the first of these that holds."""
    if fleet.asked and (found := _asked(fleet, fleet.asked)):
        return found
    if fleet.failed and _failure_stands(fleet, fleet.failed, plan, rule):
        comes, goes = _change(fleet, fleet.failed)
        return Standing(FAILED, goes=goes, comes=comes, tries=fleet.failed.tries)
    if plan is None:
        return Standing()
    there = fleet.standing
    asks = fleet.demand(there, plan.slots_with_spare)
    if asks.more:
        if not asks.listed:
            return Standing(NO_TYPE, more=asks.more)
        allowed = fleet.budget.more(there)
        if fleet.budget.limit is not None and allowed < (asks.more if rule.on else 1):
            return Standing(LIMIT, more=asks.more - (allowed if rule.on else 0))
        return Standing(MORE if rule.on else OFF_MORE, more=min(asks.more, allowed))
    if asks.spare and plan.every_day:
        return Standing(LESS if rule.on else OFF_LESS, more=1, goes=asks.spare[:1])
    return Standing(DAYS if asks.spare and rule.on else HOLDS)


def _change(fleet: Fleet, asked: restart.Ask) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The servers an ask adds, which were never recorded as ready, and the ones it removes."""
    return (
        tuple(name for name in asked.wanted if name not in fleet.recorded),
        tuple(name for name in fleet.there if name not in asked.wanted),
    )


def _asked(fleet: Fleet, asked: restart.Ask) -> Standing | None:
    """Where the open ask stands, None for one that changes nothing."""
    comes, goes = _change(fleet, asked)
    tasks = sum(fleet.there[name].runs for name in goes)
    waits = not fleet.under_way and fleet.next_start is not None and fleet.next_start > fleet.now
    after = fleet.next_start if waits and not asked.when_quiet else None
    if comes and goes:
        return Standing(ADDING if fleet.under_way else REPLACING, len(comes), goes, comes, tasks, after)
    if comes:
        return Standing(ADD_WAITS if after else ADDING, len(comes), comes=comes, after=after)
    if goes:
        case = REMOVING if tasks else REMOVE_WAITS if after else REMOVING_NOW
        return Standing(case, len(goes), goes, tasks=tasks, after=after)
    return None


def _failure_stands(fleet: Fleet, failed: restart.Ask, plan: sizing.Plan | None, rule: sizing.Rule) -> bool:
    """Whether an ask that failed is still to be told: a person's for a while, and any for as long as Muxxy would ask for
    the same."""
    if not failed.muxxys and failed.settled_at and fleet.now - failed.settled_at < FAILURE_TOLD:
        return any(_change(fleet, failed))
    return _failed_at(fleet, target(fleet, plan, rule))


async def turn(events: Any, sized: asyncio.Future[Any] | None = None) -> sizing.Plan | None:
    """One turn of the pass (the module's docstring). Sends `vm_size_planned` when what the work needs, or where adding and
    removing servers stands, changed. Returns the plan, None while no day of demand is recorded.

    sized: the planner's record of the main server's size as it starts (api.record_size). A turn waits for it, or the
    first one after a resize would count with the size from before."""
    if sized is not None:
        await asyncio.wait({sized})
    plan, asked = await asyncio.to_thread(_decide, events)
    if asked:
        repo, why = await asyncio.to_thread(restart.own_repo)
        if repo:
            await restart.started(asked, repo)
        else:
            log.warning("auto-scaling could not start a deploy: %s", why, extra={"problem": "outside"})
            await asyncio.to_thread(restart.not_started, asked)
    return plan


def until_due() -> float | None:
    """The seconds until the next time at which a turn has something to do and no event says so. It is asked after each
    turn, and a time that turn already had counts no more.

    - A new UTC day, since the rule reads the last days.
    - The demand as it is now has held for as many minutes as a level has to (sizing.held_level), today or since it
      changed.
    - An added server has not been ready for REPLACE_AFTER.
    - A person's ask that failed has been told for FAILURE_TOLD.
    - DEPLOY_LOOK_SECONDS, while an ask is open or a deploy runs for one."""
    with db.session(autocommit=True) as conn:
        now = datetime.now(UTC)
        plan, failed, since = sizing.kept(conn), restart.failed(conn), slots.demand_since(conn)
        looked = plan.worked_out_at.astimezone(UTC) if plan else now
        today = datetime.combine(looked, time(), UTC)
        times = [today + timedelta(days=1)]
        if since:
            times.append(max(since, today) + timedelta(minutes=sizing.rule().minutes))
        times += [s.unready_since + fleets.REPLACE_AFTER for s in servers.added(conn) if s.unready_since]
        if failed and failed.settled_at and not failed.muxxys:
            times.append(failed.settled_at + FAILURE_TOLD)
        left = [(at - now).total_seconds() for at in times if at > looked]
        if restart.open_ask(conn) or restart.any_under_way(conn, now):
            left.append(DEPLOY_LOOK_SECONDS)
    return min(left, default=None)


def _decide(events: Any) -> tuple[sizing.Plan | None, restart.Ask | None]:
    """The plan, kept, and the ask to start a deploy for, None when none starts now."""
    with db.session(autocommit=True) as conn:
        with restart.deciding(conn):
            now = datetime.now(UTC)
            restart.cancel_sizes(conn, now)
            change = _record(conn, restart.settle(conn, now), now)
            rule, before, fleet = sizing.rule(), sizing.kept(conn), fleets.read(conn, now)
            plan = sizing.work_out(conn, fleet, rule) if fleet else None
            start = _ask(conn, fleet, plan, rule) if fleet and clients.has_servers_key() else None
            fleet = fleets.read(conn, now)
            if plan and fleet:
                plan = replace(plan, waits=standing(fleet, plan, rule).case)
            sizing.keep(conn, plan)
    if change:
        change.tell(events)
    if plan and fleet and (before is None or _decided(before) != _decided(plan)):
        events.emit(EVENT, _payload(plan, fleet), actor="planner")
        log.info("the work needs %s task sandboxes, and %s added servers", plan.slots_with_spare, plan.servers_wanted)
    return plan, start


@dataclass(frozen=True)
class _Change:
    """A change of the added servers that was recorded, to tell once it is kept."""

    at: datetime
    size: machine.Size
    before: machine.Size
    facts: machine.Facts
    policy: dict[str, Any] | None

    def tell(self, events: Any) -> None:
        machine.tell(events, self.size, self.at, self.before, "planner", self.facts)
        if self.policy:
            config.announce(events, self.policy, "planner")


def _record(conn: psycopg.Connection, done: restart.Ask | None, now: datetime) -> _Change | None:
    """Records the added servers there are when they are others than the last recorded, once no ask is open: the change of
    the ask that is done, or one nobody asked for, as when a server was deleted by hand. One that never got ready is not
    counted among them. When the task policy allowed as many task sandboxes as the servers held, it goes on doing so."""
    before = machine.last(conn)
    if before is None or restart.open_ask(conn):
        return None
    size = before.with_servers(
        {
            server.name: machine.added(server.machine_type, server.room or 0)
            for server in servers.added(conn)
            if server.state == "ready" or server.name in before.servers
        }
    )
    if size.machine_types == before.machine_types:
        return None
    if not machine.write(conn, size, now, before, "planner"):
        return None
    budget, disk = added.budget(), servers.disk_gib(conn)
    facts = machine.Facts(
        done.asked_by if done else "",
        added.together(budget, size.machine_type, disk, size.machine_types),
        added.together(budget, before.machine_type, disk, before.machine_types),
    )
    return _Change(now, size, before, facts, config.follow_the_servers(conn, before.slots, size.slots))


def _ask(conn: psycopg.Connection, fleet: Fleet, plan: sizing.Plan | None, rule: sizing.Rule) -> restart.Ask | None:
    """Makes, changes or cancels the ask, as what there should be calls for. Returns the ask to start a deploy for now,
    marked as started, or None."""
    asked = fleet.asked
    if fleet.taken:
        return None
    wanted = _asks_next(fleet, plan, rule)
    if asked is None or wanted != asked.wanted:
        if wanted == fleet.standing:
            if asked:
                restart.cancel(conn, asked, fleet.now)
            return None
        # What a person asked for stays theirs when the limit or a server that stopped changes it.
        theirs = asked if asked and not asked.muxxys and not rule.on else None
        asked = restart.ask_servers(
            conn,
            wanted,
            theirs.asked_by if theirs else restart.AUTO,
            fleet.now,
            when_quiet=bool(theirs and theirs.when_quiet),
        )
    if restart.under_way(asked, fleet.now) or not servers.emptied(conn):
        return None
    if asked.when_quiet:
        return restart.mark_started(conn, asked, fleet.now)
    after = restart.next_start(conn, asked)
    return None if after and fleet.now < after else restart.mark_started(conn, asked, fleet.now, by_itself=True)


def _decided(plan: sizing.Plan) -> tuple[Any, ...]:
    """What a plan decides: one that differs only in the days it read, or in when it was worked out, is no change."""
    return plan.slots_needed, plan.spare_percent, plan.waits, plan.servers_wanted, plan.servers_allowed


def _payload(plan: sizing.Plan, fleet: Fleet) -> dict[str, Any]:
    """The event of a plan (events/types.py)."""
    return {
        "slots_needed": plan.slots_needed,
        "days": plan.days,
        "days_read": plan.days_read,
        "days_recorded": plan.days_recorded,
        "minutes": plan.minutes,
        "repeat_days": plan.repeat_days,
        "machine_type": fleet.main.machine_type,
        "slots": fleet.room(fleet.asked.wanted if fleet.asked else fleet.standing),
        "from_machine_type": fleet.main.machine_type,
        "from_slots": fleet.room(fleet.standing),
        "waits": plan.waits,
    }


def failure_told(conn: psycopg.Connection, fleet: Fleet) -> bool:
    """Whether the page says that no deploy could make an ask true, so Try again may ask for it once more."""
    return standing(fleet, sizing.kept(conn), sizing.rule()).case == FAILED


def _read(conn: psycopg.Connection, now: datetime) -> tuple[sizing.Rule, sizing.Plan | None, Fleet | None, Standing]:
    rule, plan, fleet = sizing.rule(), sizing.kept(conn), fleets.read(conn, now)
    return rule, plan, fleet, standing(fleet, plan, rule) if fleet else Standing()


def served(conn: psycopg.Connection, now: datetime) -> dict[str, Any]:
    """Auto-scaling as the Scale and cost page shows it: its switch, the limit and how many servers it holds, what the
    servers run and cost, and where adding and removing them stands."""
    rule, plan, fleet, stands = _read(conn, now)
    budget = fleet.budget if fleet else added.budget()
    kind = budget.kind
    return {
        "on": rule.on,
        "limit": None if budget.limit is None else float(budget.limit),
        # How many servers the limit holds in all, as the cost model's slider goes (scale.py).
        "up_to": fleet.most if fleet else budget.more({}),
        "waits": stands.case,
        "more": stands.more,
        "goes": [_named(name) for name in stands.goes],
        "comes": [_named(name) for name in stands.comes],
        "tasks": stands.tasks,
        "after": stands.after.isoformat() if stands.after else None,
        "tries": stands.tries,
        "raise_to": raise_to(fleet, stands) if fleet else None,
        "needed": plan.slots_with_spare if plan else None,
        "days_read": rule.days,
        "can_run": fleet.room(fleet.standing) if fleet else None,
        "usd_per_month": fleet.usd_per_month(fleet.standing) if fleet else None,
        # What one more server is: None when Machine prices has no type for one.
        "server": {"machine_type": kind.machine_type, "slots": kind.room, "usd_per_month": float(kind.usd_per_month)}
        if kind
        else None,
        # Whether the limit holds one more beside the servers there are and the ones asked for.
        "room_for_one": budget.more(fleet.asked.wanted if fleet.asked else fleet.standing) > 0 if fleet else False,
    }


def _named(name: str) -> dict[str, str]:
    return {"key": name, "name": server_said(name)}


def raise_to(fleet: Fleet, stands: Standing) -> int | None:
    """The lowest whole $100 that holds the servers the work needs, None when no limit a sysadmin may set does."""
    kind, cost = fleet.budget.kind, fleet.budget.cost(fleet.standing)
    if stands.case != LIMIT or kind is None or cost is None:
        return None
    asks = fleet.budget.more(fleet.standing) + stands.more
    limit = math.ceil((cost + asks * kind.usd_per_month) / 100) * 100
    most = advanced.SETTINGS[added.SETTING].most({})
    return limit if most is None or limit <= most else None


def needs(conn: psycopg.Connection, now: datetime) -> dict[str, Any]:
    """What the servers ask of the sysadmins (planner/actions.py): `room`, a server to add or remove with auto-scaling
    off; `limit`, when the work needs more than it allows; and `failed`, a change no deploy could make."""
    rule, plan, fleet, stands = _read(conn, now)
    if fleet is None:
        return {"room": None, "limit": None, "failed": None}
    limit, kind = fleet.budget.limit, fleet.budget.kind
    adds = stands.case == OFF_MORE
    room = None
    if plan and stands.case in (OFF_MORE, OFF_LESS):
        going = {name: fleet.there[name].machine_type for name in stands.goes}
        costs = kind.usd_per_month * stands.more if adds and kind else fleet.budget.cost(going)
        room = {
            "add": stands.more if adds else 0,
            "remove": stands.goes[0] if stands.goes else "",
            "can_run": fleet.room(fleet.standing),
            "usd_per_month": None if costs is None else float(costs),
            "slots_needed": plan.slots_needed,
            "spare_percent": plan.spare_percent,
            "slots_with_spare": plan.slots_with_spare,
            "days_above": plan.days_above,
            "counted_above": plan.counted_above,
            "minutes": plan.minutes,
            "repeat_days": plan.repeat_days,
        }
    raises = raise_to(fleet, stands)
    return {
        "room": room,
        "limit": {
            "more": stands.more,
            "limit": float(limit),
            "raise_to": raises,
            "usd_per_month": float(kind.usd_per_month * stands.more),
            "autoscale": rule.on,
        }
        if raises and limit is not None and kind
        else None,
        "failed": {
            "adds": len(stands.comes),
            "goes": [server_said(name) for name in stands.goes],
            "tries": stands.tries,
            "link": restart.deploys_url(restart.own_repo()[0]),
        }
        if stands.case == FAILED
        else None,
    }
