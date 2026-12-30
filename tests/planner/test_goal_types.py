"""Each goal type is one definition, and a goal stores its type, its stop and its stage (planner/goal_types.py;
docs/technical-design.md, "Goal types")."""

import dataclasses
import typing
import uuid

import goal_rows
import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness import db, migrations, owners, said
from meta_harness.config import store as config_store
from meta_harness.health import settings as health_settings
from meta_harness.planner import goal_types, specs, store

from .test_planner import OPERATOR, REPO, _label, migrated, registry  # noqa: F401
from .test_planning import _feature, _planned, draft, world  # noqa: F401
from .test_watch import _made, api, parts  # noqa: F401

WATCH = {"repos": [], "since": "2026-12-01T00:00:00+00:00", "stopped_at": None}
STOPPED = {**WATCH, "stopped_at": "2026-12-02T00:00:00+00:00"}
HEALTH = health_settings.LABEL


def kept(goal_id: str) -> tuple[str | None, str | None]:
    """The type and the stop the goal stores, read as goal_types reads them: a goal's row as the routes serve it
    leaves them out."""
    with db.connect() as conn:
        found = goal_types.stored(conn, goal_id)
    return found.goal_type, found.stops_after


def stage_now(goal_id: str) -> str:
    """The stage the goal is in, as goal_types works it out from the row the store reads."""
    with db.connect() as conn:
        row = store.get(conn, goal_id)
    return goal_types.stage_from(row, goal_types.kept_in(row))


def agrees(conn: psycopg.Connection, goal: dict, kind: str) -> None:
    """The goal's type agrees with the rules its fields said before goal types: spec or describe exactly when it plans
    from text (a planned modality, or a specification saved), watch or self_healing exactly when it has a watch, and
    self_healing exactly when it is a sysadmin goal that watches System health's label."""
    from_text = goal["modality"] in store.PLANNED_MODALITIES or specs.get(conn, goal["id"]) is not None
    watches = bool(goal.get("watch"))
    healing = goal.get("audience") == owners.SYSADMIN and watches and str(goal.get("label")).lower() == HEALTH.lower()
    assert (kind in ("spec", "describe")) == from_text, (kind, "from_text")
    assert (kind in ("watch", "self_healing")) == watches, (kind, "watch")
    assert (kind == "self_healing") == healing, (kind, "self_healing")


@pytest.fixture
def budgets_stop(monkeypatch):
    """A watching goal needs budgets that stop its spending (watch.refuse_new)."""
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")


@pytest.mark.parametrize(
    ("fields", "has_spec", "kind"),
    [
        # Issues that exist, by label or picked.
        ({"modality": "fix", "label": "bug"}, False, "issues"),
        ({"modality": "fix", "label": None}, False, "issues"),
        # A saved specification makes a spec goal, whatever its modality.
        ({"modality": "feature", "label": None}, True, "spec"),
        ({"modality": "fix", "label": "bug"}, True, "spec"),
        # A planned modality with no specification plans from its description.
        ({"modality": "feature", "label": None}, False, "describe"),
        # A watch, on or stopped.
        ({"modality": "fix", "label": "bug", "watch": WATCH}, False, "watch"),
        ({"modality": "fix", "label": "bug", "watch": STOPPED}, False, "watch"),
        # A watch of System health's label on a sysadmin goal is the Self-healing system.
        ({"modality": "fix", "label": HEALTH, "watch": WATCH, "audience": owners.SYSADMIN}, False, "self_healing"),
        # A watch of that label on a person's goal, or a sysadmin goal watching another label, only watches.
        ({"modality": "fix", "label": HEALTH, "watch": WATCH}, False, "watch"),
        ({"modality": "fix", "label": "bug", "watch": WATCH, "audience": owners.SYSADMIN}, False, "watch"),
        # A goal System health made for one problem before the Self-healing system works as it was made.
        ({"modality": "feature", "label": HEALTH, "audience": owners.SYSADMIN}, False, "describe"),
    ],
)
def test_each_of_todays_goals_gets_the_type_it_works_as_from_its_fields(fields, has_spec, kind):
    assert goal_types.worked_out(fields, has_spec).name == kind


