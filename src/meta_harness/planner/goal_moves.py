"""What a person may do to a goal now, how the goal stands against its budget, and what canceling it does.

The goal's page once chose its own buttons from the goal's status in the browser (Pause for an active goal,
Resume for a paused one, Raise budget by its own sum of spend), and the budget alert added up what was spent
and decided whether the budget stops the goal. Those are the services' decisions, made once here and served
with the goal: `moves` (best first), `budget_alert`, and the cancel dialog's counts (`cancel_effect`).

No step here is one Muxxy takes by itself at any level of autonomy: pausing, starting, resuming, reopening and
canceling a goal are its owner's, and so is its budget, which is a hard cap that only the owner raises (yolo.py
stops at it). So the moves do not change with autonomy. An outside system that holds the goal's work holds no
goal control: the owner can still pause or cancel it.

Every change to a goal is recorded the same way, by `record_change`, whoever makes it: a person, the sweep, the
budget, a deprovisioned owner's pause or the plan review setting.
"""

import json
from decimal import Decimal
from typing import Any

from meta_harness.events.client import Events

# Every move a goal can offer, with what its button does. The console holds each one's label.
MOVES = {
    "build": "Build what the plan created: the goal adds the plan's issues and starts their tasks.",
    "start": "Start the goal: it reads its issues, or plans them, and starts their tasks.",
    "resume": "Make the goal active again, so its tasks start.",
    "raise_budget": "Raise the goal's budget so its tasks start and carry on.",
    "reopen": "Reopen the goal: it makes new tasks for its open issues.",
    "sweep": "Read the goal's issues from its tracker now, without waiting for its next regular read.",
    "pause": "Pause the goal: no new task starts until it is resumed.",
    "cancel": "Cancel the goal and end the work it has not finished.",
}
ENDED = ("met", "canceled")


def _text(value: Any) -> str | None:
    """A changed field's value as goal_changed records it: a dict or a list as JSON, so a reader of the event
    gets it back with json.loads, anything else as its text, and null for a field left empty, so a budget
    cleared reads as no budget and not the text "None". Events recorded before a dict or a list was JSON hold
    its Python text instead."""
    if value is None:
        return None
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str)
    return str(value)


def record_change(events: Events, goal: dict, changed: dict, who: str, **extra: Any) -> None:
    """Records goal_changed for a change to a goal: each changed field with its old and new value, and extra in
    the payload, such as why. goal: the goal with its new values, as store.update returned it. changed: the
    fields that changed with their old values. Nothing is recorded when nothing changed.

    A status change left off the record breaks the goal's history and its running time (running_time.py), so
    every caller of store.update, and every other change to a goal, records through here."""
    if not changed:
        return
    changes = {k: {"from": _text(v), "to": _text(goal[k])} for k, v in changed.items()}
    events.emit(
        "goal_changed",
        {"goal_id": goal["id"], "changes": changes, **extra},
        actor=who,
        tags={"goal_id": goal["id"]},
    )


def _usd(value: Any) -> str:
    return f"${Decimal(str(value or 0)):.2f}"


def spent(goal: dict) -> Decimal:
    """What the goal has spent: its runs' cost (goal_costs), else what the planner recorded at its last look."""
    figure = goal.get("cost_usd")
    if figure is None:
        figure = goal.get("spent_usd")
    return Decimal(str(figure or 0))


def stops(goal: dict) -> bool:
    """Whether the goal's budget can stop it: every budget does, unless the deployment's policy only tracks."""
    return goal.get("max_usd") is not None and goal.get("budget_policy") != "track"


def budget_state(goal: dict) -> str:
    """ok, over (past its budget and still running) or blocked (stopped by it), from what the goal has spent now."""
    if goal.get("max_usd") is None:
        return "ok"
    if goal.get("status") == "budget_exhausted" or goal.get("budget_state") == "blocked":
        return "blocked"
    now = spent(goal)
    line = goal.get("budget_block_at")
    if line is not None and now >= Decimal(str(line)):
        return "blocked"
    return "over" if now >= Decimal(str(goal["max_usd"])) or goal.get("budget_state") == "over" else "ok"


