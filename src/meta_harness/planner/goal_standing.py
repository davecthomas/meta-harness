"""Where a goal stands: moving, waiting on a person, waiting on a system outside Muxxy, held, idle or done.

A goal's status says what a person set it to, or what the planner found. It does not say whether the goal is
getting anywhere. This reads that from two things, each decided in one place: whether any of its current tasks
moves (`actions.moving`, the rule the goal's needs use too) and what it needs from a person (the needs list,
planner/needs.py). So the goal's banner and its list of needs never disagree: the banner says the goal waits on
you exactly when nothing moves and the list asks for something (docs/specs/needs-one-place.md, "One decider").
"""

from typing import Any, Callable

from meta_harness import outside, said
from meta_harness.planner import actions, needs as needs_list
from meta_harness.supervisor.goals import COUNTS_AS, FINISHED

# What a goal's standing can be.
#   moving      at least one of its tasks is being worked, or will be, with no one's help
#   needs_you   nothing in it moves, and its list of needs asks a person for something
#   outside     nothing in it moves, and what is left waits on a system outside Muxxy that is down
#   held        the goal itself is not running: paused, reviewing, planning, stalled or stopped by its budget
#   idle        it is active with nothing moving and nothing asked: its next sweep decides
#   done        it is met or canceled
STATES = ("moving", "needs_you", "outside", "held", "idle", "done")

HELD = {
    "paused": ("it is paused", "Resume the goal to let its tasks start."),
    "reviewing": ("it is reviewing its document", "Its findings show on its page once the review ends."),
    "planning": ("it is planning", "Approve its plan, or ask for a new one, on its page."),
    "stalled": ("it is stalled", "Resume the goal."),
    "budget_exhausted": ("it is stopped by its budget", "Raise its budget on its page to let it go on."),
}


# A reviewing goal in its improve stage: Muxxy is fixing its document in a pull request (planner/document_improve.py).
IMPROVING = ("it is fixing its document", "Muxxy reviews it again once the pull request that fixes it merges.")
# A reviewing goal in its improve stage whose fix merged: Muxxy reads the document where it lives, then reviews it.
FIX_MERGED = ("its document's fix merged", "Muxxy reads the document and reviews it again.")

# What a goal whose document's review waits on its owner asks (actions.REVIEW_DOCUMENT).
REVIEW_ASK = "Change the document and press Review again, or accept it as it is, on its page."
# What a goal that needs its owner for more than one thing asks.
ASKS = "Each one says what to do. The goal goes on as soon as one of them is done."
# What a goal whose fix of its document ended without landing asks (actions.IMPROVE_AGAIN).
IMPROVE_ASK = "Press Improve again, Review again or Accept as it is on its page."


def of(
    status: str,
    tasks: list[dict[str, Any]],
    needs: Callable[[], list[dict]],
    improving: bool = False,
    merged: bool = False,
) -> dict[str, Any]:
    """The goal's standing: {state, reason, ask, moving, outside, said}, from its status, its current tasks
    (membership.current) and its needs. needs is called only when nothing moves, since reading them costs more
    than the tasks. outside is the id of the system outside Muxxy most of its tasks wait on, or None. improving: the
    goal is reviewing in its improve stage (goal_types.improving), so its held sentence says Muxxy is fixing its
    document; merged: and that fix merged (document_improve.merged), so it says Muxxy reads the document again."""
    if status in ("met", "canceled"):
        return _standing("done", f"it is {status}", "")
    system = waits_on(tasks)
    # A task that waits on a system outside Muxxy moves no one's work on: the goal says what it waits on.
    moving = sum(1 for task in tasks if actions.moving(task) and not _waits_outside(task))
    if status == "planning":
        asked = needs()
        if needs_list.plan_waits(asked):
            return _standing("needs_you", "its plan waits for you", HELD["planning"][1], moving, system)
    if status == "reviewing":
        asked = needs()
        if needs_list.review_waits(asked):
            return _standing("needs_you", "its document's review waits for you", REVIEW_ASK, moving, system)
        if needs_list.improve_waits(asked):
            return _standing("needs_you", "its document's fix did not land", IMPROVE_ASK, moving, system)
        # A need of one of its tasks: most often the merge of the pull request that fixes its document, which waits
        # on its owner at Chill and Standard, and at every level when it changes another file.
        current = {task["id"] for task in tasks}
        of_tasks = [need for need in asked if need.get("task_id") and need["task_id"] in current]
        if len(of_tasks) == 1 and of_tasks[0].get("what"):
            return _standing("needs_you", str(of_tasks[0]["what"]), "", moving, system)
        if of_tasks:
            return _standing(
                "needs_you", f"it needs you for {_count(len(of_tasks), 'thing', 'things')}", ASKS, moving, system
            )
        if improving:
            return _standing("held", *(FIX_MERGED if merged else IMPROVING), moving, system)
    if status in HELD:
        return _standing("held", *HELD[status], moving, system)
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
        return _standing("outside", outside.says(system), "", 0, system)
    if asked:
        return _standing(
            "needs_you",
            f"nothing in it is moving, and it needs you for {_count(len(asked), 'thing', 'things')}",
            ASKS,
            0,
            system,
        )
    return _standing("idle", "it has no task in progress and nothing waits on you", "", 0)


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


def _standing(state: str, reason: str, ask: str, moving: int = 0, system: str | None = None) -> dict[str, Any]:
    return {
        "state": state,
        "reason": reason,
        "ask": ask,
        # Kept empty for a console from before this change during a deploy; removed once none reads it.
        "yours": [],
        "moving": moving,
        "outside": system or None,
        "said": said.standing_served(reason, ask),
    }
