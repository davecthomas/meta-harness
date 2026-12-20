"""Raising a task's own spend limit once, within bounds, when it is held for it.

A run that cannot start for the task's spend limit holds the task and says how much it needs (budget_request).
The supervisor answers it itself when the raise is small and safe: it is for the task's own limit, never the
goal's budget; the new limit is at most twice the old one; and the goal's budget has room for the raise. The
raise goes to twice the limit where the ceiling and the goal's budget have room, so the task is not held again
at its next run. Each raise is counted at every level (the task policy's `remedies.raise_limit`). Past any of
those, or once its tries are used, the hold is the operator's, and where the goal asks nobody the hold ends
(end_hold.py). The most one task may spend holds at every level, and a goal's budget is never raised by a
remedy.
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from meta_harness import budget_request
from meta_harness.config.kinds import remedy_tries
from meta_harness import display
from meta_harness.planner.store import MERGES_ITSELF, autonomy_of
from meta_harness.run_service import routing
from meta_harness.supervisor import ledger, moves
from meta_harness.supervisor.remedies import Context, Outcome, Remedy
from meta_harness.tasks.client import TaskApiError

# The most a raise multiplies the task's spend limit by.
MOST = Decimal(2)


def asked(task: dict) -> tuple[Decimal, Decimal] | None:
    """The held task's spend limit and the limit its next run needs, or None when the hold is not for the
    task's own limit. Both are the task's whole limit, as the Task API holds it: the hold's own sentence
    counts from what the task had left when its workflow started, which is less by what earlier runs spent."""
    request = budget_request.parse(task.get("status_reason"))
    if not request or request.get("for") != "task":
        return None
    limit = Decimal(str(task.get("max_usd") or request["limit_usd"]))
    return limit, limit + Decimal(request["add_usd"])


def over_ceiling(task: dict) -> bool:
    """Whether the held task's next run needs more than the task policy lets one task spend: no raise can
    lift the hold."""
    from meta_harness.config import store as config_store

    found = asked(task)
    return found is not None and found[1] > config_store.task_spend_ceiling()


def for_task(task: dict) -> bool:
    """Whether the task is held for its own spend limit, not its goal's budget: the supervisor's `own_limit`, read
    by budget_request's one rule for which budget a hold names."""
    return budget_request.held_for(task.get("status_reason")) == "task"


def raise_to(task: dict, goal: dict | None) -> Decimal | None:
    """The limit the supervisor may raise the held task to, or None when it may not: the hold is not for the
    task's own limit, the run needs more than twice it or more than one task may spend, or the goal's budget
    has no room for what the run needs. It is twice the limit, less where the most one task may spend or the
    goal's budget leaves less room, and never under what the run needs."""
    from meta_harness.config import store as config_store

    found = asked(task)
    if found is None:
        return None
    limit, needs = found
    if limit <= 0 or over_ceiling(task) or needs > limit * MOST:
        return None
    most = min(limit * MOST, config_store.task_spend_ceiling())
    if goal and goal.get("max_usd") is not None:
        room = Decimal(str(goal["max_usd"])) - Decimal(str(goal.get("spent_usd") or 0))
        if room < needs - limit:
            return None
        most = min(most, limit + room)
    return max(needs, most)


# How long the Task Manager may take to raise a limit before the budget hold's buttons come back: the window of
# every step it says it is taking (moves.CLAIMED_FOR).
RAISES_WITHIN = moves.CLAIMED_FOR
RAISING = "The Task Manager is raising this task's limit."
NOT_RAISED = "The Task Manager did not raise this task's limit within 2 minutes, so it is up to you now."


def will_raise(task: dict, goal: dict | None) -> bool:
    """Whether the Task Manager will raise this held task's limit: the checks the remedy makes. The hold is for
    the task's own limit, the task policy gives raise_limit tries, the raise is within its bounds (raise_to),
    and a try is left, at every level. The task is not stopping and its goal not canceled.
    The supervisor's rules read it too (loop.py), so the page and the remedy cannot disagree."""
    if task.get("cancel_requested") or (goal or {}).get("status") == "canceled":
        return False
    most = remedy_tries(routing.task_policy(), "raise_limit")
    if raise_to(task, goal) is None or most <= 0:
        return False
    # A raise the Task API keeps refusing gives way: the hold ends, or is the person's.
    return ledger.tries(task["id"], "raise_limit") < most and not ledger.gave_way(task["id"], "raise_limit")


def for_page(task: dict, goal: dict | None, now: datetime | None = None) -> dict | None:
    """What the budget hold shows about the Task Manager's raise, served with the task; None when it will not
    raise this task's limit. While it is about to, `raising` is true and `says` names it and `until` is when the
    window ends, so the page reads the task again then: the hold shows no buttons that raise or choose. Once the
    hold is older than RAISES_WITHIN with no raise (moves.claim_holds), `raising` is false and `says` gives the
    reason the buttons are back: the task's served moves then offer the hold's answers (moves.claim_passed)."""
    if task.get("waiting_on") != "budget" or not will_raise(task, goal):
        return None
    since = task.get("updated_at")
    started = datetime.fromisoformat(str(since)) if since else None
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if moves.claim_holds(started, now or datetime.now(UTC)):
        ends = moves.claim_ends(started)
        return {"raising": True, "says": RAISING, "until": ends.isoformat() if ends is not None else None}
    return {"raising": False, "says": NOT_RAISED}


class RaiseLimit(Remedy):
    id = "raise_limit"

    def of(self, task: dict) -> int | None:
        return remedy_tries(routing.task_policy(), self.id)

    def tries(self, task: dict) -> int:
        return ledger.tries(task["id"], self.id)

    async def apply(self, ctx: Context) -> Outcome | None:
        to = raise_to(ctx.task, ctx.goal)
        if to is None:
            raise ValueError("the raise this hold needs is more than the Task Manager may make")
        was = asked(ctx.task)[0]
        # The owner may have answered the hold since this pass read it: then their answer stands, and the
        # limit is raised once. The Task API refuses a raise that is not above the limit it has.
        now = await asyncio.to_thread(ctx.supervisor.tasks.get, ctx.task["id"])
        if now.get("waiting_on") != "budget" or Decimal(str(now.get("max_usd") or was)) != was:
            return None
        try:
            await asyncio.to_thread(ctx.supervisor.tasks.budget, ctx.task["id"], "raise", str(to), "supervisor")
        except TaskApiError as err:
            if err.status == 409:
                return None
            raise
        return Outcome(
            "started",
            f"raised its spend limit from {display.money(was)} to {display.money(to)}",
            "it keeps going; if it reaches this limit too, "
            + (
                "I end its wait and take its next step"
                if autonomy_of(ctx.goal or {}) in MERGES_ITSELF
                else "I will ask you"
            ),
        )
