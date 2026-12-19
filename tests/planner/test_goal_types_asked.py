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
from meta_harness.planner import actions, goal_moves, goal_types, intake, later_work, self_healing, specs
from meta_harness.planner import started_items, store, watch

from .test_goal_budget import _goal, _sweep
from .test_planner import OPERATOR, REPO, migrated, registry  # noqa: F401
from .test_planning import CHECKS, _decided, _feature, _planned, draft, planned, untracked, world  # noqa: F401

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


def _reads_modality(node: ast.AST) -> bool:
    """Whether the node reads a modality: goal.get("modality"), goal["modality"], body.modality or a name modality."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "modality"
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "modality"
    return (isinstance(node, ast.Attribute) and node.attr == "modality") or (
        isinstance(node, ast.Name) and node.id == "modality"
    )


def _names_feature(node: ast.AST) -> bool:
    """Whether the node is the planned modality's name, "feature", alone or in a tuple, list or set."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(_names_feature(one) for one in node.elts)
    return isinstance(node, ast.Constant) and node.value == "feature"


def _plans_from_text_by_hand(node: ast.AST) -> bool:
    """Whether the node works out by hand whether a goal plans from text: it reads PLANNED_MODALITIES, imports it,
    or compares a modality with "feature"."""
    if isinstance(node, ast.Attribute) and node.attr == "PLANNED_MODALITIES":
        return True
    if isinstance(node, ast.Name) and node.id == "PLANNED_MODALITIES":
        return True
    if isinstance(node, ast.ImportFrom):
        return any(alias.name == "PLANNED_MODALITIES" for alias in node.names)
    if isinstance(node, ast.Compare):
        sides = [node.left, *node.comparators]
        return any(_names_feature(side) for side in sides) and any(_reads_modality(side) for side in sides)
    return False


def test_no_code_but_goal_types_works_out_whether_a_goal_plans_from_text():
    # A planned modality planning from text is the rule specs.from_text and goal_types.plans_from_text ask
    # goal_types for. store.py defines the modalities.
    found = [
        f"{name}:{node.lineno}"
        for name, tree in _modules()
        if name != "planner/store.py"
        for node in ast.walk(tree)
        if _plans_from_text_by_hand(node)
    ]
    assert found == [], (
        f"{found} work out from a goal's modality whether it plans from text. Ask goal_types: "
        "plans_from_text for a goal not saved yet, specs.from_text for a saved one."
    )


def test_the_plans_from_text_guard_finds_each_way_of_working_it_out_by_hand():
    caught = [
        "goal['modality'] in store.PLANNED_MODALITIES",
        "from meta_harness.planner.store import PLANNED_MODALITIES",
        "goal.get('modality') == 'feature'",
        "body.modality in ('feature', 'fix')",
        "'feature' != modality",
    ]
    passed = ["kind == 'feature'", "task_type == 'feature'", "goal.get('modality') == 'fix'"]
    assert [any(_plans_from_text_by_hand(n) for n in ast.walk(ast.parse(code))) for code in caught] == [True] * 5
    assert [any(_plans_from_text_by_hand(n) for n in ast.walk(ast.parse(code))) for code in passed] == [False] * 3


# The readers of a goal's watch as its state: whether it is on now, its repos, when it last read and what it holds.
# Each file named reads it throughout; each function named reads it there. tasks/spend.py's watching is the task
# service's sum of a goal's spend, which the scheduler and run service share and which reads a goal the planner
# serves, with no type columns: every watching type has a watch.
WATCH_STATE_FILES = ("planner/watch.py", "planner/label_watch.py")
WATCH_STATE_FUNCTIONS = (
    ("planner/goal_moves.py", "watching"),
    ("planner/service.py", "watch_of"),
    ("tasks/spend.py", "watching"),
)


