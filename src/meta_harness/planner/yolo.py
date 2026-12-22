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
- A plan that finds every part of its goal already done (plans.all_done) is no failure and is not planned again:
  its decision has no button, so no step is taken and no `replan` stop is said. The goal's owner finishes it
  (actions.FINISH).
- A plan that still cannot be approved after MAX_TRIES planning runs. A watching goal's intake goes on then with
  the part its problems are not about, and holds the issues they are about (plan_holds.py). With no part sound,
  it holds every issue of the plan and ends the intake.
- A plan whose goal has its plans reviewed, and whose review did not start or did not finish. A yolo goal's
  plan is never approved unreviewed while its goal asks for reviews: the plan's first button is then the
  review (actions.plan_decision), and Muxxy takes that once for the version. When that review reads nothing
  either, the plan is its owner's.
- A step Muxxy pressed that was refused. Its buttons go back to the owner at once (`failed`).

A step is taken once for a version of the plan (planner.yolo_step), and each is on the record as a
`plan_step_taken` event, so the goal's history says what was done without asking.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from meta_harness import db, outside
from meta_harness.config import kinds
from meta_harness.planner import plan_pass, wakes
from meta_harness.config import store as config_store
from meta_harness.supervisor import moves

log = logging.getLogger("meta_harness.planner")

YOLO = "yolo"
# The steps the planner takes for a yolo goal. Any other first button stops it: raise_budget most of all.
TAKEN = ("approve_plan", "accept_fix", "fix_findings", "replan", "review_plan")
# How many times a step that spends a planning run is taken for one goal before the plan waits for its owner.
MAX_TRIES = 2
BOUNDED = ("fix_findings", "replan", "review_plan")
# Once fix_findings has had its tries, or replan has for an intake's plan: go on with the plan's sound part, as its
# next version (sound.py, plan_holds.py).
KEEP_SOUND = "keep_sound"
# The steps whose tries, once used, Muxxy goes on from with the plan's sound part.
SOUND_AFTER = ("fix_findings", "replan")
STOPS = {
    "raise_budget": "YOLO stopped at the budget: only you can raise it.",
    "raise_or_stop_watching": "YOLO stopped at the month's budget: only you can raise it.",
    "fix_findings": (
        f"YOLO stopped: the planner tried {MAX_TRIES} times to fix the plan. Every part of it still has a "
        "serious problem or waits on one."
    ),
    "replan": f"YOLO stopped: after {MAX_TRIES} planning runs this plan still cannot be approved.",
    "review_plan": "YOLO stopped: this plan needs you.",
}


def spend_stop(why: str) -> str:
    """What a yolo goal's plan says when the planner may start no run of its own on it now: why, as
    planning_spend.refusal says it, after the words every stop in STOPS starts with. The plan's decision says it
    (actions.plan_decision), and the page says it once (`_for_page`)."""
    return f"YOLO stopped: {why}."


# How long a step Muxxy says it is taking may go untaken before its buttons come back, with why: the window of every
# step Muxxy says it is taking (moves.CLAIMED_FOR).
STARTS_WITHIN = moves.CLAIMED_FOR
# What the plan page says while Muxxy takes each step, in place of its buttons.
DOING = {
    "approve_plan": "Muxxy is approving the plan.",
    "accept_fix": "Muxxy is updating the plan with the planner's fix.",
    "fix_findings": "Muxxy is fixing the plan's serious problems.",
    "replan": "Muxxy is planning again.",
    "review_plan": "Muxxy is reviewing the plan.",
    KEEP_SOUND: "Muxxy is going on with the part of the plan that has no serious problem.",
}
NOT_STARTED = "Muxxy did not take this step within 2 minutes, so it is up to you now."
COULD_NOT = "Muxxy could not take this step, so it is up to you now."
# The actions of the plan's decision that the needs list asks the operator about.
PLAN_NEEDS = ("approve_plan", "accept_fix", "fix_plan")