def test_the_spec_type_reviews_first_and_only_the_watching_ones_never_stop_after_the_plan():
    assert [kind.name for kind in goal_types.TYPES] == [
        "issues",
        "spec",
        "describe",
        "watch",
        "pull_request",
        "self_healing",
    ]
    assert {kind.name: kind.stages for kind in goal_types.TYPES} == {
        "issues": ("plan", "build"),
        "spec": ("review", "improve", "plan", "build"),
        "describe": ("plan", "build"),
        "watch": ("plan", "build"),
        "pull_request": ("comment", "build", "merge"),
        "self_healing": ("plan", "build"),
    }
    assert {kind.name: kind.may_stop_after for kind in goal_types.TYPES} == {
        "issues": ("plan", "build"),
        "spec": ("review", "improve", "plan", "build"),
        "describe": ("plan", "build"),
        "watch": ("build",),
        "pull_request": ("comment", "build", "merge"),
        "self_healing": ("build",),
    }
    assert goal_types.STAGE_ORDER == ("review", "improve", "plan", "comment", "build", "merge")
    assert {kind.last for kind in goal_types.TYPES} == {"build"}, (
        "a pull request goal starts on Review, comment, and fix too"
    )
    assert [kind.name for kind in goal_types.TYPES if kind.sysadmin] == ["self_healing"]
    # Only a type with a merge stage merges by its stop; every other type merges as its autonomy says.
    assert [kind.name for kind in goal_types.TYPES if goal_types.merges_by_stop(kind)] == ["pull_request"]


def test_each_goal_type_has_one_card_for_new_goals_step_1_and_the_list_serves_it():
    assert list(said.GOAL_TYPE_CARDS) == [kind.name for kind in goal_types.TYPES]
    labels = [said.GOAL_TYPE_CARDS[kind.name][0] for kind in goal_types.TYPES]
    assert len(set(labels)) == len(labels), "each card has a label of its own"
    for kind in goal_types.TYPES:
        label, says = said.GOAL_TYPE_CARDS[kind.name]
        assert (goal_types.served(kind)["label"], goal_types.served(kind)["says"]) == (label, says)
        assert label and says
    assert said.GOAL_TYPE_CARDS["spec"] == (
        "A document",
        "Muxxy reviews a technical design, spec, PRD or epic, improves it, plans it into tasks and builds them. You "
        "pick where it stops.",
    )


def test_a_goals_stop_is_written_as_its_stop_alone():
    assert goal_types.stop_fields("plan") == {"stops_after": "plan"}
    assert goal_types.stop_fields("build") == {"stops_after": "build"}


@pytest.mark.parametrize(
    "stops_after, plan_only, asked",
    [
        # The stop decides, whatever plan_only says.
        ("plan", None, "plan"),
        ("build", True, "build"),
        ("review", False, "review"),
        # A New goal page from before stops_after sends plan_only alone: True is a stop after plan.
        (None, True, "plan"),
        # Neither asks for a stop: the type's last stage.
        (None, False, None),
        (None, None, None),
    ],
)
def test_a_request_asks_for_its_stop_and_an_older_pages_plan_only_asks_for_plan(stops_after, plan_only, asked):
    assert goal_types.asked_stop(stops_after, plan_only) == asked


def test_the_stop_a_request_may_name_is_one_of_the_stages():
    assert typing.get_args(goal_types.Stop) == goal_types.STAGE_ORDER
    for kind in goal_types.TYPES:
        assert list(kind.stages) == [stage for stage in goal_types.STAGE_ORDER if stage in kind.stages], kind.name


@pytest.mark.parametrize(
    ("goal", "kept", "stop"),
    [
        # The stop the goal stores.
        ({}, goal_types.Stored("spec", "plan"), "plan"),
        ({}, goal_types.Stored("spec", "build"), "build"),
        ({}, goal_types.Stored("spec", "review"), "review"),
        ({}, goal_types.Stored("spec", "improve"), "improve"),
        # No stop stored: its type's last stage.
        ({}, goal_types.Stored("spec"), "build"),
        ({}, goal_types.Stored("describe"), "build"),
        # A stop the type does not offer is its last stage.
        ({}, goal_types.Stored("watch", "review"), "build"),
        ({}, goal_types.Stored("watch", "plan"), "build"),
    ],
)
def test_a_goal_stops_after_the_stage_it_stores_when_its_type_offers_it(goal, kept, stop):
    assert goal_types.stop_from(goal, kept) == stop


