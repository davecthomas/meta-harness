"""The stages of a goal's document (planner/stages.py): what each asks, says and shows, and that the code which lists
needs, draws the standing and serves the goal asks the stage and names none."""

import ast
from pathlib import Path

import pytest

from meta_harness import db, said
from meta_harness.planner import document_fix, document_flow, goal_types, stages, store

from . import document_reviews
from .document_reviews import BLOCKS, SPEC
from .test_document_improve import host  # noqa: F401
from .test_planner import OPERATOR, REPO, migrated, registry  # noqa: F401
from .test_planning import world  # noqa: F401

PLANNER = Path(__file__).resolve().parents[2] / "src" / "meta_harness" / "planner"
# The modules that ask a goal's stage and name none: the needs, the actions they list, the standing and the turn.
ASKERS = ("needs.py", "actions.py", "goal_standing.py")
# What names a stage of a goal's document: its modules, and goal_types' names for those stages.
STAGE_NAMES = {"document_review", "document_improve", "document_flow"}
STAGE_CONSTANTS = {"REVIEW", "IMPROVE", "STAGE_BUTTONS"}
# The stages of a goal's document as a string names them.
STAGE_WORDS = set(goal_types.KEPT_STAGES)


def _about_a_stage(node: ast.AST) -> bool:
    """Whether the expression reads a goal's stage: its "stage" field, or goal_types' stage_of or stage_from."""
    for part in ast.walk(node):
        if isinstance(part, ast.Constant) and part.value == "stage":
            return True
        if isinstance(part, ast.Attribute) and part.attr in ("stage", "stage_of", "stage_from"):
            return True
    return False


def _row(goal: dict) -> dict:
    with db.session() as conn:
        return store.get(conn, goal["id"])


def _names_a_stage(source: str) -> list[str]:
    """How the source names a stage of a goal's document itself: by its module, by goal_types' name for it, by the
    words said.stage gives it, or by a string compared with a goal's stage."""
    tree = ast.parse(source)
    named = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
    stage_attrs = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "goal_types"
    }
    found = [f"a stage's module {name}" for name in sorted((named | imported) & STAGE_NAMES)]
    found += [f"goal_types.{name}" for name in sorted(stage_attrs & STAGE_CONSTANTS)]
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "stage"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "said"
        ):
            found.append(f"said.stage at line {node.lineno}")
        if (
            isinstance(node, ast.Compare)
            and any(isinstance(side, ast.Constant) and side.value in STAGE_WORDS for side in ast.walk(node))
            and _about_a_stage(node)
        ):
            found.append(f"a stage's name as a string at line {node.lineno}")
    return found


@pytest.mark.parametrize("module", ASKERS)
def test_the_needs_the_actions_and_the_standing_ask_the_stage_and_name_none(module: str):
    found = _names_a_stage((PLANNER / module).read_text())
    assert not found, f"{module} names a stage ({', '.join(found)}): it asks planner/stages.py"


@pytest.mark.parametrize(
    "source",
    [
        'said.stage("review", "works")',
        'goal.get("stage") == "improve"',
        "goal_types.stage_of(goal) == 'review'",
        "goal_types.IMPROVE",
        "from meta_harness.planner import document_flow",
    ],
)
def test_the_guard_catches_each_way_of_naming_a_stage(source: str):
    assert _names_a_stage(source)
    assert not _names_a_stage('need["action"] == "review"'), "the review of a pull request is no stage"


@pytest.mark.parametrize("stop", ["review", "build"])
def test_a_reviewing_goals_wait_is_worded_from_the_stage_it_stops_after(stop: str) -> None:
    row = {"status": goal_types.REVIEWING, "goal_type": "spec", "stops_after": stop, "stage": goal_types.REVIEW}
    kind = stages.Review().awaited(row)

    assert kind == {"review": "goal_review_only_awaited", "build": "goal_review_awaited"}[stop]
    assert stages.Improve().awaited({**row, "stage": goal_types.IMPROVE}) == "goal_improve_awaited", "whatever its stop"
    assert said.awaited(None, 60, stop=stop, stage=kind)["tasks"]["kind"] == kind, "the page says the stage's kind"


@pytest.mark.db
def test_a_goal_in_review_is_its_review_stage_until_its_review_waits_on_its_owner(world):  # noqa: F811
    client, events, _, tasks = world
    goal = document_reviews.goal(client)

    stage = stages.of(_row(goal))

    assert stage is not None and stage.name == goal_types.REVIEW
    assert goal_types.STAGE_STATUS[stage.name] == goal_types.REVIEWING, "the status it runs under is advance's"
    assert stages.asks(_row(goal)) == [], "its review runs: it asks nothing"
    assert stages.awaited(_row(goal)) == "goal_review_awaited"
    assert stages.standing(_row(goal)).works == said.stage("review", "works")
    assert stages.shown(_row(goal)) == {"document_fix": None}, "no fix yet"

    document_reviews.ends(client, events, tasks, goal, document_reviews.ASKS)

    [need] = stages.asks(_row(goal))
    assert (need["action"], need["questions"], need["improve"]) == ("review_document", True, False)