def allowed() -> bool:
    """Whether the sysadmin offers YOLO now. A goal made yolo while they did takes no step once they do not."""
    return YOLO in kinds.autonomy_modes(config_store.current_document("task_policy"))


def next_step(goal: dict, plan: dict | None, decision: dict, has_sound: bool = False) -> str:
    """The step Muxxy takes on the plan next, by the checks `step` makes; "" when it takes none and the
    plan's buttons are the owner's. has_sound: whether the plan has a sound part to go on with (sound.py)."""
    if goal.get("autonomy") != YOLO or not plan_pass.planning(goal) or plan is None or not allowed():
        return ""
    buttons = decision.get("buttons") or []
    if not buttons:
        return ""
    action = buttons[0]["action"]
    if stopped(goal, decision, plan):
        return KEEP_SOUND if action in SOUND_AFTER and has_sound else ""
    return action


def taken_at(goal_id: str, action: str, version: int) -> datetime | None:
    """When Muxxy claimed the step on this version of the plan; None when it has not."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT taken_at FROM planner.yolo_step WHERE goal_id = %s AND action = %s AND plan_version = %s",
            (goal_id, action, version),
        ).fetchone()
    return row[0] if row else None


def failed(goal_id: str, action: str, version: int) -> str | None:
    """Why Muxxy's press of the step on this version of the plan failed; None when it went through, or was
    never made."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT failed FROM planner.yolo_step WHERE goal_id = %s AND action = %s AND plan_version = %s",
            (goal_id, action, version),
        ).fetchone()
    return row[0] if row else None


def fail(goal_id: str, action: str, version: int, why: str) -> None:
    """Records why Muxxy's press of the step failed, so the plan's page hands the step to its owner at once."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.yolo_step SET failed = %s WHERE goal_id = %s AND action = %s AND plan_version = %s",
            (why or "it failed", goal_id, action, version),
        )


def review_ended(goal_id: str, version: int) -> bool:
    """Whether the review Muxxy started of this version of the plan ended with nothing read: it failed or was
    canceled after Muxxy took the step. A version gets one such review, so the plan is then its owner's."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.yolo_step s JOIN planner.plan_review r "
            "ON r.goal_id = s.goal_id AND r.version = s.plan_version "
            "WHERE s.goal_id = %s AND s.action = 'review_plan' AND s.plan_version = %s "
            "AND r.state IN ('failed', 'canceled') AND r.updated_at > s.taken_at",
            (goal_id, version),
        ).fetchone()
    return row is not None


def for_page(goal: dict, plan: dict | None, decision: dict, has_sound: bool = False) -> dict:
    """The decision as the plan's page and the needs list show it. When Muxxy is about to take its step, it
    has no buttons and says what Muxxy is doing (`acts`). A step it claimed and has not finished within
    STARTS_WITHIN gives the buttons back, with why. A step it will not take says why it waits for its owner.

    A yolo goal's plan that holds nothing for its owner is `quiet`: Muxxy writes, reviews, fixes and approves it
    itself, so the page draws no decision for it, and nothing of those steps is offered (no button, no link,
    no review to run). It speaks again when it holds the goal for the person: a question about a task that
    loosens a guard, the budget, or a step Muxxy stopped at, or a plan that finds every part of the goal already
    done, which asks its owner to finish the goal."""
    shown = _for_page(goal, plan, decision, has_sound)
    mine = goal.get("autonomy") == YOLO and plan_pass.planning(goal) and plan is not None and allowed()
    if mine and not shown.get("buttons") and shown.get("state") not in ("asks", "already_done"):
        kept = {key: value for key, value in shown.items() if key != "link"}
        return {**kept, "quiet": True, "review_button": None, "review_again": None, "questions": []}
    return shown


