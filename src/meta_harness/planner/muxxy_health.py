"""Tells every console when how Muxxy itself is doing changes, as anyone may read it: the tasks and goals the Task
Manager and the planner could not check (GET /v1/supervisor), and how many problems Muxxy has (GET
/v1/sysadmin/health-brief).

Only a sysadmin hears the events of System health's problems, which name what was logged. So `muxxy_health_changed`
reaches everyone and holds the part that changed, never what it says (events/types.py EVERYONES). It is recorded when
what a part says is not what was last told.
"""

import asyncio
from typing import Any

from meta_harness import db, passes
from meta_harness.events.client import Events
from meta_harness.health import brief

CHANGED = "muxxy_health_changed"
# The parts: the Task Manager's last check of every task, the goals whose turn could not finish, and the brief of
# Muxxy's problems.
TASK_MANAGER, GOALS, PROBLEMS = "task_manager", "goals", "problems"


class Told:
    """What each part said when every console was last told of it. The first look at a part is told too: what the
    planner before this one told is not known."""

    def __init__(self, events: Events) -> None:
        self._events = events
        self._said: dict[str, Any] = {}

    def tell(self, part: str, says: Any) -> None:
        """Records the event when the part says something else now."""
        if part in self._said and self._said[part] == says:
            return
        self._said[part] = says
        self._events.emit(CHANGED, {"part": part}, actor="planner")

    def task_manager(self, last: dict[str, Any]) -> None:
        """What the Task Manager's last check of every task could not do. A check that fails again is told again, since
        its sentence says when the next one comes (said.supervisor_failed)."""
        self.tell(TASK_MANAGER, (last.get("error") and last.get("failed_at"), last.get("errors")))

    def goals(self, turns: dict[str, dict[str, Any]]) -> None:
        """What each goal's last turn could not do. turns: each goal's last turn, as GET /v1/supervisor reads it."""
        self.tell(GOALS, {goal_id: turn["errors"] for goal_id, turn in turns.items() if turn["errors"]})

    def problems(self) -> None:
        """How many problems Muxxy has, of which kind, where and how far each fix is. When one was last logged is left
        out: the page shows that as it was when it read the brief."""
        with db.session() as conn:
            found = brief.read(conn)
        counted = [{key: value for key, value in line.items() if key != "last_seen"} for line in found["lines"]]
        self.tell(PROBLEMS, {**found, "lines": counted})


def start(told: Told) -> asyncio.Task[Any]:
    """Looks at the brief again each time a problem changed, its issue was filed or its code was checked. A line that
    was only logged is not in the brief until System health has read it, which is a change of its problem."""
    return passes.on(
        "health brief",
        lambda woken: asyncio.to_thread(told.problems),
        on=("health_problem_changed", "health_issue_filed", "health_problem_checked"),
    )