@pytest.mark.db
def test_a_goal_that_stops_after_review_waits_with_review_again_and_improve_the_document(world):  # noqa: F811
    client, events, _, tasks = world
    goal = document_reviews.goal(client, stop="review")
    assert stages.awaited(_row(goal)) == "goal_review_only_awaited"

    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    [need] = stages.asks(_row(goal))
    assert (need["action"], need["blocking"], need["improve"]) == ("review_document", 1, True)
    standing = stages.standing(_row(goal))
    assert standing is not None and standing.waits == said.stage("review", "waits")


@pytest.mark.db
def test_a_goal_in_its_improve_stage_shows_its_fix_and_says_it_is_fixing_its_document(world, host):  # noqa: F811
    client, events, _, tasks = world
    goal = document_reviews.goal(client)
    host["files"]["docs/exports.md"] = SPEC

    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    row = _row(goal)
    stage = stages.of(row)
    assert stage is not None and stage.name == goal_types.IMPROVE
    assert stages.awaited(row) == "goal_improve_awaited"
    assert stages.standing(row).works == said.stage("improve", "works")
    fix = document_fix.newest(goal["id"])
    assert fix is not None and stages.shown(row)["document_fix"]["state"] == fix.state == document_fix.RUNNING
    assert stages.asks(row) == [], "its fix is under way: it asks nothing"


@pytest.mark.db
def test_a_review_that_leaves_a_fix_muxxy_starts_by_itself_asks_its_owner_nothing(world, host, monkeypatch):  # noqa: F811
    # 2026-12-20: the first review's end recorded "Change the document where it lives and press Review again, or
    # accept it as it is", while Muxxy was already fixing the document itself.
    client, events, _, tasks = world
    goal = document_reviews.goal(client)
    host["files"]["docs/exports.md"] = SPEC

    async def not_yet(*_: object) -> None:
        return None

    with monkeypatch.context() as held:
        # The review ended, and the turn that moves the goal on to improve has not come yet.
        held.setattr(document_flow, "review_ended", not_yet)
        document_reviews.ends(client, events, tasks, goal, BLOCKS)
        row = _row(goal)
        stage = stages.of(row)
        assert stage is not None and stage.name == goal_types.REVIEW
        assert stages.asks(row) == [], "the fix starts by itself: nothing is asked"
        assert document_reviews.needs(client, goal) == []

    document_reviews.turn(client)

    row = _row(goal)
    stage = stages.of(row)
    assert stage is not None and stage.name == goal_types.IMPROVE
    fix = document_fix.newest(goal["id"])
    assert fix is not None and fix.state in (document_fix.FILING, document_fix.RUNNING)
    assert not [n for n in document_reviews.needs(client, goal) if n["action"] in ("review_document", "improve_again")]


@pytest.mark.db
def test_a_goal_being_planned_says_muxxy_writes_its_plan_at_its_top(world):  # noqa: F811
    client, events, _, tasks = world
    goal = document_reviews.goal(client)
    document_reviews.passed(client, events, tasks, goal)

    standing = stages.standing(_row(goal))

    assert standing is not None and standing.name == goal_types.PLAN
    assert standing.works == said.stage("plan", "works")
    served = document_reviews.read(client, goal)["standing"]
    assert (served["state"], served["stage"], served["reason"]) == ("held", "plan", "Muxxy is writing the plan")


@pytest.mark.db
def test_a_goal_stopped_after_its_review_offers_improve_this_document_with_whether_it_fixes(world):  # noqa: F811
    client, events, _, tasks = world
    goal = document_reviews.goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, document_reviews.CLEAN)

    row = _row(goal)

    assert stages.of(row) is None, "a paused goal works no stage"
    assert stages.asks(row) == [
        {"action": "improve_document", "ending": "reviewed", "stops": ["plan", "build"], "fixes": False}
    ], "an improvement that fixes nothing is not offered: it would end at once"
    assert stages.standing(row) is None and stages.awaited(row) == ""


@pytest.mark.db
def test_a_goal_of_a_type_with_no_document_shows_no_fix(world):  # noqa: F811
    client, *_ = world
    made = client.post(
        "/v1/goals", json={"statement": "Fix bugs", "repos": [REPO], "label": "bugs", "start": False}, headers=OPERATOR
    )
    assert made.status_code == 201, made.text

    row = _row(made.json())

    assert stages.of(row) is None and stages.asks(row) == []
    assert stages.shown(row) == {"document_fix": None}
