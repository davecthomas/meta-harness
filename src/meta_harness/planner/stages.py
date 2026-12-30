"""The stages of a goal's document, each one Stage: its review (document_review.py) and its improvement
(document_improve.py).

A spec goal works its document's review and its improvement under the status `reviewing`, and the stage column says
which (goal_types.stage_of). What a goal working one of them does at the planner's pass, asks its owner, says of where
it stands, says it waits for and shows on its page is its Stage's (`of`). So the planner's turn (service.review_turn),
the needs (needs.of_goal, through actions.for_goal), the goal's standing (goal_standing.of), what its page says it
waits for (said.awaited) and the goal's own read (service.served) ask the stage, and name none. What follows the end
of a stage is document_flow.py's.

A stage a goal can stop before is offered by a button once the stage before it ends (goal_types.STAGE_BUTTONS): each
such stage says what its button's need holds (Follows.button, read by `asks`), with every later stop the goal may go
on to (goal_types.later_stops), a button each. The plan is one, though its own work is the plan pass's (plan_pass.py,
actions.plan_decision), so `Plan` is that button here and what a planning goal says of where it stands
(`standing`), so the line at the top of its page says what Muxxy does with the plan and what comes next. A goal that
stopped after a stage says how it ended and what comes next (`stopped`), so its page never calls it paused.
"""

from collections.abc import Sequence
from typing import Any, Protocol

from meta_harness import db, said
from meta_harness.planner import (
    actions,
    document_fix,
    document_flow,
    document_improve,
    document_questions,
    document_review,
    goal_types,
    plan_review,
    plans,
    specs,
    store,
    yolo,
)
from meta_harness.planner.goal_standing import OfStage, Stopped
from meta_harness.planner.stage_deps import Deps


class Stage(Protocol):
    """One stage of a goal's document. name: as goal_types names it. The goal status it runs under is
    goal_types.STAGE_STATUS's, which goal_types.advance moves it to."""

    name: str

    async def turn(self, goal: dict, deps: Deps) -> bool:
        """The goal's turn in this stage at the planner's pass. Returns whether the goal moved to another stage whose
        turn follows in the same pass."""
        ...

    def asks(self, goal: dict) -> dict[str, Any] | None:
        """What the stage asks the goal's owner now, as its need (`action` and the fields its sentence reads), or
        None while it asks nothing."""
        ...

    def standing(self, goal: dict, tasks: Sequence[dict] | None = None) -> OfStage:
        """What the goal says of where it stands in this stage: the action of its need, and the sentences while that
        need waits on its owner and while Muxxy works (said.stage). tasks: the goal's open tasks, when read, which
        tell a fix whose task closed from one still at work."""
        ...

    def awaited(self, goal: dict) -> str:
        """The said.py kind that says what the goal's page waits for in this stage (said.awaited)."""
        ...

    def shown(self, goal: dict) -> dict[str, Any]:
        """What the goal's own read shows of the stage, for a goal whose type runs it."""
        ...


class Follows(Protocol):
    """A stage a goal can stop before, which a button offers once the stage before it ends."""

    name: str

    def button(self, goal: dict) -> dict[str, Any]:
        """The need that offers the stage to a goal stopped after the stage before it: its action
        (goal_types.STAGE_BUTTONS), how that stage ended, and what the button's sentence reads."""
        ...


def _offers(name: str, goal: dict, **more: Any) -> dict[str, Any]:
    """The need of the button that offers stage `name`, with how the stage before it ended, every later stop the goal
    may go on to (`stops`, goal_types.later_stops), one button each, and `more`."""
    return {
        "action": goal_types.STAGE_BUTTONS[name],
        "ending": goal_types.ending(goal) or "",
        "stops": goal_types.later_stops(goal),
        **more,
    }


