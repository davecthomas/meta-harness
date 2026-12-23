"""The planner's pass that works out the size of VM the work needs (sizing.py) and keeps it, so the page and what needs
the sysadmins can read it. With auto-scaling on (the Auto-scaling switch) it also moves the VM there
(docs/technical-design.md, Scale and cost).

    POST /v1/costs/scale/move-now    move the VM to the size Muxxy picked, with sandboxes alive too (admins)
    POST /v1/costs/scale/try-again   ask again for a size Muxxy could not move the VM to (admins)

Muxxy moves the VM as a person does with the Restart button (restart.py): it records an ask and starts a deploy, which
applies the ask.

- It asks at a pass that finds no sandbox alive, with an ask that waits for a quiet moment, so the deploy looks again.
- A larger size that has waited `GROW_WAITS` is asked for whatever runs. The deploy then waits for the sandboxes alive.
  A smaller one always waits for a quiet moment.
- It starts at most one deploy in `ONE_START_IN` by itself. The times are in the database, since every deploy restarts
  the planner. The deploy of a merge may apply the open ask too.
- An ask of its own that no longer fits the pick is canceled, and so is one left open when auto-scaling goes off.
- A size it could not move the VM to is not asked for again until a sysadmin presses Try again.

The pass sets no drain. Only a deploy does.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import db, errors
from meta_harness.costs import machine, restart, scale, sizing
from meta_harness.scheduler import slots
from meta_harness.work import Work

log = logging.getLogger("meta_harness.costs")

# The pass, as passes.every names it.
NAME = "Server size plan"
EVERY_SECONDS = 300.0
EVENT = "vm_size_planned"
# How long a larger size waits for a quiet moment.
GROW_WAITS = timedelta(hours=24)
# Muxxy starts at most one deploy by itself in this long.
ONE_START_IN = timedelta(hours=24)

# Why Muxxy has not moved the VM to the size the work needs. "" when the VM runs that size.
# The largest size Muxxy may pick holds too few, and the VM runs it: the one a sysadmin set, or with none set the
# largest in Machine prices.
LARGEST = "largest"
# A smaller size waits until every day the rule reads has a record.
DAYS = "days"
# Auto-scaling is off.
OFF = "off"
# Every deploy that tried it failed, and it waits for Try again.
FAILED = "failed"
# It waits for a pass with no sandbox alive.
QUIET = "quiet"
# The next deploy moves it, whatever runs.
NEXT_DEPLOY = "next_deploy"
# A deploy is moving it now.
DEPLOY = "deploy"


@dataclass(frozen=True)
class Standing:
    """Where the VM's next move stands. machine_type: the size Muxxy moves it to, or would, None when it keeps its
    size. tries: how many deploys tried a move that failed. not_before: until when Muxxy starts no deploy by itself,
    None when it may now. by: when it moves the VM whatever runs, None when it waits for a quiet moment."""

    waits: str
    machine_type: str | None = None
    tries: int = 0
    not_before: datetime | None = None
    by: datetime | None = None


def standing(
    conn: psycopg.Connection,
    plan: sizing.Plan | None,
    runs: machine.Size | None,
    sizes: Sequence[sizing.Priced],
    rule: sizing.Rule,
    now: datetime,
) -> Standing:
    """Where the next move stands, from the plan, the switch and the open ask."""
    if plan is None or runs is None:
        return Standing("")
    if plan.later_machine_type:
        return Standing(DAYS, plan.later_machine_type)
    if plan.machine_type == runs.machine_type:
        most = sizing.bounds(rule, sizes, runs).most
        # With no largest size set, the top is the most any size in Machine prices holds, or what the VM holds when
        # that is more: a VM that holds the work is not short of a larger size.
        top = max(sizing.most_listed(sizes), runs.slots or 0) if most is None else most
        return Standing(LARGEST if plan.slots_with_spare > top else "")
    size = plan.machine_type
    if not rule.on:
        return Standing(OFF, size)
    if failed := _failed(conn, size):
        return Standing(FAILED, size, tries=failed.tries)
    asked = _open(conn, size)
    if asked and restart.under_way(conn, asked, now):
        return Standing(DEPLOY, size)
    after = _next_start(conn, asked)
    not_before = after if after and after > now else None
    if asked and not asked.when_quiet:
        return Standing(NEXT_DEPLOY, size, not_before=not_before, by=not_before)
    by = max(plan.grow_since + GROW_WAITS, not_before or now) if plan.grow_since else None
    return Standing(QUIET, size, not_before=not_before, by=by)


def _open(conn: psycopg.Connection, machine_type: str) -> restart.Ask | None:
    """Muxxy's own open ask for a machine type."""
    asked = restart.open_ask(conn)
    return asked if asked and asked.muxxys and asked.machine_type == machine_type else None


