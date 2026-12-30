"""What an event's turn of the planner's sweep pass works on: the goals the event is about, and which of them wait for
the timer's turn.

The timer's turn goes over every goal. An event's turn takes the goal its events named through the same steps, and
gives each other goal they reach (`goals_of`) a turn of its own (service.woken_sweep). An event says where to look,
and each step decides from the records, as on the timer.

A step that could not finish is done again at the goal's next turn, and what it does again may be paid for, such as a
model's pick of a goal's repos. So a goal with one is left to the timer, however many events name it (`tries_again`,
`waits_for_timer`): a goal that keeps failing costs what it costs on the timer alone. An event's turn asks before it
lists the goal and again once it holds it, since the step may have failed while the turn waited for the goal.
"""

from typing import Any

import psycopg

from meta_harness.passes import Woken
from meta_harness.planner.plan_holds import HELD_WAIT

# The goals with a step to do again, since the timer's last turn began. Kept in memory: a planner that restarts starts
# with the timer's turn.
_unfinished: set[str] = set()
# Those the timer's turn that runs now took over when it began, until it ends. An event's turn runs beside it
# (passes.every, beside_timer) and may reach such a goal before the timer's turn does: it leaves the goal to that turn,
# or the step would be done again twice in one turn of the timer.
_retrying: set[str] = set()

# The fields of a goal, as goal_changed names them.
STATUS, BUDGET = "status", "max_usd"


def status_changed(event: dict[str, Any]) -> bool:
    """Whether a goal_changed event says the goal's status changed. One is recorded for every edit of a goal, and only
    its status moves other work: a goal that starts, pauses or ends."""
    return STATUS in _changed(event)


def moves_tasks(event: dict[str, Any]) -> bool:
    """Whether a goal_changed event says something the Task Manager acts on: the goal's status, or its budget, which a
    task that ran out of it waits for."""
    return bool({STATUS, BUDGET} & set(_changed(event)))


def _changed(event: dict[str, Any]) -> dict[str, Any]:
    return (event.get("payload") or {}).get("changes") or {}


def switch_changed(event: dict[str, Any]) -> bool:
    """Whether a kill_switch_changed event may let a stopped task start, or keep it from starting. A drain that begins
    does neither: a start then waits for its end."""
    return (event.get("payload") or {}).get("mode") != "drain"


def goals_of(conn: psycopg.Connection, woken: Woken) -> set[str]:
    """The goals the events of a turn reach: each goal they name, each that works in a repo they name, the goal that
    holds an issue they name, and each goal with an issue that waits on that one, by its text, its plan or its hold."""
    rows = conn.execute(
        "SELECT goal.id FROM planner.goal AS goal WHERE goal.id = ANY(%(goals)s) "
        "OR EXISTS (SELECT 1 FROM unnest(goal.repos) AS repo WHERE lower(repo) = ANY(%(repos)s)) "
        "UNION SELECT link.goal_id FROM planner.issue_link AS link WHERE link.goal_id IS NOT NULL "
        "AND NOT link.dropped AND (link.ref = ANY(%(issues)s) OR link.depends_on && %(issues)s "
        "OR link.plan_depends_on && %(issues)s OR link.held_cause = ANY(%(waits)s))",
        {
            "goals": list(woken.goals),
            "repos": [repo.lower() for repo in woken.repos],
            "issues": list(woken.issues),
            "waits": [f"{HELD_WAIT}{ref}" for ref in woken.issues],
        },
    ).fetchall()
    return {goal_id for (goal_id,) in rows}


def tries_again(goal_id: str) -> None:
    """Notes that a step of the goal's turn could not finish, so its next turn does it again. That turn is the timer's.
    A step whose failure is only logged, and that may pay for a model call each time, says so here."""
    _unfinished.add(goal_id)


def waits_for_timer(goal_id: str) -> bool:
    """Whether events leave the goal to the timer: to its next turn (`tries_again`), or to the one that runs now and
    began with the goal's step to do again."""
    return goal_id in _unfinished or goal_id in _retrying


def timer_turn() -> None:
    """The timer's turn begins: it goes over every goal, and each one that fails again notes it again. Events still
    leave the goals it began with to it, until it ends (`timer_turn_ended`)."""
    _retrying.clear()
    _retrying.update(_unfinished)
    _unfinished.clear()


def timer_turn_ended() -> None:
    """The timer's turn ended: it has been over every goal, so only those that failed again are left to the next."""
    _retrying.clear()
