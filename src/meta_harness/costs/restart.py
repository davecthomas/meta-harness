"""The Scale and cost page's Restart button: an admin asks the VM to run at another machine type, and a deploy
brings it there (docs/technical-design.md, Scale and cost).

    POST /v1/costs/scale/restart   ask the VM to run at a machine type, and start a deploy (admins)

The ask is kept here, so it outlives the deploy started for it: GitHub cancels a waiting deploy when a newer one
queues. Before it plans the VM, each deploy asks the VM for the open ask (`mh deploy size`, deploy/vm/size.sh),
which counts a try. The deploy started for the ask is also given its machine type, so it applies it even when the VM
cannot be asked. The planner settles the ask as it starts: done on the asked size, failed once MAX_TRIES deploys have
tried it and the VM runs another.

An ask that waits for a quiet moment (`when_quiet`) is applied only by a deploy that finds no sandbox alive. Any other
deploy leaves it open and counts no try.

Muxxy asks too, with auto-scaling on (autoscale.py), as `AUTO`. The button turns auto-scaling off, so the size a
person chose stays.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import code_hosts, db, errors
from meta_harness.config import advanced, store as config
from meta_harness.costs import machine, scale
from meta_harness.scheduler import drain
from meta_harness.work import Work

log = logging.getLogger(__name__)

MAX_TRIES = 3
WORKFLOW = "deploy.yml"
BRANCH = "main"
OPEN, DONE, FAILED, REPLACED, CANCELED = None, "done", "failed", "replaced", "canceled"
COLUMNS = "asked_at, machine_type, asked_by, tries, settled_at, outcome, when_quiet, deploy_at"
# Who asked, for an ask Muxxy made by itself.
AUTO = machine.AUTO
# The longest a deploy runs, as deploy.yml's `timeout-minutes` ends it: one started before that is over.
DEPLOY_MOST = timedelta(minutes=320)
TURNED_OFF = "a person chose the server's size on Scale and cost"


@dataclass(frozen=True)
class Ask:
    """A size an admin, or Muxxy, asked the VM to run at, and how far it got."""

    asked_at: datetime
    machine_type: str
    asked_by: str
    tries: int
    settled_at: datetime | None
    outcome: str | None
    # Whether a deploy applies it only when no sandbox is alive.
    when_quiet: bool = False
    # When the newest deploy for it was started, or took it. None once one that could not apply it left it.
    deploy_at: datetime | None = None

    @property
    def muxxys(self) -> bool:
        """Whether Muxxy asked by itself."""
        return self.asked_by == AUTO

    def said(self) -> dict[str, Any]:
        return {
            "asked_at": self.asked_at.isoformat(),
            "machine_type": self.machine_type,
            "asked_by": self.asked_by,
            "tries": self.tries,
            "settled_at": self.settled_at.isoformat() if self.settled_at else None,
            "outcome": self.outcome,
            "when_quiet": self.when_quiet,
        }


@contextmanager
def deciding(conn: psycopg.Connection) -> Iterator[None]:
    """One decision about the VM's size at a time: the planner's pass (autoscale.py) and each person's button read
    the open ask and the auto-scaling switch, then change them, in here."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('costs.size_ask'))")
        yield


def _ask(row: Any) -> Ask | None:
    return Ask(*row) if row else None


def open_ask(conn: psycopg.Connection) -> Ask | None:
    """The ask a deploy applies: the newest one not yet settled."""
    return _ask(
        conn.execute(
            f"SELECT {COLUMNS} FROM costs.size_ask WHERE settled_at IS NULL ORDER BY asked_at DESC LIMIT 1"
        ).fetchone()
    )


def latest(conn: psycopg.Connection, since: datetime) -> Ask | None:
    """The newest ask made at or after a time, settled or not, for the page to say how it went."""
    return _ask(
        conn.execute(
            f"SELECT {COLUMNS} FROM costs.size_ask WHERE asked_at >= %s ORDER BY asked_at DESC LIMIT 1", (since,)
        ).fetchone()
    )


def ask(conn: psycopg.Connection, machine_type: str, by: str, now: datetime, when_quiet: bool = False) -> Ask:
    """Records an ask for a machine type, which replaces any open one. when_quiet: a deploy applies it only when no
    sandbox is alive. Otherwise the deploy that applies it waits for the sandboxes alive."""
    with conn.transaction():
        conn.execute(
            "UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE settled_at IS NULL", (now, REPLACED)
        )
        conn.execute(
            "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by, when_quiet) VALUES (%s, %s, %s, %s)",
            (now, machine_type, by, when_quiet),
        )
    return Ask(now, machine_type, by, 0, None, OPEN, when_quiet)


def cancel(conn: psycopg.Connection, now: datetime) -> Ask | None:
    """Settles the open ask as canceled, when an admin asks for the size the VM runs. Returns it, or None."""
    found = open_ask(conn)
    if found:
        conn.execute(
            "UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE asked_at = %s",
            (now, CANCELED, found.asked_at),
        )
    return found