def _failed(conn: psycopg.Connection, machine_type: str) -> restart.Ask | None:
    """Muxxy's failed ask for a machine type, when nothing asked for that size after it."""
    asked = restart.newest_for(conn, machine_type)
    return asked if asked and asked.muxxys and asked.outcome == restart.FAILED else None


def _next_start(conn: psycopg.Connection, asked: restart.Ask | None) -> datetime | None:
    """When Muxxy may next start a deploy by itself: a day after its last, and after the last one for the open ask,
    whoever started that."""
    last = [at for at in (restart.self_started(conn), asked.deploy_at if asked else None) if at]
    return max(last) + ONE_START_IN if last else None


async def turn(events: Any, sized: asyncio.Future[Any] | None = None) -> sizing.Plan | None:
    """One turn of the pass: works out the plan and keeps it in place of the last, asks for the size picked when
    auto-scaling is on and it may, and sends `vm_size_planned` when the pick, the slots needed, the spare or what the
    move waits for changed. Returns the plan, None while no day of demand is recorded.

    sized: the planner's record of the VM's size as it starts (api.record_size). A turn waits for it, or the first one
    after a resize would read the size from before and move the VM again."""
    if sized is not None:
        await asyncio.wait({sized})
    plan, asked = await asyncio.to_thread(_decide, events, datetime.now(UTC))
    if asked:
        repo, why = await asyncio.to_thread(restart.own_repo)
        if repo:
            await restart.started(asked, repo)
        else:
            log.warning("auto-scaling could not start a deploy: %s", why, extra={"problem": "outside"})
            await asyncio.to_thread(restart.not_started, asked)
    return plan


def _decide(events: Any, now: datetime) -> tuple[sizing.Plan | None, restart.Ask | None]:
    """The plan, kept, and the ask to start a deploy for, None when none starts now."""
    with db.session(autocommit=True) as conn:
        with restart.deciding(conn):
            rule = sizing.rule()
            before = sizing.kept(conn)
            plan, runs, sizes = sizing.work_out(conn, now, rule)
            if plan is not None:
                plan = replace(plan, grow_since=_grow_since(plan, before, runs, sizes, rule))
            start = _ask(conn, plan, runs, rule, now)
            if plan is not None:
                plan = replace(plan, waits=standing(conn, plan, runs, sizes, rule, now).waits)
            sizing.keep(conn, plan)
    if plan is not None and (before is None or _decided(before) != _decided(plan)):
        events.emit(EVENT, _payload(plan, runs, sizes), actor="planner")
        log.info("the size the work's demand calls for is %s, for %s slots", plan.machine_type, plan.slots_needed)
    return plan, start


def _grow_since(
    plan: sizing.Plan,
    before: sizing.Plan | None,
    runs: machine.Size | None,
    sizes: Sequence[sizing.Priced],
    rule: sizing.Rule,
) -> datetime | None:
    """Since when the pick has called for a larger VM with auto-scaling on, None while it does not. Another larger
    size keeps the time: the work has waited since the first."""
    if not rule.on or plan.case(runs, sizes) != sizing.LARGER:
        return None
    return (before.grow_since if before else None) or plan.worked_out_at


def _ask(
    conn: psycopg.Connection,
    plan: sizing.Plan | None,
    runs: machine.Size | None,
    rule: sizing.Rule,
    now: datetime,
) -> restart.Ask | None:
    """Makes, changes or cancels Muxxy's own ask, as the pick and the switch call for. Returns the ask to start a
    deploy for now, marked as started, or None."""
    asked = restart.open_ask(conn)
    if asked and asked.muxxys and restart.fail_when_spent(conn, asked, now):
        asked = None
    wanted = plan.machine_type if rule.on and plan and runs and plan.machine_type != runs.machine_type else None
    if asked and asked.muxxys and asked.machine_type != wanted:
        restart.cancel(conn, now)
        asked = None
    if wanted is None or plan is None or _failed(conn, wanted):
        return None
    if asked and restart.under_way(conn, asked, now):
        return None
    # A person's ask from before auto-scaling was turned on is replaced once Muxxy asks.
    mine = asked if asked and asked.muxxys else None
    if plan.grow_since and now - plan.grow_since >= GROW_WAITS:
        mine = restart.any_moment(conn, mine) if mine else restart.ask(conn, wanted, restart.AUTO, now)
    elif mine is None or mine.when_quiet:
        if slots.held(conn):
            return None
        mine = mine or restart.ask(conn, wanted, restart.AUTO, now, when_quiet=True)
    after = _next_start(conn, mine)
    if after and now < after:
        return None
    return restart.mark_started(conn, mine, now, by_itself=True)


