"""The routes of a Muxxy dev's trust (trust.py).

    GET    /v1/admin/users/{email}/trust                  the dev's level, share, entries and merged changes
    POST   /v1/admin/users/{email}/trust/start-over       starts the record over
    POST   /v1/admin/users/{email}/trust/reverts/{task}   marks a merged change as reverted
    DELETE /v1/admin/users/{email}/trust/reverts/{task}   removes the mark
    GET    /v1/me/trust                                   the caller's own level, and nothing else
    GET    /v1/trust/changes/{task_id}                    who must approve a task's change, for Muxxy's own services

The access table gives every path under /v1/admin/users to the sysadmin alone (access_levels.USERS), so a user and a
Muxxy dev get 403 on each, from the edge and from here. `with_levels` puts each dev's level on the list of users.
"""

from meta_harness import spoken
import asyncio
import logging
from collections.abc import Callable
from typing import Any

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import access_levels, db, errors, inbound, owners
from meta_harness.config import trust as settings
from meta_harness.planner import change_authors, trust, users
from meta_harness.planner.tracker import Tracker

log = logging.getLogger("meta_harness.planner")


def with_levels(conn: psycopg.Connection, listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The users as the Users page lists them, each Muxxy dev's with their `trust_level` and, once they have a score,
    their `trust_share` in whole percent. Both are None for anyone else. The edge reads the level here too
    (edge/directory.py)."""
    devs = [user["email"] for user in listed if user["role"] == "muxxy_dev" and user["status"] != "deprovisioned"]
    try:
        scores = trust.levels(conn, devs)
    except settings.BadNumbers as err:
        # The edge reads who may sign in from this list, so numbers nobody can use never empty it.
        log.error(
            "the trust levels could not be worked out, so no Muxxy dev is trusted: %s",
            err,
            extra={"problem": "setup", "fix_at": err.fix_at},
        )
        scores = {dev.lower(): trust.Score(trust.NEW) for dev in devs}
    for user in listed:
        score = scores.get(user["email"].lower())
        user["trust_level"] = score.level if score else None
        user["trust_share"] = score.share if score else None
    return listed


def _dev(conn: psycopg.Connection, email: str) -> str:
    """The Muxxy dev this email names.

    Raises:
        errors.NotThere: No Muxxy dev who may still sign in has it.
    """
    dev = email.strip().lower()
    if users.role_of(conn, dev) != "muxxy_dev":
        raise errors.NotThere(f"{dev} is not a Muxxy dev. Reload the Users page to see who is")
    return dev


def record_of(conn: psycopg.Connection, dev: str) -> dict[str, Any]:
    """The dev's record as the sysadmin reads it: the level, the share and the bar, every entry newest first with
    whether it counts now, and every merged change newest first with who reviewed it."""
    numbers = settings.numbers()
    record = trust.entries(conn, dev)
    score = trust.score_of(record, numbers)
    counted = [e["id"] for e in trust.standing_entries(record) if e["outcome"] in trust.COUNTED][-numbers.last :]
    return {
        "email": dev,
        "level": score.level,
        "share": score.share,
        "bar": numbers.trusted_percent,
        "entries": [
            {
                "id": entry["id"],
                "outcome": entry["outcome"],
                "task_id": entry["task_id"],
                "title": entry["title"],
                "change": entry["change"],
                "why": entry["why"],
                "reason": entry["reason"],
                "decided_by": entry["decided_by"],
                "yolo": entry["yolo"],
                "at": entry["at"].isoformat(),
                "counts": entry["id"] in counted,
            }
            for entry in reversed(record)
        ],
        "changes": [{**change, "merged_at": change["merged_at"].isoformat()} for change in trust.changes(conn, dev)],
    }


def register(app: FastAPI, operator: Callable[..., str], events: Any, tracker: Tracker) -> None:
    """Adds the trust routes. tracker: reads any issue by its ref, for who changed its words."""

    @app.get(
        "/v1/admin/users/{email}/trust",
        openapi_extra=spoken.route(
            spoken.Unspoken("A sysadmin reads a dev's trust record on the Users page, beside its chart.")
        ),
    )
    def dev_record(email: str, who: str = Depends(operator)) -> dict:
        """A Muxxy dev's trust record, with the share and the bar."""
        with app.state.pool.connection() as conn:
            return record_of(conn, _dev(conn, email))

    @app.post(
        "/v1/admin/users/{email}/trust/start-over",
        openapi_extra=spoken.route(
            spoken.Unspoken("A sysadmin starts a dev's record over on the Users page, after a confirmation.")
        ),
    )
    def start_over(email: str, who: str = Depends(operator)) -> dict:
        """Starts the dev's record over: they are New again. Answers the record as it is now."""
        with app.state.pool.connection() as conn:
            dev = _dev(conn, email)
            added = trust.start_over(conn, dev, who, "A sysadmin started it over")
            answer = record_of(conn, dev)
        trust.tell(events, added)
        if added:
            events.emit("trust_started_over", {"email": dev}, actor=who)
        return answer

    @app.post(
        "/v1/admin/users/{email}/trust/reverts/{task}",
        openapi_extra=spoken.route(
            spoken.Unspoken("A sysadmin marks a revert on the Users page, by picking one of the dev's merged changes.")
        ),
    )
    def mark(email: str, task: str, who: str = Depends(operator)) -> dict:
        """Marks one of the dev's merged changes as reverted, reviewed or not. A second mark adds nothing. Answers the
        record as it is now."""
        with app.state.pool.connection() as conn:
            dev = _dev(conn, email)
            added = trust.mark_reverted(conn, dev, task, who)
            answer = record_of(conn, dev)
        _said(added, "trust_change_marked_reverted", answer, task, who)
        return answer

    @app.delete(
        "/v1/admin/users/{email}/trust/reverts/{task}",
        openapi_extra=spoken.route(
            spoken.Unspoken("A sysadmin removes a revert mark on the Users page, by picking it from the record.")
        ),
    )
    def unmark(email: str, task: str, who: str = Depends(operator)) -> dict:
        """Removes the mark. The removal is an entry too. Answers the record as it is now."""
        with app.state.pool.connection() as conn:
            dev = _dev(conn, email)
            added = trust.remove_mark(conn, dev, task, who)
            answer = record_of(conn, dev)
        _said(added, "trust_mark_removed", answer, task, who)
        return answer

    def _said(added: list[trust.Added], kind: str, answer: dict[str, Any], task: str, who: str) -> None:
        """Tells the consoles of the entry, and the Audit page who made it."""
        trust.tell(events, added)
        if added:
            change = next(e["change"] for e in answer["entries"] if e["task_id"] == task)
            events.emit(kind, {"email": answer["email"], "change": change}, actor=who)

    @app.get(
        "/v1/me/trust",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Tells you your own trust level.",
                (
                    "what is my trust level",
                    "what trust level do I have",
                    "am I trusted",
                ),
            )
        ),
    )
    def my_level(who: str = Depends(operator)) -> dict:
        """The caller's own trust level, for Settings: New, Reviewed or Trusted for a Muxxy dev, and None for anyone
        else. A sysadmin viewing Muxxy as a Muxxy dev reads New, whatever record they have from before. Nothing else of
        the record is served to them."""
        if owners.asking_role() != access_levels.MUXXY_DEV:
            return {"level": None}
        dev = owners.asking() or ""
        with app.state.pool.connection() as conn:
            return {"level": trust.level(dev, conn) if users.role_of(conn, dev) == "muxxy_dev" else trust.NEW}

    @app.get(
        "/v1/trust/changes/{task_id}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Only Muxxy's own services ask who wrote a change and who must approve it.", never=spoken.Never.PROGRAM
            )
        ),
    )
    async def change_standing(task_id: str, who: str = Depends(operator)) -> dict:
        """Who wrote a task's change to Muxxy's own repo and who must approve it, for the merge and the presses that
        allow one (change_authors.py). Muxxy's own services alone ask it."""
        if owners.asking() is not None:
            raise inbound.NotAllowed("Only Muxxy's own services read this. Open the task's page instead")

        def read() -> dict[str, Any] | None:
            with db.session(trust.READS, autocommit=True) as conn:
                return change_authors.task_of(conn, task_id)

        task = inbound.found(await asyncio.to_thread(read), f"task {task_id}")
        return (await change_authors.standing(task, tracker)).as_answer()
