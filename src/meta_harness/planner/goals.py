"""Making a goal: the one way a goal comes to exist (docs/technical-design.md, "Creating a goal").

Every goal the create route in service.py makes, a person's and the Self-healing system goal alike
(self_healing.py), is made here, so each starts the same way: in planning when started, paused when not. No goal is active before its plan is
approved (store.started), whoever made it. `tests/planner/test_starting_work.py` fails code that makes a goal
another way.
"""

import dataclasses
from typing import Any

import psycopg

from meta_harness.planner import goal_moves, plans, start_after, store


def make(
    conn: psycopg.Connection,
    who: str,
    new: store.NewGoal,
    refs: list[tuple[str, str]],
    autonomy: str | None = None,
    said: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Makes the goal, sets its level and takes in the issues picked by ref, in the caller's transaction. Returns
    the goal and the refs it took. autonomy: the goal's level, when not the one its auto_merge says. said: what
    happened to an issue another open goal holds, for the caller to tell. A goal that waits for others
    (new.start_after) keeps the issues those hold, to claim when they end (start_after.py)."""
    if new.start_after and refs:
        refs, later = start_after.hold_for(conn, new.start_after, refs, said if said is not None else [])
        new = dataclasses.replace(new, start_after_refs=[*(new.start_after_refs or []), *later] or None)
    goal = store.create(conn, who, new)
    if autonomy is not None and autonomy != store.autonomy_of(goal):
        goal, _ = store.update(conn, goal["id"], autonomy=autonomy)
    held = store.add_refs(conn, goal["id"], refs, said) if refs else []
    return goal, held


def start_approved(
    conn: psycopg.Connection, goal: dict[str, Any], who: str, source: str
) -> tuple[dict[str, Any], int, dict[str, Any]]:
    """Gives a new goal that runs no planning its empty plan, approved by who, in the caller's transaction, and makes
    it active when it was started: a watching goal (plans.WATCHING) and a pull request goal (plans.PULL_REQUEST).
    Returns the goal, the plan's version and the fields that changed with their old values, for `announce_approved`
    once the transaction commits."""
    plan = plans.save_approved_empty(conn, goal["id"], source, who)
    if goal["status"] != "planning":
        # Saved without starting: resuming it makes it active, since its plan is approved (store.started).
        return store.get(conn, goal["id"]), plan["version"], {}
    moved, changed = store.update(conn, goal["id"], status="active")
    return moved, plan["version"], changed


def announce_approved(events: Any, goal: dict[str, Any], version: int, changed: dict[str, Any], who: str) -> None:
    """Records what `start_approved` did: the plan's approval, and the goal's move to active."""
    events.emit(
        "plan_approved",
        {"goal_id": goal["id"], "version": version, "issues": []},
        actor=who,
        tags={"goal_id": goal["id"]},
    )
    goal_moves.record_change(events, goal, changed, who)


def announce(events: Any, goal: dict[str, Any], held: list[str], actor: str) -> None:
    """Records a goal's making: goal_created, and issue_added for each issue it took. A caller that made the goal
    inside a transaction of its own records it once that commits."""
    events.emit(
        "goal_created",
        {
            "goal_id": goal["id"],
            "title": goal["title"],
            "statement": goal["statement"],
            "repos": goal["repos"],
            "label": goal["label"],
            "modality": goal["modality"],
            "auto_merge": goal["auto_merge"],
            "strict_issues": goal["strict_issues"],
            "tracker": goal["tracker"],
            "tracker_settings": goal["tracker_settings"],
            # A goal made not started is paused (store.create).
            "start": goal["status"] != "paused",
        },
        actor=actor,
    )
    for ref in held:
        events.emit("issue_added", {"ref": ref, "goal_id": goal["id"]}, actor=actor, tags={"goal_id": goal["id"]})