def _decided(plan: sizing.Plan) -> tuple[str, str | None, int, int, str]:
    """What a plan decides: one that differs only in the days it read, or in when it was worked out, is no change."""
    return plan.machine_type, plan.later_machine_type, plan.slots_needed, plan.spare_percent, plan.waits


def _payload(plan: sizing.Plan, runs: machine.Size | None, sizes: list[sizing.Priced]) -> dict[str, Any]:
    """The event of a plan. Its machine_type is the size the demand calls for, the smaller one while that waits."""
    picked = plan.later_machine_type or plan.machine_type
    return {
        "slots_needed": plan.slots_needed,
        "days": plan.days,
        "days_read": plan.days_read,
        "days_recorded": plan.days_recorded,
        "minutes": plan.minutes,
        "repeat_days": plan.repeat_days,
        "machine_type": picked,
        # None for the size the VM runs, when Machine prices does not list it and its record has no slots.
        "slots": next((size.slots for size in sizes if size.machine_type == picked), runs.slots if runs else None),
        "from_machine_type": runs.machine_type if runs else None,
        "from_slots": runs.slots if runs else None,
        "waits": plan.waits,
    }


@dataclass(frozen=True)
class _Now:
    """What auto-scaling reads: the switch and the sizes, the kept plan, the VM's size and where the move stands."""

    rule: sizing.Rule
    plan: sizing.Plan | None
    runs: machine.Size | None
    sizes: list[sizing.Priced]
    standing: Standing

    def named(self, machine_type: str) -> str:
        """A size as a sentence names it (machine.server_said), with its slots from Machine prices."""
        return machine.server_said(machine_type, {s.machine_type: s.slots for s in self.sizes}.get(machine_type))


def _read(conn: psycopg.Connection, now: datetime) -> _Now:
    rule, plan, sizes = sizing.rule(), sizing.kept(conn), sizing.priced()
    runs = sizing.with_slots(machine.last(conn), sizes)
    return _Now(rule, plan, runs, sizes, standing(conn, plan, runs, sizes, rule, now))


def served(conn: psycopg.Connection, now: datetime) -> dict[str, Any]:
    """Auto-scaling as the Scale and cost page shows it: its switch and sizes, the sizes the VM stays between, and
    where the next move stands."""
    found = _read(conn, now)
    stands = found.standing

    def said(at: datetime | None) -> str | None:
        return at.isoformat() if at else None

    return {
        "on": found.rule.on,
        "ceiling": found.rule.ceiling,
        "floor": found.rule.floor,
        "between": _between(found),
        "waits": stands.waits,
        "machine_type": stands.machine_type,
        "tries": stands.tries,
        "not_before": said(stands.not_before),
        "by": said(stands.by),
    }


def _between(found: _Now) -> dict[str, Any] | None:
    """The smallest and the largest size Muxxy may move the VM to (sizing.span), and the size it runs now, None when
    that is not known: each with its slots and what the VM alone costs per month, None for a part that is not known.
    None when no size may be picked. None too while a saved size that has left Machine prices stands for a VM whose
    own size the list lacks: Muxxy then keeps the VM as it is, at a size `span` cannot name."""
    ends = sizing.span(found.rule, found.sizes, found.runs)
    if ends is None:
        return None
    prices = {size.machine_type: size.usd_per_hour for size in found.sizes}
    left = any(name and name not in prices for name in (found.rule.ceiling, found.rule.floor))
    if left and (found.runs is None or found.runs.machine_type not in prices):
        return None

    def said(size: sizing.Priced | machine.Size) -> dict[str, Any]:
        price = prices.get(size.machine_type)
        return {
            "machine_type": size.machine_type,
            "slots": size.slots,
            "usd_per_month": None if price is None else round(float(scale.a_month(price)), 2),
        }

    smallest, largest = ends
    return {
        "smallest": said(smallest),
        "largest": said(largest),
        "now": said(found.runs) if found.runs else None,
    }