def newest_for(conn: psycopg.Connection, machine_type: str) -> Ask | None:
    """The newest ask for a machine type, settled or not, whoever asked."""
    return _ask(
        conn.execute(
            f"SELECT {COLUMNS} FROM costs.size_ask WHERE machine_type = %s ORDER BY asked_at DESC LIMIT 1",
            (machine_type,),
        ).fetchone()
    )


def any_moment(conn: psycopg.Connection, found: Ask) -> Ask:
    """The ask, which no longer waits for a quiet moment: the next deploy applies it, and waits for the sandboxes
    alive."""
    conn.execute("UPDATE costs.size_ask SET when_quiet = false WHERE asked_at = %s", (found.asked_at,))
    return replace(found, when_quiet=False)


def mark_started(conn: psycopg.Connection, found: Ask, now: datetime, by_itself: bool = False) -> Ask:
    """Records that a deploy is started for an ask, before it is. by_itself: Muxxy starts it with no person's press,
    which counts toward its one in 24 hours whether or not GitHub starts it."""
    conn.execute(
        "UPDATE costs.size_ask SET deploy_at = %(now)s, "
        "self_started_at = CASE WHEN %(by_itself)s THEN %(now)s ELSE self_started_at END WHERE asked_at = %(asked_at)s",
        {"now": now, "by_itself": by_itself, "asked_at": found.asked_at},
    )
    return replace(found, deploy_at=now)


def self_started(conn: psycopg.Connection) -> datetime | None:
    """When Muxxy last started a deploy by itself, for any ask; None before the first."""
    row = conn.execute("SELECT max(self_started_at) FROM costs.size_ask").fetchone()
    return row[0] if row else None


def under_way(conn: psycopg.Connection, found: Ask, now: datetime) -> bool:
    """Whether a deploy started for an ask, or one that took it, may still move the VM. It is over once its drain has
    ended, and past the longest a deploy runs."""
    if found.deploy_at is None or now - found.deploy_at >= DEPLOY_MOST:
        return False
    return not drain.ended_since(conn, found.deploy_at)


def for_deploy(conn: psycopg.Connection, now: datetime, quiet: Callable[[], bool] | None = None) -> str:
    """The machine type a deploy brings the VM to: the open ask's, counted as one of its tries. "" when no ask is
    open, or when the open one has had its tries, which fails it. Also "" for an ask that waits for a quiet moment
    when this is not one, which counts no try. quiet: whether it is one, asked only for such an ask; it also keeps any
    sandbox from starting until the VM has moved (scheduler/drain.py). None: the deploy cannot tell, so it is not."""
    with conn.transaction():
        found = _ask(
            conn.execute(
                f"SELECT {COLUMNS} FROM costs.size_ask WHERE settled_at IS NULL "
                "ORDER BY asked_at DESC LIMIT 1 FOR UPDATE"
            ).fetchone()
        )
        if found is None:
            return ""
        if found.tries >= MAX_TRIES:
            _fail(conn, found, now)
            return ""
        if found.when_quiet and not (quiet and quiet()):
            conn.execute("UPDATE costs.size_ask SET deploy_at = NULL WHERE asked_at = %s", (found.asked_at,))
            return ""
        conn.execute(
            "UPDATE costs.size_ask SET tries = tries + 1, deploy_at = %s WHERE asked_at = %s", (now, found.asked_at)
        )
    return found.machine_type


def fail_when_spent(conn: psycopg.Connection, found: Ask, now: datetime) -> bool:
    """Fails an open ask whose every try is spent, once the last deploy that took it is over. True when it did."""
    if found.tries < MAX_TRIES or under_way(conn, found, now):
        return False
    _fail(conn, found, now)
    return True


def _fail(conn: psycopg.Connection, found: Ask, now: datetime) -> None:
    conn.execute(
        "UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE asked_at = %s", (now, FAILED, found.asked_at)
    )
    if found.muxxys:
        log.error(
            "auto-scaling could not move the VM to %s in %s deploys",
            found.machine_type,
            found.tries,
            extra={"problem": "outside"},
        )
        return
    log.error(
        "the VM did not move to the size an admin asked for in %s deploys: %s",
        found.tries,
        found.machine_type,
        extra={"problem": "outside"},
    )


def brought(conn: psycopg.Connection, runs: str, now: datetime) -> Ask | None:
    """The ask whose deploy brought the VM to the machine type it runs on, for the planner as it starts there: the
    newest ask for that machine type that no earlier start marked done, among those a deploy was started for, or took,
    so lately that the deploy may be the one that moved the VM (`deploy_at`, DEPLOY_MOST). An ask canceled, replaced
    or failed after a deploy took it counts, since that deploy moves the VM all the same. An ask no deploy took does
    not: a size a person gives a deploy by hand is nobody's ask. None when no ask did. `settle` marks the newest ask
    done, so this is read before it."""
    return _ask(
        conn.execute(
            f"SELECT {COLUMNS} FROM costs.size_ask WHERE machine_type = %s AND outcome IS DISTINCT FROM %s "
            "AND deploy_at > %s ORDER BY asked_at DESC LIMIT 1",
            (runs, DONE, now - DEPLOY_MOST),
        ).fetchone()
    )


