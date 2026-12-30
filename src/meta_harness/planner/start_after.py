# Created by the meta-harness in run t-69afc756a986:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Start after: a goal saved to wait for other goals, and the rule for when it starts.

A goal saved with `start_after` is paused and never started until every goal it names is met or canceled
(`released`). It then starts as Start does. A goal started while another goal in its area runs plans against
a main that lacks that goal's changes; one that waits plans against main as it is once they end.

An issue an awaited goal holds is kept in the waiting goal's `start_after_refs` and claimed when the wait ends
(`claim`), so the waiting goal plans over it. The wait is over only when the goal also has something to plan
(`over`): a goal whose pending issues all went to other open goals stays paused with its wait until one of them
lets an issue go. A start that finds nothing to plan never puts back a wait that is over, so no goal goes from
paused to planning and back on every pass. This module decides the rule; service.py runs it as a pass and as
part of Start, and `goals.make` sorts the picked issues with `hold_for`.
"""

import logging
from typing import Any

import psycopg

from meta_harness.planner import specs, store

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
    """What a goal's read says of its wait: each goal it waits for, then each other open goal that holds an issue
    it waits to take, since it waits for that goal to let the issue go too. So the owner sees why a goal whose
    awaited goals ended has not started. Each comes with its title (its statement's start when it has none), its
    status and `holds`, the pending issues it holds. A goal the asker cannot read, or that is gone, has no title
    and the status `unknown`. Another person's goal has no id either (owners.named_goal), and is told by whose it
    is."""
    pending = [ref for ref, _ in goal.get("start_after_refs") or []]
    held = store.holders(conn, pending)
    ids = list(goal.get("start_after") or [])
    for ref in pending:
        if held.get(ref) not in (None, goal["id"], *ids):
            ids.append(held[ref])
    found = []
    for goal_id in ids:
        holds = [ref for ref in pending if held.get(ref) == goal_id]
        try:
            other = store.get(conn, goal_id)
            name = other.get("title") or (other.get("statement") or "")[:120]
            found.append({"id": goal_id, "title": name, "status": other["status"], "holds": holds})
        except store.NotFound:
            whose = "" if goal_id else store.ANOTHERS
            found.append({"id": goal_id, "title": whose, "status": "unknown", "holds": holds})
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


def waits(goal: dict[str, Any]) -> bool:
    """Whether the goal, as it is now, is paused and waits for others."""
    return goal["status"] == "paused" and bool(goal.get("start_after"))


def waiting(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """The paused goals that wait for others, whether or not those have ended."""
    return [goal for goal in store.list_goals(conn, ["paused"]) if waits(goal)]


def plannable(conn: psycopg.Connection, goal: dict[str, Any]) -> bool:
    """Whether a waiting goal has something to plan once it starts. One that waits to take no issue has what its
    start reads: its label, the issues it holds and its text. One that waits to take issues has something once
    one of them is held by no other open goal, or when it holds an open issue now or plans from text. While its
    pending issues are all held elsewhere it has nothing: a start would find nothing to plan and stop again."""
    pending = [ref for ref, _ in goal.get("start_after_refs") or []]
    if not pending:
        return True
    held = store.holders(conn, pending)
    if any(held.get(ref) in (None, goal["id"]) for ref in pending):
        return True
    if any(link["state"] == "open" for link in store.links(conn, goal["id"])):
        return True
    return specs.from_text(conn, goal)


def startable(conn: psycopg.Connection, goal: dict[str, Any]) -> bool:
    """Whether Start on a waiting goal would find something to plan now, so its need offers Start now only then
    (actions.for_goal). What the release pass waits for counts (plannable), and so does a label: a start reads the
    label's open issues, whoever holds the issues the goal waits to take. The release pass leaves the label out
    for a goal that waits to take issues, since a start that found the label empty would end that wait and give
    those issues up (keep_wait)."""
    return bool(goal.get("label")) or plannable(conn, goal)


def over(conn: psycopg.Connection, goal: dict[str, Any]) -> bool:
    """Whether a goal's wait is over: every goal it waits for has ended, and it has something to plan. The
    release pass starts a goal on this alone, and a start that found nothing puts back only a wait that is not
    over, so the pass never starts the same goal into nothing again."""
    return released(conn, goal) and plannable(conn, goal)


def due(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """The waiting goals whose wait is over: they start on this pass."""
    return [goal for goal in waiting(conn) if over(conn, goal)]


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
