"""The buttons of Scale and cost that add and remove a server for task sandboxes (docs/technical-design.md, Scale and
cost).

    POST /v1/costs/scale/servers   {"add": 1}                  add that many servers
                                   {"remove": "mh-server-1"}   remove one: it gets no new run, and goes once it holds none
                                   {"keep": "mh-server-2"}     keep one that was to go
                                   {"now": true}               start the deploy for what is asked for, or ask again for
                                                               what its deploys could not do
                                   {"limit": 900}              set the most to spend on added servers per month
                                   {"raise_to": 900}           raise it to at least that, and never lower it

Each records an ask (restart.ask_servers), which holds it to the limit, and starts a deploy for it: at once, or when the
server to be removed holds no run, which the planner's pass sees (autoscale.py). Add, remove and keep turn auto-scaling
off, or Muxxy would undo what the person chose. A deploy a person starts does not count toward Muxxy's one in 24 hours.
"""

from __future__ import annotations

from meta_harness import spoken
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import clients, db, display, errors, passes
from meta_harness.config import advanced
from meta_harness.config import store as config
from meta_harness.costs import added, autoscale, fleet as fleets, restart
from meta_harness.costs.fleet import Fleet
from meta_harness.run_service.shared import server_said
from meta_harness.scheduler import servers
from meta_harness.work import Work

log = logging.getLogger("meta_harness.costs")

READ_AGAIN = "Read Scale and cost again to see what it does next."


class ServersIn(BaseModel):
    """What a button asks for: one of these."""

    model_config = ConfigDict(extra="forbid")

    add: int | None = Field(default=None, ge=1, le=100)
    remove: str | None = None
    keep: str | None = None
    now: Literal[True] | None = None
    limit: int | None = Field(default=None, ge=0)
    raise_to: int | None = Field(default=None, ge=0)


def register(app: FastAPI, operator: Callable[..., str], events: Any) -> None:
    """Adds the route above, which only whoever changes Scale and cost reaches (access_levels.SCALE, held by every
    service's app: auth.held_to_table). events: the event client, told when a setting changes."""

    @app.post(
        "/v1/costs/scale/servers",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It adds or removes servers and sets the limit, and a sysadmin does that on the Scale page after seeing its cost."
            )
        ),
    )
    async def change_servers(body: ServersIn, who: str = Depends(operator)) -> dict:
        """Adds, removes or keeps a server, starts the deploy for what is asked for, or sets or raises the limit. Answers
        whether a deploy started, and why GitHub would not start it when it would not."""
        if sum(getattr(body, name) is not None for name in ServersIn.model_fields) != 1:
            raise errors.YoursToFix(
                "Say one thing to do with the servers.",
                "Send add, remove, keep, now, limit or raise_to, and nothing else.",
            )
        with Work.for_deployment("a sysadmin's change of the servers").run():
            asked, why = None, ""
            if (limit := body.raise_to if body.limit is None else body.limit) is not None:
                await asyncio.to_thread(_set_limit, limit, who, events, body.raise_to is not None)
            else:
                repo = restart.known_repo()
                if asked := await asyncio.to_thread(_change, body, who, events):
                    why = await restart.started(asked, repo)
            # The pass acts on the change now, and tells every open page of it.
            await passes.part(autoscale.NAME, lambda: autoscale.turn(events))
        return {"started": asked is not None and not why, "why": why}


def _set_limit(limit: int, who: str, events: Any, raises: bool) -> None:
    """Saves the limit. The turn of the pass after it asks for what it then holds. raises: only a limit below this one
    changes. The button is pressed on a page that may be older than another sysadmin's higher limit, and a lower limit
    removes servers.

    Raises:
        YoursToFix: The limit is outside what a sysadmin may set.
    """
    setting = advanced.SETTINGS[added.SETTING]
    if advanced.problems(setting, limit, {}):
        most = display.money_whole(setting.most({}) or 0)
        raise errors.YoursToFix(f"{setting.label} goes up to {most}.", f"Give an amount from $0 to {most}.")
    with db.session(autocommit=True) as conn, restart.deciding(conn):
        now = added.budget().limit
        if raises and (now is None or now >= limit):
            return
        saved = advanced.put(conn, {added.SETTING: limit}, who, "a person changed the limit on Scale and cost")
    if saved:
        config.announce(events, saved, who)


