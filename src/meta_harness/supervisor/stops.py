"""Each task that stops stuck, logged once and recorded once.

A task the Task Manager sets aside, or hands to a person because every step it may take is used, is a stop.
A stop is the task's own state. The task's page and the list of what needs the operator say it, and System
health lists only Muxxy's own errors, so the line is INFO with no problem mark. Its template holds the cause (the
situation it stopped in). The next planning run for the repo reads its stops from each task's standing
(planner/stuck_causes.py).

A `task_stopped` event records the same stop, so every sysadmin's Inbox tells of one in another user's goal
(planner/informs.py). Its owner reads it in what needs them, from the task's standing.
"""

import logging
from typing import Any

from meta_harness import owners, said, shown
from meta_harness.events.client import Events
from meta_harness.supervisor.rules import SET_ASIDE, SETS_ASIDE, Decision

log = logging.getLogger("meta_harness.supervisor")

# A failed task whose goal is not running: its goal's resume moves it, so it is not stuck.
NOT_STUCK_KINDS = ("failed_goal_held",)


def stopped(owner: str, situation: str, kind: str) -> bool:
    """Whether a decision means the task stopped stuck: set aside, or handed to a person in a stuck situation.
    The Task Manager still acting on a task in one of those situations (a merge, a review, a start over) is no
    stop."""
    if kind in NOT_STUCK_KINDS:
        return False
    return situation == SET_ASIDE or (owner == "operator" and situation in SETS_ASIDE)


def logged(task_id: str, cause: str, reason: str) -> None:
    """Logs one stop. cause: the situation the task stopped in, before any set aside."""
    template = "a task stopped stuck (" + cause.replace("%", "") + "): %s, because %s"
    log.info(template, task_id, reason)


def recorded(events: Events, task: dict[str, Any], goal: dict[str, Any] | None, decision: Decision) -> None:
    """Logs one stop and records it as a `task_stopped` event: the task, its goal and the goal's owner, the
    situation it stopped in, and what happened in one sentence for a person.

    The event is a sysadmin's to read, so it names no task, goal or owner where the event service looks for one
    (`owners.event_clause`): one that did would reach the goal's readers, and no sysadmin's open console."""
    cause = str(decision.facts.get("cause") or decision.situation)
    logged(task["id"], cause, decision.reason)
    # The first sentence says what happened. The rest tells the goal's owner what to press.
    reason = next(iter(said.sentences(said.say(decision.reason, None, decision.kind, decision.facts).text)), "")
    events.emit(
        "task_stopped",
        {
            "task": task["id"],
            "title": shown.task_name(task),
            "goal": str((goal or {}).get("id") or ""),
            "goal_owner": owners.owner_of(goal or {}),
            "cause": cause,
            "reason": reason,
        },
        actor="supervisor",
    )
