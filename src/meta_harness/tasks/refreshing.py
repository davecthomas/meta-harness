"""Before a stopped task starts again, the planner gives it its issue's text as it is now (planner/refresh.py), so what
it runs from is what the issue says. The planner reads the issue in its tracker, so every start asks for this before it
locks the task's row, never under the lock.

A merge asks for nothing. It writes no code, and a reviewed pull request does not wait for a tracker."""

from typing import Any

import psycopg

from meta_harness import clients, errors
from meta_harness.health import dispatch
from meta_harness.stop_steps import steps
from meta_harness.tasks.client import TaskApiError
from meta_harness.work import Work

READS = Work.for_deployment("what a task's issue says before the task starts")


class IssueUnread(errors.OutsideError):
    """What the task's issue says now is not known, since the planner or the issue's tracker did not answer."""


def require_start(conn: psycopg.Connection, task: dict, operation: str = "retry") -> None:
    """Check before any tracker work or new attempt, including starts that need no issue refresh."""
    if not dispatch.live(conn):
        return
    with READS.run():
        result = clients.planner().health_start(task, operation)
    if result["state"] not in ("ordinary", "allowed"):
        raise errors.NotNow(result["reason"])


def ahead(task: dict[str, Any], step: str, person: bool) -> list[str]:
    """Has the task take its issue's text before a start of it, and returns the open issues the start has to wait for.
    step: the Task API's request (steps.py). person: a person asked for the start. For one of the Task Manager's own,
    what else holds the task is left to the scheduler, whose hold is on the task's page until it ends.

    Raises:
        NotNow: Its issue holds a person's start, and says why.
        IssueUnread: What its issue says is not known. Nothing starts from words that may be old.
    """
    from meta_harness.tasks import store

    if not task.get("goal_id") or step == steps.MERGE or task["status"] not in store.RETRYABLE:
        return []
    try:
        found = ask(task["id"], step == steps.RESTART or not task["pr_url"], person)
    except TaskApiError as err:
        if err.status == 404:
            # A planner from before it could be asked, as during a deploy: the task runs from the text it has.
            return []
        raise IssueUnread(f"{err.detail} Nothing was started.", "Try again in a minute") from err
    except errors.OutsideError as err:
        raise IssueUnread(
            "Muxxy could not check the task's issue, so nothing was started.", "Try again in a minute"
        ) from err
    if person and found["state"] == "held":
        raise errors.NotNow(f"Nothing was started: {found['why']}")
    return found["waits"]


def ask(task_id: str, anew: bool, person: bool) -> dict[str, Any]:
    """The planner's answer (planner/refresh.py Found)."""
    with READS.run():
        return clients.planner().refresh(task_id, anew, person)
