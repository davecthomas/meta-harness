"""The items of a goal's What's left that someone started a goal from, each kept as it was shown (start_items.py).

Starting a goal changes the list the item was on. A new goal that takes an issue an ended goal left deletes the
ended goal's record of it (store.add_refs), and the planner writes its suggestions again without the one that was
started. So each started item is kept in `planner.started_item`, and the next-steps read draws it from there with
the goal it started. The table's key, the goal and the item, is what makes starting an item twice make one goal.

A goal started from a suggestion before this table was made, or by the release before it while a deploy runs both,
names the suggestion in its own row (`planner.goal.from_step`). `of` reads those too, with the new goal's title and
statement, which were the suggestion's.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors
from meta_harness.planner import goal_types, store

# What an item is: a suggestion the planner wrote, an issue a review's findings went on, or an issue the goal left.
STEP = "step"
FOLLOW_UP = "follow_up"
LEFT = "left_issue"


class Taken(errors.NotNow):
    """Another start took one of these items first, while this one was being saved."""


@dataclass(frozen=True)
class Item:
    """An item as its goal's What's left shows it. key: a suggestion's step id, or an issue's ref. shown: the rest
    of its row, which its kind says (whats_left.drawn, next_steps.drawn)."""

    kind: str
    key: str
    title: str
    reason: str = ""
    shown: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Started:
    """An item a goal was started from. goal: that goal's id, title and status, with when it started, its stage and how
    it ended (goal_types.stage_and_ending), or None when whoever is asking may not see it. goal_id: its id, for code
    to compare and never to show."""

    item: Item
    goal_id: str
    goal: dict[str, str | None] | None


def record(conn: psycopg.Connection, goal_id: str, items: Iterable[Item], started_goal: str) -> None:
    """Keeps the items of goal_id that started_goal was started from, in the transaction that saves that goal.

    Raises:
        Taken: One of them started another goal already. The save ends with it, so no second goal is made.
    """
    for item in items:
        kept = conn.execute(
            "INSERT INTO planner.started_item (goal_id, key, kind, title, reason, shown, started_goal) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (goal_id, key) DO NOTHING",
            (goal_id, item.key, item.kind, item.title, item.reason, Jsonb(item.shown), started_goal),
        )
        if not kept.rowcount:
            name = item.title or item.key
            raise Taken(f'"{name}" started another goal just now. Reload the page to see it')


def _goal(row: dict[str, Any]) -> dict[str, str | None] | None:
    """The started goal, from a row that joins it: None when the row rules hide it from whoever is asking."""
    if row["id"] is None:
        return None
    return {
        "id": row["id"],
        "title": store.goal_title(row["goal_title"], row["statement"]),
        "status": row["status"],
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        **goal_types.stage_and_ending(row),
    }


def of(goal_id: str) -> dict[str, Started]:
    """The goal's started items by key, in the order they were started."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT i.key, i.kind, i.title, i.reason, i.shown, i.started_goal, g.id, g.title AS goal_title, "
            f"g.statement, g.status, g.started_at, {goal_types.columns('g')} "
            "FROM planner.started_item i LEFT JOIN planner.goal g ON g.id = i.started_goal "
            "WHERE i.goal_id = %s ORDER BY i.started_at, i.key",
            (goal_id,),
        )
        found = {
            row["key"]: Started(
                Item(row["kind"], row["key"], row["title"], row["reason"], row["shown"]),
                row["started_goal"],
                _goal(row),
            )
            for row in cur.fetchall()
        }
        cur.execute(
            f"SELECT id, title AS goal_title, statement, status, started_at, {goal_types.columns()}, from_step "
            "FROM planner.goal "
            "WHERE from_goal = %s AND from_step IS NOT NULL ORDER BY created_at",
            (goal_id,),
        )
        for row in cur.fetchall():
            title = store.goal_title(row["goal_title"], row["statement"])
            step = Item(STEP, row["from_step"], title, shown={"statement": row["statement"]})
            found.setdefault(step.key, Started(step, row["id"], _goal(row)))
    return found
