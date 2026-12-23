"""The drain: while it is on, no task starts and the sandboxes alive finish. How it starts, how it ends, and whose it is.

It is part of the kill switch's one row (`scheduler.kill_switch`). An admin sets it through `POST /v1/kill-switch`
(service.py), and only a person ends it. A deploy sets it before it restarts the VM (`mh scheduler drain`,
deploy/vm/drain.sh), and gives it an end time. The new VM's boot ends it, or the deploy itself when the VM did not
restart. When neither did, the first admission pass past the end time does (`end_late`), so a deploy that failed
never leaves Muxxy starting nothing.

A deploy never takes over a drain a person set, and never ends one.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString

import psycopg

from meta_harness import db
from meta_harness.scheduler import slots

log = logging.getLogger("meta_harness.scheduler")

# Who the switch says changed it, for a drain a deploy started or ended.
DEPLOY = "deploy"
# Who changed it, for a drain an admission pass ended at its end time.
LATE = "scheduler"
# A drain on now that is a deploy's. Only a deploy gives a drain an end time, so one whose switch a person has turned
# on meanwhile, which names them in changed_by, is still the deploy's to end.
_A_DEPLOYS = f"draining AND (changed_by = '{DEPLOY}' OR drain_until IS NOT NULL)"


def change(
    draining: bool, by: str, reason: str | None, until: datetime | None = None, only: LiteralString = "true"
) -> bool:
    """Starts or ends the drain, and leaves the kill switch as it is. until: when a drain that starts ends by itself.
    only: the SQL condition on the switch as it is now, so the check and the change are one step. True when it
    changed."""
    with db.session(autocommit=True) as conn:
        changed = conn.execute(
            "UPDATE scheduler.kill_switch SET draining = %s, changed_by = %s, reason = %s, changed_at = now(), "
            f"drain_until = %s WHERE id = 1 AND {only}",
            (draining, by, reason, until),
        )
    return changed.rowcount > 0


def start(events: Any, reason: str, minutes: int | None = None) -> bool:
    """Starts a deploy's drain, which ends by itself after so many minutes. One the deploy started already gets the
    new end time. A drain a person set stays theirs. True when the drain is now the deploy's."""
    until = datetime.now(UTC) + timedelta(minutes=minutes) if minutes else None
    started = change(True, DEPLOY, reason, until, f"(NOT draining OR {_A_DEPLOYS})")
    if started:
        tell(events, reason, DEPLOY)
    return started


def end(events: Any, reason: str) -> bool:
    """Ends a deploy's drain. A drain a person set stays on. True when there was one of a deploy's to end."""
    ended = change(False, DEPLOY, reason, only=_A_DEPLOYS)
    if ended:
        tell(events, reason, DEPLOY)
    return ended


async def end_late(events: Any) -> None:
    """Ends a drain past its end time. Each admission pass calls it before it reads the switch."""
    reason = "the drain reached its end time"
    if not await asyncio.to_thread(change, False, LATE, reason, only="draining AND drain_until < now()"):
        return
    log.error(
        "the drain ended by itself at its end time: the deploy that started it did not end it. Open that deploy's run "
        "on GitHub, under Actions, to see where it stopped",
        extra={"problem": "outside"},
    )
    await asyncio.to_thread(tell, events, reason, LATE)


def quiet(conn: psycopg.Connection, events: Any, minutes: int) -> bool:
    """Whether a deploy may stop the VM now, since no sandbox is alive. When it may, the drain is on as this returns, so
    no task starts one before the VM has moved. When a sandbox is alive, a drain this started is off again."""
    # Looked at first, so a deploy that finds work under way changes nothing.
    if slots.held(conn):
        return False
    start(events, "a deploy moves Muxxy to a server of another size", minutes)
    if not slots.held(conn):
        return True
    end(events, "a task sandbox started first, so the server keeps its size")
    return False


def ended_since(conn: psycopg.Connection, at: datetime) -> bool:
    """Whether a deploy's drain has ended since a time, by the deploy, the VM's boot or its end time, with no drain
    after it."""
    row = conn.execute(
        "SELECT 1 FROM scheduler.kill_switch WHERE id = 1 AND NOT draining AND changed_by IN (%s, %s) "
        "AND changed_at > %s",
        (DEPLOY, LATE, at),
    ).fetchone()
    return row is not None


def a_persons() -> bool:
    """Whether a drain a person set is on."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            f"SELECT 1 FROM scheduler.kill_switch WHERE id = 1 AND draining AND NOT ({_A_DEPLOYS})"
        ).fetchone()
    return row is not None


def mode_of(switch: dict) -> str:
    """The kill switch's mode: stop when it is on, drain while draining, otherwise off."""
    return "stop" if switch["engaged"] else "drain" if switch.get("draining") else "off"


def tell(events: Any, reason: str | None, by: str) -> dict:
    """Records that the kill switch or its drain changed, as it is now. Returns the switch."""
    from meta_harness.scheduler.admission import kill_switch

    switch = kill_switch()
    events.emit(
        "kill_switch_changed", {"engaged": switch["engaged"], "reason": reason, "mode": mode_of(switch)}, actor=by
    )
    return switch