def _for_page(goal: dict, plan: dict | None, decision: dict, has_sound: bool) -> dict:
    """for_page, before a plan that holds nothing for its owner is made quiet."""
    action = next_step(goal, plan, decision, has_sound)
    if action and plan is not None:
        claimed = taken_at(goal["id"], action, int(plan["version"]))
        if claimed is not None and failed(goal["id"], action, int(plan["version"])):
            # Muxxy pressed and was refused: the button is its owner's now, who is told why when they press.
            return {**decision, "says": f"{COULD_NOT} {decision['says']}"}
        if moves.claim_holds(claimed, datetime.now(UTC)):
            # Nothing of the step Muxxy takes is offered: no button, no link, no review to run in its place.
            kept = {key: value for key, value in decision.items() if key != "link"}
            return {
                **kept,
                "says": DOING[action],
                "buttons": [],
                "acts": action,
                "review_button": None,
                "review_again": None,
            }
        return {**decision, "says": f"{NOT_STARTED} {decision['says']}"}
    if goal.get("autonomy") == YOLO and plan_pass.planning(goal) and (why := stopped(goal, decision, plan)):
        # A decision whose sentence is the stop already (spend_stop) says it once.
        return decision if decision["says"] == why else {**decision, "says": f"{why} {decision['says']}"}
    return decision


# The plan's page as the planner draws it (plan_api.shown), set when the planner starts: what `acting` reads.
_shown: Callable[[dict], dict] | None = None


def show_with(shown: Callable[[dict], dict]) -> None:
    global _shown
    _shown = shown


def acting(goal: dict) -> str:
    """The step Muxxy is taking on the goal's plan, as its page says (for_page); "" when none. A page that
    cannot be read takes nothing away: its needs stay asked."""
    if goal.get("autonomy") != YOLO or not plan_pass.planning(goal) or _shown is None:
        return ""
    try:
        return str(_shown(goal)["decision"].get("acts") or "")
    except Exception as err:  # noqa: BLE001 - the owner keeps the plan's buttons
        log.warning(
            "goal %s: whether YOLO takes its plan's step could not be read: %s",
            goal.get("id"),
            err,
            extra={"problem": "defect"},
        )
        return ""


def tries(goal_id: str, action: str) -> int:
    """How many times the action was taken for the goal, over every version of its plan."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM planner.yolo_step WHERE goal_id = %s AND action = %s", (goal_id, action)
        ).fetchone()
    return int(row[0]) if row else 0


def taken_as(goal_id: str, start: str, version: int) -> int:
    """How many steps whose action starts with `start` were taken on this version of the plan."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM planner.yolo_step WHERE goal_id = %s AND plan_version = %s AND starts_with(action, %s)",
            (goal_id, version, start),
        ).fetchone()
    return int(row[0]) if row else 0


def claim(goal_id: str, action: str, version: int) -> bool:
    """Marks the step as taken for this version of the plan. False when it was taken already."""
    with db.session(autocommit=True) as conn:
        made = conn.execute(
            "INSERT INTO planner.yolo_step (goal_id, action, plan_version) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (goal_id, action, version),
        )
    return made.rowcount == 1


