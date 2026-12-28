"""A goal's budget at work: the sweep's look at what the goal has spent, and the one-step resume.

    GET  /v1/goals/budget-ceiling       the most one goal may spend, for a form that has no goal yet
    POST /v1/goals/{id}/resume-budget   raise a goal's budget so it can go on, by a worked-out amount or add_usd

Each sweep of a goal with a budget adds up what its tasks' runs spent (`attempt_finished`), saves it on the goal
for the API to show, records `goal_budget_reached` the first time the spend reaches the budget (each month, for a
goal whose budget is per month), and moves a `block` goal to `budget_exhausted` at its blocking line. A
`budget_exhausted` goal is swept too, so its pull requests are still watched, and it goes back to `active` once its
line is above what it has spent: an operator raised the budget, switched it to `warn`, or cleared it.

Registered by the planner service's create_app, which hands over what the routes share with the rest.
"""

from meta_harness import spoken
from meta_harness import inbound
from meta_harness import errors
import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import access_levels, db
from meta_harness.config import advanced
from meta_harness.config import store as config_store
from meta_harness.events.client import stable_event_id
from meta_harness import display
from meta_harness.planner import budget, goal_moves, goal_types, store
from meta_harness.tasks import spend


class ResumeIn(BaseModel):
    # What to add to the goal's budget. Left out: the amount is worked out (budget.resume_to).
    add_usd: Decimal | None = Field(default=None, gt=0)
    # The budget to set: an amount that does not depend on the budget the caller last read.
    to_usd: Decimal | None = Field(default=None, gt=0)


def figures(goal: dict, tasks: Any, events: Any, now: datetime | None = None) -> dict:
    """What the goal's runs have spent, its tasks, and the budget a resume would set with how it was worked out.
    now: the moment whose month a watching goal's spend counts from, so a caller reads the spend and its month at
    the same moment."""
    found = tasks.list(None, goal["id"], None)
    costs = spend.goal_costs(goal["id"], goal, found, events.read, now)
    spent = sum(costs.values(), Decimal(0))
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal["id"])
    # A task with no limit of its own counts at Task spend limit with no size, as its run starts with.
    worked = budget.worked_out(spent, found, costs, links, advanced.no_size_limit())
    return {"spent": spent, "tasks": found, "resume": worked}


def _save(
    goal_id: str,
    spent: Decimal,
    resume_to: Decimal | None,
    reached: Decimal | None = None,
    reached_month: date | None = None,
) -> None:
    with db.session(autocommit=True) as conn:
        store.record_spend(conn, goal_id, spent, resume_to, reached, reached_month)


def _recorded(goal: dict, max_usd: Decimal, month: date | None) -> bool:
    """Whether goal_budget_reached was already recorded for this budget, and in this month when the budget is per
    month (month given)."""
    if Decimal(goal["budget_reached_usd"] or -1) != max_usd:
        return False
    return month is None or goal.get("budget_reached_month") == month.isoformat()


def _reached_id(goal_id: str, max_usd: Decimal, month: date | None) -> str:
    """The id of goal_budget_reached: one per budget, and one per month too when the budget is per month, so the
    event service keeps each month's. A goal with no month keeps the id its events have always had."""
    if month is None:
        return stable_event_id("goal_budget_reached", goal_id, str(max_usd))
    return stable_event_id("goal_budget_reached", goal_id, str(max_usd), month.isoformat())


def _move(goal_id: str, origin: str, status: str) -> tuple[dict, dict]:
    with db.session(autocommit=True) as conn:
        return store.update(conn, goal_id, only_if=origin, status=status)


