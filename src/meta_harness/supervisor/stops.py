"""Each task that stops stuck, logged once for System health, which groups the stops by cause.

A task the Task Manager sets aside, or hands to a person because every step it may take is used, is a stop.
Its log line's template holds the cause (the situation it stopped in), so System health keeps one problem for
each cause, counts the tasks it named, and offers File issue and Fix it, as it does for any logged defect. A stop
is marked a defect: Muxxy did not take the task home.
"""

import logging

from meta_harness.supervisor.rules import SET_ASIDE, SETS_ASIDE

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
    """Logs one stop. cause: the situation the task stopped in, before any set aside; it names the problem."""
    template = "a task stopped stuck (" + cause.replace("%", "") + "): %s, because %s"
    log.warning(template, task_id, reason, extra={"problem": "defect"})
