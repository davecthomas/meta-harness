"""The epic a goal's plan makes, which its tasks are created under.

The epic carries the goal's label, so a search for the label finds it with its tasks. It is not work to do: no
goal takes it in, plans over it, or waits for it, whichever goal it was made for, since goals may share a
label. It is moved to done once its goal is met.
"""

import asyncio
from typing import Any

from meta_harness import db
from meta_harness.planner import own_edits
from meta_harness.trackers.base import DONE, Issue, TrackerError


def wanted(goal: dict[str, Any], spec: dict[str, Any] | None) -> bool:
    """Whether the goal's plan makes an epic: as its owner chose, else only for a goal with a specification."""
    chosen = goal.get("create_epic")
    return spec is not None if chosen is None else bool(chosen)


def keep(goal_id: str, ref: str) -> None:
    """Record the epic made for the goal, and name it as the parent its plan's issues are created under."""
    from meta_harness.planner import store

    with db.session(autocommit=True) as conn, conn.transaction():
        store.set_parent(conn, goal_id, ref)
        conn.execute("UPDATE planner.goal SET epic_ref = %s WHERE id = %s", (ref, goal_id))


def among(refs: list[str]) -> set[str]:
    """Which of these refs are epics Muxxy made for a goal."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute("SELECT epic_ref FROM planner.goal WHERE epic_ref = ANY(%s)", (refs,)).fetchall()
    return {row[0] for row in rows}


async def without(issues: list[Issue]) -> list[Issue]:
    """The issues, less each one that is an epic Muxxy made for a goal."""
    if not issues:
        return issues
    epics = await asyncio.to_thread(among, [issue.ref for issue in issues])
    return [issue for issue in issues if issue.ref not in epics]


async def close(goal: dict[str, Any], tracker: Any, errors: list[str]) -> bool:
    """Move a met goal's epic to done in its tracker, once. An epic with an open issue the goal set aside is not
    done, and stays open until that issue closes. Returns whether that is settled now. A move that
    fails is added to errors, and the goal's next follow-up tries again."""
    if goal.get("status") != "met":
        return False

    def open_epic() -> str:
        with db.session(autocommit=True) as conn:
            row = conn.execute(
                "SELECT epic_ref FROM planner.goal g WHERE id = %s AND epic_closed_at IS NULL AND NOT EXISTS ("
                "SELECT 1 FROM planner.issue_link l WHERE l.goal_id = g.id AND l.set_aside IS NOT NULL "
                "AND l.state = 'open' AND NOT l.dropped)",
                (goal["id"],),
            ).fetchone()
        return str(row[0] or "") if row else ""

    def closed() -> None:
        with db.session(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal SET epic_closed_at = now() WHERE id = %s", (goal["id"],))

    ref = await asyncio.to_thread(open_epic)
    if not ref:
        return False
    if not getattr(tracker, "tells_status", lambda *_: True)(ref, DONE):
        # The tracker skipped the move: the epic is not saved as closed.
        return False
    try:
        await own_edits.move(tracker, ref, DONE)
    except (TrackerError, ValueError) as err:
        errors.append(f"{ref}: the goal's epic could not be moved to done: {err}")
        return False
    await asyncio.to_thread(closed)
    return True