async def check(goal: dict, tasks: Any, events: Any) -> None:
    """A sweep's look at the goal's budget: save its spend, record the budget reached, and block or unblock it.
    Changes goal["status"] when it moves the goal."""
    if goal["status"] not in ("active", "budget_exhausted"):
        return
    line, spent = None, Decimal(0)
    if goal.get("max_usd") is not None:
        now = datetime.now(UTC)
        found = await asyncio.to_thread(figures, goal, tasks, events, now)
        spent, max_usd = found["spent"], Decimal(goal["max_usd"])
        mode = budget.mode_in_effect(goal)
        line = budget.block_at(max_usd, mode, goal["budget_overage_percent"])
        # A watching goal's budget is per month, so reaching it is recorded once a month. Any other goal's, once.
        month = spend.month_start(now).date() if goal_types.takes_in(goal) else None
        reached = None
        if spent >= max_usd and not _recorded(goal, max_usd, month):
            # Recorded before it is saved as recorded: a failed emit is tried again at the next sweep.
            events.emit(
                "goal_budget_reached",
                {
                    "goal_id": goal["id"],
                    "spent_usd": str(spent),
                    "max_usd": str(max_usd),
                    "mode": mode,
                    "block_at": str(line) if line is not None else None,
                },
                actor="planner",
                tags={"goal_id": goal["id"]},
                event_id=_reached_id(goal["id"], max_usd, month),
            )
            reached = max_usd
        resume_to = Decimal(found["resume"]["to"]) if spent >= max_usd else None
        await asyncio.to_thread(_save, goal["id"], spent, resume_to, reached, month if reached else None)
    blocked = line is not None and spent >= line
    if blocked == (goal["status"] == "budget_exhausted"):
        return
    # A goal its budget let go goes back to work under its plan, or is planned first when it has none (started).
    origin, status = ("active", "budget_exhausted") if blocked else ("budget_exhausted", store.started(goal))
    moved, changed = await asyncio.to_thread(_move, goal["id"], origin, status)
    if not changed:
        return
    goal_moves.record_change(events, moved, changed, "planner")
    goal["status"] = moved["status"]


async def wake_held(found: list[dict], tasks: Any, who: str) -> list[str]:
    """Answers each of the goal's running tasks held for the goal's budget with raise, so it looks at the budget
    again at once rather than at its next recheck. found: the goal's tasks, as the Task API serves them, each
    held one with its `budget_request`. Returns the tasks told."""
    told = []
    for task in found:
        held = task["status"] == "running" and task.get("waiting_on") == "budget"
        if not held or (task.get("budget_request") or {}).get("for") != "goal":
            continue
        try:
            await asyncio.to_thread(tasks.budget, task["id"], "raise", actor=who)
        except Exception:  # noqa: BLE001 - the task looks again by itself within its next recheck
            continue
        told.append(task["id"])
    return told


async def changed(goal: dict, tasks: Any, events: Any, who: str) -> None:
    """After an operator changes a goal's budget: look at it at once, as a sweep would, so the goal's status, its
    standing and the budget a resume would set are those of the new budget, and wake the tasks held for it."""
    await check(goal, tasks, events)
    if goal["max_usd"] is not None:
        await wake_held(await asyncio.to_thread(tasks.list, None, goal["id"], None), tasks, who)


CEILING_SPOKEN = spoken.Spoken(
    "Says the most one goal may spend.",
    ("what is the goal budget ceiling", "what is the most a goal can spend", "show the budget ceiling"),
)

