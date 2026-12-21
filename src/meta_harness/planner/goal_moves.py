"""What a person may do to a goal now, how the goal stands against its budget, and what canceling it does.

The goal's page once chose its own buttons from the goal's status in the browser (Pause for an active goal,
Resume for a paused one, Raise budget by its own sum of spend), and the budget alert added up what was spent
and decided whether the budget stops the goal. Those are the services' decisions, made once here and served
with the goal: `moves` (best first), `budget_alert`, and the cancel dialog's counts (`cancel_effect`).

The moves are the viewer's. Whoever may change the goal (owners.may_change) gets every move its state allows
(`for_goal`). Anyone else gets none, such as a Muxxy dev reading a goal Muxxy runs on itself, but for one: a
sysadmin who may not change a goal that reviews, plans or runs gets Stop (`stoppable`, owners.may_stop). The goal's
page draws each of its controls only when that control's move is served, the header's buttons and the rest (`change`
for its fields, issues, plan and settings), and the server holds every change to the same rule (owners.may_change),
Stop to `stoppable`. What canceling does to each task is one rule, `on_cancel`, which the cancel itself applies
(sweep.cancel_goal_tasks), so the dialog counts what the cancel does.

A sysadmin's Stop (`stop`) is the only change a sysadmin may make to a goal they may not change, since a sysadmin
must be able to halt any user's work (access_levels.STOPPERS). It asks for a reason and pauses the goal for its
owner (`pause_for`, which pauses a deprovisioned user's goals too), and the owner gets a notice that names the reason
(notices.GOAL_STOPPED), which the top of the goal's page says while it stays paused (goal_standing.py). The owner
resumes it as any paused goal. A pause lets a review, a check or a merge in progress end. On Muxxy's own repo a merge
deploys, so there a sysadmin may also cancel the goal's tasks (`may_cancel_tasks`, cancel_tasks_api.py), with the same
reason and notice, though its owner paused it already.

This module imports three other planner modules: goal_types, which says where a goal stands, the store, and the
store of notices. goal_types imports only the store of the planner's modules, and through it budget and voice, and
none of them imports this one. `may_cancel_tasks` reads muxxy_devs, which imports none of the planner's goals. Most of the planner records goal changes through this module, so any other planner
module it imported would import it back.

No step here is one Muxxy takes by itself at any level of autonomy: pausing, starting, resuming, reopening and
canceling a goal are its owner's, and so is its budget, which is a hard cap that only the owner raises (yolo.py
stops at it). So the moves do not change with autonomy. An outside system that holds the goal's work holds no
goal control: the owner can still pause or cancel it.

Every change to a goal is recorded the same way, by `record_change`, whoever makes it: a person, the sweep, the
budget, a deprovisioned owner's pause, a sysadmin's Stop or the plan review setting.
"""

import json
from decimal import Decimal
from typing import Any

