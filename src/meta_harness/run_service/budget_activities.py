"""Budget holds: what a task's goal has left to spend, and marking a task as waiting on an operator for budget.

A task's spend limit and its goal's budget used to be checked only before work started: a run that reached the
limit failed in the middle of its work, and a goal's tasks, each started while the goal still had budget, could
together spend several times it. The RunTask workflow now asks before every run, behind its `budget-hold`
patch. When the task or the goal has too little left for the run, the task waits, still running, marked
`waiting_on: budget`, until an operator raises the limit or ends it.

What a goal has left is measured to its blocking line, its budget plus its allowed overage, which the planner
works out and serves as `budget_block_at`. What it has already granted to runs that have not finished counts
against it too (goal_grants): spend is recorded only when a run ends, so tasks asking one after another were
each promised the same money. A goal whose budget only warns caps no run and holds none, and
neither does any goal while the deployment's budget policy is `track`.
"""

import asyncio
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.run_service import goal_grants
from meta_harness.run_service.shared import StatusReceipt
from meta_harness.run_service.task_activities import _spend_limit, _task_api_error, _tasks
from meta_harness.tasks import spend as task_spend
from meta_harness.tasks.client import TaskApiError
from meta_harness import clients


@dataclass
class GoalBudget:
    """A goal's budget as a run finds it. max_usd is "" when the goal has none, so nothing is held for it."""

    max_usd: str = ""
    spent_usd: str = "0"
    # The goal's tasks that are running now, this one included: what is left is shared among them.
    running: int = 1
    # The spend the goal stops at: its budget plus its allowed overage. "": the budget itself.
    block_at: str = ""
    # What the goal has granted to its other running tasks' unfinished runs: not spent yet, and not to grant twice.
    granted_usd: str = "0"
    # The most this task could spend of a grant: its own spend limit. "": not known, so no less is granted.
    task_limit_usd: str = ""
    # Parallel first runs only: how many of those asked for fit in what the goal has left (-1: not asked, or no
    # budget to fit), what each is granted, and what the goal has left after its other tasks' grants.
    fit: int = -1
    run_usd: str = ""
    left_usd: str = ""

    def share(self) -> Decimal | None:
        """What this task's next run may spend of the goal's budget: an equal share of what the goal has left
        before its blocking line, and never more than is left once the other tasks' unfinished grants are
        taken off, so the grants in force together never pass the line. No more than the task's own spend
        limit either, so a task holds back only what it could spend. None when the goal has no budget."""
        if not self.max_usd:
            return None
        left = Decimal(self.block_at or self.max_usd) - Decimal(self.spent_usd)
        share = left / max(self.running, 1)
        if left > 0:
            share = min(share, left - Decimal(self.granted_usd))
        if self.task_limit_usd:
            share = min(share, Decimal(self.task_limit_usd))
        return share.quantize(Decimal("0.0001"))


@dataclass
class BudgetHold:
    task_id: str
    # Why the task waits, shown as its status reason; "" ends the wait, and reason says what happens next.
    waiting: bool
    reason: str
    # What it waits on an operator for: budget, or review (a review held before its fix run).
    on: str = "budget"
    attempt: int | None = None


def measured(goal: dict[str, Any], spent: Decimal, running: int, task: dict[str, Any] | None) -> GoalBudget:
    """The goal's budget with nothing granted to others yet. running: how many of its tasks run, the one that asks
    included. task: the one that asks. A goal with no blocking line has no budget here: it only warns, or the budget
    policy only tracks spend."""
    if goal.get("max_usd") is None or ("budget_block_at" in goal and goal["budget_block_at"] is None):
        return GoalBudget()
    return GoalBudget(
        max_usd=str(goal["max_usd"]),
        spent_usd=str(spent),
        running=max(running, 1),
        block_at=str(goal.get("budget_block_at") or ""),
        task_limit_usd=_spend_limit(task) if task else "",
    )


