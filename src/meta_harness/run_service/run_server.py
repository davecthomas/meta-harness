"""Which server a run's task sandbox is on, for every step that acts on one.

A step has the run's id and no more: a message to its agent comes hours after the sandbox started, from another
activity. Each asks here (`of`), so the answer is found in one way and no other service is asked. The Lease step writes
it down (`keep`) before anything of the run goes to that server.

It is kept in `run_service.run_server`, which only this file names. A run on the main server has no row there. A
deployment with no MH_SERVERS_KEY has only the main server, so nothing is read or written for it. Neither is anything for
base checks: their commands run in a sandbox on the main server alone (sandbox.run_in), whatever the scheduler answers.

When the store cannot be read, the answer is what this process last knew of the run, else the main server: a run there
needs no store to go on, and most runs are there. A step that would lose a run's work by taking it to be here asks with
`must_know`, and is tried again.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace

from meta_harness import clients, db
from meta_harness.run_service import sandbox
from meta_harness.run_service.shared import is_base_checks

log = logging.getLogger("meta_harness.run_service")


class ServerUnknown(sandbox.SandboxError):
    """The run service's store could not keep which server a run goes to, or could not say it to a step that must know.
    An activity that ends with this ends as one whose sandbox did not start: the run is taken up again."""

    activity_type = "SandboxUnavailable"


@dataclass(frozen=True)
class _Placed:
    """A run on an added server. started: whether its sandbox has answered there."""

    server: sandbox.Server
    started: bool


# What this process last read or wrote, by run id, for when the store cannot be read. None: the main server. The oldest
# go first.
_LAST_KNOWN: dict[str, _Placed | None] = {}
_LAST_KNOWN_MAX = 10_000


async def of(run_id: str, *, must_know: bool = False) -> sandbox.Server | None:
    """The server the run's sandbox is on, or is to start on. None: the main server, this one, as for all base checks.

    must_know: for a step that brings the run's files back. Taking a run on another server to be here would leave what
    it changed there, where it is removed.

    Raises:
        ServerUnknown: With must_know, the store could not be read and this process has not met the run.
    """
    if not clients.has_servers_key() or is_base_checks(run_id):
        return None
    placed = await _placed(run_id, must_know)
    return placed.server if placed else None


async def started(run_id: str) -> bool:
    """Whether the run's sandbox has answered on the added server the run is on, so that its work may be there."""
    placed = await _placed(run_id)
    return placed is not None and placed.started


async def _placed(run_id: str, must_know: bool = False) -> _Placed | None:
    try:
        placed = await asyncio.to_thread(_read, run_id)
    except Exception as err:  # noqa: BLE001 - the statement is fixed and tested, so what fails is the database
        if must_know and run_id not in _LAST_KNOWN:
            raise ServerUnknown(
                f"Muxxy could not read which server run {run_id} is on: {err}.", "Muxxy tries again by itself."
            ) from err
        known = _LAST_KNOWN.get(run_id)
        log.warning(
            "could not read which server run %s is on, so Muxxy takes it to be on %s: %s",
            run_id,
            known.server.name if known else "the main server",
            err,
            extra={"problem": "outside"},
        )
        return known
    _know(run_id, placed)
    return placed


async def keep(run_id: str, server: sandbox.Server | None) -> None:
    """Writes down the server the run's sandbox is to start on, before anything of the run goes there. A run that goes
    to the main server has nothing to write down but that it left another, so a store that does not answer stops it only
    when this process knows that it did.

    Raises:
        ServerUnknown: It could not be written. The sandbox must not start then: a cleanup would look for it on the
            wrong server.
    """
    if is_base_checks(run_id) or (server is None and not clients.has_servers_key()):
        return
    try:
        placed = await asyncio.to_thread(_write, run_id, server)
    except Exception as err:  # noqa: BLE001 - the statement is fixed and tested, so what fails is the database
        if server is None and _LAST_KNOWN.get(run_id) is None:
            log.warning(
                "could not write down that run %s goes to the main server, where it starts all the same: %s",
                run_id,
                err,
                extra={"problem": "outside"},
            )
            return
        raise ServerUnknown(
            f"Muxxy could not write down which server run {run_id} goes to: {err}.", "Muxxy tries again by itself."
        ) from err
    _know(run_id, placed)


async def mark_started(run_id: str) -> None:
    """Writes down that the run's sandbox answered on its added server. From here on the run leaves that server only once
    the server is lost. A store that does not answer ends no run whose sandbox works: this process knows it then."""
    if known := _LAST_KNOWN.get(run_id):
        _know(run_id, replace(known, started=True))
    try:
        await asyncio.to_thread(_write_started, run_id)
    except Exception as err:  # noqa: BLE001 - the statement is fixed and tested, so what fails is the database
        log.warning(
            "could not write down that the task sandbox of run %s started: %s",
            run_id,
            err,
            extra={"problem": "outside"},
        )


async def sandboxes(run_id: str, *, must_know: bool = False) -> sandbox.Sandboxes:
    """The sandboxes on that server, the run's own among them (sandbox.at). must_know, and what it raises: as `of`."""
    return sandbox.at(await of(run_id, must_know=must_know))


def _know(run_id: str, placed: _Placed | None) -> None:
    _LAST_KNOWN[run_id] = placed
    while len(_LAST_KNOWN) > _LAST_KNOWN_MAX:
        del _LAST_KNOWN[next(iter(_LAST_KNOWN))]


def _read(run_id: str) -> _Placed | None:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT server, server_address, started_at IS NOT NULL FROM run_service.run_server WHERE run_id = %s",
            (run_id,),
        ).fetchone()
    return _Placed(sandbox.Server(row[0], row[1]), row[2]) if row else None


def _write(run_id: str, server: sandbox.Server | None) -> _Placed | None:
    """Writes the run's row, or takes it away for the main server. A run that stays on its server keeps that it started
    there."""
    with db.session(autocommit=True) as conn:
        if server is None:
            conn.execute("DELETE FROM run_service.run_server WHERE run_id = %s", (run_id,))
            return None
        row = conn.execute(
            "INSERT INTO run_service.run_server AS kept (run_id, server, server_address) VALUES (%s, %s, %s) "
            "ON CONFLICT (run_id) DO UPDATE SET server = EXCLUDED.server, server_address = EXCLUDED.server_address, "
            "placed_at = now(), started_at = CASE WHEN (kept.server, kept.server_address) = "
            "(EXCLUDED.server, EXCLUDED.server_address) THEN kept.started_at END "
            "RETURNING started_at IS NOT NULL",
            (run_id, server.name, server.address),
        ).fetchone()
    return _Placed(server, bool(row and row[0]))


def _write_started(run_id: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.run_server SET started_at = coalesce(started_at, now()) WHERE run_id = %s", (run_id,)
        )
