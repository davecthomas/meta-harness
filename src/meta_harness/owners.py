"""Who owns a goal, and what whoever asks may do with it.

Every goal has one owner: the user who created it. Everything made for a goal (its plans, tasks, runs,
events, costs) is its owner's. A person's level for a goal is one of none, read, approve or change, from the one
table of each role's level for each area (access_levels.py). This module says which area a goal is for whoever
asks: their own goal, a goal Muxxy runs on itself, a goal on Muxxy's own repo that another Muxxy dev or an admin
owns, or anyone else's. A goal a person may not read answers as if it did not exist (docs/technical-design.md,
"Users").

A sysadmin also reads every other user's goal, with its tasks, events and costs, while their work reads widely: a
request whose method changes nothing and that is about one goal or task, or lists every goal (`reading`, which
`work.Work.from_request` sets from `inbound.reads_every_goal`). The table says so (access_levels.WHILE_READING): in
any other request, Talk with Muxxy included, and in every other list, no such goal exists for them. So no route that
changes a goal reaches another user's goal, whatever it read first. The one exception is Stop, since a sysadmin must
be able to halt any user's work (access_levels.STOPPERS, `may_stop`): its route checks who asks, then pauses the goal
as the deployment's own work (planner/goal_moves.py stop).

The check is held in one place. A service's request handling names who is asking and their role
(`work.Work.from_request`), once, where it reads the caller's identity. The stores read it (`asking`,
`asking_role`) and leave out what that person may not read, so a new route that reads a goal through its store is
filtered without naming the person itself. Three questions answer what they may do with a goal they read:
`may_read`, `may_approve` and `may_change`. A read is a SQL rule (`goal_clause`, `event_clause`, the row rules in
row_rules.py), built from the same table, so every list follows from it. A change loads its goal through its
store's change load, which asks `may_change`, or `may_approve` for an approval.

Only a console user is held to it: a request the edge forwards for a signed-in person. A service's own work
(a sweep, the Task Manager) and an operator's key name nobody, and read and change everything.

A sysadmin goal (`audience` sysadmin) is Muxxy's own: the Self-healing system goal a sysadmin starts
(planner/self_healing.py), or a goal System health made for one problem before that goal fixed its issues
(health/goals.py), and owned by `system`, a name no console user can have (docs/technical-design.md). An admin, the
sysadmin, changes it, and a Muxxy dev reads it to steer the agents it runs.
"""

import functools
import re
from contextvars import ContextVar
from collections.abc import Collection, Sequence
from typing import Any, Final, LiteralString, NamedTuple, cast

from meta_harness import access_levels
from meta_harness.access_levels import ADMIN, APPROVE, CHANGE, OTHERS_GOAL, OWN_GOAL, READ, SYSTEM_GOAL, TEAM_GOAL

_asking: ContextVar[str | None] = ContextVar("mh_asking", default=None)
# The role of the console user asking (access_levels.ROLES), or "" for work that names nobody. An admin sees no more
# of another user's work than the table gives them. They also see what belongs to no goal: the deployment's own tasks
# and events, such as a deploy's smoke task or a change of configuration.
_role: ContextVar[str] = ContextVar("mh_asking_role", default="")
# Whether this work named who it is for (meta_harness.work), nobody included. Work that never named anyone, such
# as a loop a service starts, is told apart by it from a service's own request.
_named: ContextVar[bool] = ContextVar("mh_asking_named", default=False)
# Whether this work reads widely (work.Work.reading). A sysadmin's such work reads every goal.
_reading: ContextVar[bool] = ContextVar("mh_asking_reading", default=False)

# The owner of a sysadmin goal. No console user can have it: a user signs in with an email, and the users' store
# and the edge refuse it besides (planner/users.py, edge/directory.py).
SYSTEM = "system"
# The audience of a sysadmin goal: a goal Muxxy runs on itself.
SYSADMIN = "sysadmin"


