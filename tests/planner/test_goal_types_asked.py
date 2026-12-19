"""Every place that needs a goal's type, its stop or its stage asks goal_types, and none works them out from the fields
that said them before (docs/specs/goal-from-a-document.md, step 2; docs/technical-design.md, "Goal types")."""

import ast
import uuid
from datetime import UTC, datetime
from pathlib import Path

import goal_rows
import pytest
from psycopg.types.json import Jsonb

from meta_harness import db, errors, owners
from meta_harness.health import settings as health_settings
from meta_harness.planner import goal_moves, goal_types, intake, later_work, self_healing, specs, started_items, store
from meta_harness.planner import watch

from .test_planner import OPERATOR, REPO, migrated, registry  # noqa: F401
from .test_planning import _feature, _planned, draft, world  # noqa: F401

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
WATCH = {"repos": [], "since": "2026-12-01T00:00:00+00:00", "stopped_at": None}
APPROVED = "2026-12-01T00:00:00+00:00"


def _modules() -> list[tuple[str, ast.Module]]:
    """Every module of the services but goal_types, by its path under src/meta_harness, parsed."""
    return [
        (str(path.relative_to(SRC)), ast.parse(path.read_text(), str(path)))
        for path in sorted(SRC.rglob("*.py"))
        if path.name != "goal_types.py" or path.parent.name != "planner"
    ]