class Review:
    """The review of a goal's document (document_review.py)."""

    name = goal_types.REVIEW

    async def turn(self, goal: dict, deps: Deps) -> bool:
        return await document_flow.review_turn(goal, deps)

    def asks(self, goal: dict) -> dict[str, Any] | None:
        """The review's need: a question of it that blocks and waits on the goal's owner, with its answers
        (actions.ANSWER_DOCUMENT), else what else its review asks (actions.REVIEW_DOCUMENT)."""
        asked = document_review.asks(goal)
        if asked is None:
            return None
        # A review that blocks and leaves a fix Muxxy starts by itself asks its owner nothing: the planner's next
        # turn moves the goal on to improve and files the fix (document_flow.review_ended).
        if "questions" in asked and document_improve.due(goal, True):
            return None
        blocking = int(asked.get("blocking") or 0)
        stop = goal_types.stop_of(goal)
        improves = "questions" in asked and stop == goal_types.REVIEW and document_improve.improvable(goal)
        spec = specs.of(goal["id"]) or {}
        found, tried = document_review.rows(goal["id"]), document_fix.tried(goal["id"])
        open_now, autonomy = document_review.open_findings(found), store.autonomy_of(goal)
        # What each button does, in the goal's autonomy and for where its document lives (said.review_buttons).
        buttons = said.review_buttons(
            len(document_improve.applies(goal, open_now, tried)),
            blocking,
            autonomy,
            str(spec.get("source") or ""),
            improves,
            stop == goal_types.REVIEW,
            len(document_questions.itself(goal, open_now, tried)),
        )
        need = {
            "buttons": buttons,
            "action": actions.REVIEW_DOCUMENT,
            "blocking": blocking,
            "why": str(asked.get("why") or ""),
            "questions": bool(asked.get("questions")),
            # Improve the document is offered where the goal stops after its review: past it, a fix runs by itself.
            "improve": improves,
            "limit": int(asked.get("limit") or 0),
            "merged": bool(asked.get("merged")),
        }
        waits = document_questions.waiting(goal, document_review.still_blocking(found), tried)
        if "questions" not in asked or not waits:
            return need
        # One question at a time, with how many more there are, as a plan's need asks about an issue.
        question = document_questions.question(waits[0], autonomy)
        what = said.answer_waits(question["says"], len(waits) - 1)
        return {**need, "action": actions.ANSWER_DOCUMENT, "what": what, "question": question}

    def standing(self, goal: dict, tasks: Sequence[dict] | None = None) -> OfStage:
        # A review after a fix merged says it reviews the document again.
        fix = document_fix.newest(goal["id"])
        works = "again" if fix is not None and fix.state == document_fix.LANDED else "works"
        return OfStage(
            actions.REVIEW_DOCUMENT,
            said.stage(self.name, "waits"),
            said.stage(self.name, works),
            self.name,
            others={actions.ANSWER_DOCUMENT: said.stage(self.name, "asks")},
        )

    def awaited(self, goal: dict) -> str:
        return "goal_review_only_awaited" if goal_types.stop_of(goal) == goal_types.REVIEW else "goal_review_awaited"

    def shown(self, goal: dict) -> dict[str, Any]:
        # The review's findings are read on their own (GET /v1/goals/{id}/document-review).
        return {}


class Improve:
    """The improvement of a goal's document in a pull request (document_improve.py)."""

    name = goal_types.IMPROVE

    async def turn(self, goal: dict, deps: Deps) -> bool:
        return await document_flow.improve_turn(goal, deps)

    def asks(self, goal: dict) -> dict[str, Any] | None:
        asked = document_improve.asks(goal)
        if asked is None:
            return None
        return {"action": actions.IMPROVE_AGAIN, "why": str(asked.get("why") or "")}

    def button(self, goal: dict) -> dict[str, Any]:
        # Improve this document, with whether the press leaves Muxxy something to fix: its sentence says so when not,
        # and it offers only the stops after it, since an improvement that fixes nothing ends at once.
        offered = _offers(self.name, goal, fixes=document_improve.fixable(goal))
        if not offered["fixes"]:
            offered["stops"] = [stop for stop in offered["stops"] if stop != self.name]
        return offered

    def standing(self, goal: dict, tasks: Sequence[dict] | None = None) -> OfStage:
        fix = document_fix.newest(goal["id"])
        number = said.pull_number(fix.pr_url) if fix is not None else None
        works = "pull" if number is not None else "works"
        if fix is not None and (fix.state == document_fix.LANDED or _closed(fix, tasks)):
            works = "merged"
        # While its pull request waits for its owner's merge, the line says so and draws the merge's button.
        merge = said.stage(self.name, "merge", number) if number is not None else None
        return OfStage(
            actions.IMPROVE_AGAIN,
            said.stage(self.name, "waits"),
            said.stage(self.name, works, number),
            self.name,
            merge,
        )

    def awaited(self, goal: dict) -> str:
        return "goal_improve_awaited"

    def shown(self, goal: dict) -> dict[str, Any]:
        # The newest fix of its document: its issue, task, pull request and how it ended, for the goal's page.
        return {"document_fix": document_improve.shown(goal["id"])}


