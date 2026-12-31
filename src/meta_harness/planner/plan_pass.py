"""What a planning goal waits on, and so what the planner does for it at each pass.

A goal in planning waits on exactly one thing, and `waits_on` says which from the goal's records. The planner's
pass, the plan's page and YOLO read this one answer. Each used to work it out from which fields were empty, and
"planning, with no planning task" read the same for a goal whose first run never started as for one whose plan
was saved and waited for its review. The planner then started a new planning run for a finished plan at every
pass, before the review or the approval had their turn (VL-15333).

    FIRST_RUN   no plan and nothing writing one: the planner starts the goal's first planning run
    CHOICE      the same, and its owner has yet to choose among issues that are not ready (ready.py)
    DRAFT       a planning task is writing the plan: the planner collects it when it ends
    APPROVING   an approval is creating the plan's tasks
    REVIEWING   a second model is reading the newest version: the planner collects what it finds
    REVIEW_DUE  the newest version is owed a review that has not started: the planner starts it now
    DECISION    the plan waits for its decision, which is its owner's, or Muxxy's for a yolo goal (yolo.py)
    STARTING    a watching goal's intake opened and its planning run is starting: its newest plan is the one
                approved before, which is nobody's to decide, so the planner does nothing (intake.starting)

Only FIRST_RUN and CHOICE start a planning run with nobody asking, and only while the goal has no plan at all.
Every other planning run is asked for by a person or by a step that is bounded (planning_spend.py).
"""

from meta_harness import db, work
from meta_harness.planner import intake, plan_review, plans, ready, review_run

NOT_PLANNING = ""
PLANNING_STATUS = "planning"
FIRST_RUN, CHOICE, DRAFT, APPROVING = "first_run", "choice", "draft", "approving"
REVIEWING, REVIEW_DUE, DECISION = "reviewing", "review_due", "decision"
STARTING = "starting"
# Every state a planning goal rests in, for the test that leaves each one alone and finds nothing started.
STATES = (FIRST_RUN, CHOICE, DRAFT, APPROVING, REVIEWING, REVIEW_DUE, DECISION, STARTING)
# The states in which the planner starts the goal's first planning run.
STARTS_FIRST_RUN = (FIRST_RUN, CHOICE)
# The states with no planning run and nothing else to wait for: a goal that rests in one is waiting on the planner.
NO_RUN = (FIRST_RUN, STARTING)


def planning(goal: dict) -> bool:
    """Whether the goal's plan is being made: its status is planning, or an intake is open on it. The one
    question every plan step asks in place of the goal's status."""
    return goal.get("status") == PLANNING_STATUS or bool(goal.get("intake_at"))


def give(goals: list[dict]) -> None:
    """Put `planning` on each goal, which says the page shows the goal's plan: a watching goal's open intake shows
    its plan while the goal works. Served with the goal's moves (goal_moves.give)."""
    for goal in goals:
        goal["planning"] = planning(goal)


def waits_on(goal: dict, plan: dict | None, review: str, choosing: bool, approving: bool = False) -> str:
    """What the goal waits on, from its records. plan: its newest version, or None. review: where that
    version's review stands (plan_review.standing). choosing: its owner has yet to choose among issues that
    are not ready. approving: an approval of the plan is running."""
    if not planning(goal):
        return NOT_PLANNING
    if goal.get("plan_task_id"):
        return DRAFT
    if plan is None:
        return CHOICE if choosing else FIRST_RUN
    if intake.starting(goal, plan):
        return STARTING
    if approving:
        return APPROVING
    if review == review_run.RUNNING:
        return REVIEWING
    if review == review_run.DUE:
        return REVIEW_DUE
    return DECISION


def now(goal: dict) -> str:
    """What the goal waits on now (waits_on), read from its records."""
    if not planning(goal):
        return NOT_PLANNING
    if goal.get("plan_task_id"):
        return DRAFT
    with db.session(work.current(), autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"])
        approving = plans.approval(conn, goal["id"])["approving"] if plan else False
    if plan is None:
        return waits_on(goal, None, review_run.NONE, ready.waits_for_choice(goal["id"]))
    return waits_on(goal, plan, plan_review.standing(goal, plan), False, approving)


def empty_health_plan(goal: dict) -> str | None:
    """Why a System health goal's newest plan does nothing, in plain words, when it does and the goal still waits
    on it; None for any other goal or plan. A person's goal with the same plan keeps asking for Plan again. The
    reason is kept on the goal's problem, so the planner can cancel the goal and nothing asks for Plan again."""
    from meta_harness.health import goals

    if goals.signature_of(goal) is None or not planning(goal) or goal.get("plan_task_id"):
        return None
    with db.session(work.current(), autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"])
    if plan is None or plan.get("invalid") != [plans.DOES_NOTHING]:
        return None
    reason = " ".join(plans.said(plan, goal.get("repos") or []))
    goals.plan_refused(goal["id"], reason)
    return reason


def first_run_missing(goal: dict) -> bool:
    """Whether the goal's first planning run has not started: it is planning, with no plan and nothing writing
    one. The one test for starting a planning run nobody asked for at that moment."""
    return now(goal) in STARTS_FIRST_RUN
