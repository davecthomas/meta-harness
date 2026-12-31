"""How Muxxy's own events are doing, for the Health page's Events part (docs/technical-design.md, "System health").

Pages and passes act on what an event tells them, so an event that is late, lost or never sent leaves them behind.
Muxxy checks for each, and `read` serves what the checks found, with each pass of the planner:

    arrival    whether an event the planner sends comes back, and how fast (events/following.py)
    loss       whether a service lost an event it could not send (events/client.py)
    changes    whether each change that others act on had its event (events/announced.py)

A check that finds something logs it, and System health keeps the line as a problem with the file that logged it. So a
line that is not good carries its newest problem's own words and signature, by which the page links to the problem's
card. The words of a line that is good are the console's, since the time in them is written as its reader reads one.
"""

from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import passes
from meta_harness.events import following
from meta_harness.health import decision_store, decisions, rules, scheduled

# The file each check logs from, as System health keeps it (problems.where).
ARRIVAL = "src/meta_harness/events/following.py"
LOSS = "src/meta_harness/events/client.py"
CHANGES = "src/meta_harness/events/announced.py"
# The pass that looks for a change with no event (announced.watch).
WATCH = "announced changes"
# What a line says when System health has no problem of what is wrong.
NOT_BACK = "The last event the planner sent did not come back."
WATCH_FAILED = "The planner could not look for changes with no event: {why}"
# What people call the passes whose own names say less.
NAMES = {
    "sweep": "goal turn",
    "supervisor": "Task Manager",
    "VM size plan": "server plan",
    "health decisions": "health check",
    "health permissions": "permission check",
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


def _problems(conn: psycopg.Connection, now: datetime) -> dict[str, dict[str, Any]]:
    """The newest problem of the last day that each check's file logged, by that file. One a sysadmin dismissed counts:
    what it says still happened."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT DISTINCT ON (path) path, signature, message, last_seen FROM planner.health_problem "
            "WHERE path = ANY(%s) AND last_seen >= %s ORDER BY path, last_seen DESC",
            ([ARRIVAL, LOSS, CHANGES], now - rules.DAY),
        ).fetchall()
    return {row["path"]: row for row in rows}


def _moment(seconds: float | None) -> datetime | None:
    return datetime.fromtimestamp(seconds, UTC) if seconds else None


def _changes(problem: dict[str, Any] | None) -> dict[str, Any]:
    """The line on changes: not good while the watch logged one in the last day. While the watch's own turns fail it
    cannot tell, and the line says why."""
    watch = passes.status(WATCH)
    at = _moment(watch.last_ended)
    if problem:
        return _line(False, problem=problem)
    if watch.failing:
        return _line(None, at, says=WATCH_FAILED.format(why=watch.last_error))
    return _line(True if at else None, at)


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
    """Count only unresolved evidence. A missed check cannot make the Events section read clean."""
    active = [item for item in items if item.decision.status == "active"]
    if active:
        item = max(active, key=lambda r: r.decision.end)
        return _line(
            False,
            item.decision.end,
            {
                "signature": item.signature or f"health-{item.episode}",
                "message": "Muxxy lost events." if item.decision.reason == "loss" else "The latest event check failed.",
            },
        )
    if not passed or any(item.decision.status == "unknown" for item in items):
        return _line(None, says="Muxxy is waiting for a current event check.")
    return _line(True, passed)


def read(conn: psycopg.Connection, now: datetime | None = None) -> dict[str, Any]:
    """What the Events part shows: a line for each check (`_line`; arrival has the `seconds` its event took too), and
    the planner's passes."""
    now = now or datetime.now(UTC)
    check = following.last_check()
    generation = decision_store.generation(conn)
    if generation.live != "legacy":
        completed = generation.completed_at
        if generation.live != decisions.GENERATION or not completed or now >= completed + decisions.STALL:
            completed = None
        current = [item.current(now, completed) for item in decision_store.load(conn).values()]
        passed = {
            c.name: c.ended_at
            for c in scheduled.coverage(conn)
            if c.service == "planner"
            and c.passed
            and not c.missed(now)
            and completed
            and c.ended_at
            and c.ended_at <= completed
        }
        arrival = _status(
            [i for i in current if i.key.endswith(f":{following.CHECK_NAME}")],
            passed.get(following.CHECK_NAME) if generation.delivery_ok else None,
        )
        return {
            "arrival": {**arrival, "seconds": check.seconds if check and arrival["good"] else None},
            "loss": _status(
                [i for i in current if i.key.startswith("loss:")],
                generation.reader_at if completed and generation.delivery_ok else None,
            ),
            "changes": _status([i for i in current if i.key.endswith(f":{WATCH}")], passed.get(WATCH)),
            "passes": _passes(),
        }
    problems = _problems(conn, now)
    back = None if check is None else check.seconds is not None
    says = NOT_BACK if back is False else ""
    arrival = _line(back, check.at if check else None, problems.get(ARRIVAL), says)
    return {
        "arrival": {**arrival, "seconds": check.seconds if check else None},
        "loss": _line(LOSS not in problems, problem=problems.get(LOSS)),
        "changes": _changes(problems.get(CHANGES)),
        "passes": _passes(),
    }
