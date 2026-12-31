"""Where a goal stands: moving, waiting on a person, waiting on a system outside Muxxy, held, idle or done.

A goal's status says what a person set it to, or what the planner found. It does not say whether the goal is
getting anywhere. This reads that from two things, each decided in one place: whether any of its current tasks
moves (`actions.moving`, the rule the goal's needs use too) and what it needs from a person (the needs list,
planner/needs.py). So the goal's banner and its list of needs never disagree: the banner says the goal waits on
you exactly when nothing moves and the list asks for something.

`of_goal` reads both for one goal. The goal's page and the planner's updates (updates.py) take the standing from it, so
an update says no more than the banner beside it does.
"""

import functools
from dataclasses import dataclass, field
from typing import Any, Callable

from meta_harness import access_levels, outside, owners, said
from meta_harness.planner import actions, muxxy_devs, needs as needs_list
from meta_harness.supervisor.goals import COUNTS_AS, FINISHED

# What a goal's standing can be.
#   moving      at least one of its tasks is being worked, or will be, with no one's help
#   needs_you   nothing in it moves, and its list of needs asks a person for something
#   outside     nothing in it moves, and what is left waits on a system outside Muxxy that is down
#   held        the goal itself is not running: paused, reviewing, planning, stalled or stopped by its budget
#   stopped     it stopped after the stage its owner set it to stop after, and goes on to the later stop they pick
#   sysadmin_stopped  a sysadmin stopped it, for the reason they wrote, and it stays paused until its owner resumes it
#   waits_sysadmin  nothing in it moves, and what is left waits for a permission of the GitHub App, which a sysadmin gives
#   idle        it is active with nothing moving and nothing asked: its next sweep decides
#   done        it is met or canceled
STATES = ("moving", "needs_you", "outside", "held", "stopped", "sysadmin_stopped", "waits_sysadmin", "idle", "done")

HELD = {
    "paused": ("it is paused", "Resume the goal to let its tasks start."),
    "reviewing": said.REVIEWING_HELD,
    "planning": ("it is planning", "Approve its plan, or ask for a new one, on its page."),
    "stalled": ("it is stalled", "Resume the goal."),
    "budget_exhausted": ("it is stopped by its budget", "Raise its budget on its page to let it go on."),
}
# What a goal says to a reader who cannot give what it waits for, by what that is (needs.left_to_sysadmin).
WAITS_SYSADMIN = {
    needs_list.WORKFLOWS: (
        "it waits for a sysadmin to give the GitHub App the permission to change workflow files",
        "It goes on by itself after that.",
    ),
    needs_list.THE_APP: (
        "it waits for a sysadmin to give the GitHub App what a task needs",
        "Retry the task after that.",
    ),
    needs_list.ON_GITHUB: ("it waits for a sysadmin's step on a pull request", "The task's page says which step."),
}
# What a goal that needs its owner for more than one thing asks.
ASKS = "Each one says what to do. The goal goes on as soon as one of them is done."


