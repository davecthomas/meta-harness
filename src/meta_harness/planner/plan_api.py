"""The plan routes of the planner's API: read a feature goal's plan, edit it, ask for a new one, approve it.

    GET  /v1/goals/{id}/plan      the newest plan version, and the planning task in flight if there is one;
                                  `planning_usd` is one planning run's limit, null when none is set
    GET  /v1/goals/{id}/plan/earlier   every issue the plans before the newest decided on (plan_view.earlier)
    PUT  /v1/goals/{id}/plan      save edited drafts as the next version, and cancel a running review
    POST /v1/goals/{id}/replan    start a new planning task, with a note; a running review goes on
    POST /v1/goals/{id}/approve   cancel a running review, create the plan's issues and make the goal active
    POST /v1/goals/{id}/plan/gaps/dismiss   say one of the newest version's open questions is not a problem
    POST /v1/goals/{id}/plan/waits/add      add an issue the plan's tasks wait on to the goal
    POST /v1/goals/{id}/plan/waits/without  start the plan's tasks without an issue they wait on
    POST /v1/goals/enrich, /v1/goals/{id}/enrich/accept   a richer statement, and saving it (enrich.py)

An edit, a replan and an approval may each name the plan `version` they were made on. The planner then refuses
when the plan has a newer one (plans.NotNewest), so nobody changes or approves a version they have not read. The
console names none. A connected app always does (edge/connect_plans.py).

Registered by the planner service's create_app, which hands over what the routes share with the rest.
"""

from meta_harness import errors, inbound
from meta_harness import passes
import asyncio
import logging
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import access_levels, db, overrides, owners, spoken
from meta_harness import said as plain_words
from meta_harness.said import capped
from meta_harness.config import advanced
from meta_harness.config import store as config_store
from meta_harness.planner import (
    actions,
    enrich,
    fix_issue,
    goal_changes,
    goal_changes_apply,
    goal_moves,
    goal_types,
    intake,
    plan_pass,
    plan_questions,
    plan_review,
    plan_steps,
    plan_view,
    plan_waits,
    planning,
    planning_spend,
    plans,
    ready,
    review_run,
    plan_holds,
    sound,
    yolo,
    specs,
    store,
    suggestions,
)
from meta_harness.planner.sweep import goal_tracker
from meta_harness.trackers.own import SCHEME as OWN
from meta_harness.work import Work, current

log = logging.getLogger("meta_harness.planner")
# How long a read of the plan waits for an ended planning task's plan to be collected before it answers with
# what stands.
PLAN_WAIT_SECONDS = 2.0


def _says(says: str, phrases: tuple[str, ...], at_once: bool = False, **takes: spoken.Input) -> spoken.Spoken:
    """A plan route's words: it always takes the goal, plus what else it reads."""
    return spoken.Spoken(says, phrases, takes={"goal_id": spoken.Input.goal(), **takes}, at_once=at_once)


PLAN_SPOKEN = _says(
    "Reads the goal's plan as it stands: its tasks, sizes, open questions and review.",
    ("show the plan", "what is the plan for the goal", "read the goal's plan"),
)
EARLIER_SPOKEN = _says(
    "Lists the issues that the goal's earlier plans decided on, with the last decision on each.",
    ("show the earlier plans", "what did the earlier plans decide", "list the issues planned before"),
)
VERSIONS_SPOKEN = _says(
    "Lists the plan's versions, oldest first, with who made each and when.",
    ("show the plan versions", "list the versions of the plan", "who changed the plan"),
)
VERSION_UNSPOKEN = spoken.Unspoken(
    "It returns every task of one saved version, word for word. GET /v1/goals/{goal_id}/plan/versions says who made each version and when.",
    answered_by="GET /v1/goals/{goal_id}/plan/versions",
)
LEFT_OUT_SPOKEN = _says(
    "Lists what the goal goes on without beside its issues, such as what YOLO left out of the plan.",
    ("what was left out of the goal", "show what the goal left out", "what does the goal go on without"),
)
SAVE_PLAN_UNSPOKEN = spoken.Unspoken(
    "A saved plan sends the text of every task, which no one says. Edit the plan and save it on the Plan page."
)
REVIEW_SETTING_SPOKEN = _says(
    "Turns the adversarial review of the goal's plan on or off.",
    ("turn on the plan review", "turn off the plan review", "switch the plan review {on}"),
    on=spoken.Input.switch(),
)
APPROVE_SPOKEN = _says(
    "Approves the plan and starts the goal, adding its new tasks to the goal's tracker as issues.",
    ("approve the plan", "approve the plan and start the goal", "start the goal from the plan"),
)
REPLAN_SPOKEN = _says(
    "Asks the planner for a new plan, which replaces this one. Say what to change.",
    ("plan the goal again", "make a new plan with {note}", "replan the goal"),
    note=spoken.Input.words(),
)
ACCEPT_FIX_SPOKEN = _says(
    "Makes the planner's fix the plan's next version. You still approve the plan before any task runs.",
    ("update the plan with the planner's fix", "accept the planner's fix", "take the suggested fix"),
)
DISMISS_FIX_SPOKEN = _says(
    "Leaves the planner's fix behind, so the plan stands as it is.",
    ("dismiss the planner's fix", "ignore the suggested fix", "keep the plan as it is"),
)
REVIEW_SPOKEN = _says(
    "Has a second model review the plan as it stands now.",
    ("review the plan", "have the plan reviewed", "run a plan review"),
    True,
)
FIX_FINDINGS_SPOKEN = _says(
    "Sends the planner back for the review's open findings that block the plan.",
    ("fix the plan's findings", "fix what the plan review found", "send the planner back on the findings"),
)
FINDING_UNSPOKEN = spoken.Unspoken(
    "A finding is picked by its id, which no one says. Dismiss it beside the finding on the Plan page."
)
GAP_UNSPOKEN = spoken.Unspoken(
    "A gap is sent as its full text with the version it was read on, which no one says. Dismiss it beside the gap on the Plan page."
)
UNDO_FIX_SPOKEN = _says(
    "Puts back the plan the planner's fix replaced.",
    ("undo the planner's fix", "put back the old plan", "undo the plan fix"),
)
ADD_WAITED_SPOKEN = _says(
    "Adds an issue the plan's tasks wait for to the goal, so the goal does it first. Name the issue by its key or number.",
    ("add the issue {ref} the plan waits for", "add {ref} to this goal", "let the goal do {ref} first"),
    ref=spoken.Input.issues(),
)
START_WITHOUT_SPOKEN = _says(
    "Starts the plan's tasks without an issue they wait for. Name the issue by its key or number.",
    ("start without the issue {ref}", "start the plan without {ref}", "do not wait for {ref}"),
    ref=spoken.Input.issues(),
)