def settle(conn: psycopg.Connection, runs: str, now: datetime) -> None:
    """Settles the newest ask as the planner starts on a machine type: done when it is the asked one, even after
    a deploy failed it; failed when it is another and every try is spent."""
    newest = latest(conn, datetime.min.replace(tzinfo=UTC))
    if newest is None or newest.outcome not in (OPEN, FAILED):
        return
    if newest.machine_type == runs:
        conn.execute(
            "UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE asked_at = %s", (now, DONE, newest.asked_at)
        )
        log.info("the VM runs at %s, as %s asked", runs, newest.asked_by if newest.muxxys else "an admin")
    elif newest.outcome is OPEN and newest.tries >= MAX_TRIES:
        _fail(conn, newest, now)


async def start_deploy(repo: str, machine_type: str | None = None) -> None:
    """Starts a deploy of main in Muxxy's own repo, as the GitHub App. machine_type: the size it brings the VM to.
    None: the deploy reads the open ask from the VM (`for_deploy`).

    Raises:
        CodeHostError: GitHub would not start it. An open ask then waits for the next deploy.
    """
    await code_hosts.of().start_workflow(repo, WORKFLOW, BRANCH, {"machine_type": machine_type} if machine_type else {})


async def started(found: Ask, repo: str, machine_type: str | None = None) -> str:
    """Starts a deploy for an ask marked as started (mark_started). Returns "", or why GitHub would not start it: the
    ask then waits for the next deploy."""
    try:
        await start_deploy(repo, machine_type)
    except code_hosts.CodeHostError as err:
        log.warning("could not start a deploy for a new size: %s", err, extra={"problem": "outside"})
        await asyncio.to_thread(not_started, found)
        return str(err)
    return ""


def not_started(found: Ask) -> None:
    """Records that no deploy began for an ask marked as started."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE costs.size_ask SET deploy_at = NULL WHERE asked_at = %s AND deploy_at = %s",
            (found.asked_at, found.deploy_at),
        )


def deploys_url(repo: str) -> str:
    """Where the deploys of Muxxy's own repo are listed on GitHub; "" when the repo is not known."""
    return f"https://github.com/{repo}/actions/workflows/{WORKFLOW}" if repo else ""


def own_repo() -> tuple[str, str]:
    """Muxxy's own repo, which the deploy runs from, and why it is not known when it is not."""
    from meta_harness.health import settings as health

    return health.own_repo(None)


def known_repo() -> str:
    """Muxxy's own repo, for a button that starts a deploy of it.

    Raises:
        SettingError: It is not known, so no deploy can start.
    """
    repo, why = own_repo()
    if not repo:
        raise errors.SettingError(why)
    return repo


class RestartAsk(BaseModel):
    """The machine type an admin asks the VM to run at."""

    machine_type: str


def register(app: FastAPI, operator: Callable[..., str], events: Any) -> None:
    """Adds POST /v1/costs/scale/restart, which only whoever changes Scale and cost reaches (access_levels.SCALE,
    held by every service's app: auth.held_to_table). events: the event client, told when auto-scaling goes off."""

    @app.post("/v1/costs/scale/restart")
    async def restart(body: RestartAsk, who: str = Depends(operator)) -> dict:
        """Asks the VM to run at a machine type from the price list, and starts a deploy that brings it there.
        Asking for the size the VM runs cancels an open ask. Either turns auto-scaling off, or Muxxy would move the
        VM from the size chosen. Only a sysadmin may, since it stops Muxxy while the VM changes size and changes what
        it costs."""
        name = body.machine_type.strip()
        if name not in {m["machine_type"] for m in scale.machines()}:
            raise errors.YoursToFix(
                f"{name or 'That'} is not in the machine price list.",
                "Pick a size on the Scale and cost page, or add it in Configuration, Machine prices",
            )
        repo = known_repo()
        with Work.for_deployment("an admin's restart of the VM at a new size").run():
            now = datetime.now(UTC)

            def record() -> tuple[Ask | None, Ask | None]:
                """The new ask, or none and the open ask it canceled when the VM runs the size asked for."""
                with db.session(autocommit=True) as conn:
                    with deciding(conn):
                        off = advanced.turn_off_autoscale(conn, who, TURNED_OFF)
                        runs = machine.last(conn)
                        if runs and runs.machine_type == name:
                            asked, canceled = None, cancel(conn, now)
                        else:
                            asked, canceled = mark_started(conn, ask(conn, name, who, now), now), None
                if off:
                    config.announce(events, off, who)
                return asked, canceled

            asked, canceled = await asyncio.to_thread(record)
            if asked is None:
                return {"ask": None, "canceled": canceled.said() if canceled else None, "started": False, "why": ""}
            why = await started(asked, repo, name)
        return {"ask": asked.said(), "canceled": None, "started": not why, "why": why}
