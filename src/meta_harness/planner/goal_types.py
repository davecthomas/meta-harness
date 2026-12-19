"""The goal types: one definition for each kind of goal (docs/technical-design.md, "Goal types").

    GET /v1/goals/types   every goal type: its stages in order, the ones it may stop after, where its work comes
                          from, and whether only a sysadmin may start it

A type is one record in TYPES, in the order New goal offers them. A goal stores its type (`goal_type`), the stage it
stops after (`stops_after`) and the stage it is in (`stage`), and this module reads those columns: `of`,
`stops_after` and `stage`. A goal saved before them, or by code from before them while a deploy runs old and new
code side by side, has none. Its type is worked out from the fields that said it before (`worked_out`), its stop
from `plan_only`, and its stage from its status and its plan's approval.

`plan_only` is written beside the stop (`stop_fields`), so code from before stops a goal that stops after plan.
"""

import dataclasses
from collections.abc import Callable, Mapping
from typing import Any

import psycopg
from fastapi import Depends, FastAPI

from meta_harness.planner import self_healing, specs, store

# The stages, in the order a goal's work goes through them.
PLAN, BUILD = "plan", "build"


@dataclasses.dataclass(frozen=True)
class GoalType:
    """One kind of goal. name: as a goal stores it. stages: in order. may_stop_after: the stages a goal of the type
    may stop after. comes_from: where its work comes from. sysadmin: only a sysadmin may start it."""

    name: str
    stages: tuple[str, ...]
    may_stop_after: tuple[str, ...]
    comes_from: str
    sysadmin: bool = False

    @property
    def last(self) -> str:
        """The stage a goal of the type stops after unless it is told to stop sooner."""
        return self.stages[-1]


# Issues that exist, by label, picked by hand or assigned to Muxxy.
ISSUES = GoalType("issues", (PLAN, BUILD), (PLAN, BUILD), "issues")
# A document: a file in one of the goal's repos, an issue whose description it is, or an upload (specs.py).
SPEC = GoalType("spec", (PLAN, BUILD), (PLAN, BUILD), "document")
# What the person describes.
DESCRIBE = GoalType("describe", (PLAN, BUILD), (PLAN, BUILD), "description")
# Each open issue with a label, now and later (watch.py). It never stops after its plan.
WATCH = GoalType("watch", (PLAN, BUILD), (BUILD,), "watch")
# The issues System health files, watched by the Self-healing system goal (self_healing.py).
SELF_HEALING = GoalType("self_healing", (PLAN, BUILD), (BUILD,), "system_health", sysadmin=True)
TYPES = (ISSUES, SPEC, DESCRIBE, WATCH, SELF_HEALING)
_BY_NAME = {kind.name: kind for kind in TYPES}


def worked_out(goal: Mapping[str, Any], has_spec: bool) -> GoalType:
    """The type a goal works as, from the fields that said it before a goal stored its type: a watch of System
    health's label on a sysadmin goal is the Self-healing system, and any other watch watches a label. A goal with a
    specification is planned from it, one with a planned modality from its description, and the rest work on issues
    that exist. has_spec: whether the goal has a specification saved, or is being saved with one."""
    if goal.get("watch"):
        return SELF_HEALING if self_healing.is_goal(dict(goal)) else WATCH
    if has_spec:
        return SPEC
    if goal.get("modality") in store.PLANNED_MODALITIES:
        return DESCRIBE
    return ISSUES


def of(conn: psycopg.Connection, goal: Mapping[str, Any]) -> GoalType:
    """The goal's type: the one it stores, else the one its fields make it (worked_out)."""
    stored = _BY_NAME.get(goal.get("goal_type") or "")
    if stored is not None:
        return stored
    return worked_out(goal, specs.summary(conn, goal["id"]) is not None)


def stops_after(conn: psycopg.Connection, goal: Mapping[str, Any]) -> str:
    """The stage the goal stops after. plan_only, which code from before writes and reads, says plan. A stored stop
    of plan with plan_only cleared was cleared by code from before, whose Build this plan knew only plan_only, so the
    goal builds. Otherwise the stop the goal stores, else its type's last stage."""
    if goal.get("plan_only"):
        return PLAN
    kind = of(conn, goal)
    stored = goal.get("stops_after")
    if stored in kind.may_stop_after and stored != PLAN:
        return str(stored)
    return kind.last


def stage(conn: psycopg.Connection, goal: Mapping[str, Any]) -> str:
    """The stage the goal is in: the one it stores, else the one its status and its plan say. A goal is in plan
    until its plan is approved, and again while it is planned again. Once its plan is approved it builds, unless it
    stops after plan, when it stays in plan."""
    stored = goal.get("stage")
    if stored and stored in of(conn, goal).stages:
        return str(stored)
    if goal.get("status") == "planning" or not goal.get("plan_approved_at"):
        return PLAN
    return PLAN if stops_after(conn, goal) == PLAN else BUILD


def stop_fields(stop: str) -> dict[str, Any]:
    """The goal's fields that say it stops after this stage: the stop, and plan_only beside it, so code from before
    stops a goal that stops after plan."""
    return {"stops_after": stop, "plan_only": stop == PLAN}


def for_new(new: store.NewGoal, has_spec: bool) -> dict[str, Any]:
    """What a new goal stores of its type and its stop: the type its fields make it (worked_out), and the stop its
    plan_only asks for, else its type's last stage. has_spec: whether it is saved with a specification."""
    kind = worked_out(dataclasses.asdict(new), has_spec)
    return {"goal_type": kind.name, **stop_fields(PLAN if new.plan_only else kind.last)}


def served(kind: GoalType) -> dict[str, Any]:
    """A goal type as the planner serves it."""
    return {
        "name": kind.name,
        "stages": list(kind.stages),
        "may_stop_after": list(kind.may_stop_after),
        "comes_from": kind.comes_from,
        "sysadmin": kind.sysadmin,
    }


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the route."""

    @app.get("/v1/goals/types")
    def goal_types(who: str = Depends(operator)) -> dict:
        """Every goal type, in the order New goal offers them."""
        return {"types": [served(kind) for kind in TYPES]}

    # The goal's own read, GET /v1/goals/{goal_id}, is added earlier and would take "types" for a goal's id: this
    # route goes in front of it, as budget_api's does.
    app.router.routes.insert(0, app.router.routes.pop())