# Another approval of the plan holds it (plans.py). YOLO takes the class from here.
ApprovalRunning = plans.ApprovalRunning


class DraftIn(BaseModel):
    draft_id: str = Field(min_length=1, max_length=40)
    repo: str
    title: str = Field(max_length=200)
    body: str = Field(max_length=60000)
    labels: list[str] = []
    depends_on: list[str] = []
    # The size the planner gave it, sent back as it was read. An edit to the task's text sizes it again.
    size: str | None = None


class ItemIn(BaseModel):
    ref: str = Field(min_length=1, max_length=300)
    decision: str = Field(min_length=1, max_length=20)
    # The reason's kind, sent back as it was read (plans.OPENINGS): left out, it is read from the reason's opening.
    kind: str = Field(default="", max_length=20)
    reason: str = Field(default="", max_length=2000)
    depends_on: list[str] = []
    replaced_by: list[str] = []
    # What the planning run added for a kept issue, sent back as it was read.
    checks: list[str] = Field(default=[], max_length=20)
    paths: list[str] = Field(default=[], max_length=40)


class PlanIn(BaseModel):
    drafts: list[DraftIn] = Field(max_length=200)
    # The decisions on the issues the goal already had. Left out: those of the version before stay.
    items: list[ItemIn] | None = Field(default=None, max_length=500)
    # The version the edit was made from. Sent, the edit is refused when the plan has a newer one (plans.NotNewest).
    # Left out, as the console leaves it, the edit replaces whichever version is newest.
    version: int | None = None


class ApproveIn(BaseModel):
    # Whether the plan's new tasks become issues in the goal's tracker (true), or are kept in the meta-harness
    # alone. Left out: the tracker, as before. A goal with no tracker keeps them either way.
    track: bool = True
    # The version the person read and approves. Sent, only that version is approved: the approval is refused when
    # the plan has a newer one, as it starts and again before it writes anything (plans.NotNewest). Left out, as
    # the console leaves it, the newest version is approved.
    version: int | None = None


class ReplanIn(BaseModel):
    note: str = Field(default="", max_length=4000)
    # The version the person read and asks to have planned again. Sent, the run starts only when it is still the
    # newest (plans.NotNewest). Left out, as the console leaves it, the newest version is planned again.
    version: int | None = None


class GapDismissIn(BaseModel):
    # The plan version the operator read the gap on, and the gap as it was shown.
    version: int
    gap: str = Field(min_length=1, max_length=4000)


class WaitIn(BaseModel):
    # The issue outside the plan that its tasks wait on, as the plan's question names it.
    ref: str = Field(min_length=1, max_length=300)


def _limits(goal: dict) -> tuple[dict[str, str], int | None]:
    """What the plan's figures are worked out from: the spend limit for each task size (Task spend limit by size,
    on the Advanced settings), and the most of the goal's tasks that can start at once: its own limit, or the
    most sandboxes at once when that is less. A policy that cannot be read gives none: the figures then count nothing, and the page says the tasks are not sized."""
    try:
        policy = config_store.current_document("task_policy")
    except Exception:  # noqa: BLE001 - the plan is still shown, without what it may spend
        return {}, goal.get("max_parallel")
    # The goal's owner may have set their own limit for a task of a size (overrides.py).
    mine, ceiling = overrides.of(owners.owner_of(goal)), policy.get("max_task_usd")
    limits = {
        size: str(overrides.size_limit(size, limit, ceiling, mine))
        for size, limit in advanced.value("max_usd_by_size").items()
    }
    try:
        at_once = config_store.max_parallel()
    except Exception:  # noqa: BLE001 - a policy with a mistake elsewhere in it still says its number
        at_once = policy.get("max_parallel")
    most = [limit for limit in (goal.get("max_parallel"), at_once) if limit]
    return limits, min(most, default=None)


def _planning_usd() -> str | None:
    """The spend limit of one planning run, for a button that starts one to name."""
    try:
        return str(planning.settings()["max_usd"])
    except Exception:  # noqa: BLE001 - the button is still offered, without the figure
        return None


def _review_usd() -> str | None:
    """The spend limit of one plan review, with two decimals, for the button that starts one to name."""
    try:
        return f"{review_run.spend_limit():.2f}"
    except Exception:  # noqa: BLE001 - the button is still offered, without the figure
        return None


APPROVALS_READ = 50
# The actors that stand for Muxxy: the planner's own steps are recorded under the first.
MUXXY_ACTORS = ("planner", "muxxy")


def approved_by(events: Any, goal_id: str, approved: bool) -> dict:
    """Who approved the goal's plan last, and which version: the newest plan_approved event. `approved_by_app`
    is the connected app they approved through, null when they did it in Muxxy. Muxxy's own approval reads as Muxxy. A plan with no approval is not looked up. Events that cannot be read give nothing, and the page still shows the plan."""
    nobody: dict = {"approved_by": None, "approved_by_app": None, "approved_version": None}
    if not approved:
        return nobody
    try:
        page = events.read(0, APPROVALS_READ, before_position=2**62, event_type="plan_approved", goal_id=goal_id)
    except Exception as err:  # noqa: BLE001 - the plan is shown without who approved it
        log.warning("goal %s: could not read who approved its plan: %s", goal_id, err, extra={"problem": "outside"})
        return nobody
    found = sorted(page.get("events") or [], key=lambda e: int(e.get("position") or 0))
    if not found:
        return nobody
    last = found[-1]
    actor = str(last.get("actor") or "")
    version = (last.get("payload") or {}).get("version")
    # Under YOLO the planner presses approve_plan as the goal's owner, so the event names the owner. The
    # step Muxxy claimed for that version says the approval was Muxxy's.
    own = actor.lower() in MUXXY_ACTORS
    if not own and version is not None:
        try:
            own = yolo.taken_at(goal_id, "approve_plan", int(version)) is not None
        except Exception as err:  # noqa: BLE001 - the approver is shown as the event names it
            log.warning("goal %s: could not read Muxxy's plan steps: %s", goal_id, err, extra={"problem": "defect"})
    return {
        "approved_by": ("Muxxy" if own else actor) or None,
        "approved_by_app": None if own else (last.get("tags") or {}).get("app"),
        "approved_version": int(version) if version is not None else None,
    }


