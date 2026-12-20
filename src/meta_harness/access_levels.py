"""Each role's level for each area of Muxxy: the one table that decides access (docs/technical-design.md, "Users").

A person's level for a thing is one of four, each holding the ones before it:

- none: they never see it, and it answers as if it did not exist;
- read: they see it and change nothing;
- approve: read, and they approve a pull request that waits for them (its merge, or a workflow change's push);
- change: they do everything the thing offers.

The role is the console user's: `admin` (the sysadmin), `muxxy_dev` or `user` (planner/users.py). The table holds
the goals' areas. `owners.py` says which area a goal is for whoever asks, and asks this table for their level. A new
role, or a new level for a role, is one line here.
"""

from __future__ import annotations

# The roles, as the edge sends them (X-MH-Role) and the users' store keeps them (planner/users.py ROLES).
ADMIN, MUXXY_DEV, USER = "admin", "muxxy_dev", "user"
ROLES = (ADMIN, MUXXY_DEV, USER)

# The levels, lowest first: each holds the ones before it.
NONE, READ, APPROVE, CHANGE = "none", "read", "approve", "change"
LEVELS = (NONE, READ, APPROVE, CHANGE)

# The goals' areas. A person's own goal (OWN_GOAL). A goal Muxxy runs on itself: the Self-healing system goal and
# System health's goals (SYSTEM_GOAL, `audience` sysadmin, owned by `system`). A goal on Muxxy's own repo that another
# person owns, a Muxxy dev or an admin (TEAM_GOAL): the devs work on that repo together. Anyone else's goal
# (OTHERS_GOAL).
OWN_GOAL, SYSTEM_GOAL, TEAM_GOAL, OTHERS_GOAL = "own_goal", "system_goal", "team_goal", "others_goal"

TABLE: dict[str, dict[str, str]] = {
    OWN_GOAL: {ADMIN: CHANGE, MUXXY_DEV: CHANGE, USER: CHANGE},
    SYSTEM_GOAL: {ADMIN: CHANGE, MUXXY_DEV: READ, USER: NONE},
    TEAM_GOAL: {ADMIN: APPROVE, MUXXY_DEV: APPROVE, USER: NONE},
    OTHERS_GOAL: {ADMIN: READ, MUXXY_DEV: NONE, USER: NONE},
}
# The areas whose level holds only while the work reads widely: a read about one goal or task, or of the list of
# every goal (work.Work.reading, inbound.reads_every_goal). A sysadmin reads another user's goal on its own page and
# in the Goals list. Outside such a read their level is none, so a change, and every other list (the Tasks page,
# Activity, Search, costs, needs, the Overview), finds no such goal.
WHILE_READING = frozenset({OTHERS_GOAL})
# The roles whose approve holds only once the person is trusted. Until then they read.
APPROVE_NEEDS_TRUST = frozenset({MUXXY_DEV})
# The areas whose spend stays its owner's, and the roles it stays hidden from: a Muxxy dev who reads another dev's
# goal on Muxxy's own repo sees its plan, tasks and history, and none of what it or its tasks spent. A reader of a
# system goal sees its spend, and a sysadmin sees what every goal they read spent.
SPEND_HIDDEN: dict[str, frozenset[str]] = {TEAM_GOAL: frozenset({MUXXY_DEV})}
# The roles that may stop any goal they may not change, whatever their level for it. A sysadmin must be able to halt
# any user's work: Stop pauses the goal for a reason its owner reads, and its owner resumes it (planner/goal_moves.py
# stop). It is the one change a role makes to a goal it may not change, and it widens no level above: a sysadmin
# still reads another user's goal only in a read, and changes nothing else of it.
STOPPERS = frozenset({ADMIN})


def is_trusted(user: str) -> bool:
    """Whether this Muxxy dev is trusted to approve another dev's change. The trust score in docs/specs/muxxy-devs.md
    answers it. Until that score is built, no Muxxy dev is trusted, so only an admin approves."""
    return False


def level(role: str, area: str, user: str, reading: bool = False) -> str:
    """The level this person, in this role, has for this area, while their work reads widely or not (reading). A
    role the table does not name has none, and so does an area of WHILE_READING outside such a read."""
    if area in WHILE_READING and not reading:
        return NONE
    found = TABLE[area].get(role, NONE)
    if found == APPROVE and role in APPROVE_NEEDS_TRUST and not is_trusted(user):
        return READ
    return found


def at_least(found: str, wanted: str) -> bool:
    """Whether a level holds another: change holds approve, approve holds read, and read holds none."""
    return LEVELS.index(found) >= LEVELS.index(wanted)


def readers(area: str) -> tuple[str, ...]:
    """The roles that read this area at least, whatever their trust: the roles the read rules let see it, for an area
    of WHILE_READING while their work reads widely."""
    return tuple(role for role in ROLES if at_least(TABLE[area].get(role, NONE), READ))


def sees_spend(role: str, area: str) -> bool:
    """Whether a person in this role who reads a goal of this area sees what it and its tasks spent (SPEND_HIDDEN)."""
    return role not in SPEND_HIDDEN.get(area, frozenset())


def may_stop(role: str) -> bool:
    """Whether a person in this role may stop any goal they may not change (STOPPERS). One who may change a goal
    pauses it instead."""
    return role in STOPPERS


def role_of(role: str | None) -> str:
    """A role as a service reads it: one the table names, and a user for any other value, so a role the code does
    not know grants nothing."""
    return role if role in ROLES else USER
