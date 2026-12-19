"""The fix of a goal's document as the planner keeps it: one row for each review that left a fix (planner.document_fix).

The improve stage (document_improve.py) files one fix issue for each review of the goal's document that left a fix,
never a second, so the row is keyed by the goal and that review's round. This module is the row's one reader and
writer in the planner: the row as a record (`Fix`), the states it moves through, the table of the moves allowed
between them (FIX_MOVES), and one guarded move (`move`), shaped as goal_types.advance is. A turn reads the row once
and passes the record on. The run service reads the row by its task (run_service/document_fix.py).

A fix is FILING while its issue is filed, RUNNING while its task is under way, LANDED once its pull request merged,
ENDED when its pull request closed, its task failed or was canceled, or it could not be filed (`why` says which), and
LEFT once its goal moved past it without it, as its owner asked.
"""

import dataclasses
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors
from meta_harness.planner import document_lives

FILING, RUNNING, LANDED, ENDED, LEFT = "filing", "running", "landed", "ended", "left"
# The moves a fix makes, from each state: to the same state when only its fields change (its issue's ref while it
# is filed, its pull request and the marks of its comments while it runs, why its merged document could not be read).
# A fix that ended runs again, on a person's Retry or Improve again, is filed anew, or is left. One that was left is
# filed anew on Improve again. One that landed stays landed.
FIX_MOVES: dict[str, tuple[str, ...]] = {
    FILING: (FILING, RUNNING, ENDED),
    RUNNING: (RUNNING, LANDED, ENDED),
    ENDED: (RUNNING, FILING, LEFT),
    LEFT: (FILING,),
    LANDED: (LANDED,),
}
# The fields a move may change besides the state.
FIELDS = ("ref", "task_id", "why", "pr_url", "told_at", "linked_at", "landed_at", "read_at")
_TIMES = ("created_at", "updated_at", "told_at", "linked_at", "landed_at", "read_at")


@dataclasses.dataclass(frozen=True)
class Fix:
    """One row of planner.document_fix, its times as ISO text. finding_ids: the review's findings the fix was given.
    seed: for a document that becomes a new file, the text the pull request's first commit adds."""

    goal_id: str
    round: int
    version: str
    ref: str | None
    task_id: str | None
    repo: str
    path: str
    finding_ids: tuple[str, ...]
    seed: str | None
    state: str
    why: str
    pr_url: str
    told_at: str | None
    linked_at: str | None
    asked_by: str
    created_at: str
    updated_at: str
    landed_at: str | None
    read_at: str | None

    @property
    def lands(self) -> document_lives.Lands:
        """The one file the fix edits, and whether its pull request adds it as a new file."""
        return document_lives.Lands(self.repo, self.path, self.seed is not None)


# The row's columns, as Fix names them.
COLUMNS = (
    "goal_id, round, version, ref, task_id, repo, path, finding_ids, seed, state, why, pr_url, told_at, linked_at, "
    "asked_by, created_at, updated_at, landed_at, read_at"
)


class FixMoveError(errors.Fault):
    """A move of a fix that FIX_MOVES does not list: Muxxy asked for a move it never makes. Never a ValueError, so no
    caller takes it for a failure of the work it was doing (document_improve.file_fix)."""


def _fix(row: dict[str, Any]) -> Fix:
    for key in _TIMES:
        row[key] = row[key].isoformat() if row.get(key) is not None else None
    return Fix(**{**row, "finding_ids": tuple(str(i) for i in row.get("finding_ids") or [])})


def rows(goal_id: str) -> list[Fix]:
    """The goal's fixes, oldest first."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM planner.document_fix WHERE goal_id = %s ORDER BY round", (goal_id,))
        return [_fix(r) for r in cur.fetchall()]


def of_round(goal_id: str, round_no: int) -> Fix | None:
    """The fix filed for the goal's review of this round, or None."""
    return next((fix for fix in rows(goal_id) if fix.round == round_no), None)


def newest(goal_id: str) -> Fix | None:
    """The goal's newest fix, or None."""
    found = rows(goal_id)
    return found[-1] if found else None


def landed(goal_id: str) -> bool:
    """Whether a fix of the goal's document has merged: the document was improved."""
    return any(fix.state == LANDED for fix in rows(goal_id))


def tried(goal_id: str) -> set[str]:
    """The ids of the findings the goal's fixes were given."""
    return {i for fix in rows(goal_id) for i in fix.finding_ids}


# The lead of the sentence the code before kept as why on a fix whose document could not be read after it merged, around
# the read's own error: taken off, so the goal's sentences say it once (`read_error`).
_OLD_UNREAD = "Muxxy could not read the document after its fix merged: "