@dataclass(frozen=True)
class OfStage:
    """What a goal working a stage of its document, or its plan, says of where it stands (stages.standing): the action
    of the stage's need, the reason and step while that need waits on its owner, the reason and step while Muxxy works
    (said.stage), and the stage's name, which the standing serves so the goal's page draws it at its top. merge: the
    reason and step while the pull request that fixes the document waits for its owner's merge, or None when the
    stage has no such pull request. others: the reason and step while another need of the stage waits on its owner, by
    its action."""

    action: str
    waits: tuple[str, str]
    works: tuple[str, str]
    name: str = ""
    merge: tuple[str, str] | None = None
    others: dict[str, tuple[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Stopped:
    """What a goal that stopped after a stage says of where it stands (stages.stopped): the stage it stopped after,
    and the reason and step, how that stage ended and what comes next (said.stopped_after)."""

    name: str
    reason: str
    step: str


def of(
    status: str,
    tasks: list[dict[str, Any]],
    needs: Callable[[], list[dict]],
    stage: OfStage | None = None,
    stopped: Stopped | None = None,
    sysadmin_stop: str | None = None,
    resumes: bool = True,
    left_to_sysadmin: Callable[[], str] = lambda: "",
) -> dict[str, Any]:
    """The goal's standing: {state, reason, ask, moving, outside, stage, need, said}, from its status, its current
    tasks (membership.current) and its needs. needs is called only when nothing moves, since reading them costs more
    than the tasks. outside is the id of the system outside Muxxy most of its tasks wait on, or None. stage: what the
    stage of its document a reviewing goal works, or the plan of a planning goal, says of it (stages.standing).
    stopped: what a goal that stopped after a stage says of it (stages.stopped), which is never that it is paused.
    The served `stage` names the stage either speaks for, so the goal's page draws that standing at its top at every
    stage; None for any other standing. The served `need` is the one need the standing names, whose button the line
    at the top of the goal's page draws (its action and its key in the needs list, needs.key_of): the merge of the
    pull request that fixes the document, or the plan that waits for its owner. None when it names none.
    sysadmin_stop: the reason a sysadmin gave when they stopped the goal (goal_moves.stop), which it keeps while it
    stays paused: the line says it in the sentence the owner's notice says too (said.sysadmin_stopped). resumes:
    whether the reader may resume the goal; the line offers that step only to one who may (owners.may_change), so a
    sysadmin reading another user's goal is told no step they cannot take. left_to_sysadmin: what the goal waits for a
    sysadmin to give, whom its needs do not name to this reader (needs.left_to_sysadmin), read only when nothing moves
    and nothing is asked."""
    if status in ("met", "canceled"):
        return _standing("done", f"it is {status}", "")
    system = waits_on(tasks)
    # A task that waits on a system outside Muxxy moves no one's work on: the goal says what it waits on.
    moving = sum(1 for task in tasks if actions.moving(task) and not _waits_outside(task))
    if status == "paused" and sysadmin_stop:
        step = HELD["paused"][1] if resumes else ""
        return _standing("sysadmin_stopped", said.sysadmin_stopped(sysadmin_stop), step, moving)
    if status == "paused" and stopped is not None:
        return _standing("stopped", stopped.reason, stopped.step, moving, system, stopped.name)
    if status == "planning":
        asked = needs()
        named = stage.name if stage is not None else ""
        # The plan waits for its owner: the line says what its need says, and draws its button.
        if (plan := needs_list.plan_need(asked)) is not None:
            said_of = (str(plan["what"]), "") if plan.get("what") else ("its plan waits for you", HELD["planning"][1])
            return _standing("needs_you", *said_of, moving, system, named, plan)
        # Muxxy works on the plan, and nothing else is asked: what it does and what comes next.
        if stage is not None and not asked:
            return _standing("held", *stage.works, moving, system, named)
    if status == "reviewing":
        asked = needs()
        named = stage.name if stage is not None else ""
        waits = {stage.action: stage.waits, **stage.others} if stage is not None else {}
        if own := next((waits[need["action"]] for need in asked if need["action"] in waits), None):
            return _standing("needs_you", *own, moving, system, named)
        # A need of one of its tasks: most often the merge of the pull request that fixes its document, which waits
        # on its owner at Chill and Standard, and at every level when it changes another file. The line names it and
        # draws its button: the merge in the stage's words, any other in its need's.
        current = {task["id"] for task in tasks}
        of_tasks = [need for need in asked if need.get("task_id") and need["task_id"] in current]
        if len(of_tasks) == 1 and of_tasks[0].get("what"):
            need = of_tasks[0]
            merge = stage.merge if stage is not None and need["action"] == actions.MERGE else None
            return _standing("needs_you", *(merge or (str(need["what"]), "")), moving, system, named, need)
        if of_tasks:
            return _standing(
                "needs_you",
                f"it needs you for {_count(len(of_tasks), 'thing', 'things')}",
                ASKS,
                moving,
                system,
                named,
            )
        if stage is not None:
            return _standing("held", *stage.works, moving, system, named)
    if status in HELD:
        return _standing("held", *HELD[status], moving, system)
    if moving and (waits := sum(1 for task in tasks if actions.waits_for_another(task))) == moving:
        # Its last work is written, and someone else approves it: a change to Muxxy's own repo.
        waiting = _count(waits, "pull request waits", "pull requests wait")
        return _standing("moving", f"{waiting} for someone else's approval", "", moving, system)
    if moving:
        return _standing(
            "moving",
            f"{_count(moving, 'task is', 'tasks are')} being worked on or waiting to start",
            "",
            moving,
            system,
        )
    asked = needs()
    if system and not asked:
        # All that is left waits on a system that is down: said in the one sentence about it, and asked of nobody.
        return _standing("outside", outside.waits(system), "", 0, system)
    if asked:
        return _standing(
            "needs_you",
            f"nothing in it is moving, and it needs you for {_count(len(asked), 'thing', 'things')}",
            ASKS,
            0,
            system,
        )
    if theirs := left_to_sysadmin():
        return _standing("waits_sysadmin", *WAITS_SYSADMIN[theirs])
    return _standing("idle", "it has no task in progress and nothing waits on you", "", 0)


def of_goal(goal: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """The goal's standing (of) for the person reading it, from its row and its open tasks (membership.current, in
    rules.OPEN_STATUSES): what the stage it works, its needs and its stop say is read here."""
    # The stages import this module for what they say of a standing (OfStage, Stopped).
    from meta_harness.planner import stages

    return of(
        goal["status"],
        tasks,
        functools.partial(needs_list.of_goal, goal, tasks),
        stages.standing(goal, tasks),
        stages.stopped(goal),
        goal.get("sysadmin_stop_reason"),
        owners.access_of(goal) == access_levels.CHANGE and muxxy_devs.may_work(goal),
        functools.partial(needs_list.left_to_sysadmin, goal, tasks),
    )


def waits_on(tasks: list[dict[str, Any]]) -> str | None:
    """The id of the system outside Muxxy that most of these tasks wait on, or None when none waits on one."""
    waits = [str(t["standing"].get("system") or t["standing"].get("outside") or "") for t in tasks if _waits_outside(t)]
    waits = [w for w in waits if outside.get(w)]  # a stored id since removed from the registry is no system
    return max(set(waits), key=waits.count) if waits else None


def _waits_outside(task: dict[str, Any]) -> bool:
    """Whether the Task Manager left the task to wait on a system outside Muxxy."""
    owner = (task.get("standing") or {}).get("owner") or ""
    return task.get("status") not in FINISHED and COUNTS_AS.get(owner) == "outside"


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _standing(
    state: str,
    reason: str,
    ask: str,
    moving: int = 0,
    system: str | None = None,
    stage: str = "",
    need: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "state": state,
        "reason": reason,
        "ask": ask,
        # Kept empty for a console from before this change during a deploy; removed once none reads it.
        "yours": [],
        "moving": moving,
        "outside": system or None,
        # The stage the standing speaks for: the stage of its document the goal works, or the one it stopped after.
        "stage": stage or None,
        # The one need the standing names, whose button the line at the top of the goal's page draws.
        "need": {"action": need["action"], "key": needs_list.key_of(need)} if need is not None else None,
        "said": said.standing_served(reason, ask),
    }
