# Created by the meta-harness in run t-d6e287836f92:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's plan before it reaches its Plan stage: its stages up to its stop, each with where it stands.

A document goal reads and reviews its document, improves it in a pull request, then plans and builds when it stops
after those (goal_types.SPEC). Until it reaches its Plan stage it has no planner's plan, so the plan's decision
(actions.plan_decision) serves these steps in its place, and the Plan tab and Talk with Muxxy read them from it.
`of` gives them, or None for a goal with no stage before its plan: it has the planner's plan, or none yet.
"""

from typing import Any

from meta_harness.planner import document_fix, goal_types, stages

# What each stage does, as the Plan tab says it.
LABELS = {
    goal_types.REVIEW: "Read and review the document",
    goal_types.IMPROVE: "Improve the document in a pull request",
    goal_types.PLAN: "Plan the work",
    goal_types.BUILD: "Build the plan",
}
# Where a step stands.
DONE, WORKING, WAITING, NEXT, NOT_REACHED = "done", "working", "waiting", "next", "not_reached"


def of(goal: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The goal's steps in order, or None when it is not before its Plan stage. Each step: stage, label, state
    (DONE, WORKING, WAITING on its owner, NEXT, or NOT_REACHED past its stop), stop (the goal stops after it), and
    the task and pull request it has, when it has them."""
    kept = goal_types.kept_in(goal)
    now = goal_types.stage_from(goal, kept)
    if now not in goal_types.KEPT_STAGES:
        return None
    order = goal_types.runs(goal, kept)
    stop = goal_types.stop_from(goal, kept)
    at, last = order.index(now), order.index(stop) if stop in order else len(order) - 1
    ended = goal_types.ending(goal) is not None
    fix = document_fix.newest(goal["id"])
    found: list[dict[str, Any]] = []
    for index, stage in enumerate(order):
        if index < at or (index == at and ended):
            state = DONE
        elif index == at:
            state = _current(goal)
        elif index <= last:
            state = NEXT
        else:
            state = NOT_REACHED
        step: dict[str, Any] = {
            "stage": stage,
            "label": LABELS[stage],
            "state": state,
            "stop": index == last,
            "task_id": None,
            "pr_url": None,
        }
        if stage == goal_types.IMPROVE and fix is not None:
            step["task_id"], step["pr_url"] = fix.task_id, fix.pr_url or None
        found.append(step)
    return found


def _current(goal: dict[str, Any]) -> str:
    """Where the stage the goal is in stands: working, waiting on its owner, or next when the goal is paused."""
    if goal.get("status") != goal_types.REVIEWING:
        return NEXT
    return WAITING if stages.asks(goal) else WORKING
