"""YOLO: a goal that takes its plan's recommended step itself.

A goal's autonomy has four levels (store.AUTONOMY). The top one, yolo, does what full does for the goal's
tasks, and also acts on the goal's plan: where the Plan page shows a decision with buttons
(actions.plan_decision), the planner presses the first one, the recommended one, as the goal's owner. Planning and
review runs it starts are recorded as Muxxy's. So the plan is approved, the planner's fix is accepted, and a plan
that cannot be approved is planned again, with nobody asked.

It stops for what it must not decide or cannot settle:

- A budget. A spend limit is a hard cap, so raising one is the owner's.
- Serious problems a review found that the planner could not fix. After MAX_TRIES fix runs, the tasks they are
  about are left out and the rest goes on (sound.py). A problem about the whole plan leaves no sound part, so
  the plan waits with it shown. A plan is never approved with a serious problem open.
- A plan that still cannot be approved after MAX_TRIES planning runs.

A step is taken once for a version of the plan (planner.yolo_step), and each is on the record as a
`plan_step_taken` event, so the goal's history says what was done without asking.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from meta_harness import db
from meta_harness.config import kinds
from meta_harness.config import store as config_store

log = logging.getLogger("meta_harness.planner")

YOLO = "yolo"
# The steps the planner takes for a yolo goal. Any other first button stops it: raise_budget most of all.
TAKEN = ("approve_plan", "accept_fix", "fix_findings", "replan", "review_plan")
# How many times a step that spends a planning run is taken for one goal before the plan waits for its owner.
MAX_TRIES = 2
BOUNDED = ("fix_findings", "replan", "review_plan")
# Once fix_findings has had its tries: go on with the plan's sound part, as its next version (sound.py).
KEEP_SOUND = "keep_sound"
STOPS = {
    "raise_budget": "YOLO stopped at the budget: only you can raise it.",
    "fix_findings": (
        f"YOLO stopped: the planner tried {MAX_TRIES} times to fix the plan. The serious problems still open "
        "leave no part of it to go on with."
    ),
    "replan": f"YOLO stopped: after {MAX_TRIES} planning runs this plan still cannot be approved.",
    "review_plan": "YOLO stopped: the plan's review did not finish.",
}


def tries(goal_id: str, action: str) -> int:
    """How many times the action was taken for the goal, over every version of its plan."""
    with db.connect(autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM planner.yolo_step WHERE goal_id = %s AND action = %s", (goal_id, action)
        ).fetchone()
    return int(row[0]) if row else 0


def claim(goal_id: str, action: str, version: int) -> bool:
    """Marks the step as taken for this version of the plan. False when it was taken already."""
    with db.connect(autocommit=True) as conn:
        made = conn.execute(
            "INSERT INTO planner.yolo_step (goal_id, action, plan_version) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (goal_id, action, version),
        )
    return made.rowcount == 1


def unclaim(goal_id: str, action: str, version: int) -> None:
    """Gives a step back, so the next pass takes it again."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "DELETE FROM planner.yolo_step WHERE goal_id = %s AND action = %s AND plan_version = %s",
            (goal_id, action, version),
        )


def stopped(goal: dict, decision: dict) -> str:
    """Why a yolo goal's plan waits for its owner, as a sentence; "" when it does not, or the goal is not yolo."""
    if goal.get("autonomy") != YOLO or not decision.get("buttons"):
        return ""
    first = decision["buttons"][0]["action"]
    if first not in TAKEN:
        return STOPS.get(first, "YOLO stopped: this step needs you.")
    if decision.get("yolo_stop") and first in BOUNDED:
        return str(decision["yolo_stop"])
    if first in BOUNDED and tries(goal["id"], first) >= MAX_TRIES:
        return STOPS[first]
    return ""


async def step(
    goal: dict,
    plan: dict | None,
    decision: dict,
    press: Callable[[str, str, str], Awaitable[Any]],
    events: Any,
    has_sound: Callable[[dict], bool] = lambda plan: False,
) -> str:
    """Takes the plan's recommended step for a yolo goal, as its owner. Returns the action taken, or "".

    decision: what the Plan page shows (actions.plan_decision). press(goal_id, action, who) does what the
    button does. has_sound(plan): whether the plan has a sound part to go on with (sound.py). Nothing is taken while the plan is being written or reviewed (no buttons), for a step this
    version already had, or where `stopped` says why not.
    """
    if goal.get("autonomy") != YOLO or goal.get("status") != "planning" or plan is None:
        return ""
    # A goal made yolo while the sysadmin offered it stops taking steps once they no longer do.
    if YOLO not in kinds.autonomy_modes(config_store.current_document("task_policy")):
        return ""
    buttons = decision.get("buttons") or []
    if not buttons:
        return ""
    action = buttons[0]["action"]
    if stopped(goal, decision):
        if action != "fix_findings" or not await asyncio.to_thread(has_sound, plan):
            return ""
        action = KEEP_SOUND
    owner = str(goal.get("owner") or goal.get("created_by") or "")
    who = "planner" if action in BOUNDED else owner
    if not who or not claim(goal["id"], action, int(plan["version"])):
        return ""
    try:
        await press(goal["id"], action, who)
    except Exception as err:  # noqa: BLE001 - logged; the plan stays the owner's to act on
        # Refused for something that passes (an approval already running, which may have been left by a
        # stopped planner): the step is not used up, and the next pass takes it again.
        if getattr(err, "status_code", None) == 409 and "being approved already" in str(getattr(err, "detail", err)):
            unclaim(goal["id"], action, int(plan["version"]))
            log.warning("goal %s: YOLO waits for the approval already running; it tries again next pass", goal["id"])
            return ""
        log.error(
            "goal %s: YOLO could not take %s on version %s of its plan: %s: %s. The plan waits for its owner, "
            "who can press the same button on the Plan page",
            goal["id"], action, plan["version"], type(err).__name__, getattr(err, "detail", err),
        )  # fmt: skip
        return ""
    events.emit(
        "plan_step_taken",
        {"goal_id": goal["id"], "action": action, "version": int(plan["version"])},
        actor="planner",
        tags={"goal_id": goal["id"]},
    )
    return action
