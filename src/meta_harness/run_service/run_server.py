"""Which server a run's task sandbox is on, for every step that acts on one.

A step has the run's id and no more: a message to its agent comes hours after the sandbox started, from another
activity. Each asks here (`of`), so the answer is found in one way and no other service is asked. The Lease step writes
it down (`keep`) before anything of the run goes to that server.

It is kept in the run's `run_cost` row. A run on the main server has none written there. A deployment with no
MH_SERVERS_KEY has only the main server, so nothing is read or written for it. Neither is anything for base checks: their
commands run in a sandbox on the main server alone (sandbox.run_in), whatever the scheduler answers.
"""

from __future__ import annotations

import asyncio
import logging

from meta_harness import clients, db
from meta_harness.run_service import sandbox
from meta_harness.run_service.shared import is_base_checks

log = logging.getLogger("meta_harness.run_service")


class ServerUnknown(sandbox.SandboxError):
    """The run service's store could not say, or keep, which server a run is on. An activity that ends with this ends
    as one whose sandbox did not start: the run is taken up again."""

    activity_type = "SandboxUnavailable"


# What this process last read or wrote, by run id, for when the store cannot be read: a sandbox whose server nobody can
# tell is left running. The oldest go first.
_LAST_KNOWN: dict[str, sandbox.Server | None] = {}
_LAST_KNOWN_MAX = 10_000


async def of(run_id: str) -> sandbox.Server | None:
    """The server the run's sandbox is on, or is to start on. None: the main server, this one, as for all base checks.

    Raises:
        ServerUnknown: The run service's store could not be read, and this process does not know the run.
    """
    if not clients.has_servers_key() or is_base_checks(run_id):
        return None
    try:
        server = await asyncio.to_thread(_read, run_id)
    except Exception as err:  # noqa: BLE001 - the statement is fixed and tested, so what fails is the database
        if run_id not in _LAST_KNOWN:
            raise ServerUnknown(
                f"Muxxy could not read which server run {run_id} is on: {err}.", "Muxxy tries again by itself."
            ) from err
        log.warning(
            "could not read which server run %s is on, so the last one known is used: %s",
            run_id,
            err,
            extra={"problem": "outside"},
        )
        return _LAST_KNOWN[run_id]
    _know(run_id, server)
    return server


async def keep(run_id: str, server: sandbox.Server | None) -> None:
    """Writes down the server the run's sandbox is to start on, before anything of the run goes there.

    Raises:
        ServerUnknown: It could not be written. The sandbox must not start then: a cleanup would look for it on the
            wrong server.
    """
    if is_base_checks(run_id) or (server is None and not clients.has_servers_key()):
        return
    try:
        await asyncio.to_thread(_write, run_id, server)
    except Exception as err:  # noqa: BLE001 - the statement is fixed and tested, so what fails is the database
        raise ServerUnknown(
            f"Muxxy could not write down which server run {run_id} goes to: {err}.", "Muxxy tries again by itself."
        ) from err
    _know(run_id, server)


async def sandboxes(run_id: str) -> sandbox.Sandboxes:
    """The sandboxes on that server, the run's own among them (sandbox.at).

    Raises:
        ServerUnknown: As `of`.
    """
    return sandbox.at(await of(run_id))


def _know(run_id: str, server: sandbox.Server | None) -> None:
    _LAST_KNOWN[run_id] = server
    while len(_LAST_KNOWN) > _LAST_KNOWN_MAX:
        del _LAST_KNOWN[next(iter(_LAST_KNOWN))]


def _read(run_id: str) -> sandbox.Server | None:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT server, server_address FROM run_service.run_cost WHERE run_id = %s AND server IS NOT NULL",
            (run_id,),
        ).fetchone()
    return sandbox.Server(row[0], row[1] or "") if row else None


def _write(run_id: str, server: sandbox.Server | None) -> None:
    with db.session(autocommit=True) as conn:
        if server is None:
            # A run on the main server gets no row for it, only takes away the server it was moved off.
            conn.execute(
                "UPDATE run_service.run_cost SET server = NULL, server_address = NULL "
                "WHERE run_id = %s AND server IS NOT NULL",
                (run_id,),
            )
            return
        conn.execute(
            "INSERT INTO run_service.run_cost (run_id, server, server_address, no_grant) VALUES (%s, %s, %s, true) "
            "ON CONFLICT (run_id) DO UPDATE SET server = EXCLUDED.server, server_address = EXCLUDED.server_address",
            (run_id, server.name, server.address),
        )