@pytest.mark.parametrize(
    ("goal", "stage"),
    [
        # Planning, or not started, with no approved plan: plan.
        ({"status": "planning", "plan_approved_at": None}, "plan"),
        ({"status": "paused", "plan_approved_at": None}, "plan"),
        # Planned again after its approval: plan.
        ({"status": "planning", "plan_approved_at": "2026-12-01"}, "plan"),
        # Under way, paused, stopped or ended after its approval: build.
        ({"status": "active", "plan_approved_at": "2026-12-01"}, "build"),
        ({"status": "paused", "plan_approved_at": "2026-12-01"}, "build"),
        ({"status": "met", "plan_approved_at": "2026-12-01"}, "build"),
        # A goal that stops after its plan stays in plan once its plan is approved, until Build this plan.
        ({"status": "paused", "plan_approved_at": "2026-12-01", "stops_after": "plan"}, "plan"),
        # Under way, stalled, out of budget or met with no approved plan: a goal made before plans needed approval,
        # past its plan. Met means Muxxy did the work.
        ({"status": "active", "plan_approved_at": None}, "build"),
        ({"status": "stalled", "plan_approved_at": None}, "build"),
        ({"status": "budget_exhausted", "plan_approved_at": None}, "build"),
        ({"status": "met", "plan_approved_at": None}, "build"),
        # A goal that stops after its plan did its work once its plan was made.
        ({"status": "met", "plan_approved_at": None, "stops_after": "plan"}, "plan"),
        # Canceled with no approved plan: it never got past its plan.
        ({"status": "canceled", "plan_approved_at": None}, "plan"),
        ({"status": "canceled", "plan_approved_at": "2026-12-01"}, "build"),
    ],
)
def test_a_goals_stage_is_the_one_its_status_and_plan_say_when_it_stores_none(goal, stage):
    assert goal_types.stage_from(goal, goal_types.Stored("spec", goal.get("stops_after"))) == stage


def test_a_stored_stage_is_the_goals_stage_only_where_its_status_cannot_say_it():
    # Review is the stage column's to say: a goal reviewing, or paused or canceled in its review, is in review.
    for status in ("reviewing", "paused", "canceled"):
        assert goal_types.stage_from({"status": status}, goal_types.Stored("spec", stage="review")) == "review"
    # Plan and build are its status's and its plan's, so code from before that approves a plan during a deploy
    # never leaves a stale stage behind.
    approved = {"status": "active", "plan_approved_at": "2026-12-01"}
    assert goal_types.stage_from(approved, goal_types.Stored("spec", stage="plan")) == "build"
    # A type without review never reads a stored review.
    assert goal_types.stage_from(approved, goal_types.Stored("issues", stage="review")) == "build"


def test_a_pull_request_goal_that_stops_after_comment_is_in_comment_and_only_reviews():
    approved = {"status": "active", "plan_approved_at": "2026-12-01", "pull_request": "https://x/pull/1"}
    comment = {**approved, "goal_type": "pull_request", "stops_after": "comment"}
    build = {**approved, "goal_type": "pull_request", "stops_after": "build"}

    assert goal_types.stage_from(comment, goal_types.kept_in(comment)) == "comment"
    assert goal_types.stage_from(build, goal_types.kept_in(build)) == "build"
    assert goal_types.reviews_only(comment) and not goal_types.reviews_only(build)
    assert not goal_types.merging(goal_types.PULL_REQUEST, "comment"), "only Merge merges"
    assert said.stage_labels("pull_request", goal_types.PULL_REQUEST.stages) == {
        "comment": "Review and comment",
        "build": "Review, comment, and fix",
        "merge": "Merge",
    }


