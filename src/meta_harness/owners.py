"""Who owns a goal, who may see it and who may change it.

Every goal has one owner: the user who created it. Everything made for a goal (its plans, tasks, runs,
events, costs) is its owner's. A console user reads and acts on their own goals only, and a goal they do not
own answers as if it did not exist (docs/technical-design.md, "Users").

A sysadmin also reads every other user's goal, with its tasks, events and costs, while their work reads widely: a
request whose method changes nothing and that is about one goal or task, or lists every goal (`reading`, which
`work.Work.from_request` sets from `inbound.reads_every_goal`). Any other request, Talk with Muxxy included, is a
change, and a change, like every other list, is held to the goals its user may change (`may_change`): their own,
and for a sysadmin the sysadmin goals. So no route that changes a goal can reach another user's, whatever it
reads first, and a list outside one goal's page shows a sysadmin their own work. The one exception is a sysadmin's
Stop of another user's goal, which pauses it as the deployment's own work once its route has checked who asks
(planner/goal_moves.py stop).

The check is held in one place. A service's request handling names who is asking (`work.Work.from_request`),
once, where it reads the caller's identity. The stores read it (`asking`) and leave out what that user may not see. So a new
route that reads a goal through its store is filtered without naming the user itself.

Only a console user is held to it: a request the edge forwards for a signed-in person. A service's own work
(a sweep, the Task Manager) and an operator's key name nobody, and read everything.

Sharing a goal later is one more clause in `may_see`: no caller changes.

A sysadmin goal (`audience` sysadmin) is Muxxy's own: the Self-healing system goal a sysadmin starts
(planner/self_healing.py), or a goal System health made for one problem before that goal fixed its issues
(health/goals.py), and owned by `system`, a name no console user can have (docs/technical-design.md). Only a sysadmin sees it, its tasks,
events and costs: an admin is the sysadmin. `may_see`, `goal_clause` and `event_clause` say so, and every list
follows from them.
"""

from contextvars import ContextVar
from collections.abc import Sequence
from typing import Any

from psycopg.rows import tuple_row

_asking: ContextVar[str | None] = ContextVar("mh_asking", default=None)
# Whether the console user asking is an admin. An admin reads another user's work only while their work reads
# widely (_reading). They also see what belongs to no goal: the deployment's own tasks and events, such as a
# deploy's smoke task or a change of configuration.
_admin: ContextVar[bool] = ContextVar("mh_asking_admin", default=False)
# Whether this work named who it is for (meta_harness.work), nobody included. Work that never named anyone, such
# as a loop a service starts, is told apart by it from a service's own request.
_named: ContextVar[bool] = ContextVar("mh_asking_named", default=False)
# Whether this work reads widely (work.Work.reading). A sysadmin's such work reads every goal.
_reading: ContextVar[bool] = ContextVar("mh_asking_reading", default=False)

# The owner of a sysadmin goal. No console user can have it: a user signs in with an email, and the users' store
# and the edge refuse it besides (planner/users.py, edge/directory.py).
SYSTEM = "system"
# The audience of a sysadmin goal: only a sysadmin sees it.
SYSADMIN = "sysadmin"


def is_system(user: str | None) -> bool:
    """Whether this name is the system's, which no console user may have."""
    return bool(user) and str(user).strip().lower() == SYSTEM


def for_sysadmin(goal: dict[str, Any]) -> bool:
    """Whether this is a sysadmin goal, which only a sysadmin sees."""
    return goal.get("audience") == SYSADMIN


# What a service sends another when it calls for a console user: the user, and whether they are an admin. The
# edge names the user with X-MH-Actor and X-MH-Role. A service calling a second service inside that user's
# request sent neither, so the second answered as for a service's own work, with every user's rows: the
# planner's search, activity and pull request routes read the task service that way and showed any user's
# tasks. So every service-to-service client adds these (for_headers) and every service reads them (work.py).
# FOR_READING says the user's request reads widely (inbound.reads_every_goal), so a sysadmin's read of another user's
# goal reads its tasks and events from the next service too. Any other request sends none, and the next service
# holds it to the user's own goals.
FOR_USER, FOR_ADMIN, FOR_READING = "X-MH-For", "X-MH-For-Admin", "X-MH-For-Reading"