def unclaim(goal_id: str, action: str, version: int) -> None:
    """Gives a step back, so the next pass takes it again."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "DELETE FROM planner.yolo_step WHERE goal_id = %s AND action = %s AND plan_version = %s",
            (goal_id, action, version),
        )


# The steps that end at the owner when their runs did not finish. While a system those runs need is down,
# they wait for it instead.
WAITS_OUT = ("review_plan", "replan", "fix_findings")


def waits_on() -> "outside.System | None":
    """The first system a planning run needs that is down now (outside.RUN_NEEDS); None when all are up."""
    return outside.health_now().first_down(outside.RUN_NEEDS)


def infra(err: BaseException) -> "outside.System | None":
    """The outside system a failed step names, from the error or the detail an HTTP error carries."""
    return outside.classify(err) or outside.classify(str(getattr(err, "detail", "") or ""))


def stopped(goal: dict, decision: dict, plan: dict | None = None) -> str:
    """Why a yolo goal's plan waits for its owner, as a sentence; "" when it does not, or the goal is not yolo.
    plan: the version the decision is about, for a stop that is about that version."""
    if goal.get("autonomy") != YOLO or not decision.get("buttons"):
        return ""
    first = decision["buttons"][0]["action"]
    if first in WAITS_OUT and waits_on() is not None:
        # The step did not finish because a system its run needs is down. That is not the owner's to settle:
        # the plan waits, and Muxxy takes the step once the system is back.
        return ""
    if first not in TAKEN:
        return STOPS.get(first, "YOLO stopped: this step needs you.")
    if decision.get("yolo_stop") and first in BOUNDED:
        return str(decision["yolo_stop"])
    if first in BOUNDED and tries(goal["id"], first) >= MAX_TRIES:
        return STOPS[first]
    if first == "review_plan" and plan is not None and review_ended(goal["id"], int(plan["version"])):
        # The review it started of this version read nothing. A version gets one from Muxxy.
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
    button does. has_sound(plan): whether the plan has a sound part to go on with (sound.py, plan_holds.py). Nothing is taken while the plan is being written or reviewed (no buttons), for a step this
    version already had, or where `stopped` says why not.
    """
    if plan is None:
        return ""
    first = ((decision.get("buttons") or [{}])[0]).get("action")
    sound = first in SOUND_AFTER and bool(stopped(goal, decision, plan)) and await asyncio.to_thread(has_sound, plan)
    action = next_step(goal, plan, decision, sound)
    if not action:
        return ""
    if (down := (await outside.health()).first_down(outside.RUN_NEEDS)) is not None:
        # Nothing is started into a system that is down: the step waits, and a later pass takes it.
        log.info("goal %s: YOLO waits to take %s, since %s is down", goal["id"], action, down.name)
        return ""
    owner = str(goal.get("owner") or goal.get("created_by") or "")
    who = "planner" if action in BOUNDED else owner
    if not who or not claim(goal["id"], action, int(plan["version"])):
        return ""
    # Imported here: plan_api imports this module for its press.
    from meta_harness.planner.plan_api import ApprovalRunning

    try:
        await press(goal["id"], action, who)
    except Exception as err:  # noqa: BLE001 - logged; the plan stays the owner's to act on
        # Refused for something that passes (an approval already running, which may have been left by a
        # stopped planner): the step is not used up, and the next pass takes it again. Told by its class, never
        # by its words.
        if isinstance(err, ApprovalRunning):
            unclaim(goal["id"], action, int(plan["version"]))
            log.warning(
                "goal %s: YOLO waits for the approval already running; it tries again next pass",
                goal["id"],
                extra={"problem": "work"},
            )
            return ""
        system = infra(err)
        if system is not None:
            # A system outside the plan failed under the step: the step is not used up and the plan is not
            # handed to its owner. The next pass takes it again, and waits while that system is down.
            unclaim(goal["id"], action, int(plan["version"]))
            outside.gave_up(system, str(getattr(err, "detail", err)))
            wakes.tries_again(goal["id"])
            log.info(
                "goal %s: YOLO could not take %s yet (%s: %s), and it is tried again next pass",
                goal["id"], action, type(err).__name__, getattr(err, "detail", err),
            )  # fmt: skip
            return ""
        # Most often the step's route refused it for the goal's state; other systems' failures are told apart above.
        log.error(
            "goal %s: YOLO could not take %s on version %s of its plan: %s: %s. The plan waits for its owner, "
            "who can press the same button on the Plan page",
            goal["id"], action, plan["version"], type(err).__name__, getattr(err, "detail", err), extra={"problem": "work"},
        )  # fmt: skip
        fail(goal["id"], action, int(plan["version"]), str(getattr(err, "detail", err)))
        return ""
    events.emit(
        "plan_step_taken",
        {"goal_id": goal["id"], "action": action, "version": int(plan["version"])},
        actor="planner",
        tags={"goal_id": goal["id"]},
    )
    return action
