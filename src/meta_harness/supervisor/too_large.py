# Created by the meta-harness in run t-30372f9daa0d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""One decision, shared by the supervisor and the planner's auto split: whether a failed task is too large
for one run. Both read it here, so the Task Manager never hands a task to the Goal Planner that the planner
then leaves alone."""

from typing import Any

from meta_harness.config.kinds import remedy_tries
from meta_harness.run_service import routing
from meta_harness.supervisor import failures, ledger

REMEDY = "auto_split"


def too_large(task: dict, events: Any, ref: str | None = None) -> bool:
    """Whether the failed task has no pull request, stopped at a turn or time limit, and is larger than one
    run: past its size's turns on any tier, of high complexity, or last routed to the complex tier. It must
    also have an auto_split try left on its issue (ref, or the task's own). A task that fails any of these is
    the operator's to retry or cancel."""
    # Imported here: the supervisor's loop imports this module.
    from meta_harness.supervisor import loop

    ref = ref or task.get("external_ref") or ""
    if task.get("status") != "failed" or task.get("pr_url") or not ref:
        return False
    if not failures.of(task).out_of_run:
        return False
    if ledger.tries_for_issue(ref, REMEDY) >= remedy_tries(routing.task_policy(), REMEDY):
        return False
    return (
        task.get("complexity") == "high"
        or loop.last_tier(events, task["id"]) == "complex"
        or loop.over_turns(events, task)
    )