class Plan:
    """The plan of a goal, as the stages reach it: Plan this document, the button that offers it to a goal stopped
    after its review or its improvement, and what a goal being planned says of where it stands."""

    name = goal_types.PLAN

    def button(self, goal: dict) -> dict[str, Any]:
        return _offers(self.name, goal)

    def standing(self, goal: dict, tasks: Sequence[dict] | None = None) -> OfStage:
        """What a planning goal says while Muxxy works on its plan: it creates the plan's tasks while an approval
        runs, a second model checks the plan while its review runs, else Muxxy writes it, and approves it itself at
        YOLO. A plan that waits for its owner says what its need says (goal_standing.of)."""
        with db.session(autocommit=True) as conn:
            latest = plans.latest(conn, goal["id"])
        plan = plan_review.marked(goal["id"], latest, goal) if latest is not None else None
        works = "yolo" if goal.get("autonomy") == yolo.YOLO and yolo.allowed() else "works"
        if plan is not None and plan.get("approving"):
            works = "approving"
        elif plan is not None and plan.get("reviewing") and not goal.get("plan_task_id"):
            works = "reviewing"
        return OfStage("approve_plan", said.stage(self.name, works), said.stage(self.name, works), self.name)


def _closed(fix: document_fix.Fix, tasks: Sequence[dict] | None) -> bool:
    """Whether the fix's task closed with its pull request, before the improve stage's turn records how
    (document_improve.turn): a fix under way, with a pull request, whose task is no longer among the goal's open
    tasks. Muxxy merges the pull request and closes the task in one step at Assertive and YOLO, so the line on the
    goal's page says the fix merged from then, not from the next pass. False when the open tasks were not read."""
    if tasks is None or fix.state != document_fix.RUNNING or not fix.task_id or not fix.pr_url:
        return False
    return all(task.get("id") != fix.task_id for task in tasks)


# The stages of a goal's document, by name.
STAGES: dict[str, Stage] = {stage.name: stage for stage in (Review(), Improve())}
# The plan, as the stages reach it.
PLAN = Plan()
# The stages a goal can stop before that a button of the stages offers, by name. Build this plan is the plan's
# (actions.for_goal).
FOLLOWS: dict[str, Follows] = {stage.name: stage for stage in (Improve(), PLAN)}


def of(goal: dict) -> Stage | None:
    """The stage the goal works now (goal_types.stage_of), or None when it works none of its document's."""
    name = goal_types.stage_of(goal)
    return STAGES.get(name) if name else None


def asks(goal: dict) -> list[dict[str, Any]]:
    """What the stages of the goal's document ask its owner now, as needs: the need of the stage it works, and for a
    goal that stopped after a stage of its document, the button of its next stage (FOLLOWS)."""
    found: list[dict[str, Any]] = []
    stage = of(goal)
    if stage is not None and (asked := stage.asks(goal)) is not None:
        found.append(asked)
    after = goal_types.next_stage(goal)
    if after in FOLLOWS:
        found.append(FOLLOWS[after].button(goal))
    return found


def standing(goal: dict, tasks: Sequence[dict] | None = None) -> OfStage | None:
    """What the goal says of where it stands in the stage of its document it works, or of its plan while it is
    planned (Plan.standing), or None when it works neither. tasks: its open tasks, when read (Stage.standing)."""
    stage = of(goal)
    if stage is not None:
        return stage.standing(goal, tasks)
    if goal.get("status") == goal_types.STAGE_STATUS[goal_types.PLAN]:
        return PLAN.standing(goal, tasks)
    return None


def stopped(goal: dict) -> Stopped | None:
    """What a goal that stopped after a stage says of where it stands (goal_types.ending): the stage it stopped
    after, how that stage ended and what comes next (said.stopped_after), and, for a goal whose improvement is one of its
    later stops, whether that would fix anything (document_improve.fixable). None for any other goal."""
    how = goal_types.ending(goal)
    if how is None:
        return None
    later = goal_types.later_stops(goal)
    fixes = goal_types.IMPROVE not in later or document_improve.fixable(goal)
    return Stopped(goal_types.stop_of(goal), *said.stopped_after(how, fixes))


def awaited(goal: dict) -> str:
    """The said.py kind that says what the goal's page waits for in the stage it works, or "" when it works none."""
    stage = of(goal)
    return stage.awaited(goal) if stage is not None else ""


def shown(goal: dict) -> dict[str, Any]:
    """What the goal's own read shows of the stages of its document: each stage its type runs shows its part, and a
    stage it never runs shows its part empty, so every goal's read has the same fields."""
    runs = goal_types.type_from(goal, goal_types.kept_in(goal)).stages
    found: dict[str, Any] = {"document_fix": None}
    for stage in STAGES.values():
        if stage.name in runs:
            found.update(stage.shown(goal))
    return found