from meta_harness import access_levels, auth, db, display, errors, owners, shown
from meta_harness.events.client import Events
from meta_harness.planner import goal_types, muxxy_devs, notices, store
from meta_harness.scheduler.admission import AT_PULL_REQUEST
from meta_harness.work import Work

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
    "stop": "Stop another user's goal, for a reason its owner reads: it pauses until they resume it.",
    "cancel_tasks": "Cancel every task another user's goal has on Muxxy's own repo, for a reason its owner reads. A "
    "running goal pauses too, until they resume it.",
}
ENDED = ("met", "canceled")
# The statuses a goal may be paused from (store.GOAL_MOVES): it reviews, plans or runs. A pause of another person's
# goal pauses one of these: a sysadmin's Stop, and a deprovisioned user's goals (users.end_work).
PAUSABLE = tuple(status for status, moves in store.GOAL_MOVES.items() if "paused" in moves)
# Another person's goal is read and paused as the deployment's own work, since whoever asks may not change it, and
# the row rules hold their change to what they may (owners.may_change). Each caller checks first that they may.
FOR_OWNER = Work.for_deployment("pause another person's goal for them")
# The longest reason a sysadmin may give for a stop (service.py StopIn).
MAX_STOP_REASON = 1000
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
        words = (
            f"over budget, stops at {display.money(line)}" if line is not None else "over budget, and it keeps going"
        )
        after = (
            "The budget policy only tracks spend, so nothing is stopped."
            if goal.get("budget_policy") == "track"
            else "The goal keeps running until it reaches that amount."
            if stops(goal)
            else "Its budget only warns, so nothing is stopped."
        )
    says = f"{display.money(spent(goal))} spent of {display.money(goal['max_usd'])}: {words}. {after}"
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
    paused goal starts. A pull request goal never plans: its one task is made from the goal (goal_types.adopts)."""
    if goal_types.adopts(goal):
        return False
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


def stoppable(goal: dict) -> bool:
    """Whether whoever is asking may stop this goal now: they may stop a goal they may not change (owners.may_stop),
    and it reviews, plans or runs. Offered as Stop (moves) and held by its route (stop)."""
    return owners.may_stop(goal) and goal.get("status") in PAUSABLE


def may_cancel_tasks(goal: dict) -> bool:
    """Whether whoever is asking may cancel the tasks of this goal, which they may not change: they may stop it
    (owners.may_stop), it works on Muxxy's own repo and it has not ended. Offered whether it runs or not, since a
    paused goal's review, check or merge in progress goes on."""
    return owners.may_stop(goal) and goal.get("status") not in ENDED and muxxy_devs.works_on_muxxy(goal)


# The moves that put a goal back to work: a goal that may not work now (muxxy_devs.may_work) offers none of them.
PUTS_TO_WORK = frozenset(
    {"start", "resume", "reopen", "raise_budget", "build", "improve_document", "plan_document", "plan_build_document"}
)


def moves(goal: dict, may_work: bool | None = None) -> list[str]:
    """The moves whoever is asking may make with the goal now, best first: every move its state allows for
    whoever may change it (owners.may_change), Stop for one who may stop it (stoppable) and the cancel of its tasks for
    one who may do that (may_cancel_tasks), and none for anyone else. A
    goal offers no approval: one who may approve its changes approves them on its tasks (tasks/service.py), and reads
    the goal. The goal's `access`, when its row carries it (owners.give), is their level.

    A goal that may not work now (muxxy_devs.may_work: its owner is no longer a Muxxy dev) offers no move that puts
    it back to work (PUTS_TO_WORK), since the save refuses each. may_work: the answer, when the caller read it for
    a list of goals (`give`); asked here when left out."""
    if owners.access_of(goal) == access_levels.CHANGE:
        offered = for_goal(goal)
        if not PUTS_TO_WORK.intersection(offered):
            return offered
        if may_work is None:
            may_work = muxxy_devs.may_work(goal)
        return offered if may_work else [move for move in offered if move not in PUTS_TO_WORK]
    halts = (("stop", stoppable), ("cancel_tasks", may_cancel_tasks))
    return [move for move, may in halts if may(goal)]


def pause_for(
    events: Events, goal_id: str, who: str, only_if: str | None = None, sets: dict | None = None, **why: Any
) -> tuple[dict, dict]:
    """Pauses another person's goal for them, as the deployment's own work, and records the pause with who asked
    and why (record_change): a sysadmin's Stop, and the pause of a deprovisioned user's goals (users.end_work).
    Returns (goal, the fields that changed with their old values), as store.update does. The caller checks first that
    who may pause it.

    only_if: pause it only from this status (store.update). sets: the goal's fields the pause changes with its status,
    such as the reason of a sysadmin's stop. why: what the record says besides. Raises store.GoalError for a status
    that cannot become paused, and store.NotFound for no such goal."""
    with FOR_OWNER.run(), db.session(autocommit=True) as conn:
        goal, changed = store.update(conn, goal_id, only_if=only_if, status="paused", **(sets or {}))
    record_change(events, goal, changed, who, **why)
    return goal, changed


class StopRefused(errors.NotNow):
    """The goal cannot be stopped now: it is the sysadmin's own, or it does not review, plan or run."""