def is_system(user: str | None) -> bool:
    """Whether this name is the system's, which no console user may have."""
    return bool(user) and str(user).strip().lower() == SYSTEM


def for_sysadmin(goal: dict[str, Any]) -> bool:
    """Whether this is a sysadmin goal, one Muxxy runs on itself."""
    return goal.get("audience") == SYSADMIN


# What a service sends another when it calls for a console user: the user, their role, and whether their request
# reads widely. The edge names the user with X-MH-Actor and X-MH-Role. A service calling a second service inside that
# user's request sent neither, so the second answered as for a service's own work, with every user's rows: the
# planner's search, activity and pull request routes read the task service that way and showed any user's
# tasks. So every service-to-service client adds these (for_headers) and every service reads them (work.py).
# An admin is said with X-MH-For-Admin and a user with no role header, as code from before the role says them, so
# while a deploy runs both, the old code reads each right. Only a role those cannot say, a Muxxy dev, adds
# X-MH-For-Role: code before the role reads a Muxxy dev as a user, which reads less. FOR_READING says the user's
# request reads widely (inbound.reads_every_goal), so a sysadmin's read of another user's goal reads its tasks and
# events from the next service too. Any other request sends none.
FOR_USER, FOR_ADMIN, FOR_ROLE, FOR_READING = "X-MH-For", "X-MH-For-Admin", "X-MH-For-Role", "X-MH-For-Reading"


def for_headers() -> dict[str, str]:
    """The headers that carry the asking user to the next service. Empty for a service's own work."""
    who = asking()
    if who is None:
        return {}
    role = asking_role()
    return {
        FOR_USER: who,
        **({FOR_ADMIN: "1"} if role == ADMIN else {}),
        **({FOR_ROLE: role} if role not in (ADMIN, access_levels.USER) else {}),
        **({FOR_READING: "1"} if reading() else {}),
    }


# The names Muxxy's own services act under when they act for themselves: the Task Manager raising a held task's
# limit, the planner's sweep closing a task. No console user can have one: a user signs in with an email.
SERVICE_ACTORS = ("supervisor", "planner", "scheduler", "sweep")


def is_service_actor(actor: str | None) -> bool:
    """Whether this name is one a service acts under for itself."""
    return bool(actor) and str(actor).strip().lower() in SERVICE_ACTORS


def asking_role() -> str:
    """The role of the console user asking (access_levels.ROLES), or "" for work that names nobody."""
    return access_levels.role_of(_role.get()) if _asking.get() is not None else ""


def asking_admin() -> bool:
    """Whether the console user asking is an admin."""
    return asking_role() == ADMIN


def named() -> bool:
    """Whether this work named who it is for: a request, or a service's work for one owner. Nobody counts."""
    return _named.get()


def reading() -> bool:
    """Whether this work reads widely: a read about one goal or task, or of the list of every goal
    (inbound.reads_every_goal). A change, Talk with Muxxy included, never does."""
    return _reading.get()


def reads_every_goal() -> bool:
    """Whether whoever is asking reads every goal now: their role reads another user's goal (access_levels.py), as a
    sysadmin does while their work reads widely."""
    user = asking()
    return user is not None and access_levels.level(asking_role(), OTHERS_GOAL, user, reading()) != access_levels.NONE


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