@pytest.mark.db
def test_a_goals_type_is_the_one_it_stores_and_a_row_with_none_works_as_its_fields_make_it():
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    with db.connect(autocommit=True) as conn:
        made = {
            "issues": goal_rows.insert(conn, by),
            "describe": goal_rows.insert(conn, by, label=None, modality="feature"),
            "watch": goal_rows.insert(conn, by, watch=Jsonb(WATCH)),
            # Ended, so no test that looks for the open Self-healing system goal finds it.
            "self_healing": goal_rows.insert(
                conn,
                by,
                status="canceled",
                label=HEALTH,
                watch=Jsonb(WATCH),
                audience=owners.SYSADMIN,
                owner=owners.SYSTEM,
            ),
            # A stored type is the goal's type, whatever its fields say.
            "describe-stored": goal_rows.insert(conn, by, goal_type="describe"),
            "spec-stored": goal_rows.insert(conn, by, modality="feature", goal_type="spec"),
        }
        specs.save(conn, made["spec-stored"], "exports-prd.md", "Export the data.", by, specs.Lives(specs.UPLOAD))
        found = {name: goal_types.of(conn, store.get(conn, goal_id)).name for name, goal_id in made.items()}
        for name, goal_id in made.items():
            if name != "describe-stored":
                agrees(conn, store.get(conn, goal_id), found[name])

    assert found == {
        "issues": "issues",
        "describe": "describe",
        "watch": "watch",
        "self_healing": "self_healing",
        "describe-stored": "describe",
        "spec-stored": "spec",
    }


@pytest.mark.db
def test_the_planner_serves_every_goal_type_in_the_order_new_goal_offers_them(world):  # noqa: F811
    client, *_ = world

    served = client.get("/v1/goals/types", headers=OPERATOR)

    assert served.status_code == 200, served.text
    types = served.json()["types"]
    assert [t["name"] for t in types] == ["issues", "spec", "describe", "watch", "pull_request", "self_healing"]
    assert types[1] == {
        "name": "spec",
        "label": "A document",
        "says": said.GOAL_TYPE_CARDS["spec"][1],
        "stages": ["review", "improve", "plan", "build"],
        "may_stop_after": ["review", "improve", "plan", "build"],
        "labels": {"review": "Review", "improve": "Improve", "plan": "Plan", "build": "Build"},
        "default_stop": "build",
        "sysadmin": False,
    }
    # A pull request goal's comment is its review alone, its build is its review and its fixes, and its merge is a
    # stop of its own.
    assert types[4]["labels"] == {
        "comment": "Review and comment",
        "build": "Review, comment, and fix",
        "merge": "Merge",
    }
    assert (types[4]["may_stop_after"], types[4]["default_stop"]) == (["comment", "build", "merge"], "build")
    assert [t["name"] for t in types if t["sysadmin"]] == ["self_healing"]
    assert client.get("/v1/goals/types").status_code in (401, 403)


@pytest.mark.db
def test_a_new_goal_stores_the_type_it_was_made_as_and_its_stop(world):  # noqa: F811
    client, *_ = world

    issues = client.post(
        "/v1/goals",
        json={"statement": "Fix bugs", "repos": [REPO], "label": _label(), "start": False},
        headers=OPERATOR,
    ).json()
    described = _feature(client)
    specced = _feature(client, spec={"name": "exports-prd.md", "text": "Export the data."})
    planned_only = _feature(client, stops_after="plan")

    made = (issues, described, specced, planned_only)
    assert [kept(g["id"]) for g in made] == [
        ("issues", "build"),
        ("describe", "build"),
        ("spec", "build"),
        ("describe", "plan"),
    ]
    # The goal's row as the routes serve it leaves the type and the stop out: only goal_types reads them. Its stage is
    # the one goal_types works out, in place of the stored column. No goal is served plan_only: its stop says it.
    for goal in made:
        for row in (goal, client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()):
            assert not {"goal_type", "stops_after", "plan_only"} & set(row)
            assert row["stage"] == stage_now(goal["id"])
    with db.connect() as conn:
        for goal in made:
            agrees(conn, goal, str(kept(goal["id"])[0]))
    # Nothing works out a stage for a new goal yet: the module says it from the goal's status.
    assert stage_now(described["id"]) == "plan"


