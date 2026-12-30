# Created by the meta-harness in run t-4b63ab993d53:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Goal changes: what people ask to change on a goal, kept on the goal.

    POST /v1/goals/{id}/changes   save a described change and answer with the goal

Each change is `{"text", "by", "at", "plan_version"}` in `planner.goal.changes`, oldest first. `plan_version` stays
null until a plan takes the change in. Plan again with a note saves the note the same way (plan_api.replan).
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import spoken
from meta_harness import db, errors, inbound
from meta_harness.planner import store

MAX_TEXT = 4000
CLOSED = ("met", "canceled")


class GoalClosed(errors.NotNow):
    """The goal is met or canceled, so it takes no change until it is reopened."""


class ChangeIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)


def changes_of(goal_id: str) -> list[dict]:
    """The goal's changes, oldest first."""
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT changes FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
    return list((row[0] if row else None) or [])


def add(goal_id: str, text: str, who: str, events: Any) -> dict:
    """Append a change to the goal and emit goal_change_asked. Returns the change.

    The same text as the newest change no plan has taken in yet is that change, sent again: it is returned, and
    nothing is saved or emitted. A person who sent a change and saw no run start sends it again, and every later
    planning prompt held both copies."""
    text = text.strip()
    if not text:
        raise errors.YoursToFix("describe the change in a few words")
    if len(text) > MAX_TEXT:
        raise errors.YoursToFix(f"a change can be at most {MAX_TEXT} characters: shorten it")
    # Locked, so two sends of one change at once save it once.
    with db.session(autocommit=True) as conn, conn.transaction():
        # A described change is the goal's owner's to make: one who may only read the goal is told who can.
        store.get_to_change(conn, goal_id)
        status, changes = inbound.found(
            conn.execute("SELECT status, changes FROM planner.goal WHERE id = %s FOR UPDATE", (goal_id,)).fetchone(),
            "goal",
        )
        if status in CLOSED:
            raise GoalClosed("this goal is closed: reopen it first, then describe the change")
        waiting = [c for c in changes or [] if c.get("plan_version") is None]
        if waiting and waiting[-1].get("text") == text:
            return waiting[-1]
        # Dated by the database's clock, as plan_asked_at is: `pending` orders the two (db.now). The time is the
        # transaction's, which the UPDATE below gives updated_at too.
        at = db.now(conn).astimezone(UTC).isoformat()
        change = {"text": text, "by": who, "at": at, "plan_version": None}
        conn.execute(
            "UPDATE planner.goal SET changes = coalesce(changes, '[]'::jsonb) || %s::jsonb, updated_at = now() "
            "WHERE id = %s",
            (json.dumps([change]), goal_id),
        )
    events.emit(
        "goal_change_asked",
        {"goal_id": goal_id, "text": text},
        actor=who,
        tags={"goal_id": goal_id},
    )
    return change


def pending(conn: psycopg.Connection, goal_id: str) -> list[dict]:
    """The changes no plan has taken in that were asked before the goal's planning run started: the ones that
    run's prompt held. A change asked while it drafted waits for the next run."""
    row = conn.execute("SELECT changes, plan_asked_at FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
    if row is None:
        return []
    asked = row[1]
    return [
        c
        for c in row[0] or []
        if c.get("plan_version") is None and (asked is None or datetime.fromisoformat(c["at"]) <= asked)
    ]


def note_of(taken: list[dict]) -> str | None:
    """The note of a plan version that took changes in: what they asked, oldest first."""
    return "Changes asked for: " + "; ".join(c["text"] for c in taken) if taken else None


def mark(conn: psycopg.Connection, goal_id: str, taken: list[dict], version: int) -> None:
    """Sets plan_version on the changes a saved plan version took in (from `pending`)."""
    if not taken:
        return
    keys = {(c["at"], c["text"]) for c in taken}
    with conn.transaction():
        row = conn.execute("SELECT changes FROM planner.goal WHERE id = %s FOR UPDATE", (goal_id,)).fetchone()
        changes = [
            {**c, "plan_version": version} if (c["at"], c["text"]) in keys and c.get("plan_version") is None else c
            for c in (row[0] if row else None) or []
        ]
        conn.execute("UPDATE planner.goal SET changes = %s::jsonb WHERE id = %s", (json.dumps(changes), goal_id))


CHANGES_SPOKEN = spoken.Spoken(
    "Saves what should change about the goal and plans the change.",
    ("change the goal", "change the goal to {text}", "save a change to the goal"),
    takes={"goal_id": spoken.Input.goal(), "text": spoken.Input.words()},
)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    served: Callable[[str], Awaitable[dict]],
    events: Any,
    apply: Callable[[str, str, str], Awaitable[list[str]]],
) -> None:
    """Adds the route. served(goal_id) is the goal as its own read serves it, changes included (service.py).
    apply(goal_id, who, text) lets the saved change revise the plan (goal_changes_apply.py), and returns why no run
    started when its start was refused."""

    @app.post("/v1/goals/{goal_id}/changes", openapi_extra=spoken.route(CHANGES_SPOKEN))
    async def ask(goal_id: str, body: ChangeIn, who: str = Depends(operator)) -> dict:
        """Save a described change on the goal, let it revise the plan, and return the goal as its own read serves
        it, so a page shows it at once in every list. A start refused once the change is saved answers with
        `said`, why no run started: the change stays."""
        change = await asyncio.to_thread(add, goal_id, body.text, who, events)
        said = await apply(goal_id, who, change["text"])
        goal = await served(goal_id)
        return {**goal, "said": said} if said else goal