# The SQL functions the database answers the team's goals with (row_rules.FUNCTIONS makes them): whether a goal's
# repos hold Muxxy's own repo, which each connection names (db.ASKING), and whether a person is a Muxxy dev or an
# admin who may still sign in (planner/users.py is_muxxy_dev). The read rules and the change checks both ask them, so
# the two never disagree on which goals are the team's.
ON_MUXXY_REPO = "planner.on_muxxy_repo"
TEAMMATE = "planner.muxxy_teammate"
# Each goal area a role may read, as a SQL condition on planner.goal's own columns. A person's own goal takes the
# asking user once (%s); a read rule names them with the database's own function instead (row_rules.py).
OWN_SQL = f"(lower(COALESCE(owner, created_by)) = {{user}} AND audience IS DISTINCT FROM '{SYSADMIN}')"
TEAM_SQL: Final = (
    f"(audience IS DISTINCT FROM '{SYSADMIN}' AND {ON_MUXXY_REPO}(repos) "
    f"AND {TEAMMATE}(lower(COALESCE(owner, created_by))))"
)
# Anyone else's goal, as every goal: a role that reads it, the sysadmin, reads every other area and its spend too
# (tests/test_access_levels.py holds the table to that).
AREA_SQL = {SYSTEM_GOAL: f"audience = '{SYSADMIN}'", TEAM_GOAL: TEAM_SQL, OTHERS_GOAL: "true"}


def _on_team(goal: dict[str, Any]) -> bool:
    """Whether the goal works on Muxxy's own repo and its owner is a Muxxy dev or an admin: a goal the Muxxy devs
    share. Reads the database, by the functions the read rules use, unless the goal's repos already say no."""
    from meta_harness import db
    from meta_harness.planner import muxxy_devs

    # The same test as ON_MUXXY_REPO, without a read for the many goals on other repos.
    if goal.get("repos") is not None and not muxxy_devs.on_muxxy(goal["repos"]):
        return False
    with db.session(autocommit=True) as conn:
        if goal.get("repos") is not None:
            row = conn.execute(
                f"SELECT {ON_MUXXY_REPO}(%s::text[]) AND {TEAMMATE}(%s)", (list(goal["repos"]), owner_of(goal))
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT {TEAM_SQL} FROM planner.goal WHERE id = %s", (str(goal.get("id") or ""),)
            ).fetchone()
    return bool(row and row[0])


def area(goal: dict[str, Any], user: str, role: str, on_team: bool | None = None) -> str:
    """Which area of the access table (access_levels.py) a goal is for this person. on_team: whether it is a goal
    the Muxxy devs share, when the caller has read it; read from the database when needed and not given. goal: its
    audience, owner and created_by, and its repos or its id."""
    if for_sysadmin(goal):
        return SYSTEM_GOAL
    if owner_of(goal) == user.strip().lower():
        return OWN_GOAL
    if role in access_levels.readers(TEAM_GOAL) and (on_team if on_team is not None else _on_team(goal)):
        return TEAM_GOAL
    return OTHERS_GOAL


def level(goal: dict[str, Any], on_team: bool | None = None) -> str:
    """What whoever is asking may do with this goal (access_levels.LEVELS): change for a service's own work, and for
    a console user what the table gives their role for the goal's area. on_team as `area` takes it: a list of goals
    gives it from one read (judge)."""
    return _access(goal, on_team).level


class Access(NamedTuple):
    """What whoever is asking may do with one goal (access_levels.LEVELS), and whether they see what it and its tasks
    spent (access_levels.sees_spend)."""

    level: str
    spend: bool


# A field that carries spend: what a goal or a task spent, cost or may spend, and its budget, as a goal row's
# `spent_usd`, `cost_usd`, `max_usd` and `budget_state` do. A reader who may not see a goal's spend is served none of
# them (drop_spend).
SPEND_FIELD = re.compile(r"(^|_)(usd|spent|cost|budget)(_|$)")


def _access(goal: dict[str, Any], on_team: bool | None = None) -> Access:
    """What whoever is asking may do with this goal, and whether they see its spend: everything for a service's own
    work, and for a console user what the table gives their role for the goal's area."""
    user = asking()
    if user is None:
        return Access(CHANGE, True)
    role = asking_role()
    found = area(goal, user, role, on_team)
    return Access(access_levels.level(role, found, user, reading()), access_levels.sees_spend(role, found))


def shows_spend(goal: dict[str, Any], on_team: bool | None = None) -> bool:
    """Whether whoever is asking sees what this goal and its tasks spent. A goal the Muxxy devs share keeps its spend
    its owner's for another Muxxy dev; a reader of a system goal sees its spend, and a sysadmin sees every goal's they
    read."""
    return _access(goal, on_team).spend