@pytest.mark.db
def test_an_issues_goal_and_a_describe_goal_stop_after_the_stage_sent_or_an_older_pages_plan_only(world):  # noqa: F811
    client, *_ = world
    issues = client.post(
        "/v1/goals",
        json={"statement": "Fix bugs", "repos": [REPO], "label": _label(), "start": False, "stops_after": "plan"},
        headers=OPERATOR,
    ).json()
    described = _feature(client, stops_after="plan")
    built = _feature(client, stops_after="build")
    # A page loaded before this planner sends plan_only beside the stop: the stop decides.
    beside = _feature(client, stops_after="build", plan_only=True)
    # A New goal page loaded before stops_after, its form half filled, sends plan_only alone: it stops after plan.
    alone = _feature(client, plan_only=True)
    neither = _feature(client, plan_only=False)

    made = (issues, described, built, beside, alone, neither)
    assert [(*kept(g["id"]), g["stop"]) for g in made] == [
        ("issues", "plan", "plan"),
        ("describe", "plan", "plan"),
        ("describe", "build", "build"),
        ("describe", "build", "build"),
        ("describe", "plan", "plan"),
        ("describe", "build", "build"),
    ]
    assert not any("plan_only" in g for g in made)
    refused = client.post(
        "/v1/goals",
        json={"statement": "Add exports", "repos": [REPO], "modality": "feature", "stops_after": "review"},
        headers=OPERATOR,
    )
    assert refused.status_code == 422 and "can't stop after its review stage" in refused.text


@pytest.mark.db
def test_a_new_watching_goal_stores_the_watch_type_and_builds(api, budgets_stop):  # noqa: F811
    goal = _made(api, _label())

    assert kept(goal["id"]) == ("watch", "build") and "plan_only" not in goal
    with db.connect() as conn:
        agrees(conn, goal, "watch")


@pytest.mark.db
def test_build_this_plan_moves_the_stop_to_build(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client, stops_after="plan")
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert stage_now(goal["id"]) == "plan", "it stopped after its plan"

    built = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert built.status_code == 200, built.text
    goal = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert (goal["status"], *kept(goal["id"])) == ("active", "describe", "build")
    assert not {"stops_after", "plan_only"} & set(goal)
    with db.connect() as conn:
        assert goal_types.stops_after(conn, goal) == "build"
    assert stage_now(goal["id"]) == "build"


@pytest.mark.parametrize(
    ("kind", "frm", "to", "allowed"),
    [
        # The moves the stage column records: a spec goal leaves its review for its improvement or its plan, and its
        # improvement for its next review or its plan.
        (goal_types.SPEC, "review", "plan", True),
        (goal_types.SPEC, "review", "improve", True),
        (goal_types.SPEC, "improve", "review", True),
        (goal_types.SPEC, "improve", "plan", True),
        # Every other move is refused: back to review or improve from the plan, past the plan, or back from build.
        (goal_types.SPEC, "plan", "review", False),
        (goal_types.SPEC, "plan", "improve", False),
        (goal_types.SPEC, "improve", "build", False),
        (goal_types.SPEC, "build", "improve", False),
        (goal_types.SPEC, "review", "build", False),
        (goal_types.SPEC, "plan", "build", False),
        (goal_types.SPEC, "build", "plan", False),
        (goal_types.SPEC, "build", "review", False),
        # A type with no review has no move the stage column records: its status and plan say its stage.
        (goal_types.ISSUES, "review", "plan", False),
        (goal_types.DESCRIBE, "plan", "build", False),
        (goal_types.WATCH, "plan", "build", False),
    ],
)
def test_each_move_in_the_stage_table_is_allowed_or_refused(kind, frm, to, allowed):
    assert goal_types.may_move(kind, frm, to) is allowed