def _why_not_stopped(goal: dict, cancels: bool) -> str:
    """Why this goal cannot be stopped now, or its tasks canceled by someone who may not change it."""
    if owners.may_change(goal):
        return f"this goal is yours to change: {'cancel its tasks on their pages' if cancels else 'pause it'} instead"
    if cancels and not muxxy_devs.works_on_muxxy(goal):
        return "you can cancel another user's tasks only on Muxxy's own repo. Stop the goal instead"
    return "the goal is not running now, so there is nothing to stop. Reload the page to see where it stands"


def stop(events: Events, goal_id: str, who: str, reason: str, cancels: bool = False) -> dict:
    """A sysadmin's Stop: pauses another user's goal that reviews, plans or runs (stoppable), records who stopped it
    and why, keeps the reason on the goal while it stays paused (goal_standing.py), and tells its owner in a notice
    they close (notices.GOAL_STOPPED). Returns the goal paused. Its running tasks are told by the route, as at its
    owner's pause (service.py tell_running). A reason is needed: the owner reads it.

    cancels: the stop before its tasks are canceled (may_cancel_tasks, cancel_tasks_api.py). A goal that does not run
    now is stopped too: a paused one keeps the reason, and one that is stalled or out of budget keeps its status."""
    if not owners.stops():
        raise auth.NotAllowed("only a sysadmin can stop another user's goal. Its owner can pause it on its page")
    reason = " ".join(reason.split())
    if not reason:
        raise errors.YoursToFix("write why you are stopping the goal, then stop it again: its owner reads the reason")
    with FOR_OWNER.run(), db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
    if not (may_cancel_tasks(goal) if cancels else stoppable(goal)):
        raise StopRefused(_why_not_stopped(goal, cancels))
    runs = goal["status"] in PAUSABLE
    paused = goal
    if runs or goal["status"] == "paused":
        paused, changed = pause_for(events, goal_id, who, goal["status"], {"sysadmin_stop_reason": reason})
        if ("status" not in changed) if runs else (paused["status"] != "paused"):
            raise StopRefused("the goal changed while you stopped it. Reload the page to see where it stands")
    title = store.goal_title(paused.get("title"), paused.get("statement") or "")
    key = f"{notices.GOAL_STOPPED}:{goal_id}:{paused['updated_at']}"
    notices.add(
        events,
        owners.owner_of(paused),
        key,
        notices.GOAL_STOPPED,
        f"/goals/{goal_id}",
        {"reason": reason, "label": title},
    )
    return paused


def give(goals: list[dict]) -> None:
    """Put on each goal what the console draws of it without deciding: `moves` (the viewer's), `mine` (whether the
    viewer may change it, which every list of their own goals holds to), `budget_alert`, and `ended`, which says the
    page shows an ended goal. Called after the goal's cost is on it (goal_costs), and after its `access` (owners.give),
    which both read. The planning phase is plan_pass.give's."""
    working = muxxy_devs.may_work_each([goal for goal in goals if owners.access_of(goal) == access_levels.CHANGE])
    for goal in goals:
        goal["mine"] = owners.access_of(goal) == access_levels.CHANGE
        goal["moves"] = moves(goal, working.get(id(goal)))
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


def on_stop(task: dict) -> str | None:
    """What a sysadmin's cancel of a goal's tasks does to the task: it ends, whatever it holds, one whose pull request
    waits for a merge included. Its pull request stays open on the code host. None when it has ended. The rule
    sweep.cancel_goal_tasks applies for that cancel, in place of `on_cancel`."""
    status = task.get("status")
    if status in shown.LIVE:
        return "stopped"
    return "canceled" if status in shown.CANCELABLE else None


def cancel_effect(tasks: list[dict]) -> dict[str, list[str]]:
    """What canceling the goal does to its tasks (on_cancel), for the cancel dialog: task ids, by what happens to
    them."""
    effect: dict[str, list[str]] = {"canceled": [], "stopped": [], "left": []}
    for task in tasks:
        if fate := on_cancel(task):
            effect[fate].append(task["id"])
    return effect