def _goal_budget(goal_id: str, task_id: str = "", runs: int = 0, run_usd: Decimal = Decimal(0)) -> GoalBudget:
    """The goal's budget as task_id's next run finds it, with that run's share written down as granted. With
    no task_id nothing is written: the budget is only read. With runs, the task asks for that many parallel runs
    of run_usd each instead: as many as fit in what the goal has left are written down as granted, as one grant,
    and the budget says how many (fit)."""
    goal = clients.planner().get(goal_id)
    # No blocking line: the goal only warns at its budget, or the budget policy only tracks spend.
    if goal.get("max_usd") is None or ("budget_block_at" in goal and goal["budget_block_at"] is None):
        return GoalBudget()
    events = clients.events("run_service")

    def read() -> tuple[GoalBudget, set[str]]:
        """The budget with nothing granted to others yet, and the goal's running tasks."""
        tasks = _tasks().list(None, goal_id, None)
        running = {task["id"] for task in tasks if task["status"] == "running"}
        mine = next((task for task in tasks if task["id"] == task_id), None)
        spent = task_spend.goal_spent(goal_id, goal, tasks, events.read)
        return measured(goal, spent, len(running), mine), running

    if not task_id:
        return read()[0]
    # One task at a time reads what the goal has left and takes its share of it.
    with goal_grants.locked(goal_id) as conn:
        budget, running = read()
        budget = replace(budget, granted_usd=str(goal_grants.outstanding(conn, goal_id, running - {task_id})))
        if runs:
            left = Decimal(budget.block_at or budget.max_usd) - Decimal(budget.spent_usd) - Decimal(budget.granted_usd)
            fit = min(runs, int(left // run_usd)) if left > 0 and run_usd > 0 else 0
            goal_grants.reserve(conn, task_id, goal_id, run_usd * fit)
            return replace(budget, fit=fit, run_usd=str(run_usd), left_usd=str(max(left, Decimal(0))))
        # Only a task of the goal holds a share of it back.
        if budget.task_limit_usd:
            goal_grants.reserve(conn, task_id, goal_id, budget.share() or Decimal(0))
    return budget


@activity.defn
async def goal_budget(goal_id: str) -> GoalBudget:
    """The goal's budget, what its tasks' runs have spent and been granted, and how many of its tasks are
    running. The share it leaves the asking task, whose workflow this is, is held for that task's next run."""
    try:
        return await asyncio.to_thread(_goal_budget, goal_id, activity.info().workflow_id)
    except TaskApiError as err:
        raise _task_api_error(err) from err
    except Exception as err:  # noqa: BLE001 - an unreachable planner or event service is retried
        raise ApplicationError(f"could not read goal {goal_id}'s budget: {err}", type="BudgetUnavailable") from err


@dataclass
class ParallelRequest:
    """A task's ask for parallel first runs: how many, and what each is granted."""

    goal_id: str
    runs: int
    run_usd: str


@activity.defn
async def goal_parallel_budget(request: ParallelRequest) -> GoalBudget:
    """The goal's budget with how many of the task's parallel first runs fit in what the goal has left, the
    other running tasks' grants counted. What those runs are granted is held for them until the first is recorded."""
    task_id: str = activity.info().workflow_id or ""
    try:
        return await asyncio.to_thread(_goal_budget, request.goal_id, task_id, request.runs, Decimal(request.run_usd))
    except TaskApiError as err:
        raise _task_api_error(err) from err
    except Exception as err:  # noqa: BLE001 - an unreachable planner or event service is retried
        raise ApplicationError(
            f"could not read goal {request.goal_id}'s budget: {err}", type="BudgetUnavailable"
        ) from err


@activity.defn
async def budget_hold(hold: BudgetHold) -> StatusReceipt | None:
    """Marks the running task as waiting on an operator for budget, or as waiting no longer, with why."""
    waiting_on = hold.on if hold.waiting else ""
    try:
        task = await asyncio.to_thread(
            lambda: _tasks().set_status(hold.task_id, "running", hold.reason, waiting_on=waiting_on)
        )
        return StatusReceipt.for_write(task, hold.attempt)
    except TaskApiError as err:
        raise _task_api_error(err) from err