@pytest.mark.parametrize(
    ("goal", "kept", "ending"),
    [
        # Stopped after its review, paused there: how the review ended.
        ({"status": "paused"}, goal_types.Stored("spec", "review", "review", stage_ending="reviewed"), "reviewed"),
        ({"status": "paused"}, goal_types.Stored("spec", "review", "review", stage_ending="accepted"), "accepted"),
        # Stopped after its improvement, paused there: how the improvement ended, and Plan this document is next.
        ({"status": "paused"}, goal_types.Stored("spec", "improve", "improve", stage_ending="improved"), "improved"),
        (
            {"status": "paused"},
            goal_types.Stored("spec", "improve", "improve", stage_ending="accepted"),
            "accepted_after_improve",
        ),
        # Paused in its review by its owner, or still reviewing: no ending.
        ({"status": "paused"}, goal_types.Stored("spec", "review", "review"), None),
        ({"status": "reviewing"}, goal_types.Stored("spec", "review", "review", stage_ending="reviewed"), None),
        # A goal that stops after build, paused in its review, ended nothing.
        ({"status": "paused"}, goal_types.Stored("spec", "build", "review", stage_ending="reviewed"), None),
        # Stopped after its plan, approved and paused: planned.
        ({"status": "paused", "plan_approved_at": "2026-12-01"}, goal_types.Stored("spec", "plan"), "planned"),
    ],
)
def test_a_goal_stopped_after_a_stage_says_how_it_ended_and_which_stage_is_next(goal, kept, ending):
    row = _row(goal, kept)
    # After its review comes its improvement, then its plan, then its build.
    nexts = {"reviewed": "improve", "accepted": "improve", "improved": "plan", "planned": "build", None: None}
    nexts["accepted_after_improve"] = "plan"
    assert goal_types.ending(row) == ("accepted" if ending == "accepted_after_improve" else ending)
    assert goal_types.next_stage(row) == nexts[ending]


def test_start_resume_and_reopen_go_to_reviewing_while_the_goal_is_in_its_review():
    in_review = goal_types.Stored("spec", "build", "review")
    assert goal_types.started_status(_row({"status": "paused"}, in_review)) == "reviewing"
    assert goal_types.started_status(_row({"status": "canceled"}, in_review)) == "reviewing"
    planned = goal_types.Stored("spec", "build", "plan")
    assert goal_types.started_status(_row({"status": "paused"}, planned)) == "planning"
    assert goal_types.started_status(_row({"status": "paused", "plan_approved_at": "2026-12-01"}, planned)) == "active"


def _row(goal: dict, kept: goal_types.Stored) -> dict:
    """A goal row that holds what the goal stores, as the store reads it."""
    return {**goal, **dataclasses.asdict(kept)}


def test_a_spec_goal_from_before_its_review_and_improve_stages_is_served_only_the_stages_it_runs():
    before = {"id": "g-1", "status": "planning", "goal_type": "spec", "stops_after": None, "stage": None}
    since = {**before, "stage": goal_types.REVIEW, "status": goal_types.REVIEWING}

    served = goal_types.as_served(before)

    assert (served["stages"], served["stage"]) == (["plan", "build"], "plan"), "no Review or Improve it never ran"
    assert goal_types.as_served(since)["stages"] == ["review", "improve", "plan", "build"]
    assert goal_types.as_served(since)["type"] == "spec", "the page gets the type its words come from"
    assert goal_types.as_served({**since, "stage": goal_types.PLAN, "status": "planning"})["stages"][:2] == [
        "review",
        "improve",
    ], "a goal that moved on from its review stores its stage"


@pytest.mark.parametrize(
    ("row", "ending", "said_as"),
    [
        # Met after it built: its status says how it ended.
        ({"status": "met", "plan_approved_at": "2026-12-01", "stops_after": "build"}, None, ""),
        # Stopped after its plan, approved and paused, with no stored ending: planned, from its stop alone.
        ({"status": "paused", "plan_approved_at": "2026-12-01", "stops_after": "plan"}, "planned", "Planned"),
        # Canceled, whatever its stop: its status says how it ended.
        ({"status": "canceled", "plan_approved_at": "2026-12-01", "stops_after": "plan"}, None, ""),
        ({"status": "canceled", "plan_approved_at": None, "stops_after": "build"}, None, ""),
        # Paused before its plan was approved: no ending yet.
        ({"status": "paused", "plan_approved_at": None, "stops_after": "plan"}, None, ""),
    ],
)
def test_a_finished_goal_with_no_stored_ending_is_served_the_ending_its_status_and_stop_say(row, ending, said_as):
    goal = {"id": "g-1", "goal_type": "describe", "stage": None, "stage_ending": None, **row}

    served = goal_types.as_served(goal)
    short = goal_types.stage_and_ending(goal)

    assert (served["ending"], served["ending_said"]) == (ending, said_as)
    assert (short["ending"], short["ending_said"]) == (ending, said_as), "a short list serves the same ending"
    assert "plan_only" not in served