def read_error(fix: Fix) -> str:
    """Why the fix's document could not be read after it merged: the read's own error, kept as the fix's why."""
    return fix.why.removeprefix(_OLD_UNREAD)


def unread(goal_id: str, found: list[dict[str, Any]]) -> str:
    """Why the document could not be read where it lives once the goal's fix merged (document_improve._landed), so the
    review that fix asks for did not start: the read's own error, for said.fix_unread. Kept on the fix, never on the
    review it settles, which ran and keeps its findings. "" when the newest fix did not land, the document was read
    since, or a review started since. found: the goal's document reviews (document_review.rows)."""
    fix = newest(goal_id)
    if fix is None or fix.state != LANDED or not found or int(found[-1]["round"]) != fix.round:
        return ""
    return read_error(fix)


def running_task(conn: psycopg.Connection, goal_id: str) -> str | None:
    """The task of the goal's fix that is under way, or None: the one task besides its review runs that the scheduler
    starts while the goal is reviewing, and that the Task Manager treats as an active goal's."""
    row = conn.execute(
        "SELECT task_id FROM planner.document_fix WHERE goal_id = %s AND state = %s AND task_id IS NOT NULL "
        "ORDER BY round DESC LIMIT 1",
        (goal_id, RUNNING),
    ).fetchone()
    return str(row[0]) if row else None


def covers(goal_id: str, ref: str) -> bool:
    """Whether the issue is the fix issue Muxxy is filing for a review of the goal's document, whose task is not made
    yet: the review that asked for it stands in for an approved plan (sweep.new_task), once. A fix under way, ended,
    left or landed has its task, or never gets another."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.document_fix WHERE goal_id = %s AND ref = %s AND state = %s", (goal_id, ref, FILING)
        ).fetchone()
    return row is not None


def refs(conn: psycopg.Connection, goal_id: str) -> set[str]:
    """The goal's fix issues, however each ended: no plan plans over one, since the improve stage runs it from its
    own prompt (service.issues_found)."""
    found = conn.execute(
        "SELECT ref FROM planner.document_fix WHERE goal_id = %s AND ref IS NOT NULL", (goal_id,)
    ).fetchall()
    return {str(row[0]) for row in found}


def is_fix(goal_id: str, ref: str) -> bool:
    """Whether the issue is a fix issue of the goal's document, however it ended: its task runs only while the goal
    improves its document, from the prompt the improve stage writes, never from the issue."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.document_fix WHERE goal_id = %s AND ref = %s", (goal_id, ref)
        ).fetchone()
    return row is not None


def add(
    goal_id: str,
    round_no: int,
    version: str,
    lands: document_lives.Lands,
    finding_ids: list[str],
    seed: str | None,
    asked_by: str,
) -> Fix | None:
    """Keeps a new fix, FILING, for the goal's review of this round, once: a second add for the round changes nothing.
    Returns the round's fix, whichever add kept it."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.document_fix (goal_id, round, version, repo, path, finding_ids, seed, state, asked_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (goal_id, round) DO NOTHING",
            (goal_id, round_no, version, lands.repo, lands.path, Jsonb(finding_ids), seed, FILING, asked_by),
        )
    return of_round(goal_id, round_no)


def move(fix: Fix, to: str, **fields: Any) -> Fix | None:
    """Moves the fix from the state it was read in to `to`, with `fields` changed in the same update: only while it is
    still in that state, so two passes moving one fix make one move. Returns the fix as it is now, or None when another
    pass moved it first.

    Raises:
        FixMoveError: FIX_MOVES lists no such move, or a field is not one a move changes.
    """
    if to not in FIX_MOVES[fix.state]:
        raise FixMoveError(f"a document fix never moves from {fix.state} to {to}")
    if set(fields) - set(FIELDS):
        raise FixMoveError(f"a document fix's move changes only {', '.join(FIELDS)}")
    sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in ("state", *fields))
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            sql.SQL(
                "UPDATE planner.document_fix SET {}, updated_at = now() WHERE goal_id = %s AND round = %s "
                "AND state = %s RETURNING {}"
            ).format(sets, sql.SQL(COLUMNS)),
            (to, *fields.values(), fix.goal_id, fix.round, fix.state),
        )
        row = cur.fetchone()
    return _fix(row) if row else None


def move_or_read(fix: Fix, to: str, **fields: Any) -> Fix:
    """Moves the fix as `move` does, and returns it as it is now either way: moved, or as the pass that moved it first
    left it (of_round). So a caller goes on from the fix's real state, and its next move starts there.

    Raises:
        FixMoveError: FIX_MOVES lists no such move, or a field is not one a move changes.
    """
    now = move(fix, to, **fields)
    if now is None:
        # Another pass moved it first. A fix's row is never deleted, so it is read as that pass left it.
        now = of_round(fix.goal_id, fix.round)
    return now or fix