def _reads_plan_only(node: ast.AST) -> bool:
    """Whether the node reads a goal's plan_only: goal.get("plan_only"), goal["plan_only"] or goal.plan_only. A
    request's field (body.plan_only) is what a person asked for, and a dict that holds plan_only writes it."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "plan_only"
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "plan_only"
    if isinstance(node, ast.Attribute) and node.attr == "plan_only" and isinstance(node.ctx, ast.Load):
        return not (isinstance(node.value, ast.Name) and node.value.id == "body")
    return False


def test_no_code_but_goal_types_reads_a_goals_plan_only():
    # store.py writes a new goal's row, plan_only with it.
    found = [
        f"{name}:{node.lineno}"
        for name, tree in _modules()
        if name != "planner/store.py"
        for node in ast.walk(tree)
        if _reads_plan_only(node)
    ]
    assert found == [], (
        f"{found} read a goal's plan_only. Ask goal_types: stops_after for where it stops, stage for where it is, "
        "and ending for how it ended."
    )


def test_no_code_but_goal_types_works_out_whether_a_goal_plans_from_text():
    # A planned modality planning from text is the rule specs.from_text and goal_types.plans_from_text ask
    # goal_types for. store.py defines the modalities.
    found = [
        f"{name}:{node.lineno}"
        for name, tree in _modules()
        if name != "planner/store.py"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "PLANNED_MODALITIES"
    ]
    assert found == [], (
        f"{found} read PLANNED_MODALITIES to tell whether a goal plans from text. Ask goal_types: "
        "plans_from_text for a goal not saved yet, specs.from_text for a saved one."
    )


@pytest.mark.parametrize(
    ("goal", "takes_in"),
    [
        # A watch, on or stopped, makes a goal a watching goal, or the Self-healing system on a sysadmin goal that
        # watches System health's label.
        ({"id": "g", "modality": "fix"}, False),
        ({"id": "g", "modality": "feature"}, False),
        ({"id": "g", "watch": WATCH}, True),
        ({"id": "g", "watch": {**WATCH, "stopped_at": APPROVED}}, True),
        ({"id": "g", "watch": WATCH, "label": health_settings.LABEL, "audience": owners.SYSADMIN}, True),
    ],
)
def test_a_goals_issues_come_in_by_a_watch_as_its_type_says(goal, takes_in):
    assert goal_types.takes_in(goal) is takes_in


def test_whether_a_goals_issues_come_in_by_a_watch_follows_its_type(monkeypatch):
    monkeypatch.setattr(goal_types, "type_from", lambda goal, kept: goal_types.SELF_HEALING)
    assert goal_types.takes_in({"id": "g"})

    monkeypatch.setattr(goal_types, "type_from", lambda goal, kept: goal_types.SPEC)
    assert not goal_types.takes_in({"id": "g", "watch": WATCH})


def test_a_goal_not_saved_yet_plans_from_text_with_a_specification_or_a_planned_modality():
    assert goal_types.plans_from_text("fix", has_spec=True)
    assert goal_types.plans_from_text("feature", has_spec=False)
    assert not goal_types.plans_from_text("fix", has_spec=False)
    assert not goal_types.plans_from_text(None, has_spec=False)


@pytest.mark.parametrize(
    ("goal", "ending"),
    [
        # Paused at its stop after plan, once the plan is approved.
        ({"status": "paused", "plan_approved_at": APPROVED, "plan_only": True}, "planned"),
        # Not approved yet, not paused, or it builds.
        ({"status": "paused", "plan_approved_at": None, "plan_only": True}, None),
        ({"status": "active", "plan_approved_at": APPROVED, "plan_only": True}, None),
        ({"status": "paused", "plan_approved_at": APPROVED, "plan_only": False}, None),
        ({"status": "paused", "plan_approved_at": APPROVED}, None),
    ],
)
def test_a_goal_that_stopped_after_its_plan_ended_planned(goal, ending):
    assert goal_types.ending({"id": "g", **goal}) == ending


def test_each_goal_row_is_served_with_its_stage_and_how_it_ended():
    goals = [
        {"id": "a", "status": "paused", "plan_approved_at": APPROVED, "plan_only": True},
        {"id": "b", "status": "active", "plan_approved_at": APPROVED, "plan_only": False},
        {"id": "c", "status": "planning", "plan_approved_at": None},
    ]

    goal_types.give(goals)

    assert [(g["stage"], g["ending"]) for g in goals] == [("plan", "planned"), ("build", None), ("plan", None)]


def test_a_goal_only_planned_and_may_be_planned_again_when_goal_types_says_it_ended_planned(monkeypatch):
    goal = {"id": "g", "status": "paused", "started_at": APPROVED, "plan_approved_at": APPROVED, "plan_only": False}
    assert not goal_moves.planned_only(goal)

    monkeypatch.setattr(goal_types, "ending", lambda goal: goal_types.PLANNED)

    assert goal_moves.planned_only(goal)
    assert goal_moves.replannable(goal)
    assert goal_moves.for_goal(goal) == ["build", "cancel"]


def test_later_work_asks_goal_types_where_the_goal_stops_and_how_its_issues_come_in(monkeypatch):
    goal = {"id": "g", "plan_only": False}
    assert later_work.applies(goal)

    monkeypatch.setattr(goal_types, "stops_after_plan", lambda goal: True)
    assert not later_work.applies(goal)

    monkeypatch.setattr(goal_types, "stops_after_plan", lambda goal: False)
    monkeypatch.setattr(goal_types, "takes_in", lambda goal: True)
    assert not later_work.applies(goal)


def test_an_intake_is_due_only_for_a_goal_whose_type_takes_its_issues_in(monkeypatch):
    goal = {"id": "g", "status": "active", "watch": WATCH}
    assert intake.due(goal, None)

    monkeypatch.setattr(goal_types, "takes_in", lambda goal: False)

    assert not intake.due(goal, None)


def test_a_saved_goal_plans_from_text_as_its_type_says(monkeypatch):
    # The type is goal_types.of's, so a fix goal whose type is spec plans from text, and no specification is read.
    monkeypatch.setattr(goal_types, "of", lambda conn, goal: goal_types.SPEC)
    assert specs.from_text(None, {"id": "g", "modality": "fix"})  # type: ignore[arg-type]

    monkeypatch.setattr(goal_types, "of", lambda conn, goal: goal_types.ISSUES)
    assert not specs.from_text(None, {"id": "g", "modality": "feature"})  # type: ignore[arg-type]


def test_a_watching_goal_is_refused_a_stop_its_type_does_not_offer(monkeypatch):
    with pytest.raises(errors.YoursToFix, match="Leave out the specification"):
        watch.refuse_new("bug", 10, False, goal_types.PLAN)
    with pytest.raises(errors.YoursToFix, match="Leave out the specification"):
        watch.refuse_new("bug", 10, True, goal_types.BUILD)

    # A watch that could stop after its plan would pass that check, and meet the next: its budget.
    monkeypatch.setattr(
        goal_types, "WATCH", goal_types.GoalType("watch", ("plan", "build"), ("plan", "build"), "watch")
    )
    with pytest.raises(errors.YoursToFix, match="Set a budget"):
        watch.refuse_new("bug", None, False, goal_types.PLAN)


@pytest.mark.db
def test_the_approval_pauses_a_goal_that_goal_types_says_stops_after_its_plan(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store")])
    monkeypatch.setattr(goal_types, "stops_after_plan", lambda row: row["id"] == goal["id"])

    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200

    approved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert (approved["status"], approved["plan_only"]) == ("paused", False)
    assert (approved["ending"], approved["moves"][0]) == ("planned", "build")


@pytest.mark.db
def test_build_this_plan_moves_the_stop_on_only_when_goal_types_says_the_goal_stops_after_its_plan(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client, plan_only=True)
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    monkeypatch.setattr(goal_types, "stops_after_plan", lambda row: False)

    built = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert built.status_code == 200, built.text
    goal = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    # goal_types said it builds already, so Build this plan wrote no stop.
    assert (goal["status"], goal["plan_only"]) == ("active", True)


@pytest.mark.db
def test_a_goal_is_served_its_stage_and_ending_through_its_plan_and_build_this_plan(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client, plan_only=True)
    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert (shown["stage"], shown["ending"]) == ("plan", None)
    assert shown["awaited"]["tasks"]["kind"] == "goal_plan_only_awaited"
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    listed = next(g for g in client.get("/v1/goals", headers=OPERATOR).json()["goals"] if g["id"] == goal["id"])
    assert (listed["stage"], listed["ending"]) == ("plan", "planned")

    assert client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR).status_code == 200

    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert (shown["status"], shown["stage"], shown["ending"]) == ("active", "build", None)


@pytest.mark.db
def test_a_planning_goals_wait_says_what_goal_types_says_of_its_stop(world, monkeypatch):  # noqa: F811
    client, *_ = world
    goal = _feature(client)
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["awaited"]["tasks"]["kind"] == (
        "goal_plan_awaited"
    )
    monkeypatch.setattr(goal_types, "stops_after_plan", lambda row: True)

    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()

    assert shown["awaited"]["tasks"]["kind"] == "goal_plan_only_awaited"


@pytest.mark.db
def test_a_new_goal_asks_goal_types_whether_it_plans_from_text(world, monkeypatch):  # noqa: F811
    client, *_ = world
    monkeypatch.setattr(goal_types, "plans_from_text", lambda modality, has_spec: False)

    refused = client.post(
        "/v1/goals", json={"statement": "Add exports", "repos": [REPO], "modality": "feature"}, headers=OPERATOR
    )

    assert refused.status_code == 422, refused.text
    assert "a goal needs issues to work on" in refused.text


@pytest.mark.db
def test_a_goals_row_answers_as_its_stored_columns_say_for_each_type_and_each_stop_it_may_store():
    """The questions of a row (kept_in) give what a read of the stored columns gives (of, stops_after, stage), for
    each type, each stop it may store, each stage it may store or none, and the statuses a goal passes through. A
    stored stop of plan with plan_only cleared is one old code's Build this plan cleared."""
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    approved = datetime(2026, 12, 1, tzinfo=UTC)
    moments = (("planning", None), ("paused", None), ("paused", approved), ("active", approved), ("met", approved))
    made: list[str] = []
    with db.connect(autocommit=True) as conn:
        for kind in goal_types.TYPES:
            fields: dict = {"watch": Jsonb(WATCH)} if kind in goal_types.WATCHING else {}
            if kind is goal_types.SELF_HEALING:
                fields |= {"label": health_settings.LABEL, "audience": owners.SYSADMIN}
            for stop in kind.may_stop_after:
                for plan_only in {stop == goal_types.PLAN, False}:
                    for stage in (None, *kind.stages):
                        for status, approved_at in moments:
                            made.append(
                                goal_rows.insert(
                                    conn,
                                    by,
                                    status=status,
                                    plan_approved_at=approved_at,
                                    goal_type=kind.name,
                                    stops_after=stop,
                                    plan_only=plan_only,
                                    stage=stage,
                                    **fields,
                                )
                            )

    with db.connect() as conn:
        for goal_id in made:
            row = store.get(conn, goal_id)
            kind, stop = goal_types.of(conn, row), goal_types.stops_after(conn, row)
            served = goal_types.as_served(row)
            assert goal_types.kept_in(row) == goal_types.stored(conn, goal_id), goal_id
            assert goal_types.takes_in(row) == (kind in goal_types.WATCHING), goal_id
            assert goal_types.stops_after_plan(row) == (stop == goal_types.PLAN), goal_id
            assert served["stage"] == goal_types.stage(conn, row), goal_id
            stopped = row["status"] == "paused" and row["plan_approved_at"] and stop == goal_types.PLAN
            assert served["ending"] == (goal_types.PLANNED if stopped else None), goal_id
            assert not {"goal_type", "stops_after"} & set(served), goal_id


