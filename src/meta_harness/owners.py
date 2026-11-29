"""Who owns a goal, and who may see it.

Every goal has one owner: the user who created it. Everything made for a goal (its plans, tasks, runs,
events, costs) is its owner's. A console user reads and acts on their own goals only, and a goal they do not
own answers as if it did not exist (docs/specs/multi-user.md).

The check is held in one place. A service's request handling names who is asking (`ask_as`), once, where it
reads the caller's identity. The stores read it (`asking`) and leave out what that user may not see. So a new
route that reads a goal through its store is filtered without naming the user itself.

Only a console user is held to it: a request the edge forwards for a signed-in person. A service's own work
(a sweep, the Task Manager) and an operator's key name nobody, and read everything.

Sharing a goal later is one more clause in `may_see`: no caller changes.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_asking: ContextVar[str | None] = ContextVar("mh_asking", default=None)


def ask_as(user: str | None) -> None:
    """Names the console user this request is for, or nobody for a service's own work. It holds for the
    request's own task and for the threads and tasks started from it."""
    _asking.set(user.strip().lower() if user and user.strip() else None)


@contextmanager
def acting_as(user: str | None) -> Iterator[None]:
    """For a service's own work done for one owner, such as their Overview report written between visits:
    inside it, the stores read what that owner may see."""
    token = _asking.set(user.strip().lower() if user and user.strip() else None)
    try:
        yield
    finally:
        _asking.reset(token)


def asking() -> str | None:
    """The console user this work is for, or None when it is a service's own and reads everything."""
    return _asking.get()


def owner_of(goal: dict[str, Any]) -> str:
    """A goal's owner: the one it records, or for a goal from before owners were recorded, its creator."""
    return str(goal.get("owner") or goal.get("created_by") or "").strip().lower()


def may_see(user: str, goal: dict[str, Any]) -> bool:
    """Whether this user may read or act on this goal. Today: only its owner."""
    return owner_of(goal) == user.strip().lower()


# The goals a user may see, as SQL: the one place a query outside the planner's goal store asks it. Sharing
# later widens this as it widens may_see.
_MY_GOALS = "SELECT id FROM planner.goal WHERE lower(COALESCE(owner, created_by)) = %s"


def goal_clause(column: str = "goal_id") -> tuple[str, list[str]] | None:
    """A SQL condition and its values that hold rows to the goals whoever is asking may see, by the column that
    names a row's goal. None for a service's own work, which reads every row. A row with no goal is no console
    user's: it is a service's or an operator's own (a deploy's smoke task)."""
    user = asking()
    if user is None:
        return None
    return f"{column} IN ({_MY_GOALS})", [user]


def sees_goal(conn: Any, goal_id: str | None) -> bool:
    """Whether whoever is asking may see the goal with this id: any goal for a service's own work, and for a
    console user only their own. A row with no goal is not a console user's."""
    user = asking()
    if user is None:
        return True
    if not goal_id:
        return False
    return conn.execute(f"SELECT 1 FROM ({_MY_GOALS}) mine WHERE id = %s", (user, goal_id)).fetchone() is not None


def allowed(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may see this goal: its owner, or a service's own work."""
    user = asking()
    return user is None or may_see(user, goal)