def needs(conn: psycopg.Connection, now: datetime) -> dict[str, Any]:
    """What auto-scaling asks of the sysadmins (planner/actions.py): `due`, another size the work calls for, with
    auto-scaling off (sizing.due); `sizes`, each saved size to pick again, with the field it is in; and `failed`, a
    move Muxxy could not make."""
    found = _read(conn, now)
    rule, plan, listed = found.rule, found.plan, {size.machine_type: size.slots for size in found.sizes}
    sizes: list[dict[str, Any]] = [
        {"field": field, "machine_type": name, "slots": None}
        for field, name in (("autoscale_ceiling", rule.ceiling), ("autoscale_floor", rule.floor))
        if name and name not in listed
    ]
    if plan and rule.ceiling in listed and plan.slots_with_spare > listed[rule.ceiling]:
        sizes.append(
            {
                "field": "autoscale_ceiling",
                "machine_type": rule.ceiling,
                "slots": listed[rule.ceiling],
                "slots_needed": plan.slots_needed,
                "spare_percent": plan.spare_percent,
                "slots_with_spare": plan.slots_with_spare,
                "repeat_days": plan.repeat_days,
            }
        )
    failed = found.standing if found.standing.waits == FAILED else None
    return {
        "due": None if rule.on else sizing.due(conn),
        "sizes": sizes,
        "failed": {
            "machine_type": failed.machine_type,
            "slots": listed.get(failed.machine_type or ""),
            "tries": failed.tries,
            "link": restart.deploys_url(restart.own_repo()[0]),
        }
        if failed
        else None,
    }


class SizeShown(BaseModel):
    """The machine type the button named, so a press never moves the VM to one picked since."""

    machine_type: str


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the routes above, which only whoever changes Scale and cost reaches (access_levels.SCALE, held by every
    service's app: auth.held_to_table). A deploy a person starts here does not count toward Muxxy's one in 24 hours."""

    async def act(change: Callable[[psycopg.Connection, datetime], restart.Ask]) -> dict[str, Any]:
        """Records what a person's press asks for, and starts its deploy when the change marked one."""
        repo = restart.known_repo()

        def record() -> restart.Ask:
            with db.session(autocommit=True) as conn, restart.deciding(conn):
                return change(conn, datetime.now(UTC))

        with Work.for_deployment("a sysadmin's move of the VM to the size Muxxy picked").run():
            asked = await asyncio.to_thread(record)
            why = await restart.started(asked, repo) if asked.deploy_at else ""
        return {"ask": asked.said(), "canceled": None, "started": bool(asked.deploy_at) and not why, "why": why}

    @app.post("/v1/costs/scale/move-now")
    async def move_now(body: SizeShown, who: str = Depends(operator)) -> dict:
        """Moves the VM to the size Muxxy picked without waiting for a quiet moment: its deploy waits for the
        sandboxes alive. Muxxy's ask is made first when it has made none."""

        def change(conn: psycopg.Connection, now: datetime) -> restart.Ask:
            found = _read(conn, now)
            stands = found.standing
            if stands.machine_type != body.machine_type or stands.waits not in (QUIET, NEXT_DEPLOY):
                raise errors.NotNow(
                    f"Muxxy is not waiting to move to {found.named(body.machine_type)} now.",
                    "Read Scale and cost again to see what it does next",
                )
            asked = _open(conn, body.machine_type)
            asked = (
                restart.any_moment(conn, asked) if asked else restart.ask(conn, body.machine_type, restart.AUTO, now)
            )
            return restart.mark_started(conn, asked, now)

        return await act(change)

    @app.post("/v1/costs/scale/try-again")
    async def try_again(body: SizeShown, who: str = Depends(operator)) -> dict:
        """Asks again for the size Muxxy could not move the VM to, on the terms of its first ask: it waits for a quiet
        moment unless a larger size has waited a day. A deploy starts now unless the ask waits. The planner then
        starts one at the first such moment, once a day has passed since its last."""

        def change(conn: psycopg.Connection, now: datetime) -> restart.Ask:
            found = _read(conn, now)
            if found.standing.waits != FAILED or found.standing.machine_type != body.machine_type:
                raise errors.NotNow(
                    f"Muxxy has no failed move to {found.named(body.machine_type)}.",
                    "Read Scale and cost again to see what it does next",
                )
            since = found.plan.grow_since if found.plan else None
            quiet = since is None or now - since < GROW_WAITS
            asked = restart.ask(conn, body.machine_type, restart.AUTO, now, when_quiet=quiet)
            return asked if quiet and slots.held(conn) else restart.mark_started(conn, asked, now)

        return await act(change)