def test_the_self_healing_system_is_told_by_one_rule_of_goal_types(monkeypatch):
    sysadmin_goal = {"id": "g", "watch": WATCH, "label": health_settings.LABEL.upper(), "audience": owners.SYSADMIN}
    assert goal_types.is_self_healing(sysadmin_goal) and self_healing.is_goal(sysadmin_goal)
    assert not goal_types.is_self_healing({**sysadmin_goal, "audience": None})

    monkeypatch.setattr(goal_types, "is_self_healing", lambda goal: True)

    assert self_healing.is_goal({"id": "g"})
    assert goal_types.worked_out({"id": "g", "watch": WATCH}, has_spec=False) is goal_types.SELF_HEALING


@pytest.mark.db
def test_every_goal_answer_and_short_list_says_a_goal_that_stopped_after_its_plan_ended_planned(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client, plan_only=True, title=f"Exports {uuid.uuid4().hex[:8]}")
    assert (goal["stage"], goal["ending"]) == ("plan", None), "the create answer"
    assert not {"goal_type", "stops_after"} & set(goal)
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200

    found = client.get("/v1/search", params={"q": goal["title"]}, headers=OPERATOR).json()["goals"]
    assert [(g["status"], g["stage"], g["ending"]) for g in found] == [("paused", "plan", "planned")]
    assert "started_at" in found[0]

    paused = client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).json()
    assert (paused["stage"], paused["ending"]) == ("plan", "planned"), "the pause answer"
    built = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR).json()
    assert (built["status"], built["stage"], built["ending"]) == ("active", "build", None), "Build this plan's answer"
    assert not {"goal_type", "stops_after"} & set(built)
    canceled = client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).json()
    assert (canceled["status"], canceled["ending"]) == ("canceled", None)
    reopened = client.post(f"/v1/goals/{goal['id']}/reopen", headers=OPERATOR).json()
    assert ("ending" in reopened, "goal_type" in reopened) == (True, False)


def test_a_goal_started_from_whats_left_is_shown_with_its_stage_and_ending():
    approved = datetime(2026, 12, 1, tzinfo=UTC)
    row = {
        "id": "g",
        "goal_title": "Exports",
        "statement": "Add exports",
        "status": "paused",
        "started_at": approved,
        "plan_approved_at": approved,
        "plan_only": True,
        "watch": None,
        "modality": "feature",
        "label": None,
        "audience": None,
        "goal_type": "describe",
        "stops_after": "plan",
        "stage": None,
    }

    shown = started_items._goal(row)

    assert shown == {
        "id": "g",
        "title": "Exports",
        "status": "paused",
        "started_at": approved.isoformat(),
        "stage": "plan",
        "ending": "planned",
    }
    assert set(goal_types.ASKED_COLUMNS) <= set(row), "the query reads every column the questions of a row read"