FOLLOWS = migrations.PACKAGE_DIR / "planner" / "migrations" / "0123_goal_plan_only_follows_stop.sql"
DROPPED = migrations.PACKAGE_DIR / "planner" / "migrations" / "0124_goal_plan_only_dropped.sql"


@pytest.mark.db
def test_the_migration_drops_plan_only_its_trigger_and_its_function_and_keeps_every_stop(migrated):  # noqa: F811
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    # One transaction, rolled back at the end, so every other test reads the schema mh migrate made.
    with db.connect() as conn:
        try:
            # The database as 1.93.2 left it: the column, and migration 0123's trigger keeping it in step with the stop.
            conn.execute("ALTER TABLE planner.goal ADD COLUMN plan_only boolean")
            conn.execute(FOLLOWS.read_text())
            made = {
                "plan": goal_rows.insert(conn, by, status="paused", goal_type="describe", stops_after="plan"),
                "build": goal_rows.insert(conn, by, status="paused", goal_type="describe", stops_after="build"),
                "review": goal_rows.insert(conn, by, status="paused", goal_type="spec", stops_after="review"),
            }
            ids = list(made.values())

            def column(name: str) -> dict[str, object]:
                rows = conn.execute(f"SELECT id, {name} FROM planner.goal WHERE id = ANY(%s)", (ids,)).fetchall()
                found = dict(rows)
                return {key: found[goal_id] for key, goal_id in made.items()}

            assert column("plan_only") == {"plan": True, "build": False, "review": False}, "the trigger is in place"

            conn.execute(DROPPED.read_text())

            left = conn.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'planner' AND table_name = 'goal' AND column_name = 'plan_only'"
            ).fetchone()
            trigger = conn.execute(
                "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'planner.goal'::regclass "
                "AND tgname = 'goal_plan_only_follows_stop'"
            ).fetchone()
            function = conn.execute("SELECT to_regprocedure('planner.goal_plan_only_follows_stop()')").fetchone()
            assert (left[0], trigger[0], function[0]) == (0, 0, None)
            assert column("stops_after") == {"plan": "plan", "build": "build", "review": "review"}
            # A write of the stop, as Build this plan makes, and a new goal fire nothing that names the column.
            conn.execute("UPDATE planner.goal SET stops_after = 'build' WHERE id = %s", (made["plan"],))
            goal_rows.insert(conn, by, status="paused", goal_type="describe", stops_after="plan")
            assert column("stops_after")["plan"] == "build"
        finally:
            conn.rollback()


@pytest.mark.db
def test_a_goal_that_reviews_has_its_started_at_set_by_its_first_move_to_reviewing(migrated):  # noqa: F811
    """The Started line of a goal's page shows when its first stage began, and a goal that stops after its review
    never reaches active."""
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    with db.connect() as conn:
        goal_id = goal_rows.insert(conn, by, status="paused", goal_type="spec", stops_after="review")
        conn.execute("UPDATE planner.goal SET started_at = NULL WHERE id = %s", (goal_id,))
        before = conn.execute("SELECT started_at FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
        store.update(conn, goal_id, status="reviewing")
        first = conn.execute("SELECT started_at FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
        store.update(conn, goal_id, status="paused")
        store.update(conn, goal_id, status="reviewing")
        again = conn.execute("SELECT started_at FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
        conn.rollback()
    assert before[0] is None and first[0] is not None
    assert again[0] == first[0], "a later move to reviewing keeps the first start"
