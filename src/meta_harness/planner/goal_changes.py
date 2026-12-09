# Created by the meta-harness in run t-4b63ab993d53:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Goal changes: what people ask to change on a goal, kept on the goal.

    POST /v1/goals/{id}/changes   save a described change and answer with the goal

Each change is `{"text", "by", "at", "plan_version"}` in `planner.goal.changes`, oldest first. `plan_version` stays
null until a plan takes the change in. Plan again with a note saves the note the same way (plan_api.replan).
"""

import json
from datetime import UTC, datetime
from typing import Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import db, errors, inbound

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
    """Append a change to the goal and emit goal_change_asked. Returns the change."""
    text = text.strip()
    if not text:
        raise errors.YoursToFix("describe the change in a few words")
    if len(text) > MAX_TEXT:
        raise errors.YoursToFix(f"a change can be at most {MAX_TEXT} characters: shorten it")
    change = {"text": text, "by": who, "at": datetime.now(UTC).isoformat(), "plan_version": None}
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE planner.goal SET changes = coalesce(changes, '[]'::jsonb) || %s::jsonb, updated_at = now() "
            "WHERE id = %s AND status <> ALL(%s) RETURNING id",
            (json.dumps([change]), goal_id, list(CLOSED)),
        ).fetchone()
        if row is None:
            status = conn.execute("SELECT status FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
            inbound.found(status, "goal")
            raise GoalClosed("this goal is closed: reopen it first, then describe the change")
    events.emit(
        "goal_change_asked",
        {"goal_id": goal_id, "text": text},
        actor=who,
        tags={"goal_id": goal_id},
    )
    return change


def register(app: FastAPI, operator: Callable[..., str], load: Callable[[str], dict], events: Any) -> None:
    """Adds the route. load(goal_id) reads the goal."""

    @app.post("/v1/goals/{goal_id}/changes")
    def ask(goal_id: str, body: ChangeIn, who: str = Depends(operator)) -> dict:
        """Save a described change on the goal and return the goal, with its changes."""
        add(goal_id, body.text, who, events)
        goal = load(goal_id)
        goal["changes"] = changes_of(goal_id)
        return goal