RESUME_BUDGET_SPOKEN = spoken.Spoken(
    "Raises the goal's budget so its tasks start and carry on. With no amount, the planner works it out.",
    (
        "raise the goal's budget",
        "raise the budget by {add_usd} and carry on",
        "carry on with the goal and raise its budget",
    ),
    takes={"goal_id": spoken.Input.goal(), "add_usd": spoken.Input.amount(), "to_usd": spoken.Input.amount()},
)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    change_with: Callable[..., tuple[dict, dict]],
    events: Any,
    tasks: Any,
) -> None:
    """Adds the resume route. change_with(goal_id, who, event_extra, **fields) changes a goal and records
    goal_changed, as the service's other routes do."""

    @app.get("/v1/goals/budget-ceiling", openapi_extra=spoken.route(CEILING_SPOKEN))
    async def budget_ceiling(who: str = Depends(operator)) -> dict:
        """The most one goal may spend (the task policy's max_goal_usd), so New goal and Change goal can hold a
        budget to it before Save. The same amount a saved goal's `budget_ceiling` says."""
        ceiling = await asyncio.to_thread(config_store.goal_spend_ceiling)
        return {"ceiling_usd": str(Decimal(ceiling).quantize(budget.CENT))}

    # The goal's own read, GET /v1/goals/{goal_id}, is added earlier and would take "budget-ceiling" for a goal's
    # id: this route goes in front of it.
    app.router.routes.insert(0, app.router.routes.pop())

    @app.post("/v1/goals/{goal_id}/resume-budget", openapi_extra=spoken.route(RESUME_BUDGET_SPOKEN))
    async def resume_budget(goal_id: str, body: ResumeIn | None = None, who: str = Depends(operator)) -> dict:
        """Raise the budget of a goal that is over it or stopped by it, so the goal can go on: to a worked-out
        budget, or by add_usd. A budget_exhausted goal becomes active, and its running tasks held for the
        goal's budget are told to look again at once. The answer says the old budget, the new one and how it
        was worked out."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal.get("budget_policy") == "track":
            raise errors.NotNow("the budget policy only tracks spend, so no goal is stopped: nothing to resume")
        if goal.get("max_usd") is None:
            raise errors.NotNow("the goal has no budget, so nothing stops it for what it has spent: nothing to resume")
        if goal["status"] not in ("active", "budget_exhausted"):
            raise errors.NotNow(
                f"the goal is {goal['status']}, not stopped by its budget, so there is nothing to resume"
            )
        with inbound.reading("what the goal has spent", "Try again"):
            found = await asyncio.to_thread(figures, goal, tasks, events)
        spent, old = found["spent"], Decimal(goal["max_usd"])
        mode, percent = goal["budget_mode"], goal["budget_overage_percent"]
        if budget.state(old, mode, percent, spent, goal["status"]) == "ok":
            raise errors.NotNow(
                f"the goal has spent {display.money(spent)} of its {display.money(old)} budget: nothing to resume"
            )
        add = body.add_usd if body else None
        target = body.to_usd if body else None
        if target is not None:
            if target <= old:
                raise errors.NotNow(
                    f"the goal's budget is already {display.money(old)}, so {display.money(target)} is not a raise. Set an amount above "
                    f"{display.money(old)}"
                )
            new, how = target, f"set to the {display.money(target)} asked for"
        elif add is not None:
            new, how = old + add, f"{display.money(old)} plus the {display.money(add)} asked for"
        else:
            new, how = Decimal(found["resume"]["to"]), found["resume"]["how"]
        # No raise passes the most one goal may spend: the budget goes as far as the ceiling, and no further.
        ceiling = Decimal(goal.get("budget_ceiling") or config_store.goal_spend_ceiling())
        if new > ceiling:
            if old >= ceiling:
                raise errors.NotNow(
                    f"the goal's budget is already {display.money(old)}, the most one goal may spend. Raise that amount "
                    "in the task policy (Configuration, Task policy) if it needs more, or start a new goal "
                    "for the work left"
                )
            new, how = ceiling, f"{how}, held to {display.money(ceiling)}, the most one goal may spend"
        line = budget.block_at(new, mode, percent)
        if spent >= line:
            raise errors.NotNow(
                f"a budget of {display.money(new)} stops the goal at {display.money(line)}, and it has already spent {display.money(spent)}. "
                "Set a higher budget"
            )
        fields: dict[str, Any] = {"max_usd": new}
        if goal["status"] == "budget_exhausted":
            fields["status"] = store.started(goal)
        await asyncio.to_thread(lambda: change_with(goal_id, who, {"resumed": True}, **fields))
        await asyncio.to_thread(_save, goal_id, spent, None)
        told = await wake_held(found["tasks"], tasks, who)
        return {
            "goal": goal_types.as_served(await asyncio.to_thread(load, goal_id)),
            "from": str(old),
            "to": str(new),
            "spent_usd": str(spent.quantize(budget.CENT)),
            "how": how,
            "tasks_told": told,
        }