def why_no_spend(goal: dict[str, Any]) -> tuple[str, str]:
    """What a person who reads a goal but not its spend is told when they ask for its spend, and who sees it."""
    return "Only the goal's owner sees what it spent.", f"Ask its owner, {owner_of(goal)}."


def spend_shown(goal: dict[str, Any], answer: Any) -> Any:
    """An answer about this goal as whoever is asking is served it: as it is, or without its spend (drop_spend) for
    a reader who may not see the goal's spend. Every route that answers about one goal, its plan or its tasks with
    figures passes its answer here."""
    return answer if shows_spend(goal) else drop_spend(answer)


def drop_spend(value: Any) -> Any:
    """The value with every field that carries spend (SPEND_FIELD) left out, at any depth: what a reader who may not
    see a goal's spend is served of the goal, its tasks or its plan."""
    if isinstance(value, dict):
        return {key: drop_spend(item) for key, item in value.items() if not SPEND_FIELD.search(str(key))}
    if isinstance(value, list):
        return [drop_spend(item) for item in value]
    return value


def hide_spend(rows: Sequence[dict[str, Any]], hidden: Collection[str], key: str = "id") -> None:
    """Leaves out, in place, every spend field of each row whose goal is one of the hidden, by the field that names
    its goal (key): for a list served once each row holds all it shows."""
    for row in rows:
        if str(row.get(key) or "") in hidden:
            kept = drop_spend(row)
            row.clear()
            row.update(kept)


