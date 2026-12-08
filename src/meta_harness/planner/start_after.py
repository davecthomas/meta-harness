# Created by the meta-harness in run t-69afc756a986:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Start after: a goal saved to wait for other goals, and the rule for when it starts.

A goal saved with `start_after` is paused and never started until every goal it names is met or canceled
(`released`). It then starts as Start does. A goal started while another goal in its area runs plans against
a main that lacks that goal's changes; one that waits plans against main as it is once they end.

An issue an awaited goal holds is kept in the waiting goal's `start_after_refs` and claimed when the wait ends
(`claim`), so the waiting goal plans over it. This module decides the rule; service.py runs it as a pass and
as part of Start, and `goals.make` sorts the picked issues with `hold_for`.
"""

import logging
from typing import Any

import psycopg

from meta_harness.planner import store

log = logging.getLogger("meta_harness.planner")

# A goal in one of these has ended: it holds no issue and no longer holds anything up.
ENDED = ("met", "canceled")
# Who the planner records a release as: its own, as for its other moves.
ACTOR = "planner"


def check(conn: psycopg.Connection, ids: list[str], start: bool) -> None:
    """Refuses a wait the create route cannot keep: one sent without a start (Save holds no wait, since it
    never starts a goal), and a goal the person cannot read, or one that has ended. Raises store.Invalid."""
    if not ids:
        return
    if not start:
        raise store.Invalid(
            "Start after needs the goal to start: Save does not start a goal, so it holds no wait. "
            "Use Save and start, or leave Start after empty"
        )
    for goal_id in ids:
        try:
            other = store.get(conn, goal_id)
        except store.NotFound:
            raise store.Invalid(f"goal {goal_id} is not one you can wait for: no such goal") from None
        if other["status"] not in store.OPEN_GOAL_STATUSES:
            raise store.Invalid(f"goal {goal_id} is {other['status']}, so there is nothing to wait for")


def hold_for(
    conn: psycopg.Connection, ids: list[str], refs: list[tuple[str, str]], said: list[str]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Sorts the picked issues of a goal that waits for these goals. Returns (the refs to hold now, the refs an
    awaited goal holds, to claim when it ends). Each of the second kind adds a sentence to `said`. A ref any
    other open goal holds stays with the first, where adding it leaves it out as it does for any goal."""
    held = store.holders(conn, [ref for ref, _ in refs])
    now, later = [], []
    for ref, repo in refs:
        if held.get(ref) in ids:
            said.append(f"{ref} is held by goal {held[ref]}; this goal takes it when that goal ends.")
            later.append((ref, repo))
        else:
            now.append((ref, repo))
    return now, later


def standing(conn: psycopg.Connection, goal: dict[str, Any]) -> list[dict[str, Any]]:
    """What a goal's read says of its wait: each goal it waits for with its title (its statement's start when it has none) and status. A goal the asker
    cannot read, or that is gone, has no title and the status `unknown`."""
    found = []
    for goal_id in goal.get("start_after") or []:
        try:
            other = store.get(conn, goal_id)
            name = other.get("title") or (other.get("statement") or "")[:120]
            found.append({"id": goal_id, "title": name, "status": other["status"]})
        except store.NotFound:
            found.append({"id": goal_id, "title": "", "status": "unknown"})
    return found


def released(conn: psycopg.Connection, goal: dict[str, Any]) -> bool:
    """Whether every goal this one waits for has ended. A goal that is gone holds nothing up."""
    for goal_id in goal.get("start_after") or []:
        try:
            if store.get(conn, goal_id)["status"] not in ENDED:
                return False
        except store.NotFound:
            continue
    return True


def waiting(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """The paused goals that wait for others, whether or not those have ended."""
    return [goal for goal in store.list_goals(conn, ["paused"]) if goal.get("start_after")]


def due(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """The waiting goals whose wait is over: they start on this pass."""
    return [goal for goal in waiting(conn) if released(conn, goal)]


def claim(conn: psycopg.Connection, goal: dict[str, Any]) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Takes the issues the goal waited for: an ended goal's issue moves to this goal. One another open goal took
    meanwhile is left out and logged for the owner. Returns (the refs now held that were not, for the caller to
    record as issue_added; the sentences for what was left out; the pairs left out, still to claim). Repeating it
    after a failure adds nothing twice."""
    pairs = list(goal.get("start_after_refs") or [])
    if not pairs:
        return [], [], []
    said: list[str] = []
    added = store.add_refs(conn, goal["id"], pairs, said)
    for sentence in said:
        log.info("goal %s, started after others: %s", goal["id"], sentence)
    held = store.holders(conn, [ref for ref, _ in pairs])
    left = [(ref, repo) for ref, repo in pairs if held.get(ref) not in (None, goal["id"])]
    return added, said, left