def provenance(events: Any, plan: dict) -> dict | None:
    """The model call that wrote this version of the plan, from the planning run that recorded it. None for a version
    a person edited, which names no run. Events that cannot be read give nothing, and the page still shows the plan."""
    if not plan.get("task_id"):
        return None
    try:
        page = events.read(0, 1, before_position=2**62, event_type="plan_summarized", task_id=plan["task_id"])
    except errors.OutsideError as err:
        log.warning(
            "goal %s: could not read which model call wrote its plan: %s",
            plan["goal_id"],
            err,
            extra={"problem": "outside"},
        )
        return None
    return plans.latest_call(page.get("events") or [])


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    tracker: Any,
    tasks: Any,
    activate: Callable[[str, str], Any],
    issues_of: Callable[[dict], Any],
    plan_again: Callable[..., Any],
    served: Callable[[str], Awaitable[dict]],
    sizer: Any = None,
    complete_of: Any = None,
    *,
    waits: plan_waits.Waits,
    look: Callable[[str], Awaitable[dict | None]],
) -> None:
    """Adds the plan routes. activate(goal_id, who) makes a planning goal active and sweeps it. issues_of(goal)
    reads the issues the goal has that no task has started on, for its planning task to plan over.
    plan_again(goal_id, who) sends a goal whose approved plan may be planned again back to planning
    (goal_moves.replannable), and with back=True puts it back to work, or to waiting for Build this plan.
    served(goal_id) is the goal as its own read serves it (service.py), which a send that changes the goal's own
    settings answers. complete_of(goal) says whether its new issues must be complete (ready.py). waits: the work on the
    issues outside a plan that its tasks wait on. look(goal_id) works out where they stand now, and never fails."""
    enrich.register(app, operator, load, events, served)
    # The collectings a read started and did not wait out, kept so they are not dropped half done.
    pending: set[asyncio.Task] = set()

    def _collected(task: asyncio.Task) -> None:
        pending.discard(task)
        if not task.cancelled() and (err := task.exception()):
            # planning.collect handles the task service's failures itself: what reaches here is most often unexpected.
            log.error(
                "the plan a read asked for could not be collected: %s: %s. The next sweep collects it",
                type(err).__name__,
                err,
                extra={"problem": "defect"},
            )

    def planning_goal(goal_id: str) -> dict:
        """The planning goal, for whoever is asking to change it: every route that takes it changes its plan."""
        goal = load(goal_id, access_levels.CHANGE)
        if not plan_pass.planning(goal):
            raise errors.NotNow(
                f"the goal is {goal['status']}, and its plan can be changed only while the goal is planning. "
                "Reload the page"
            )
        return goal

    def waits_for_approval(goal: dict) -> None:
        """Refuses a connected app's Plan again unless the goal's plan waits for approval: the goal is planning,
        and no approval of its plan is running."""
        if not plan_pass.planning(goal):
            raise errors.NotNow(
                f"this goal is {goal['status']}, and an app plans a goal again only while its plan waits for approval.",
                "Plan it again on the goal's Plan tab",
            )
        with db.session(autocommit=True) as conn:
            approving = plans.approval(conn, goal["id"])["approving"]
        if approving:
            raise ApprovalRunning(
                "an approval of this plan is running, so no planning run can start.", "Wait for the approval to end"
            )

    def stop_review(goal_id: str, who: str, reason: str) -> None:
        """Cancels the goal's running review, which nobody will read now, and keeps what it found. A cancel
        that fails is logged: what the operator asked for goes on."""
        try:
            plan_review.cancel(goal_id, tasks, events, who, reason)
        except Exception as err:  # noqa: BLE001 - the review runs on to its end, and its findings are kept
            # The cancel reads and writes the event service, which is most often what failed.
            log.error(
                "goal %s: the running plan review could not be canceled: %s: %s",
                goal_id,
                type(err).__name__,
                err,
                extra={"problem": "outside"},
            )

    def has_sound(goal: dict, plan: dict | None, asks: dict) -> bool:
        """Whether a yolo goal whose fixes or planning runs ran out has a sound part of its plan to go on with.
        Read only then."""
        first = ((asks.get("buttons") or [{}])[0]).get("action")
        if plan is None or first not in yolo.SOUND_AFTER or not yolo.stopped(goal, asks):
            return False
        return goes_on(goal["id"], plan)

    def shown(goal: dict) -> dict:
        # Taken before the plan is read, so the plan read decides whether the step is still under way.
        taken = planning.step(goal["id"])
        with db.session(autocommit=True) as conn:
            plan = plans.latest(conn, goal["id"])
            approval = plans.approval(conn, goal["id"])
            asked = plans.asked_at(conn, goal["id"])
            changed = plan_view.changes(conn, goal["id"], plan) if plan else None
            outside = [wait["ref"] for wait in (plan or {}).get("waits") or []]
            has_them = store.holding(conn, outside) if plan_pass.planning(goal) else {}
        goal, step = planning.as_read(goal, plan, taken)
        by_size, parallel = _limits(goal)
        if plan:
            # Why it cannot be approved, for a person: `invalid` is written for the planning model.
            plan = {
                **plan,
                "invalid_said": plans.said(plan, list(goal.get("repos") or [])),
                # Every part of the goal is already done: nothing to build, and nothing to plan again.
                "already_done": plans.all_done(plan),
                # Its open questions about a task that loosens a guard, which only a person in Muxxy answers: a
                # connected app tells its person so (edge/connect_plans.py).
                "guard_gaps": plans.guard_gaps(plan),
                # Each new task with its size and spend limit. Read-only: a save ignores `limit_usd` (DraftIn).
                "drafts": plan_view.sized_drafts(plan, by_size),
                "provenance": provenance(events, plan),
            }
        suggestion = suggestions.current(goal["id"])
        glance = plan_view.glance(goal, plan, by_size, parallel) if plan else None
        review = plan_review.current(goal["id"])
        stands = plan_review.standing(goal, plan)
        yolo_stop = None
        if goal.get("autonomy") == yolo.YOLO and plan and not goal.get("plan_task_id"):
            yolo_stop = planning_spend.refusal(goal, planning.settings(), tasks, events)
        asks = actions.plan_decision(
            goal,
            # Marked with where its review stands: about to start, so the decision asks nothing in that
            # moment, or owed and not read through, so the decision offers the review first.
            {
                **plan,
                "review_due": stands == review_run.DUE,
                "review_unfinished": stands == review_run.UNFINISHED,
                "approving": approval["approving"],
            }
            if plan
            else plan,
            glance,
            suggestion,
            _planning_usd(),
            review,
            _review_usd(),
            choosing=plan is None and plan_pass.planning(goal) and ready.waits_for_choice(goal["id"]),
            yolo_stop=yolo_stop,
            step=step,
            pickup=plan is None and plan_pass.planning(goal) and ready.waits_for_pickup(goal["id"]),
            steps=plan_steps.of(goal) if plan is None else None,
        )
        return {
            # The plan's adversarial review: who reviewed, its rounds, and every finding with its status; None
            # when the plan has none.
            "review": review,
            # What a review started by the Review button may spend: the limit the review runs under.
            "review_usd": _review_usd(),
            # The spend limit of one planning run, for the answer button's label; None when no limit is set.
            "planning_usd": _planning_usd(),
            # The plan's state and the one thing it asks now, with its buttons (actions.plan_decision): the Plan
            # page draws this and decides nothing itself.
            # What the plan asks of its owner, as the page shows it: when Muxxy takes the step itself, no button
            # and what it is doing (yolo.for_page). asks: the decision before that, which Muxxy acts on.
            "decision": yolo.for_page(goal, plan, asks, has_sound(goal, plan, asks)),
            "asks": asks,
            # What the plan waits on that asks nobody: an issue another goal has, and which goal that is.
            "waits": plan_questions.elsewhere(plan, has_them) if plan_pass.planning(goal) else [],
            # The plan's figures for a glance, and what it changes about the version it is compared with.
            "glance": glance,
            "changes": changed,
            "goal_id": goal["id"],
            "status": goal["status"],
            # An approval is writing the plan's new tasks to the tracker now: `plan.created` grows as each
            # exists. And why the last approval stopped, when it did not finish.
            **approval,
            # The planning task still drafting, if one is: its page shows the run.
            "planning_task_id": goal.get("plan_task_id"),
            "approved_at": goal.get("plan_approved_at"),
            # Who approved it (Muxxy for its own approval) and which version they approved; null when unknown.
            **approved_by(events, goal["id"], bool(goal.get("plan_approved_at"))),
            # When planning was last asked for: with the plan's created_at, how long the planner took.
            "planning_asked_at": asked.isoformat() if asked else None,
            "label": goal["label"] or planning.goal_label(goal),
            "plan": plan,
            # A fix the planner suggests for this plan, with what it changes; None when there is none.
            "suggestion": suggestion,
            # A fix the planner applied itself to make this version, with why and what it changed, and which
            # version undo puts back; None when this version is not one.
            "applied_fix": suggestions.applied(goal["id"]),
        }

    def shown_now(goal_id: str) -> dict:
        """The plan as it stands now, with the goal read again: what every plan send answers once its change is
        made. It is what GET /v1/goals/{id}/plan gives right after, so the console shows it with no second read,
        though the goal changed while the send ran."""
        return shown(load(goal_id))

    @app.get("/v1/goals/{goal_id}/plan/versions", openapi_extra=spoken.route(VERSIONS_SPOKEN))
    def plan_versions(goal_id: str, who: str = Depends(operator)) -> dict:
        """The plan's versions, oldest first: who or what made each, when, and how many tasks it had."""
        goal = load(goal_id)
        with db.session(autocommit=True) as conn:
            return owners.spend_shown(goal, {"goal_id": goal["id"], "versions": plan_view.versions(conn, goal["id"])})

    @app.get("/v1/goals/{goal_id}/plan/earlier", openapi_extra=spoken.route(EARLIER_SPOKEN))
    def planned_earlier(goal_id: str, who: str = Depends(operator)) -> dict:
        """The issues the goal's plans before the newest decided on, the newest plan's first, each once with the last
        decision on it (plan_view.earlier). The goal's plan and these together are every issue it has planned."""
        goal = load(goal_id)
        with db.session(autocommit=True) as conn:
            return {"goal_id": goal["id"], "issues": plan_view.earlier(conn, goal["id"])}

    @app.get("/v1/goals/{goal_id}/plan/versions/{version}", openapi_extra=spoken.route(VERSION_UNSPOKEN))
    def plan_version(goal_id: str, version: int, who: str = Depends(operator)) -> dict:
        """One version of the plan as Muxxy saved it: each task with the words and the size it was saved with. A
        planning task's page reads the version its run made, which a later version does not replace, and reading
        it starts no collecting."""
        goal = load(goal_id)
        with db.session(autocommit=True) as conn:
            plan = plans.at(conn, goal["id"], version)
        found = inbound.found(plan, f"version {version} of this goal's plan")
        return owners.spend_shown(goal, {"goal_id": goal["id"], "plan": found})

    @app.get("/v1/goals/{goal_id}/plan", openapi_extra=spoken.route(PLAN_SPOKEN))
    async def read_plan(goal_id: str, who: str = Depends(operator)) -> dict:
        """The goal's plan as it stands. An ended planning task's drafts become the plan when it is first asked
        for, not only at the next sweep. Sizing a plan's tasks can take a minute, so the answer waits a moment
        for it and then says the planner is still working: the collecting goes on, and the page asks again."""
        goal = load(goal_id)
        # Only the copy that leads collects: while a deploy runs two, the other shows the plan as it stands, and the
        # page asks again (passes.lead). A reader who may not change the goal, such as a sysadmin reading another
        # user's, collects nothing either: the planner's sweep collects it.
        planning_ended = (plan_pass.planning(goal) or goal["status"] == "paused") and goal.get("plan_task_id")
        if planning_ended and passes.leads() and owners.may_change(goal):
            collecting = passes.awaited(
                "plan collecting",
                planning.collect(
                    goal, tasks, events, sizer=sizer, issues_of=issues_of, complete_of=complete_of, look=look
                ),
            )
            pending.add(collecting)
            collecting.add_done_callback(_collected)
            await asyncio.wait({collecting}, timeout=PLAN_WAIT_SECONDS)
            # Read again whether or not it ended: another caller's collecting may have saved the plan meanwhile.
            goal = load(goal_id)
        return owners.spend_shown(goal, await asyncio.to_thread(shown, goal))

    @app.put("/v1/goals/{goal_id}/plan", openapi_extra=spoken.route(SAVE_PLAN_UNSPOKEN))
    async def save_plan(goal_id: str, body: PlanIn, who: str = Depends(operator)) -> dict:
        def save() -> None:
            goal = planning_goal(goal_id)
            if goal.get("plan_task_id"):
                raise errors.NotNow("the planning task is still drafting: wait for it, or cancel it")
            items = [i.model_dump() for i in body.items] if body.items is not None else None
            planning.edit(goal, [d.model_dump() for d in body.drafts], who, events, items, version=body.version)
            # The review read the version before the edit: its findings are kept, and it stops spending.
            stop_review(goal_id, who, "the operator edited the plan")

        await asyncio.to_thread(save)
        # What the edit made its tasks wait on is worked out before the page asks about it.
        await look(goal_id)
        return await asyncio.to_thread(shown_now, goal_id)

    @app.post("/v1/goals/{goal_id}/replan", status_code=202, openapi_extra=spoken.route(REPLAN_SPOKEN))
    async def replan(goal_id: str, body: ReplanIn | None = None, who: str = Depends(operator)) -> dict:
        """Start a new planning task for the goal, with a note. For a goal whose plan is being made
        (plan_pass.planning), its plan is made again. For a planned goal that is under way, the goal goes back to
        planning first: the tasks already running go on, the issues no task has started on are planned again, and
        nothing new starts until the new plan is approved. A goal that only planned goes back to planning too, and
        its new plan's approval pauses it again for Build this plan. Any other goal is refused, by the rule that
        offers Plan again (goal_moves.replannable). A note is saved as a change: a start refused after that answers
        with `said`, why no run started, and the note stays saved (goal_changes_apply.revise).

        A connected app's ask (Work.app) is refused for a goal whose plan does not wait for approval, since
        planning a started goal again holds up its work. Its note answers no question."""
        goal = load(goal_id, access_levels.CHANGE)
        if goal["status"] == goal_types.REVIEWING:
            # It has no plan yet: its document changes where it lives, and Review again reads it.
            raise errors.NotNow(plain_words.REVIEW_FIRST)
        from_app = bool(current().app)
        held = body.version if body else None
        if from_app:
            await asyncio.to_thread(waits_for_approval, goal)
        if not plan_pass.planning(goal) and not goal_moves.replannable(goal):
            raise errors.NotNow(
                f"this goal cannot be planned again: it is {goal['status']}. Reload the page to see what it can do now"
            )
        note = (body.note.strip() if body else "") or None

        def answered() -> None:
            # An answer to a question about a task that loosens a guard (the Plan page sends "About <gap>:
            # <answer>") is the person's: it is recorded on the version it was asked on and leaves its gaps, so
            # the next version does not ask it again.
            with db.session(autocommit=True) as conn:
                latest = plans.latest(conn, goal_id)
                if latest is None:
                    return
                for gap in plans.guard_gaps(latest):
                    if note and note.startswith(f"About {gap}:"):
                        plans.dismiss_gap(conn, goal_id, latest["version"], gap, who)

        def newest() -> None:
            with db.session(autocommit=True) as conn:
                latest = plans.latest(conn, goal_id)
            if held is not None and (latest is None or latest["version"] != held):
                raise plans.NotNewest(held, latest["version"] if latest else None)

        async def before_start() -> None:
            if load(goal_id).get("plan_task_id"):
                raise errors.NotNow(
                    "a planning task is already drafting this goal's plan: wait for it, then look again"
                )
            # Before the note is saved: a replan refused for its version leaves nothing behind.
            await asyncio.to_thread(newest)
            if note:
                # A note is a described change: it is saved on the goal as one, as POST /changes saves it.
                await asyncio.to_thread(goal_changes.add, goal_id, note, who, events)
            if not from_app:
                # Only a person in Muxxy answers for a task that loosens a guard: an app's note is never read as
                # an answer, whatever its words.
                await asyncio.to_thread(answered)

        said = await goal_changes_apply.revise(
            goal,
            who,
            note,
            plan_again=plan_again,
            load=load,
            tasks=tasks,
            events=events,
            issues_of=issues_of,
            before_start=before_start,
        )
        answer = await asyncio.to_thread(shown_now, goal_id)
        return {**answer, "said": said} if said else answer

    @app.post("/v1/goals/{goal_id}/suggestion/accept", openapi_extra=spoken.route(ACCEPT_FIX_SPOKEN))
    def accept_suggestion(goal_id: str, who: str = Depends(operator)) -> dict:
        """Make the planner's suggested fix the goal's next plan version, for the operator to approve."""
        goal = planning_goal(goal_id)
        if goal.get("plan_task_id"):
            raise errors.NotNow("a planning task is drafting a new plan: wait for it, then look again")
        suggestions.accept(goal, who, events)
        return shown_now(goal_id)

    @app.post("/v1/goals/{goal_id}/plan/review", openapi_extra=spoken.route(REVIEW_SPOKEN))
    async def review_again(goal_id: str, who: str = Depends(operator)) -> dict:
        """Have a second model review the plan as it stands now, whatever the goal's setting and however many
        reviews it has had: the operator asked."""
        goal = planning_goal(goal_id)
        with db.session(autocommit=True) as conn:
            plan = plans.latest(conn, goal_id)
        started = await plan_review.maybe_start(goal, plan, tasks, events, asked_by=who)
        if started is None:
            raise errors.NotNow(
                "this version of the plan cannot be reviewed now: it is being written, it cannot be "
                "approved yet, or it was reviewed already. Change the plan, or plan again, and ask then"
            )
        return await asyncio.to_thread(shown_now, goal_id)

    @app.post("/v1/goals/{goal_id}/plan/review/fix", openapi_extra=spoken.route(FIX_FINDINGS_SPOKEN))
    async def fix_findings(goal_id: str, who: str = Depends(operator)) -> dict:
        """Send the planner back for the review's findings that block and are still open. Its result is the
        plan's next version, which changes only what the findings name."""
        goal = planning_goal(goal_id)
        if goal.get("plan_task_id"):
            raise errors.NotNow("a planning task is drafting a new plan: wait for it, then look again")
        still = plan_review.open_blocking(goal_id)
        if not still:
            raise errors.NotNow("the review has no open problem to fix. Approve the plan, or plan again")
        # As Plan again: a person's press, or Muxxy's own run for a yolo goal.
        await planning.start(
            goal,
            tasks,
            events,
            who,
            note=plan_review.revision_note(still),
            issues=await issues_of(goal),
            unasked=who == plan_review.PLANNER,
        )
        ids = [f["id"] for f in still]
        await asyncio.to_thread(plan_review.settle, goal_id, ids, review_run.REVISED)
        events.emit(
            "plan_findings_settled",
            {"goal_id": goal_id, "findings": ids, "how": "sent_back"},
            actor=who,
            tags={"goal_id": goal_id},
        )
        return await asyncio.to_thread(shown_now, goal_id)

    @app.post(
        "/v1/goals/{goal_id}/plan/review/findings/{finding_id}/dismiss", openapi_extra=spoken.route(FINDING_UNSPOKEN)
    )
    def dismiss_finding(goal_id: str, finding_id: str, who: str = Depends(operator)) -> dict:
        """Say a review's finding is not a problem: it stops asking, and the plan's history keeps who said so."""
        planning_goal(goal_id)
        if not plan_review.settle(goal_id, [finding_id], review_run.DISMISSED):
            raise errors.NotThere(f"the plan's review has no open finding {finding_id}. Reload the plan")
        events.emit(
            "plan_findings_settled",
            {"goal_id": goal_id, "findings": [finding_id], "how": "dismissed"},
            actor=who,
            tags={"goal_id": goal_id},
        )
        return shown_now(goal_id)

    @app.post("/v1/goals/{goal_id}/plan/gaps/dismiss", openapi_extra=spoken.route(GAP_UNSPOKEN))
    def dismiss_gap(goal_id: str, body: GapDismissIn, who: str = Depends(operator)) -> dict:
        """Say one of the plan's open questions is not a problem: it leaves the newest version's gaps, and the
        version keeps who dismissed it. A fix the planner suggested only for dismissed questions goes with them."""
        planning_goal(goal_id)
        with db.session(autocommit=True) as conn:
            latest = plans.latest(conn, goal_id)
        if latest is None or latest["version"] != body.version:
            raise errors.NotNow(f"version {body.version} is not the plan's newest: reload the plan and look again")
        held, fix_left = suggestions.dismiss_gap(goal_id, body.version, body.gap, who)
        if not held:
            raise errors.NotThere(f"version {body.version} of the plan has no such open question. Reload the plan")
        events.emit(
            "plan_gap_dismissed",
            {"goal_id": goal_id, "version": body.version, "gap": body.gap},
            actor=who,
            tags={"goal_id": goal_id},
        )
        if fix_left:
            # The planner's fix was only for questions now dismissed: it goes with them, on the record.
            events.emit("plan_fix_dismissed", {"goal_id": goal_id}, actor=who, tags={"goal_id": goal_id})
        return shown_now(goal_id)

    @app.post("/v1/goals/{goal_id}/plan/waits/add", openapi_extra=spoken.route(ADD_WAITED_SPOKEN))
    async def add_waited(goal_id: str, body: WaitIn, who: str = Depends(operator)) -> dict:
        """Add an issue the plan's tasks wait on to the goal, which takes it in at once: its label goes on the issue,
        and the plan runs it. No planning run starts. Answers with `said` when the issue could not be moved to its
        project's pick-up status."""
        await asyncio.to_thread(planning_goal, goal_id)
        said = await waits.add(goal_id, body.ref, who)
        answer = await asyncio.to_thread(shown_now, goal_id)
        return {**answer, "said": said} if said else answer

    @app.post("/v1/goals/{goal_id}/plan/waits/without", openapi_extra=spoken.route(START_WITHOUT_SPOKEN))
    def start_without(goal_id: str, body: WaitIn, who: str = Depends(operator)) -> dict:
        """Start the plan's tasks without an issue they wait on, whatever their own text says. No planning run
        starts."""
        planning_goal(goal_id)
        waits.without(goal_id, body.ref, who)
        return shown_now(goal_id)

    class ReviewSettingIn(BaseModel):
        on: bool

    @app.put("/v1/goals/{goal_id}/plan/review-setting", openapi_extra=spoken.route(REVIEW_SETTING_SPOKEN))
    async def review_setting(goal_id: str, body: ReviewSettingIn, who: str = Depends(operator)) -> dict:
        """Turn the goal's adversarial plan review on or off. On, a plan waiting for approval is reviewed at the
        planner's next pass. Answers the goal as its own read serves it, so a page shows it at once in every
        list."""

        def turn() -> None:
            goal = load(goal_id, access_levels.CHANGE)
            was = bool(goal.get("adversarial_review"))
            plan_review.set_enabled(goal["id"], body.on)
            changed = {"adversarial_review": was} if was != body.on else {}
            goal_moves.record_change(events, {**goal, "adversarial_review": body.on}, changed, who)

        await asyncio.to_thread(turn)
        return await served(goal_id)

    @app.post("/v1/goals/{goal_id}/plan/undo-fix", openapi_extra=spoken.route(UNDO_FIX_SPOKEN))
    def undo_fix(goal_id: str, who: str = Depends(operator)) -> dict:
        """Put back the plan the planner's applied fix replaced: a person can always decide differently."""
        goal = planning_goal(goal_id)
        if goal.get("plan_task_id"):
            raise errors.NotNow("a planning task is drafting a new plan: wait for it, then look again")
        plan = suggestions.undo(goal, who)
        planning.emit_saved(events, plan, who)
        return shown_now(goal_id)

    @app.post("/v1/goals/{goal_id}/suggestion/dismiss", openapi_extra=spoken.route(DISMISS_FIX_SPOKEN))
    def dismiss_suggestion(goal_id: str, who: str = Depends(operator)) -> dict:
        """Leave the planner's suggested fix behind: the current plan stands."""
        goal = planning_goal(goal_id)
        suggestions.dismiss(goal)
        events.emit("plan_fix_dismissed", {"goal_id": goal_id}, actor=who, tags={"goal_id": goal_id})
        return shown_now(goal_id)

    @app.post("/v1/goals/{goal_id}/approve", openapi_extra=spoken.route(APPROVE_SPOKEN))
    async def approve(goal_id: str, body: ApproveIn | None = None, who: str = Depends(operator)) -> dict:
        goal = planning_goal(goal_id)
        track = body.track if body else True
        if goal.get("plan_task_id"):
            raise errors.NotNow("the planning task is still drafting: wait for its plan")

        def latest() -> dict | None:
            with db.session(autocommit=True) as conn:
                return plans.latest(conn, goal_id)

        approving = await asyncio.to_thread(latest)
        held = body.version if body else None
        if held is not None and (approving is None or approving["version"] != held):
            raise plans.NotNewest(held, approving["version"] if approving else None)
        if intake.starting(goal, approving):
            # The newest plan is the one approved before the intake opened (intake.starting).
            raise errors.NotNow("Muxxy is starting the planning run for the new issues: wait for their plan")
        if open_guard := plans.guard_gaps(approving):
            # A task that loosens a check, a limit or a guard runs only once a person has answered for it.
            raise errors.NotNow(
                "a planned task would remove or loosen a check, a limit or a review. Answer the plan's question "
                f"about it on the Plan tab first: {open_guard[0]}"
            )
        if not goal["label"]:
            # The plan's issues carry the goal's own label, so its sweep and the operator both find them.
            def label() -> None:
                with db.session(autocommit=True) as conn:
                    store.update(conn, goal_id, label=planning.goal_label(goal))

            await asyncio.to_thread(label)
            goal = load(goal_id)

        def claim() -> bool:
            with db.session(autocommit=True) as conn:
                return plans.claim_approval(
                    conn, goal_id, who, track, approving["version"] if approving else None, held=held is not None
                )

        # One approval at a time. It writes each new task to the tracker, which outlasts a browser's wait, and
        # an operator who saw no answer pressed again: each press created every issue once more.
        if not await asyncio.to_thread(claim):
            raise ApprovalRunning(
                "this plan is being approved already: its tasks are being created now, and the goal's page "
                "shows each as it appears. Nothing more is needed"
            )
        # Recorded, so every page showing the goal reads it again now: an approval runs for minutes, and a
        # page told nothing kept offering Approve all that time.
        events.emit("plan_approval_started", {"goal_id": goal_id}, actor=who, tags={"goal_id": goal_id})
        # The approval runs as a task of its own, which a request cut short (a browser gone, a planner stopping
        # its requests) does not stop: its answer is this request's when it is still waiting.
        return await asyncio.shield(started_approval(goal_id, who, track, passes.awaited, held))

    # The approvals running now. A planner that stops cancels them before it lets go of its database, so each
    # keeps its claim, and the planner that starts next carries it on (resume_approvals). Only then: an approval
    # cancelled while the planner runs on lets its claim go.
    running_approvals: set[asyncio.Task] = set()
    planner_stopping: list[bool] = []

    def tell_stopped(goal_id: str, reason: str, who: str) -> None:
        """Says that an approval stopped before it finished, once its claim is let go."""
        events.emit(
            "plan_approval_stopped",
            {"goal_id": goal_id, "reason": capped(reason)},
            actor=who,
            tags={"goal_id": goal_id},
        )

    def started_approval(
        goal_id: str, who: str, track: bool, start: Callable[..., asyncio.Task], version: int | None = None
    ) -> asyncio.Task:
        task = start("plan approval", carry_out(goal_id, who, track, version))
        running_approvals.add(task)
        task.add_done_callback(running_approvals.discard)
        return task

    async def carry_out(goal_id: str, who: str, track: bool, version: int | None = None) -> dict:
        """Runs the approval its claim holds to the end, as `who`, into the goal's tracker when `track` asks (and
        when the goal's tracker is the only one there is). Returns the goal's plan as shown.

        version: the plan version the approval is held to, when whoever approved named one, or when a planner
        that restarted carries the approval on. A plan with a newer version is then not approved.

        A stop of the planner leaves the claim as it is, for the next planner to carry the approval on. Any
        other end lets the claim go and keeps why it stopped.

        Raises:
            OutsideError: The tracker refused, after creating the tasks it says.
            NotNow: The plan cannot be approved as it stands, with why.
            plans.NotNewest: The approval is held to a version, and the plan has a newer one.
        """
        goal = load(goal_id)
        writer = goal_tracker(tracker, goal)
        # Kept in the meta-harness: the new tasks go to its own tracker, which a tracked goal's tracker carries
        # beside its own. A goal with no tracker has only that one.
        kept = getattr(writer, "own", None)
        # In the tracker when asked, or when the goal's tracker is the only one there is to write to.
        tracked = getattr(writer, "scheme", "") != OWN and (track or kept is None)

        def end(error: str | None = None) -> None:
            with db.session(autocommit=True) as conn:
                plans.end_approval(conn, goal_id, error)

        def stop(error: str) -> None:
            """The approval ends before it finished, with why, and the goal's page is told."""
            end(error)
            tell_stopped(goal_id, error, who)

        def keep() -> None:
            with db.session(autocommit=True) as conn:
                plans.keep_approval(conn, goal_id)

        async def alive() -> None:
            # Renews the claim while the approval runs: one of a large plan can outlast APPROVAL_CLAIM_MINUTES.
            while True:
                await asyncio.sleep(plans.APPROVAL_REFRESH_SECONDS)
                try:
                    await asyncio.to_thread(keep)
                except Exception as err:  # A missed renewal is retried at the next; the claim still stands.
                    log.warning(
                        "could not renew the approval claim on goal %s: %s", goal_id, err, extra={"problem": "outside"}
                    )

        # This copy's own approval keeps its claim, whichever copy leads.
        renewing = passes.once("plan approval claim", alive(), everywhere=True)
        try:

            def approvable() -> bool:
                with db.session(autocommit=True) as conn:
                    latest = plans.latest(conn, goal_id)
                if latest and version is not None and latest["version"] != version:
                    return False
                return bool(latest) and not latest["invalid"]

            # A review still reading the plan is of no use once the operator approves it as it stands. Only
            # once this approval is the one that runs, on a plan it will not refuse: an approval refused (a
            # second press, a plan that cannot be approved) used to end the review all the same.
            if await asyncio.to_thread(approvable):
                await asyncio.to_thread(stop_review, goal_id, who, "the operator approved the plan")
            plan = await planning.approve(
                goal,
                writer if tracked or kept is None else kept,
                events,
                who,
                tracked,
                originals=writer,
                spec=await asyncio.to_thread(specs.of, goal_id),
                version=version,
            )

            def approved() -> None:
                with db.session(autocommit=True) as conn:
                    plans.set_approved(conn, goal_id)

            await asyncio.to_thread(approved)
            await add_planned_parts(goal, plan)
            await activate(goal_id, who)
        except (planning.PlanError, plans.NotNewest) as err:
            await asyncio.to_thread(stop, str(err))
            if isinstance(err, plans.NotNewest):
                # Raised as it is: a caller reads its code, and reads the plan again.
                raise
            kind = errors.OutsideError if isinstance(err, planning.TrackerRefused) else errors.NotNow
            raise kind(str(err)) from err
        except asyncio.CancelledError:
            # The planner is stopping (a deploy): the claim stays, and the planner that starts next carries the
            # approval on from the tasks already created. Any other cancel ends it, as any other stop does.
            if not planner_stopping:
                await asyncio.shield(
                    asyncio.to_thread(
                        stop,
                        "the approval was stopped before it finished. Approve again to finish: the tasks already "
                        "created are kept",
                    )
                )
            raise
        except BaseException as err:
            # Whatever else stopped it, the claim is let go and the reason kept: the operator reads it on the
            # goal's page, and approving again carries on from the tasks already created.
            await asyncio.shield(
                asyncio.to_thread(stop, f"the approval stopped before it finished: {err or 'no reason was given'}")
            )
            raise
        finally:
            renewing.cancel()
        await asyncio.to_thread(end)
        # The approval's own changes were told while its claim still stood, so a page read then says it is still running.
        events.emit("plan_approval_finished", {"goal_id": goal_id}, actor=who, tags={"goal_id": goal_id})
        return await asyncio.to_thread(shown_now, goal_id)

    async def add_planned_parts(goal: dict, plan: dict) -> None:
        """Writes the checks and paths the planning run worked out for each kept issue to its ticket, before the
        issue becomes a task (a YOLO goal's approval comes here too). An issue that cannot take them is left as
        it is: the plan is approved all the same, and the ticket keeps what it had."""
        fixer = fix_issue.Fixer(tracker, tasks, events, sizer)
        for item in plan_view.added(plan):
            try:
                await fixer.add_planned(goal, item)
            except Exception as err:  # noqa: BLE001 - a ticket that stays as it was never stops an approval
                log.warning(
                    "could not add the plan's checks and paths to %s: %s",
                    item["ref"],
                    err,
                    extra={"problem": "outside"},
                )

    async def resume_approvals() -> list[str]:
        """Carries on each approval a stopped planner left, as the person who approved it: a deploy restarts the
        planner while plans are approved, and the person was told nothing more was needed. Returns the goals."""

        def left() -> list[tuple[str, str, bool, int, str | None]]:
            with db.session(autocommit=True) as conn:
                return plans.resumable_approvals(conn)

        def stop(goal_id: str, why: str, who: str) -> None:
            with db.session(autocommit=True) as conn:
                plans.end_approval(conn, goal_id, why)
            tell_stopped(goal_id, why, who)

        resumed: list[str] = []
        for goal_id, who, track, version, through in await asyncio.to_thread(left):
            # Each on its own: one goal that cannot be read holds no other goal's claim.
            try:
                goal = await asyncio.to_thread(load, goal_id)
            except Exception as err:  # noqa: BLE001 - its claim is let go, with why, and the rest carry on
                log.error(
                    "goal %s: its approval could not be carried on: %s", goal_id, err, extra={"problem": "outside"}
                )
                why = f"the planner restarted, and could not carry the approval on: {err}. Approve again"
                await asyncio.to_thread(stop, goal_id, why, who)
                continue
            with Work.for_goal(goal).through(through).run():
                # Held to the version its claim names: one saved since is not what the person approved.
                started_approval(goal_id, who, track, passes.once, version)
            resumed.append(goal_id)
        return resumed

    def stop_approvals() -> None:
        """Cancels the approvals running now, leaving their claims for the planner that starts next."""
        planner_stopping.append(True)
        passes.stop(*running_approvals)

    def sound_part(goal_id: str, plan: dict) -> sound.Sound | None:
        problems = [(f["tasks"], f["says"]) for f in plan_review.open_blocking(goal_id)]
        return sound.part(plan, load(goal_id)["repos"], problems)

    def goes_on(goal_id: str, plan: dict) -> bool:
        """Whether Muxxy can go on without the parts of the plan that have a problem: a watching goal's intake
        plan with problems the planner did not fix (plan_holds.due), or a plan with a sound part beside the
        review's open problems."""
        if plan.get("invalid"):
            return plan_holds.due(load(goal_id), plan)
        return sound_part(goal_id, plan) is not None

    def keep_sound(goal_id: str, who: str) -> dict:
        """Make the plan's sound part its next version. It is approved, or stopped by the budget, as any other.
        An intake's plan with problems the planner did not fix holds the issues they are about (plan_holds.go_on)."""
        goal = planning_goal(goal_id)
        with db.session(autocommit=True) as conn:
            plan = plans.latest(conn, goal_id)
        if plan and plan.get("invalid") and plan_holds.due(goal, plan):
            plan_holds.go_on(goal, plan, who, events)
            return shown_now(goal_id)
        found = sound_part(goal_id, plan) if plan else None
        if found is None:
            raise errors.NotNow("every part of the plan has an open problem or waits on one. Fix them, or plan again")
        with db.session(autocommit=True) as conn:
            sound.keep(conn, goal_id, found.left_out)
        planning.edit(goal, found.drafts, who, events, found.items)
        return shown_now(goal_id)

    async def press(goal_id: str, action: str, who: str) -> Any:
        """Does what a button of the plan's decision does, as `who`: the planner's own way to take a step for a
        yolo goal (planner/yolo.py). The same functions the routes run, so every check a press meets applies."""
        if action == "approve_plan":
            return await approve(goal_id, None, who)
        if action == "accept_fix":
            return await asyncio.to_thread(accept_suggestion, goal_id, who)
        if action == "fix_findings":
            return await fix_findings(goal_id, who)
        if action == "replan":
            return await replan(goal_id, None, who)
        if action == "review_plan":
            return await review_again(goal_id, who)
        if action == yolo.KEEP_SOUND:
            return await asyncio.to_thread(keep_sound, goal_id, who)
        raise ValueError(f"{action} is not a step the planner takes for a goal")

    @app.get("/v1/goals/{goal_id}/left-out", openapi_extra=spoken.route(LEFT_OUT_SPOKEN))
    def left_out(goal_id: str, who: str = Depends(operator)) -> dict:
        """What the goal goes on without beside its issues: what YOLO left out of its plan, each with why
        (sound.py), and each default branch whose repair did not work, as the action that repairs it."""
        from meta_harness.planner import base_fix

        goal = load(goal_id)
        with db.session(autocommit=True) as conn:
            plan = sound.left_out(conn, goal_id)
        return owners.spend_shown(
            goal, {"goal_id": goal_id, "plan": plan, "bases": actions.for_bases(base_fix.not_repaired(goal))}
        )

    app.state.press_plan = press
    app.state.resume_approvals = resume_approvals
    app.state.stop_approvals = stop_approvals
    app.state.plan_has_sound = goes_on
    app.state.plan_shown = shown
    yolo.show_with(shown)