def may_read(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may read this goal, with its tasks, runs, events and costs."""
    return access_levels.at_least(level(goal), READ)


def may_approve(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may approve a change of this goal that waits for them: a pull request's merge, or
    a workflow change's push."""
    return access_levels.at_least(level(goal), APPROVE)


def may_change(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may change this goal or anything of it: its fields, plan, issues and tasks."""
    return access_levels.at_least(level(goal), CHANGE)


def stops() -> bool:
    """Whether whoever is asking may stop a goal they may not change (access_levels.may_stop): a named person in a
    role that may. A service's own work changes every goal, so it pauses one instead."""
    return asking() is not None and access_levels.may_stop(asking_role())


def may_stop(goal: dict[str, Any]) -> bool:
    """Whether whoever is asking may stop this goal: they may stop a goal they may not change (`stops`), and they may
    not change this one, which they would pause instead."""
    return stops() and not access_levels.at_least(access_of(goal), CHANGE)


def area_level(area: str) -> str:
    """What whoever is asking may do with an area of the access table that holds no one goal, such as a configuration
    kind, Muxxy Health or the costs (access_levels.py): change for a service's own work, and for a console user what
    the table gives their role. A route's own check reads it where its answer holds more for some readers than for
    others, such as every user's costs."""
    user = asking()
    return CHANGE if user is None else access_levels.level(asking_role(), area, user)


def reads_area(area: str) -> bool:
    """Whether whoever is asking reads this area of the access table (area_level)."""
    return access_levels.at_least(area_level(area), READ)


def changes_area(area: str) -> bool:
    """Whether whoever is asking changes this area of the access table (area_level): what a need asks of a person
    is held to it too, so no one is asked to make a change they cannot make."""
    return access_levels.at_least(area_level(area), CHANGE)


def access_of(goal: dict[str, Any]) -> str:
    """What whoever is asking may do with the goal (access_levels.LEVELS): the `access` its row carries (`give`), so a
    list asks nothing again, else their level read now (`level`)."""
    return str(goal.get("access") or level(goal))


def _teams(goals: Sequence[dict[str, Any]]) -> dict[str, bool]:
    """Whether each goal is one the Muxxy devs share, by id, for whoever is asking: one read for the whole list, by
    the function the read rules use. Only goals whose rows carry their repos are told; `area` reads any other alone."""
    user, role = asking(), asking_role()
    if user is None or role not in access_levels.readers(TEAM_GOAL):
        return {}
    from meta_harness import db
    from meta_harness.planner import muxxy_devs

    me = user.strip().lower()
    known = [goal for goal in goals if goal.get("repos") is not None]
    maybe = {
        str(goal["id"]): owner_of(goal)
        for goal in known
        if not for_sysadmin(goal) and owner_of(goal) != me and muxxy_devs.on_muxxy(goal["repos"])
    }
    mates: set[str] = set()
    if maybe:
        with db.session(autocommit=True) as conn:
            rows = conn.execute(
                f"SELECT asked FROM unnest(%s::text[]) AS asked WHERE {TEAMMATE}(asked)", (sorted(set(maybe.values())),)
            ).fetchall()
        mates = {str(row[0]) for row in rows}
    return {str(goal["id"]): str(goal["id"]) in maybe and maybe[str(goal["id"])] in mates for goal in known}


def judge(goals: Sequence[dict[str, Any]]) -> dict[str, Access]:
    """What whoever is asking may do with each of these goal rows, by id, and whether they see its spend: one read
    for the whole list, however many of them the Muxxy devs share."""
    teams = _teams(goals)
    return {str(goal["id"]): _access(goal, teams.get(str(goal["id"]))) for goal in goals}


def held(goals: Sequence[dict[str, Any]], wanted: str = CHANGE) -> list[dict[str, Any]]:
    """The goals whoever is asking holds at the wanted level or above: with change, the goals that are theirs to run,
    as a person's own pages (the Overview) show."""
    found = judge(goals)
    return [goal for goal in goals if access_levels.at_least(found[str(goal["id"])].level, wanted)]


def give(goals: list[dict[str, Any]]) -> set[str]:
    """Gives each goal row its `access` for whoever is asking: change, approve or read. The console reads it and
    never works access out from a role. Returns the ids of the goals whose spend they may not see, which the caller
    leaves out (hide_spend) once each row holds all it serves."""
    found = judge(goals)
    for goal in goals:
        goal["access"] = found[str(goal["id"])].level
    return {goal_id for goal_id, access in found.items() if not access.spend}


def _goals(conn: Any, goal_ids: Sequence[str]) -> dict[str, tuple[dict[str, Any], Access]]:
    """Each of these goals that whoever is asking may read, by id: its audience, owner and creator, and their access
    to it. Read in one query, the team's goals with the functions the read rules use."""
    wanted = sorted({goal_id for goal_id in goal_ids if goal_id})
    if not wanted:
        return {}
    rows = conn.execute(
        f"SELECT id, audience, owner, created_by, {TEAM_SQL} FROM planner.goal WHERE id = ANY(%s)",
        (wanted,),
    ).fetchall()
    found = {}
    for row in rows:
        goal = {"id": row[0], "audience": row[1], "owner": row[2], "created_by": row[3]}
        found[str(row[0])] = (goal, _access(goal, bool(row[4])))
    return {goal_id: item for goal_id, item in found.items() if item[1].level != access_levels.NONE}


def levels(conn: Any, goal_ids: Sequence[str]) -> dict[str, str]:
    """What whoever is asking may do with each of these goals, by id. A goal they may not read is left out. A
    service's own work changes every goal, and reads none to say so."""
    return {goal_id: found.level for goal_id, found in accesses(conn, goal_ids).items()}


def accesses(conn: Any, goal_ids: Sequence[str]) -> dict[str, Access]:
    """What whoever is asking may do with each of these goals, by id, and whether they see its spend. A goal they may
    not read is left out. A service's own work changes every goal and sees its spend, and reads none to say so."""
    if asking() is None:
        return {goal_id: Access(CHANGE, True) for goal_id in goal_ids if goal_id}
    return {goal_id: found for goal_id, (_, found) in _goals(conn, goal_ids).items()}


def goal_access(conn: Any, goal_id: str | None) -> tuple[dict[str, Any] | None, Access]:
    """The goal of something, such as a task, with what whoever is asking may do with it and whether they see its
    spend: its audience, owner and creator, and their access. For something of no goal, None and what they may do with
    the deployment's own (`loose`). A goal they may not read has level none."""
    if not goal_id:
        return None, Access(loose(), True)
    found = _goals(conn, [goal_id]).get(goal_id)
    if found is not None:
        return found
    # A service's own work changes everything, a goal whose row is gone included.
    return None, Access(CHANGE, True) if asking() is None else Access(access_levels.NONE, False)


def goal_level(conn: Any, goal_id: str | None) -> tuple[dict[str, Any] | None, str]:
    """The goal of something, such as a task, with what whoever is asking may do with it (goal_access)."""
    goal, found = goal_access(conn, goal_id)
    return goal, found.level


def loose() -> str:
    """What whoever is asking may do with what belongs to no goal, such as a deploy's smoke task: change for an admin
    and a service's own work, and nothing for anyone else."""
    return CHANGE if asking() is None or asking_admin() else access_levels.NONE


def why_not(goal: dict[str, Any], wanted: str = CHANGE) -> tuple[str, str]:
    """What a person told they may not change or approve a goal they read is told, and who can do it: a sysadmin
    for a goal Muxxy runs on itself, and otherwise the goal's owner, or for an approval its owner or a sysadmin."""
    doing = "approve its changes" if wanted == APPROVE else "change it"
    what = f"You can read this goal, but you cannot {doing}."
    if for_sysadmin(goal):
        return what, "Only a sysadmin can do that. Ask a sysadmin."
    owner = owner_of(goal)
    if wanted == APPROVE:
        return what, f"Only its owner, {owner}, or a sysadmin can do that. Ask one of them."
    return what, f"Only its owner, {owner}, can do that. Ask them."


def _areas(role: str, wanted: str = READ, spend: bool = False) -> tuple[str, ...]:
    """The areas beyond a person's own goals whose goals this role holds at the wanted level or above now, whatever
    their trust: an area of access_levels.WHILE_READING only while the work reads widely (reading). With spend, only
    those whose spend it sees too (access_levels.sees_spend)."""
    return tuple(
        found
        for found in AREA_SQL
        if access_levels.at_least(access_levels.TABLE[found].get(role, access_levels.NONE), wanted)
        and (found not in access_levels.WHILE_READING or reading())
        and (not spend or access_levels.sees_spend(role, found))
    )


def _visible(wanted: str = READ, spend: bool = False) -> str:
    """What may_read says, as a SQL condition on planner.goal's own columns that takes the asking user once: their
    own goals, and each area the table lets their role read. wanted: a level above read, such as change for a
    person's own figures. spend: only the goals whose spend they see."""
    shown = [OWN_SQL.format(user="%s")] + [AREA_SQL[found] for found in _areas(asking_role(), wanted, spend)]
    return f"({' OR '.join(shown)})"


def goal_row_clause(changes: bool = False) -> tuple[str, list[str]] | None:
    """A SQL condition on planner.goal's own columns and its values, holding goals to those whoever is asking
    may read, or with changes to those they may change (Only mine on the Goals page). None for a service's own work,
    which reads every goal."""
    user = asking()
    return None if user is None else (_visible(CHANGE if changes else READ), [user])


def _my_goals(wanted: str = READ, spend: bool = False) -> str:
    """The ids of the goals whoever is asking may read, as SQL taking the user once: the one place a query
    outside the planner's goal store asks it. wanted and spend as _visible takes them."""
    return f"SELECT id FROM planner.goal WHERE {_visible(wanted, spend)}"


def goal_clause(column: str = "goal_id", wanted: str = READ, spend: bool = False) -> tuple[str, list[str]] | None:
    """A SQL condition and its values that hold rows to the goals whoever is asking may read, by the column that
    names a row's goal. None for a service's own work, which reads every row. A row with no goal is no console
    user's: it is a service's or an operator's own (a deploy's smoke task), and an admin's. wanted: a level above
    read, such as change for a person's own figures. spend: only the goals whose spend they see."""
    user = asking()
    if user is None:
        return None
    if asking_admin():
        return f"({column} IS NULL OR {column} IN ({_my_goals(wanted, spend)}))", [user]
    return f"{column} IN ({_my_goals(wanted, spend)})", [user]


def held_tasks(conn: Any, task_ids: Sequence[str], wanted: str = CHANGE, spend: bool = False) -> set[str]:
    """Which of these tasks whoever is asking holds at the wanted level or above, by their goals: all of them for a
    service's own work. With change, the tasks that are theirs to run, whose figures a person's own pages add up.
    spend: only those whose goal's spend they see, for figures that carry a cost."""
    clause = goal_clause(wanted=wanted, spend=spend)
    if clause is None:
        return set(task_ids)
    query = f"SELECT id FROM tasks.task WHERE id = ANY(%s) AND {clause[0]}"
    # The clause is this module's own text (goal_clause); every value is a parameter.
    return {str(row[0]) for row in conn.execute(cast(LiteralString, query), [list(task_ids), *clause[1]]).fetchall()}


@functools.cache
def spend_events() -> tuple[str, ...]:
    """The event types that carry spend: each whose schema names a spend field (SPEND_FIELD), and the run reports a
    task's spend is added up from (tasks/spend.py). A reader who may not see a goal's spend reads none of its."""
    from meta_harness.events import types
    from meta_harness.tasks import spend

    def fields(schema: Any) -> set[str]:
        if not isinstance(schema, dict):
            return set()
        found = set((schema.get("properties") or {}).keys())
        nested = [*(schema.get("properties") or {}).values(), schema.get("items"), schema.get("additionalProperties")]
        nested += [*(schema.get("anyOf") or []), *(schema.get("oneOf") or []), *(schema.get("allOf") or [])]
        for part in nested:
            found |= fields(part)
        return found

    named = {
        kind for (kind, _), found in types.by_key().items() if any(map(SPEND_FIELD.search, fields(found.json_schema)))
    }
    return tuple(sorted(named | set(spend.SPEND_EVENT_TYPES)))


def event_clause(own: Sequence[str] = (), everyones: Sequence[str] = ()) -> tuple[str, list[Any]] | None:
    """A SQL condition and its values that hold events to those whoever is asking may read. None for a service's
    own work, which reads every event.

    An event is a console user's when it is about one of the goals they may read (its tags or its payload name the
    goal, or it is about one of the goal's tasks), or its payload names them as its owner, as their Overview report
    does. So a sysadmin goal's events reach whoever reads the goal. An event about no goal is no console user's but an
    admin's, except the Audit page's changes by people that the reader's role reads (access_levels.AUDITED), such as
    a change of a configuration kind they read. Of a goal whose spend stays its owner's, a reader gets every event but
    those that carry spend (spend_events).

    A reader that is sent no payload, only that something changed, is told of more (events/store.py). own: the
    event types that are a person's own, which reach the person who did them, as a change to their settings does.
    everyones: the event types every console user is told of, as a change of configuration is."""
    user = asking()
    if user is None:
        return None

    def about(goals: str) -> str:
        return (
            f"tags->>'goal_id' IN ({goals}) OR payload->>'goal_id' IN ({goals}) "
            f"OR task_id IN (SELECT id FROM tasks.task WHERE goal_id IN ({goals}))"
        )

    if _areas(asking_role()) == _areas(asking_role(), spend=True):
        mine = f"{about(_my_goals())} OR payload->>'owner' = %s"
        values: list[Any] = [user, user, user, user]
    else:
        # A goal they read whose spend stays its owner's (access_levels.sees_spend): its events, less those
        # that carry spend.
        mine = (
            f"({about(_my_goals(spend=True))}) OR (event_type <> ALL(%s) AND ({about(_my_goals())})) "
            "OR payload->>'owner' = %s"
        )
        values = [user, user, user, list(spend_events()), user, user, user, user]
    if asking_admin():
        # The deployment's own: about no goal and nobody's, and about no task or a task of no goal.
        nobodys = "tags->>'goal_id' IS NULL AND payload->>'goal_id' IS NULL AND payload->>'owner' IS NULL"
        loose_tasks = "task_id IS NULL OR task_id IN (SELECT id FROM tasks.task WHERE goal_id IS NULL)"
        mine += f" OR ({nobodys} AND ({loose_tasks}))"
    # The Audit page's changes by people that their role reads (access_levels.AUDITED): the kill switch turned on or
    # off, and a configuration saved or rolled back of a kind they read. A sysadmin reads these as the deployment's
    # own besides, and no one else reads a user invited, a role changed or access ended.
    audited = [
        kind
        for kind, area in access_levels.AUDITED.items()
        if kind != access_levels.CONFIG_CHANGED and reads_area(area)
    ]
    if audited:
        mine += " OR event_type = ANY(%s)"
        values.append(audited)
    kinds = [kind for kind in access_levels.CONFIG_KINDS if reads_area(kind)]
    if kinds and reads_area(access_levels.AUDITED[access_levels.CONFIG_CHANGED]):
        mine += " OR (event_type = %s AND payload->>'kind' = ANY(%s))"
        values += [access_levels.CONFIG_CHANGED, kinds]
    if own:
        mine += " OR (lower(actor) = %s AND event_type = ANY(%s))"
        values += [user, list(own)]
    if everyones:
        mine += " OR event_type = ANY(%s)"
        values.append(list(everyones))
    return f"({mine})", values


def sees_goal(conn: Any, goal_id: str | None) -> bool:
    """Whether whoever is asking may read the goal with this id: any goal for a service's own work, and for a
    console user those the table lets them read. A row with no goal is an admin's."""
    user = asking()
    if user is None:
        return True
    if not goal_id:
        return asking_admin()
    return conn.execute(f"SELECT 1 FROM ({_my_goals()}) mine WHERE id = %s", (user, goal_id)).fetchone() is not None


def owned_tasks(tasks: Sequence[dict[str, Any]], user: str) -> list[dict[str, Any]]:
    """The tasks whose goal this user owns (OWN_SQL, the rule the row rules use), for Activity's Only mine. Muxxy's own
    work is left out: tasks of a sysadmin goal and tasks of no goal. A task's `mine` field is not used, since it is
    also true for Muxxy's own work when a sysadmin asks. Reads the goals as the deployment's own work, so what the
    asker reads widely does not change the answer."""
    from meta_harness import db
    from meta_harness.work import Work

    wanted = sorted({str(task["goal_id"]) for task in tasks if task.get("goal_id")})
    if not wanted:
        return []
    query = f"SELECT id FROM planner.goal WHERE id = ANY(%s) AND {OWN_SQL.format(user='%s')}"
    with db.session(Work.for_deployment("owned tasks"), autocommit=True) as conn:
        # OWN_SQL is this module's own text; the user and the ids are parameters.
        rows = conn.execute(cast(LiteralString, query), (wanted, user.strip().lower())).fetchall()
    mine = {str(row[0]) for row in rows}
    return [task for task in tasks if str(task.get("goal_id") or "") in mine]


def named_goal(goal: dict[str, Any]) -> str:
    """How a goal is named to whoever is asking when it holds something they reach, such as an issue: by its id, or
    for a sysadmin goal they may not read, as the system's. "" for another person's goal they may not read, which is
    never named to them. goal: its id, audience, owner and created_by."""
    if may_read(goal):
        return str(goal["id"])
    return SYSTEM if for_sysadmin(goal) else ""