def _reads_watch(node: ast.AST) -> bool:
    """Whether the node reads a goal's watch: goal.get("watch") or goal["watch"]."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "watch"
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "watch"
    return False


def _tested(node: ast.AST) -> list[ast.AST]:
    """The expressions the node tests for truth: an if's, a loop's, a ternary's and an assert's test, a
    comprehension's conditions, each operand of and, or and not, and what bool() is given."""
    if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)):
        return [node.test]
    if isinstance(node, ast.comprehension):
        return list(node.ifs)
    if isinstance(node, ast.BoolOp):
        return list(node.values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return [node.operand]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "bool":
        return list(node.args[:1])
    return []


def _watch_truth_tests(tree: ast.AST) -> list[tuple[int, str]]:
    """Each truth test of a goal's watch in the module, by its line and the function it is in ("" at the top): of a
    read of the watch, or of a name a read of the watch was given in the same function."""
    found: list[tuple[int, str]] = []

    def visit(scope: ast.AST, function: str) -> None:
        held = {
            target.id
            for node in ast.walk(scope)
            if isinstance(node, ast.Assign) and _reads_watch(node.value)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.iter_child_nodes(scope):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node, node.name)
                continue
            for inner in ast.walk(node):
                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and inner is not node:
                    continue
                for tested in _tested(inner):
                    if _reads_watch(tested) or (isinstance(tested, ast.Name) and tested.id in held):
                        found.append((tested.lineno, function))

    visit(tree, "")
    return sorted(set(found))


def test_no_code_but_goal_types_and_the_readers_of_its_state_tests_a_goals_watch():
    # Whether a goal's issues come in by a watch is its type (goal_types.takes_in). Whether the watch is on now, its
    # repos and when it last read are its state, which the readers named above keep.
    found = [
        f"{name}:{line} ({function or 'module'})"
        for name, tree in _modules()
        if name not in WATCH_STATE_FILES
        for line, function in _watch_truth_tests(tree)
        if (name, function) not in WATCH_STATE_FUNCTIONS
    ]
    assert found == [], (
        f"{found} test a goal's watch. Ask goal_types.takes_in whether its issues come in by a watch, or "
        "goal_moves.watching whether the watch is on now."
    )


def test_the_watch_guard_finds_a_test_of_the_watch_and_of_a_name_that_holds_it():
    code = """
def a(goal):
    if goal.get("watch"):
        return 1
def b(goal):
    watch = goal["watch"]
    return bool(watch) and not watch.get("stopped_at")
def c(goal):
    return (goal.get("watch") or {}).get("repos")
def d(goal):
    return goal.get("watch")
"""
    assert _watch_truth_tests(ast.parse(code)) == [(3, "a"), (7, "b"), (9, "c")]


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
    monkeypatch.setattr(goal_types, "stop_of", lambda row: goal_types.PLAN)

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
            assert served["stage"] == goal_types.stage_from(row, goal_types.stored(conn, row["id"])), goal_id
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
        "stage_ending": None,
        "stage_open_findings": None,
    }

    shown = started_items._goal(row)

    assert shown == {
        "id": "g",
        "title": "Exports",
        "status": "paused",
        "started_at": approved.isoformat(),
        "stage": "plan",
        "ending": "planned",
        "ending_said": "Planned",
    }
    assert set(goal_types.ASKED_COLUMNS) <= set(row), "the query reads every column the questions of a row read"


def test_the_drafting_note_says_new_issues_wait_as_goal_types_says(monkeypatch):
    goal = {"id": "g", "status": "planning", "intake_at": APPROVED, "autonomy": "standard"}
    assert "New issues wait" not in actions._drafting_note(goal, None)

    monkeypatch.setattr(goal_types, "takes_in", lambda goal: True)

    assert "New issues wait" in actions._drafting_note(goal, None)


@pytest.mark.db
def test_the_sweep_lists_a_goals_label_only_when_goal_types_says_its_issues_do_not_come_in_by_a_watch(
    world,  # noqa: F811
    monkeypatch,
):
    client, _, tracker, _ = world
    goal = _goal(client, tracker)
    listed: list[str] = []
    list_open = tracker.list_open

    async def listing(repo: str, label: str) -> list:
        listed.append(label)
        return await list_open(repo, label)

    monkeypatch.setattr(tracker, "list_open", listing)
    _sweep(client, goal)
    assert goal["label"] in listed
    listed.clear()

    monkeypatch.setattr(goal_types, "takes_in", lambda goal: True)
    _sweep(client, goal)

    assert goal["label"] not in listed


@pytest.mark.db
def test_a_goal_with_no_issue_to_plan_waits_in_planning_when_goal_types_says_a_watch_brings_them(
    world,  # noqa: F811
    real_plans,
    monkeypatch,
):
    client, *_ = world
    body = {"statement": "Fix bugs", "repos": [REPO], "label": f"bug-{uuid.uuid4().hex[:6]}"}
    assert client.post("/v1/goals", json=body, headers=OPERATOR).json()["status"] == "paused"

    monkeypatch.setattr(goal_types, "takes_in", lambda goal: True)
    waiting = client.post("/v1/goals", json={**body, "label": f"bug-{uuid.uuid4().hex[:6]}"}, headers=OPERATOR)

    assert waiting.json()["status"] == "planning"


@pytest.mark.db
def test_a_new_goals_source_is_the_prompt_when_goal_types_says_it_plans_from_text(world, monkeypatch):  # noqa: F811
    client, *_ = world
    label = f"bug-{uuid.uuid4().hex[:6]}"
    body = {"statement": "Fix bugs", "repos": [REPO], "label": label, "start": False}
    assert client.post("/v1/goals", json=body, headers=OPERATOR).json()["source"] == [label]

    monkeypatch.setattr(goal_types, "plans_from_text", lambda modality, has_spec: True)
    made = client.post("/v1/goals", json=body, headers=OPERATOR)

    assert made.status_code == 201, made.text
    assert made.json()["source"] == ["prompt"]


@pytest.mark.db
def test_a_plan_again_whose_run_cannot_start_goes_back_to_waiting_when_goal_types_says_it_stops_after_its_plan(
    planned,  # noqa: F811
    monkeypatch,
):
    from meta_harness.planner import planning

    client, events, github, tasks, _ = planned
    goal, _, _ = _decided(client, events, tasks, github)
    client.patch(f"/v1/goals/{goal['id']}", json={"autonomy": "full"}, headers=OPERATOR)
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)

    async def refused(*args, **kwargs):
        raise planning.PlanError("planning has spent what it may on this goal without asking")

    monkeypatch.setattr(planning, "start", refused)
    monkeypatch.setattr(goal_types, "stops_after_plan", lambda goal: True)
    late = github.add(REPO, 1_000_000 + uuid.uuid4().int % 10**12, labels=[goal["label"]], body=f"Later.\n\n{CHECKS}")
    swept = client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).json()

    assert swept["unplanned"] == [late]
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "paused"
