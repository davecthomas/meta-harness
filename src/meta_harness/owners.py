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
# Whether the console user asking is an admin. An admin sees no more of another user's work than anyone does.
# They also see what belongs to no goal: the deployment's own tasks and events, such as a deploy's smoke task
# or a change of configuration.
_admin: ContextVar[bool] = ContextVar("mh_asking_admin", default=False)
# Whether this work named who it is for (ask_as or acting_as), nobody included. Work that never named anyone, such
# as a loop a service starts, is told apart by it from a service's own request.
_named: ContextVar[bool] = ContextVar("mh_asking_named", default=False)


def ask_as(user: str | None, role: str | None = None) -> None:
    """Names the console user this request is for, or nobody for a service's own work, and their role as the
    edge sends it. It holds for the request's own task and for the threads and tasks started from it."""
    _asking.set(user.strip().lower() if user and user.strip() else None)
    _admin.set(role == "admin")
    _named.set(True)


# What a service sends another when it calls for a console user: the user, and whether they are an admin. The
# edge names the user with X-MH-Actor and X-MH-Role. A service calling a second service inside that user's
# request sent neither, so the second answered as for a service's own work, with every user's rows: the
# planner's search, activity and pull request routes read the task service that way and showed any user's
# tasks. So every service-to-service client adds these (for_headers) and every service reads them (ask_for).
FOR_USER, FOR_ADMIN = "X-MH-For", "X-MH-For-Admin"


def for_headers() -> dict[str, str]:
    """The headers that carry the asking user to the next service. Empty for a service's own work."""
    who = asking()
    if who is None:
        return {}
    return {FOR_USER: who, **({FOR_ADMIN: "1"} if asking_admin() else {})}


def ask_for(actor: str | None, role: str | None, for_user: str | None, for_admin: str | None) -> None:
    """Names who a request is for, as ask_as does, from what the edge sent (actor, role) or, when a service
    called for a user, from what that service sent (for_user, for_admin). The edge's word comes first."""
    if actor and actor.strip():
        ask_as(actor, role)
    else:
        ask_as(for_user, "admin" if for_user and for_admin == "1" else None)


@contextmanager
def acting_as(user: str | None, admin: bool = False) -> Iterator[None]:
    """For a service's own work done for one owner, such as their Overview report written between visits:
    inside it, the stores read what that owner may see."""
    token = _asking.set(user.strip().lower() if user and user.strip() else None)
    role = _admin.set(admin)
    named = _named.set(True)
    try:
        yield
    finally:
        _asking.reset(token)
        _admin.reset(role)
        _named.reset(named)


def asking_admin() -> bool:
    """Whether the console user asking is an admin."""
    return _admin.get()


def named() -> bool:
    """Whether this work named who it is for: a request, or a service's work for one owner. Nobody counts."""
    return _named.get()


def asking() -> str | None:
    """The console user this work is for, or None when it is a service's own and reads everything."""
    return _asking.get()


def owner_of(goal: dict[str, Any]) -> str:
    """A goal's owner: the one it records, or for a goal from before owners were recorded, its creator."""
    return str(goal.get("owner") or goal.get("created_by") or "").strip().lower()


def owner_of_goal(goal_id: str | None) -> str:
    """The owner of the goal with this id, read from the planner's goals; "" when there is no such goal or no
    goal named. For work done for a task by code that holds the goal's id and not its row: naming its tasks,
    reading its failure. The owner's keys then pay for the model call."""
    if not goal_id:
        return ""
    from meta_harness import db

    with db.connect(autocommit=True) as conn:
        row = conn.execute(
            "SELECT lower(COALESCE(owner, created_by)) FROM planner.goal WHERE id = %s", (goal_id,)
        ).fetchone()
    return str(row[0] or "") if row else ""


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
    if _admin.get():
        return f"({column} IS NULL OR {column} IN ({_MY_GOALS}))", [user]
    return f"{column} IN ({_MY_GOALS})", [user]


def event_clause() -> tuple[str, list[str]] | None:
    """A SQL condition and its values that hold events to those whoever is asking may see. None for a service's
    own work, which reads every event.

    An event is a console user's when it is about one of their goals (its tags or its payload name the goal,
    or it is about one of the goal's tasks), or its payload names them as its owner, as their Overview report
    does. An event about no goal, such as a change of configuration, is no console user's."""
    user = asking()
    if user is None:
        return None
    mine = (
        f"tags->>'goal_id' IN ({_MY_GOALS}) OR payload->>'goal_id' IN ({_MY_GOALS}) "
        f"OR task_id IN (SELECT id FROM tasks.task WHERE goal_id IN ({_MY_GOALS})) OR payload->>'owner' = %s"
    )
    if _admin.get():
        # The deployment's own: about no goal and nobody's, and about no task or a task of no goal.
        nobodys = "tags->>'goal_id' IS NULL AND payload->>'goal_id' IS NULL AND payload->>'owner' IS NULL"
        loose = "task_id IS NULL OR task_id IN (SELECT id FROM tasks.task WHERE goal_id IS NULL)"
        mine += f" OR ({nobodys} AND ({loose}))"
    return f"({mine})", [user, user, user, user]


def sees_goal(conn: Any, goal_id: str | None) -> bool:
    """Whether whoever is asking may see the goal with this id: any goal for a service's own work, and for a
    console user only their own. A row with no goal is not a console user's."""
    user = asking()
    if user is None:
        return True
    if not goal_id:
        return _admin.get()
    return conn.execute(f"SELECT 1 FROM ({_MY_GOALS}) mine WHERE id = %s", (user, goal_id)).fetchone() is not None


def allowed(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may see this goal: its owner, or a service's own work."""
    user = asking()
    return user is None or may_see(user, goal)