def for_headers() -> dict[str, str]:
    """The headers that carry the asking user to the next service. Empty for a service's own work."""
    who = asking()
    if who is None:
        return {}
    return {FOR_USER: who, **({FOR_ADMIN: "1"} if asking_admin() else {}), **({FOR_READING: "1"} if reading() else {})}


# The names Muxxy's own services act under when they act for themselves: the Task Manager raising a held task's
# limit, the planner's sweep closing a task. No console user can have one: a user signs in with an email.
SERVICE_ACTORS = ("supervisor", "planner", "scheduler", "sweep")


def is_service_actor(actor: str | None) -> bool:
    """Whether this name is one a service acts under for itself."""
    return bool(actor) and str(actor).strip().lower() in SERVICE_ACTORS


def asking_admin() -> bool:
    """Whether the console user asking is an admin."""
    return _admin.get()


def named() -> bool:
    """Whether this work named who it is for: a request, or a service's work for one owner. Nobody counts."""
    return _named.get()


def reading() -> bool:
    """Whether this work reads widely: a read about one goal or task, or of the list of every goal
    (inbound.reads_every_goal). A change, Talk with Muxxy included, never does."""
    return _reading.get()


def reads_every_goal() -> bool:
    """Whether whoever is asking reads every goal now: a sysadmin whose work reads widely (may_see)."""
    return _admin.get() and _reading.get()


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

    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT lower(COALESCE(owner, created_by)) FROM planner.goal WHERE id = %s", (goal_id,)
        ).fetchone()
    return str(row[0] or "") if row else ""


def may_change(user: str, goal: dict[str, Any], admin: bool = False) -> bool:
    """Whether this user may change this goal or act on it: its owner, and for a sysadmin goal a sysadmin and
    nobody else, its owner's name included."""
    if for_sysadmin(goal):
        return admin
    return owner_of(goal) == user.strip().lower()


def may_see(user: str, goal: dict[str, Any], admin: bool = False, reading: bool = False) -> bool:
    """Whether this user may read this goal: whoever may change it, and a sysadmin whose work reads widely, who
    reads every goal. A change stays with whoever may_change says."""
    return (admin and reading) or may_change(user, goal, admin)


def _visible(changes: bool = False) -> str:
    """What may_see says, or with changes what may_change says, as a SQL condition on planner.goal's own columns
    that takes the asking user once."""
    mine = f"(lower(COALESCE(owner, created_by)) = %s AND audience IS DISTINCT FROM '{SYSADMIN}')"
    if not _admin.get():
        return mine
    if reads_every_goal() and not changes:
        # Every goal. The condition still takes the user once, as every caller passes it.
        return f"({mine} OR TRUE)"
    return f"({mine} OR audience = '{SYSADMIN}')"


def goal_row_clause(changes: bool = False) -> tuple[str, list[str]] | None:
    """A SQL condition on planner.goal's own columns and its values, holding goals to those whoever is asking
    may see, or with changes to those they may change. None for a service's own work, which reads every goal.
    Sharing later widens this as it widens may_see."""
    user = asking()
    return None if user is None else (_visible(changes), [user])


def _my_goals() -> str:
    """The ids of the goals whoever is asking may see, as SQL taking the user once: the one place a query
    outside the planner's goal store asks it."""
    return f"SELECT id FROM planner.goal WHERE {_visible()}"


def goal_clause(column: str = "goal_id") -> tuple[str, list[str]] | None:
    """A SQL condition and its values that hold rows to the goals whoever is asking may see, by the column that
    names a row's goal. None for a service's own work, which reads every row. A row with no goal is no console
    user's: it is a service's or an operator's own (a deploy's smoke task)."""
    user = asking()
    if user is None:
        return None
    if _admin.get():
        return f"({column} IS NULL OR {column} IN ({_my_goals()}))", [user]
    return f"{column} IN ({_my_goals()})", [user]


