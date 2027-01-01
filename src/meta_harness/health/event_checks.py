"""How Muxxy's own events are doing, for the Health page's Events part (docs/technical-design.md, "System health").

Pages and passes act on what an event tells them, so an event that is late or lost leaves them behind.
`read` serves how each stands, with each pass of the planner:

    arrival    whether the planner hears the event stream (events/following.py)
    loss       whether a service lost an event it could not send (events/client.py)

A service that lost events logs it, and System health keeps the line as a problem with the file that logged it. So that
line carries its newest problem's own words and signature, by which the page links to the problem's card. The words of a
line that is good are the console's.
"""

from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import passes
from meta_harness.events import following
from meta_harness.health import decision_store, decisions, rules

# The file that logs a lost event, as System health keeps it (problems.where).
LOSS = "src/meta_harness/events/client.py"
# Two checks that no pass runs: the file each logged from (scheduled.EVENTS_CHECK, announced.CHECK), and the name of the
# second. System health reads their past runs and problems by them.
ARRIVAL = "src/meta_harness/events/following.py"
CHANGES = "src/meta_harness/events/announced.py"
WATCH = "announced changes"
# What the arrival line says while the planner does not hear the event stream.
NOT_HEARD = (
    "The planner lost its connection to the event service. Check that the event service runs, then read its log."
)
# What people call the passes whose own names say less.
NAMES = {
    "sweep": "goal turn",
    "supervisor": "Task Manager",
    "VM size plan": "server plan",
    "health decisions": "health check",
    "health permissions": "permission check",
    "health release check": "release check",
    "health reports": "problem reader",
    "health task impact": "task impact check",
}


def _line(good: bool | None, at: datetime | None = None, problem: dict[str, Any] | None = None, says: str = "") -> dict:
    """One line. good: whether the check found nothing wrong, or None while it cannot tell. at: when it looked, or for
    a problem when that was last logged. says and signature: the problem's own words, and its card."""
    found = problem if good is False and problem else {}
    when = found.get("last_seen") or at
    return {
        "good": good,
        "at": when.isoformat() if when else None,
        "says": str(found.get("message") or says),
        "signature": str(found.get("signature") or ""),
    }


# The answer's `changes` line, which says "not checked yet" and nothing wrong. A console that loaded before the watch was
# removed still reads this line, and goes blank without it.
NOT_CHECKED = _line(None)


def _arrival() -> dict[str, Any]:
    """Whether the planner hears the event stream. It cannot tell while it makes its first connection."""
    at = following.last_heard()
    if not following.hears():
        return _line(False, at, says=NOT_HEARD)
    return _line(None if at is None else True, at)


def _lost(conn: psycopg.Connection, now: datetime) -> dict[str, Any] | None:
    """The newest problem of the last day that says events were lost. One a sysadmin dismissed counts: what it says
    still happened."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT signature, message, last_seen FROM planner.health_problem "
            "WHERE path = %s AND last_seen >= %s ORDER BY last_seen DESC LIMIT 1",
            (LOSS, now - rules.DAY),
        ).fetchone()


def _moment(seconds: float | None) -> datetime | None:
    return datetime.fromtimestamp(seconds, UTC) if seconds else None


def _passes() -> list[dict[str, Any]]:
    """Each repeating pass of the planner: what wakes it or why no event can, how many turns an event and the timer
    started, when the last one started, and why it failed when it did. A part of a turn and work behind a request are
    left out: neither waits for anything."""
    found = [
        {
            "name": NAMES.get(one["name"], one["name"]),
            "on": one["on"],
            "why": one["why"],
            "by_event": one["by_event"],
            "by_timer": one["by_timer"],
            "last_ran": at.isoformat() if (at := _moment(one["last_started"])) else None,
            "last_error": one["last_error"],
        }
        for one in passes.statuses()
        if one["on"] or one["why"]
    ]
    return sorted(found, key=lambda one: one["name"].lower())


def _status(items: list[decisions.Record], passed: datetime | None) -> dict[str, Any]:
    """How the loss line stands by the live decisions. passed: when System health last read the events, or None when it
    has not read the latest, which cannot make the line read clean."""
    active = [item for item in items if item.decision.status == "active"]
    if active:
        item = max(active, key=lambda r: r.decision.end)
        return _line(
            False,
            item.decision.end,
            {
                "signature": item.signature or f"health-{item.episode}",
                "message": "Muxxy lost events.",
            },
        )
    if not passed or any(item.decision.status == "unknown" for item in items):
        return _line(None, says="System health has not read the latest events yet.")
    return _line(True, passed)


def read(conn: psycopg.Connection, now: datetime | None = None) -> dict[str, Any]:
    """What the Events part shows: a line for each of the two (`_line`), and the planner's passes. Arrival has `seconds`
    too, always None: a console that loaded before the stream answered for it still reads that."""
    from meta_harness.health import report_feed  # it imports this module

    now = now or datetime.now(UTC)
    generation = decision_store.generation(conn)
    if generation.live == "legacy":
        problem = _lost(conn, now)
        loss = _line(problem is None, problem=problem)
    else:
        decided = generation.live == decisions.GENERATION and generation.completed_at is not None
        losses = [item.current(now) for key, item in decision_store.load(conn).items() if key.startswith("loss:")]
        log = report_feed.coverage(conn, now)["planner"]
        loss = _status(losses, log.end if decided and log.complete else None)
    return {
        "arrival": {**_arrival(), "seconds": None},
        "loss": loss,
        "changes": NOT_CHECKED,
        "passes": _passes(),
    }
