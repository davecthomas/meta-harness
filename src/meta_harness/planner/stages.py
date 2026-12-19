"""The stages of a goal's document, each one Stage: its review (document_review.py) and its improvement
(document_improve.py).

A spec goal works its document's review and its improvement under the status `reviewing`, and the stage column says
which (goal_types.stage_of). What a goal working one of them does at the planner's pass, asks its owner, says of where
it stands, says it waits for and shows on its page is its Stage's (`of`). So the planner's turn (service.review_turn),
the needs (needs.of_goal, through actions.for_goal), the goal's standing (goal_standing.of), what its page says it
waits for (said.awaited) and the goal's own read (service.served) ask the stage, and name none. What follows the end
of a stage is document_flow.py's.
"""

from typing import Any, Protocol

from meta_harness import said
from meta_harness.planner import actions, document_fix, document_flow, document_improve, document_review, goal_types
from meta_harness.planner.goal_standing import OfStage


class Stage(Protocol):
    """One stage of a goal's document. name: as goal_types names it. status: the goal status it runs under."""

    name: str
    status: str

    async def turn(self, goal: dict, deps: document_flow.Deps) -> bool:
        """The goal's turn in this stage at the planner's pass. Returns whether the goal moved to another stage whose
        turn follows in the same pass."""
        ...

    def asks(self, goal: dict) -> dict[str, Any] | None:
        """What the stage asks the goal's owner now, as its need (`action` and the fields its sentence reads), or
        None while it asks nothing."""
        ...

    def button(self, goal: dict) -> dict[str, Any]:
        """What the stage's button says of itself, for a goal stopped after the stage before it (the need of
        goal_types.STAGE_BUTTONS), besides how that stage ended."""
        ...

    def standing(self, goal: dict) -> OfStage:
        """What the goal says of where it stands in this stage: the action of its need, and the sentences while that
        need waits on its owner and while Muxxy works (said.stage)."""
        ...

    def awaited(self, goal: dict) -> str:
        """The said.py kind that says what the goal's page waits for in this stage (said.awaited)."""
        ...

    def shown(self, goal: dict) -> dict[str, Any]:
        """What the goal's own read shows of the stage, for a goal whose type runs it."""
        ...


class Review:
    """The review of a goal's document (document_review.py)."""

    name = goal_types.REVIEW
    status = goal_types.REVIEWING

    async def turn(self, goal: dict, deps: document_flow.Deps) -> bool:
        return await document_flow.review_turn(goal, deps)

    def asks(self, goal: dict) -> dict[str, Any] | None:
        asked = document_review.asks(goal)
        if asked is None:
            return None
        blocking = int(asked.get("blocking") or 0)
        stop = goal_types.stop_from(goal, goal_types.kept_in(goal))
        return {
            "action": actions.REVIEW_DOCUMENT,
            "blocking": blocking,
            "why": str(asked.get("why") or ""),
            "questions": bool(asked.get("questions")),
            # Improve the document is offered where the goal stops after its review: past it, a fix runs by itself.
            "improve": "questions" in asked and stop == goal_types.REVIEW and document_improve.improvable(goal),
            "limit": int(asked.get("limit") or 0),
            "merged": bool(asked.get("merged")),
        }

    def button(self, goal: dict) -> dict[str, Any]:
        return {}

    def standing(self, goal: dict) -> OfStage:
        return OfStage(actions.REVIEW_DOCUMENT, said.stage(self.name, "waits"), said.stage(self.name, "works"))

    def awaited(self, goal: dict) -> str:
        return "goal_review_only_awaited" if goal_types.stop_of(goal) == goal_types.REVIEW else "goal_review_awaited"

    def shown(self, goal: dict) -> dict[str, Any]:
        # The review's findings are read on their own (GET /v1/goals/{id}/document-review).
        return {}


class Improve:
    """The improvement of a goal's document in a pull request (document_improve.py)."""

    name = goal_types.IMPROVE
    status = goal_types.REVIEWING

    async def turn(self, goal: dict, deps: document_flow.Deps) -> bool:
        return await document_flow.improve_turn(goal, deps)

    def asks(self, goal: dict) -> dict[str, Any] | None:
        asked = document_improve.asks(goal)
        if asked is None:
            return None
        return {"action": actions.IMPROVE_AGAIN, "why": str(asked.get("why") or "")}

    def button(self, goal: dict) -> dict[str, Any]:
        # Whether the press leaves Muxxy something to fix: its sentence says so when it does not.
        return {"fixes": document_improve.fixable(goal)}

    def standing(self, goal: dict) -> OfStage:
        fix = document_fix.newest(goal["id"])
        works = "merged" if fix is not None and fix.state == document_fix.LANDED else "works"
        return OfStage(actions.IMPROVE_AGAIN, said.stage(self.name, "waits"), said.stage(self.name, works))

    def awaited(self, goal: dict) -> str:
        return "goal_improve_awaited"

    def shown(self, goal: dict) -> dict[str, Any]:
        # The newest fix of its document: its issue, task, pull request and how it ended. The scheduler admits a
        # reviewing goal's running fix task by it.
        return {"document_fix": document_improve.shown(goal["id"])}


# The stages of a goal's document, by name.
STAGES: dict[str, Stage] = {stage.name: stage for stage in (Review(), Improve())}


def of(goal: dict) -> Stage | None:
    """The stage the goal works now (goal_types.stage_of), or None when it works none of its document's."""
    name = goal_types.stage_of(goal)
    return STAGES.get(name) if name else None


def asks(goal: dict) -> list[dict[str, Any]]:
    """What the stages of the goal's document ask its owner now, as needs: the need of the stage it works, and for a
    goal that stopped after a stage of its document, its next stage's button (goal_types.STAGE_BUTTONS) with how that
    stage ended. Build this plan, after a plan, is the plan's (actions.for_goal)."""
    found: list[dict[str, Any]] = []
    stage = of(goal)
    if stage is not None and (asked := stage.asks(goal)) is not None:
        found.append(asked)
    after = goal_types.next_stage(goal)
    if after in (goal_types.IMPROVE, goal_types.PLAN):
        offered = STAGES[after].button(goal) if after in STAGES else {}
        found.append({"action": goal_types.STAGE_BUTTONS[after], "ending": goal_types.ending(goal) or "", **offered})
    return found


def standing(goal: dict) -> OfStage | None:
    """What the goal says of where it stands in the stage it works, or None when it works none."""
    stage = of(goal)
    return stage.standing(goal) if stage is not None else None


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
