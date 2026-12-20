"""What a person may do to a goal now, how the goal stands against its budget, and what canceling it does.

The goal's page once chose its own buttons from the goal's status in the browser (Pause for an active goal,
Resume for a paused one, Raise budget by its own sum of spend), and the budget alert added up what was spent
and decided whether the budget stops the goal. Those are the services' decisions, made once here and served
with the goal: `moves` (best first), `budget_alert`, and the cancel dialog's counts (`cancel_effect`).

The moves are the viewer's. Whoever may change the goal (owners.changeable) gets every move its state allows
(`for_goal`); anyone else gets none, such as a sysadmin reading another user's goal. The goal's page draws each of
its controls only when that control's move is served, the header's buttons and the rest (`change` for its fields,
issues, plan and settings), and the server holds every change to the same rule (owners.may_change). What
canceling does to each task is one rule, `on_cancel`, which the cancel itself applies (sweep.cancel_goal_tasks),
so the dialog counts what the cancel does.

This module imports one other planner module, goal_types, which says where a goal stands. goal_types imports only
the store of the planner's modules, and through it budget and voice, and none of them imports this one. Most of the
planner records goal changes through this module, so any other planner module it imported would import it back.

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

from meta_harness import owners, shown
from meta_harness.events.client import Events
from meta_harness.planner import goal_types
from meta_harness.scheduler.admission import AT_PULL_REQUEST

# Every move a goal can offer, with what its button does. The console holds each one's label.
MOVES = {
    "build": "Build what the plan created: the goal adds the plan's issues and starts their tasks.",
    "improve_document": "Improve the reviewed document: Muxxy fixes it in a pull request and stops once it is improved.",
    "plan_document": "Plan the reviewed document: the goal plans it and stops once you approve the plan.",
    "plan_build_document": "Plan the reviewed document and build it: the goal plans it, then builds once the plan has "
    "its approval.",
    "start": "Start the goal: it reads its issues, or plans them, and starts their tasks.",
    "resume": "Make the goal active again, so its tasks start.",
    "raise_budget": "Raise the goal's budget so its tasks start and carry on.",
    "reopen": "Reopen the goal: it makes new tasks for its open issues.",
    "sweep": "Read the goal's issues from its tracker now, without waiting for its next regular read.",
    "pause": "Pause the goal: no new task starts until it is resumed.",
    "cancel": "Cancel the goal and end the work it has not finished.",
    "change": "Change the goal until it is met or canceled: its title, description, issues, plan and settings.",
    "follow_up": "Start a goal from what this goal leaves, or close the issues it left.",
    "delete": "Delete the canceled goal from the Goals page.",
}
ENDED = ("met", "canceled")
# A task in one of these has not started: canceling its goal cancels it, unless it holds a pull request.
NOT_STARTED = ("queued", "blocked")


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
    """Whether the goal only planned: it stopped after its plan, which is approved and its issues created, and it
    waits, paused, for Build this plan (goal_types.ending)."""
    return goal_types.ending(goal) == goal_types.PLANNED


def stopped_after_stage(goal: dict) -> bool:
    """Whether the goal stopped after a stage and waits, paused, for its next stage's button: Improve this document
    after its review, Plan this document after its improvement, Build this plan after its plan
    (goal_types.next_stage)."""
    return goal_types.next_stage(goal) is not None


def replannable(goal: dict) -> bool:
    """Whether the goal's approved plan may be planned again, which sends the goal back to planning: it works
    under that plan, active or stalled, or it only planned and waits for Build this plan (planned_only). The one
    rule for Plan again's button (actions.plan_decision), its route (plan_api.replan), a saved change
    (goal_changes_apply) and the planner's move back to planning (service.plan_again), so the page offers Plan
    again exactly where the route takes it. A goal paused by its owner starts no planning run, since no task of a
    paused goal starts."""
    at_work = goal.get("status") in ("active", "stalled")
    return (at_work and bool(goal.get("plan_approved_at"))) or planned_only(goal)


def watching(goal: dict) -> bool:
    """Whether the goal watches its label now: it has a watch, and the watch has not stopped. Only such a goal
    gets new issues the sweep has not read already, so only it is offered Check for new issues now."""
    watch = goal.get("watch")
    return bool(watch) and not watch.get("stopped_at")


def for_goal(goal: dict) -> list[str]:
    """The moves the goal's state allows now, best first: what moves it on, then the rest, then the page's own:
    change until it ends, follow_up in every state, and delete once it is canceled. A sysadmin goal is never
    deleted: only its owner's canceled goals are (store.delete_canceled)."""
    status = goal.get("status") or ""
    if status in ENDED:
        deletes = status == "canceled" and not owners.for_sysadmin(goal)
        return ["reopen", "follow_up", *(["delete"] if deletes else [])]
    first: list[str] = []
    # A goal that stopped after a stage offers a button for each later stop (goal_types.later_stops, stop_button),
    # and no Start or Resume. A goal that only planned and stops after build still offers its next stage's.
    after = goal_types.next_stage(goal)
    if after:
        first.extend(goal_types.stop_button(goal, stop) for stop in goal_types.later_stops(goal) or [after])
    elif status == "paused" and not goal.get("started_at"):
        first.append("start")
    elif status in ("paused", "stalled"):
        first.append("resume")
    if stops(goal) and status in ("active", "budget_exhausted") and budget_state(goal) != "ok":
        first.append("raise_budget")
    rest = ["pause"] if status == "active" else []
    if status == "active" and watching(goal):
        rest.insert(0, "sweep")
    return [*first, *rest, "cancel", "change", "follow_up"]


def moves(goal: dict) -> list[str]:
    """The moves whoever is asking may make with the goal now, best first: every move its state allows for
    whoever may change it (owners.changeable), and none for anyone else."""
    return for_goal(goal) if owners.changeable(goal) else []


def give(goals: list[dict]) -> None:
    """Put on each goal what the console draws of it without deciding: `moves` (the viewer's), `mine` (whether the
    viewer may change it, which every list of their own goals holds to), `budget_alert`, and `ended`, which says the
    page shows an ended goal. Called after the goal's cost is on it (goal_costs). The planning phase is
    plan_pass.give's."""
    for goal in goals:
        goal["mine"] = owners.changeable(goal)
        goal["moves"] = moves(goal)
        goal["budget_alert"] = budget_alert(goal)
        goal["ended"] = goal.get("status") in ENDED


def on_cancel(task: dict) -> str | None:
    """What canceling its goal does to the task. canceled: it has not started. stopped: its workflow runs
    (shown.LIVE: running, or taken over by a person), with a pull request or not, since a canceled goal spends
    nothing more. left: it holds a pull request and does not run, so the pull request stays open on the code host.
    None: it has ended, or it stopped with no pull request on a code host (a local repo's), so there is nothing to
    end. The one rule the cancel applies (sweep.cancel_goal_tasks) and its dialog counts (cancel_effect)."""
    status = task.get("status")
    if status in shown.LIVE:
        return "stopped"
    if status == "failed":
        return "canceled"
    if status not in (*NOT_STARTED, *AT_PULL_REQUEST):
        return None
    if task.get("pr_url"):
        return "left"
    return "canceled" if status in NOT_STARTED else None


def cancel_effect(tasks: list[dict]) -> dict[str, list[str]]:
    """What canceling the goal does to its tasks (on_cancel), for the cancel dialog: task ids, by what happens to
    them."""
    effect: dict[str, list[str]] = {"canceled": [], "stopped": [], "left": []}
    for task in tasks:
        if fate := on_cancel(task):
            effect[fate].append(task["id"])
    return effect