def budget_alert(goal: dict) -> dict[str, Any]:
    """How the goal stands against its budget: {state, words, title, says}. words: the short phrase after a spend
    figure ("over budget, stops at $11.00"); title and says: the alert's heading and sentence. A goal within its
    budget has state ok and nothing to say."""
    state = budget_state(goal)
    if state == "ok":
        return {"state": "ok", "words": "", "title": "", "says": ""}
    line = goal.get("budget_block_at")
    if state == "blocked":
        words = "stopped by its budget"
        after = "No new task starts, and running tasks pause before their next run."
    else:
        words = f"over budget, stops at {_usd(line)}" if line is not None else "over budget, and it keeps going"
        after = (
            "The budget policy only tracks spend, so nothing is stopped."
            if goal.get("budget_policy") == "track"
            else "The goal keeps running until it reaches that amount."
            if stops(goal)
            else "Its budget only warns, so nothing is stopped."
        )
    says = f"{_usd(spent(goal))} spent of {_usd(goal['max_usd'])}: {words}. {after}"
    title = "Stopped by its budget" if state == "blocked" else "Over budget"
    return {"state": state, "words": words, "title": title, "says": says}


def planned_only(goal: dict) -> bool:
    """Whether the goal only planned: its plan is approved and its issues created, and it waits, paused, for
    Build this plan."""
    return bool(goal.get("plan_only")) and goal.get("status") == "paused" and bool(goal.get("plan_approved_at"))


def for_goal(goal: dict) -> list[str]:
    """The moves a person is offered for the goal now, best first: what moves it on, then the rest."""
    status = goal.get("status") or ""
    if status in ENDED:
        return ["reopen"]
    first: list[str] = []
    if planned_only(goal):
        first.append("build")
    elif status == "paused" and not goal.get("started_at"):
        first.append("start")
    elif status in ("paused", "stalled"):
        first.append("resume")
    if stops(goal) and status in ("active", "budget_exhausted") and budget_state(goal) != "ok":
        first.append("raise_budget")
    rest = ["sweep", "pause"] if status == "active" else []
    return [*first, *rest, "cancel"]


def give(goals: list[dict]) -> None:
    """Put on each goal what the console draws of it without deciding: `moves`, `budget_alert`, and `ended`
    and `planning`, which say which phase the page shows. Called after the goal's cost is on it (goal_costs).
    `planning` is plan_pass.planning, so a watching goal's open intake shows its plan while the goal works."""
    # Imported here: plan_pass imports planning, which imports this module.
    from meta_harness.planner import plan_pass

    for goal in goals:
        goal["moves"] = for_goal(goal)
        goal["budget_alert"] = budget_alert(goal)
        goal["ended"] = goal.get("status") in ENDED
        goal["planning"] = plan_pass.planning(goal)


def cancel_effect(tasks: list[dict]) -> dict[str, list[str]]:
    """What canceling the goal does to each of its tasks, by the rule the cancel applies (sweep.cancel_goal_tasks):
    canceled (not started), stopped (running, pull request or not), left (finished with a pull request open, left
    as it is on the code host). Task ids, by what happens to them."""
    # Imported here: the sweep records its goal changes through this module.
    from meta_harness.planner.sweep import LEFT_WITH_PULL_REQUEST, UNSTARTED_OR_RUNNING

    effect: dict[str, list[str]] = {"canceled": [], "stopped": [], "left": []}
    for task in tasks:
        status = task.get("status")
        if status in ("queued", "blocked"):
            effect["canceled"].append(task["id"])
        elif status not in LEFT_WITH_PULL_REQUEST:
            continue
        elif status in UNSTARTED_OR_RUNNING:
            effect["stopped"].append(task["id"])
        elif task.get("pr_url"):
            effect["left"].append(task["id"])
    return effect
