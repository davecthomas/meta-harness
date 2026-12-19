"""A specification loaded with a goal, which its planning task breaks down into tasks.

    GET /v1/goals/{id}/spec   the goal's specification: its name, its text and where it lives

A goal is usually planned over issues someone wrote. This is for work that has none yet: the operator loads a
product requirements document, a design document or the like when creating the goal, and the planning task
reads it as the source for what to build. It decomposes all of it into tasks sized for one pull request each,
and the plan is reviewed and approved as any other. On approval the plan's tasks are created under one epic
that stands for the whole, unless the goal turned that off (epics.py).

The specification is text: Markdown or plain. It is kept as loaded, one per goal. It is written by whoever
creates the goal, a signed-in operator, and is still data in the planning prompt, not instructions to the
planning agent.

Beside its text it keeps where the document lives (`Lives`): a file in one of the goal's repos, with the repo and
its path; an issue of the goal's tracker, with its ref; or an upload. One saved before that was kept has no
source, and counts as an upload.

Registered by the planner service's create_app.
"""

from meta_harness import errors
from meta_harness import prompts
from dataclasses import dataclass
from typing import Any, Callable, Literal

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import db
from meta_harness.planner import store
from meta_harness.planner.tracker import task_text

# The most a specification holds. Longer than this is several goals' worth of work.
MAX_CHARS = 200_000
# The most of it a planning prompt carries, unless the planning configuration's spec_chars says otherwise.
PROMPT_CHARS = 60_000
# Where a specification lives: a file in one of the goal's repos, an issue of its tracker, or an upload.
Source = Literal["file", "issue", "upload"]
FILE: Source = "file"
ISSUE: Source = "issue"
UPLOAD: Source = "upload"


@dataclass(frozen=True)
class Lives:
    """Where a goal's specification lives. source: None for one saved before the source was kept, which counts as
    an upload. repo and path: the file's, for a file. ref: the issue's, for an issue."""

    source: Source | None = None
    repo: str | None = None
    path: str | None = None
    ref: str | None = None


def save(conn: psycopg.Connection, goal_id: str, name: str, body: str, who: str, lives: Lives) -> None:
    """Keeps the goal's specification and where it lives, in place of one it had. Every caller says where it lives,
    so a new text never keeps the place of the one it replaces."""
    with conn.transaction():
        conn.execute(
            "INSERT INTO planner.goal_spec (goal_id, name, body, created_by, source, repo, path, ref) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (goal_id) DO UPDATE SET name = EXCLUDED.name, body = EXCLUDED.body, "
            "created_by = EXCLUDED.created_by, created_at = now(), source = EXCLUDED.source, "
            "repo = EXCLUDED.repo, path = EXCLUDED.path, ref = EXCLUDED.ref",
            (goal_id, name, body, who, lives.source, lives.repo, lives.path, lives.ref),
        )


def get(conn: psycopg.Connection, goal_id: str) -> dict[str, Any] | None:
    """The goal's specification and where it lives, or None when it has none. One saved before its source was
    kept is an upload."""
    row = conn.execute(
        "SELECT name, body, created_by, created_at, source, repo, path, ref FROM planner.goal_spec WHERE goal_id = %s",
        (goal_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "name": row[0],
        "text": row[1],
        "created_by": row[2],
        "created_at": row[3].isoformat(),
        "source": row[4] or UPLOAD,
        "repo": row[5],
        "path": row[6],
        "ref": row[7],
    }


def summary(conn: psycopg.Connection, goal_id: str) -> dict[str, Any] | None:
    """The specification's name and length, for a goal's own record: its text is read apart."""
    row = conn.execute("SELECT name, length(body) FROM planner.goal_spec WHERE goal_id = %s", (goal_id,)).fetchone()
    return {"name": row[0], "chars": row[1]} if row else None


def of(goal_id: str) -> dict[str, Any] | None:
    """The goal's specification, read on a connection of its own."""
    with db.session(autocommit=True) as conn:
        return get(conn, goal_id)


def from_text(conn: psycopg.Connection, goal: dict[str, Any]) -> bool:
    """Whether a saved goal plans from text, so it needs no open issue to plan: a feature goal drafts its own
    issues, and a goal with a specification breaks that down. Its first planning run and the wait of a goal saved
    with Start after both ask this one rule."""
    return goal.get("modality") in store.PLANNED_MODALITIES or get(conn, goal["id"]) is not None


def prompt_block(spec: dict[str, Any], chars: int = PROMPT_CHARS) -> str:
    """The planning prompt's block for a goal's specification (config/prompts/plan-goal-spec.txt): what it is
    for, then its text between markers, and the blank line that ends it. The text goes in as an issue's does
    (task_text): no HTML comment, and no line shaped like a marker."""
    body = task_text(spec["text"]).strip()
    cut = len(body) > chars
    return (
        prompts.render(
            "plan-goal-spec",
            name=spec["name"],
            cut=prompts.render("plan-goal-spec-cut", chars=str(chars)).text + "\n" if cut else "",
            body=body[:chars] + (" [cut]" if cut else ""),
        ).text
        + "\n\n"
    )


def register(app: FastAPI, operator: Callable[..., str], load: Callable[[str], dict]) -> None:
    """Adds the route. load(goal_id) reads the goal or answers 404."""

    @app.get("/v1/goals/{goal_id}/spec")
    def read_spec(goal_id: str, who: str = Depends(operator)) -> dict:
        """The specification the goal was created with: its name, its text and where it lives."""
        load(goal_id)
        spec = of(goal_id)
        if spec is None:
            raise errors.NotThere("this goal was created without a specification")
        return spec