def _change(body: ServersIn, who: str, events: Any) -> restart.Ask | None:
    """Records what the person asks for. Returns the ask to start a deploy for now, None when none starts."""
    with db.session(autocommit=True) as conn:
        with restart.deciding(conn):
            now = datetime.now(UTC)
            found = fleets.read(conn, now)
            if found is None or not clients.has_servers_key():
                raise errors.SettingError(
                    "This deployment has no servers for task sandboxes beside the main one.",
                    "Deploy Muxxy to Google Cloud with deploy/README.md. A deploy makes the key they need.",
                )
            if body.now:
                return _start_now(conn, found, who)
            wanted = _wanted(found, body)
            # The ask is held to the limit too, and this holds what no ask is made for: a server that is kept.
            added.check(found.budget, wanted, found.there)
            off = advanced.turn_off_autoscale(conn, who, restart.TURNED_OFF)
            if wanted == found.standing:
                if found.asked:
                    restart.cancel(conn, found.asked, now)
                start = None
            else:
                start = _asked(conn, found, wanted, who)
        if off:
            config.announce(events, off, who)
        return start


def _asked(conn: psycopg.Connection, found: Fleet, wanted: dict[str, str], who: str) -> restart.Ask | None:
    """Records the ask of a person's. Returns it, marked as started, once a deploy may take it: when a server it removes
    still holds a run, the planner's pass starts that deploy as soon as it holds none."""
    asked = restart.ask_servers(conn, wanted, who, found.now, when_quiet=True)
    return restart.mark_started(conn, asked, found.now) if servers.emptied(conn) else None


def _wanted(found: Fleet, body: ServersIn) -> dict[str, str]:
    """The added servers there should be once this is done, from the ones asked for, or the ones there are."""
    there = found.asked.wanted if found.asked else found.standing
    if body.add:
        return _with_more(found, there, body.add)
    if body.remove:
        if body.remove not in there:
            raise errors.NotNow(f"{server_said(body.remove)} is not a server to remove.", READ_AGAIN)
        left = {name: kind for name, kind in there.items() if name != body.remove}
        return found.replacing(found.within_limit(left), found.names(left))
    name = body.keep or ""
    if name not in found.there or name in there:
        raise errors.NotNow(f"{server_said(name)} is not a server Muxxy is removing.", READ_AGAIN)
    if name in found.going:
        raise errors.NotNow(
            f"A deploy is removing {server_said(name)} now.", "Add a server on Scale and cost once it is gone."
        )
    # It keeps its place, so nothing comes in it.
    return {**{one: kind for one, kind in there.items() if one in found.there}, name: found.standing[name]}


def _with_more(found: Fleet, there: dict[str, str], count: int) -> dict[str, str]:
    """These servers and so many more. A server that was to go, and that no deploy is removing, is kept before a new one
    is made.

    Raises:
        SettingError: Machine prices has no machine type for a new server.
    """
    kept = [name for name in found.standing if name not in there and not found.is_broken(name)][:count]
    wanted = {**there, **{name: found.standing[name] for name in kept}}
    names, kind = found.names(wanted), found.budget.kind
    if count > len(kept) and kind is None:
        err = errors.SettingError(
            f"No machine type in Machine prices holds 1 to {added.MOST_ROOM} task sandboxes.",
            "Add one in Configuration, Machine prices.",
        )
        err.fix_at = "config:machine_prices"
        raise err
    for _ in range(count - len(kept)):
        if kind:
            wanted[names.new(kind.machine_type)] = kind.machine_type
    return found.replacing(wanted, names)


def _start_now(conn: psycopg.Connection, found: Fleet, who: str) -> restart.Ask | None:
    """The open ask, for a deploy that starts now. With none open, the one that failed is made again, with a new number
    for each server that never got ready."""
    if found.asked:
        if found.under_way:
            raise errors.NotNow("A deploy for this is running.", READ_AGAIN)
        if not servers.emptied(conn):
            raise errors.NotNow("A server Muxxy is removing still runs tasks.", "It goes once they finish.")
        return restart.mark_started(conn, found.asked, found.now)
    failed = found.failed
    if failed is None or not autoscale.failure_told(conn, found):
        raise errors.NotNow("Muxxy waits for no deploy now.", READ_AGAIN)
    names = found.names({})
    used = set(servers.names_used(conn))
    wanted = {
        name if name in found.recorded or name not in used else names.new(kind): kind
        for name, kind in failed.wanted.items()
    }
    return _asked(conn, found, wanted, who)
