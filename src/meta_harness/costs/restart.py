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
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import code_hosts, db, errors
from meta_harness.costs import machine, scale
from meta_harness.work import Work

log = logging.getLogger(__name__)

MAX_TRIES = 3
WORKFLOW = "deploy.yml"
BRANCH = "main"
OPEN, DONE, FAILED, REPLACED, CANCELED = None, "done", "failed", "replaced", "canceled"
COLUMNS = "asked_at, machine_type, asked_by, tries, settled_at, outcome, when_quiet"


@dataclass(frozen=True)
class Ask:
    """A size an admin asked the VM to run at, and how far it got."""

    asked_at: datetime
    machine_type: str
    asked_by: str
    tries: int
    settled_at: datetime | None
    outcome: str | None
    # Whether a deploy applies it only when no sandbox is alive.
    when_quiet: bool = False

    def said(self) -> dict[str, Any]:
        return {
            "asked_at": self.asked_at.isoformat(),
            "machine_type": self.machine_type,
            "asked_by": self.asked_by,
            "tries": self.tries,
            "settled_at": self.settled_at.isoformat() if self.settled_at else None,
            "outcome": self.outcome,
        }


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
            return ""
        conn.execute("UPDATE costs.size_ask SET tries = tries + 1 WHERE asked_at = %s", (found.asked_at,))
    return found.machine_type


def _fail(conn: psycopg.Connection, found: Ask, now: datetime) -> None:
    conn.execute(
        "UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE asked_at = %s", (now, FAILED, found.asked_at)
    )
    log.error(
        "the VM did not move to the size an admin asked for in %s deploys: %s",
        found.tries,
        found.machine_type,
        extra={"problem": "outside"},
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
        log.info("the VM runs at %s, as an admin asked", runs)
    elif newest.outcome is OPEN and newest.tries >= MAX_TRIES:
        _fail(conn, newest, now)


async def start_deploy(repo: str, machine_type: str | None = None) -> None:
    """Starts a deploy of main in Muxxy's own repo, as the GitHub App. machine_type: the size it brings the VM to.
    None: the deploy reads the open ask from the VM (`for_deploy`).

    Raises:
        CodeHostError: GitHub would not start it. An open ask then waits for the next deploy.
    """
    await code_hosts.of().start_workflow(repo, WORKFLOW, BRANCH, {"machine_type": machine_type} if machine_type else {})


def deploys_url(repo: str) -> str:
    """Where the deploys of Muxxy's own repo are listed on GitHub; "" when the repo is not known."""
    return f"https://github.com/{repo}/actions/workflows/{WORKFLOW}" if repo else ""


def own_repo() -> tuple[str, str]:
    """Muxxy's own repo, which the deploy runs from, and why it is not known when it is not."""
    from meta_harness.health import settings as health

    return health.own_repo(None)


class RestartAsk(BaseModel):
    """The machine type an admin asks the VM to run at."""

    machine_type: str


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds POST /v1/costs/scale/restart, which only whoever changes Scale and cost reaches (access_levels.SCALE,
    held by every service's app: auth.held_to_table)."""

    @app.post("/v1/costs/scale/restart")
    async def restart(body: RestartAsk, who: str = Depends(operator)) -> dict:
        """Asks the VM to run at a machine type from the price list, and starts a deploy that brings it there.
        Asking for the size the VM runs cancels an open ask. Only a sysadmin may, since it stops Muxxy while the VM
        changes size and changes what it costs."""
        name = body.machine_type.strip()
        if name not in {m["machine_type"] for m in scale.machines()}:
            raise errors.YoursToFix(
                f"{name or 'That'} is not in the machine price list.",
                "Pick a size on the Scale and cost page, or add it in Configuration, Machine prices",
            )
        repo, why = own_repo()
        if not repo:
            raise errors.SettingError(why)
        with Work.for_deployment("an admin's restart of the VM at a new size").run():
            now = datetime.now(UTC)

            def record() -> tuple[Ask | None, Ask | None]:
                """The new ask, or none and the open ask it canceled when the VM runs the size asked for."""
                with db.session(autocommit=True) as conn:
                    runs = machine.last(conn)
                    if runs and runs.machine_type == name:
                        return None, cancel(conn, now)
                    return ask(conn, name, who, now), None

            asked, canceled = await asyncio.to_thread(record)
            if asked is None:
                return {"ask": None, "canceled": canceled.said() if canceled else None, "started": False, "why": ""}
            try:
                await start_deploy(repo, name)
            except code_hosts.CodeHostError as err:
                log.warning("could not start a deploy for a new size: %s", err, extra={"problem": "outside"})
                return {"ask": asked.said(), "canceled": None, "started": False, "why": str(err)}
        return {"ask": asked.said(), "canceled": None, "started": True, "why": ""}
