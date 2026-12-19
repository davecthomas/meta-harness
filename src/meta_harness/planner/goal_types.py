"""The goal types: one definition for each kind of goal (docs/technical-design.md, "Goal types").

    GET /v1/goals/types   every goal type: its stages in order, the ones it may stop after, where its work comes
                          from, and whether only a sysadmin may start it

A type is one record in TYPES, in the order New goal offers them. A goal stores its type (`goal_type`) and the stage
it stops after (`stops_after`), beside a column for the stage it is in (`stage`) that no code writes yet. This
module is the one reader of those columns (`of`, `stops_after` and `stage`), and the goal rows the routes serve
leave them out (store.TYPE_COLUMNS). A goal saved before them, or by code from before them while a deploy runs old
and new code side by side, has none. Its type is worked out from the fields that said it before (`worked_out`), its
stop from `plan_only`, and its stage from its status and its plan's approval. As the planner starts, it stores the
worked-out type of each goal with none, once (`store_worked_out`).

`plan_only` is written beside the stop (`stop_fields`), so code from before stops a goal that stops after plan.
"""

import dataclasses
from collections.abc import Callable, Mapping
from typing import Any

import psycopg
from fastapi import Depends, FastAPI
from psycopg.rows import dict_row

from meta_harness import db, work
from meta_harness.planner import self_healing, store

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


@dataclasses.dataclass(frozen=True)
class Stored:
    """What a goal stores of its type, its stop and its stage, each None when it has none, and whether it has a
    specification saved, which a goal with no stored type gets its type from."""

    goal_type: str | None = None
    stops_after: str | None = None
    stage: str | None = None
    has_spec: bool = False


def stored(conn: psycopg.Connection, goal_id: str) -> Stored:
    """What the goal stores, in one read. The specification is looked for only when no type is stored."""
    row = conn.execute(
        "SELECT g.goal_type, g.stops_after, g.stage, g.goal_type IS NULL AND EXISTS "
        "(SELECT 1 FROM planner.goal_spec s WHERE s.goal_id = g.id) FROM planner.goal g WHERE g.id = %s",
        (goal_id,),
    ).fetchone()
    return Stored(row[0], row[1], row[2], bool(row[3])) if row else Stored()


def type_from(goal: Mapping[str, Any], kept: Stored) -> GoalType:
    """The goal's type: the one it stores, else the one its fields make it (worked_out)."""
    return _BY_NAME.get(kept.goal_type or "") or worked_out(goal, kept.has_spec)


def stop_from(goal: Mapping[str, Any], kept: Stored) -> str:
    """The stage the goal stops after. plan_only, which code from before writes and reads, says plan. A stored stop
    of plan with plan_only cleared was cleared by code from before, whose Build this plan knew only plan_only, so the
    goal builds. Otherwise the stop the goal stores, else its type's last stage."""
    if goal.get("plan_only"):
        return PLAN
    kind = type_from(goal, kept)
    if kept.stops_after in kind.may_stop_after and kept.stops_after != PLAN:
        return str(kept.stops_after)
    return kind.last


# The statuses only a goal past its plan reaches: under way, stalled, out of budget, or met, when Muxxy has done its
# work. Each needs an approved plan, but a goal made before plans needed approval has none.
PAST_THE_PLAN = ("active", "stalled", "budget_exhausted", "met")


def stage_from(goal: Mapping[str, Any], kept: Stored) -> str:
    """The stage the goal is in: the one it stores, else the one its status and its plan say. A goal is in plan
    while it plans, the first time or again, and while it has no approved plan, unless its status says it got past
    its plan (PAST_THE_PLAN). A goal past its plan builds, unless it stops after plan, when it stays in plan."""
    if kept.stage and kept.stage in type_from(goal, kept).stages:
        return kept.stage
    status = goal.get("status")
    if status == "planning" or (status not in PAST_THE_PLAN and not goal.get("plan_approved_at")):
        return PLAN
    return PLAN if stop_from(goal, kept) == PLAN else BUILD


def of(conn: psycopg.Connection, goal: Mapping[str, Any]) -> GoalType:
    """The goal's type (type_from)."""
    return type_from(goal, stored(conn, goal["id"]))


def stops_after(conn: psycopg.Connection, goal: Mapping[str, Any]) -> str:
    """The stage the goal stops after (stop_from)."""
    return stop_from(goal, stored(conn, goal["id"]))


def stage(conn: psycopg.Connection, goal: Mapping[str, Any]) -> str:
    """The stage the goal is in (stage_from)."""
    return stage_from(goal, stored(conn, goal["id"]))


# The name of the pass that stores the type of each goal from before, as the planner starts.
STORE_PASS = "the types of goals from before"


def store_worked_out() -> int:
    """Stores the type each goal with none works as (worked_out), so `of` reads it and looks for no specification.
    The planner runs this once as it starts, as the deployment's own work. A goal that code from before makes while a
    deploy runs old and new code side by side has none until the next start, and `of` works its type out meanwhile.
    Returns how many goals it stored a type for."""
    with work.Work.for_deployment(STORE_PASS).run(), db.session() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT g.id, g.modality, g.watch, g.label, g.audience, EXISTS "
                "(SELECT 1 FROM planner.goal_spec s WHERE s.goal_id = g.id) AS has_spec "
                "FROM planner.goal g WHERE g.goal_type IS NULL"
            )
            typeless = cur.fetchall()
        for goal in typeless:
            conn.execute(
                "UPDATE planner.goal SET goal_type = %s WHERE id = %s AND goal_type IS NULL",
                (worked_out(goal, goal["has_spec"]).name, goal["id"]),
            )
    return len(typeless)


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