def event_clause(own: Sequence[str] = (), everyones: Sequence[str] = ()) -> tuple[str, list[Any]] | None:
    """A SQL condition and its values that hold events to those whoever is asking may see. None for a service's
    own work, which reads every event.

    A sysadmin goal's events are a sysadmin's: about one of the goals they may see (goal_clause).

    An event is a console user's when it is about one of their goals (its tags or its payload name the goal,
    or it is about one of the goal's tasks), or its payload names them as its owner, as their Overview report
    does. An event about no goal, such as a change of configuration, is no console user's.

    A reader that is sent no payload, only that something changed, is told of more (events/store.py). own: the
    event types that are a person's own, which reach the person who did them, as a change to their settings does.
    everyones: the event types every console user is told of, as a change of configuration is."""
    user = asking()
    if user is None:
        return None
    goals = _my_goals()
    mine = (
        f"tags->>'goal_id' IN ({goals}) OR payload->>'goal_id' IN ({goals}) "
        f"OR task_id IN (SELECT id FROM tasks.task WHERE goal_id IN ({goals})) OR payload->>'owner' = %s"
    )
    values: list[Any] = [user, user, user, user]
    if _admin.get():
        # The deployment's own: about no goal and nobody's, and about no task or a task of no goal.
        nobodys = "tags->>'goal_id' IS NULL AND payload->>'goal_id' IS NULL AND payload->>'owner' IS NULL"
        loose = "task_id IS NULL OR task_id IN (SELECT id FROM tasks.task WHERE goal_id IS NULL)"
        mine += f" OR ({nobodys} AND ({loose}))"
    if own:
        mine += " OR (lower(actor) = %s AND event_type = ANY(%s))"
        values += [user, list(own)]
    if everyones:
        mine += " OR event_type = ANY(%s)"
        values.append(list(everyones))
    return f"({mine})", values


def sees_goal(conn: Any, goal_id: str | None) -> bool:
    """Whether whoever is asking may see the goal with this id: any goal for a service's own work, and for a
    console user only their own. A row with no goal is not a console user's."""
    user = asking()
    if user is None:
        return True
    if not goal_id:
        return _admin.get()
    return conn.execute(f"SELECT 1 FROM ({_my_goals()}) mine WHERE id = %s", (user, goal_id)).fetchone() is not None


def named_goal(goal: dict[str, Any]) -> str:
    """How a goal is named to whoever is asking when it holds something they reach, such as an issue: by its id, or
    for a sysadmin goal they may not see, as the system's. "" for another person's goal, which is never named to
    them. goal: its id, audience, owner and created_by."""
    if allowed(goal):
        return str(goal["id"])
    return SYSTEM if for_sysadmin(goal) else ""


def allowed(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may see this goal: its owner, a sysadmin for a sysadmin goal and for every goal
    while their work reads widely, or a service's own work."""
    user = asking()
    return user is None or may_see(user, goal, _admin.get(), _reading.get())


def changeable(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may change this goal: its owner, a sysadmin for a sysadmin goal, or a service's
    own work. What a person may do with a goal (goal_moves.moves) and what it asks of them (needs.for_reader)
    follow from this."""
    user = asking()
    return user is None or may_change(user, goal, _admin.get())


def changeable_goals(conn: Any, goal_ids: Sequence[str]) -> set[str]:
    """Which of these goals whoever is asking may change (changeable), in one read: for each task row, which says
    whether its reader may change it (`mine`)."""
    ids = sorted({str(i) for i in goal_ids if i})
    clause = goal_row_clause(changes=True)
    if not ids or clause is None:
        return set(ids)
    where, params = clause
    with conn.cursor(row_factory=tuple_row) as cur:
        found = cur.execute(f"SELECT id FROM planner.goal WHERE id = ANY(%s) AND {where}", [ids, *params]).fetchall()
    return {str(row[0]) for row in found}
