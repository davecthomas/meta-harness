"""Each goal type is one definition, and a goal stores its type, its stop and its stage (planner/goal_types.py;
docs/specs/goal-from-a-document.md, steps 1, 3 and 7)."""

import dataclasses
import typing
import uuid

import goal_rows
import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness import db, owners, said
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
    assert [kind.name for kind in goal_types.TYPES] == ["issues", "spec", "describe", "watch", "self_healing"]
    assert {kind.name: kind.stages for kind in goal_types.TYPES} == {
        "issues": ("plan", "build"),
        "spec": ("review", "improve", "plan", "build"),
        "describe": ("plan", "build"),
        "watch": ("plan", "build"),
        "self_healing": ("plan", "build"),
    }
    assert {kind.name: kind.may_stop_after for kind in goal_types.TYPES} == {
        "issues": ("plan", "build"),
        "spec": ("review", "improve", "plan", "build"),
        "describe": ("plan", "build"),
        "watch": ("build",),
        "self_healing": ("build",),
    }
    assert {kind.last for kind in goal_types.TYPES} == {"build"}
    assert [kind.name for kind in goal_types.TYPES if kind.sysadmin] == ["self_healing"]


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


def test_a_goals_stop_is_written_with_plan_only_beside_it():
    assert goal_types.stop_fields("plan") == {"stops_after": "plan", "plan_only": True}
    assert goal_types.stop_fields("build") == {"stops_after": "build", "plan_only": False}


@pytest.mark.parametrize(
    ("stops_after", "plan_only", "stop"),
    [
        # The stop a request names wins, whatever plan_only says beside it.
        ("plan", None, "plan"),
        ("plan", True, "plan"),
        ("build", True, "build"),
        ("review", None, "review"),
        # An older page, still open after a deploy, sends only plan_only.
        (None, True, "plan"),
        (None, False, None),
        # No stop asked for: the goal stops after its type's last stage (for_new).
        (None, None, None),
    ],
)
def test_a_request_asks_for_its_stop_by_stops_after_and_an_older_pages_plan_only_still_says_plan(
    stops_after, plan_only, stop
):
    assert goal_types.asked_stop(stops_after, plan_only) == stop


def test_the_stop_a_request_may_name_is_one_of_the_stages():
    assert typing.get_args(goal_types.Stop) == goal_types.SPEC.stages


@pytest.mark.parametrize(
    ("goal", "kept", "stop"),
    [
        # A goal from before: plan_only says plan, else its type's last stage.
        ({"plan_only": True}, goal_types.Stored("spec"), "plan"),
        ({"plan_only": None}, goal_types.Stored("spec"), "build"),
        ({"plan_only": False}, goal_types.Stored("spec"), "build"),
        # A new goal: the stop it stores, with plan_only beside it.
        ({"plan_only": True}, goal_types.Stored("spec", "plan"), "plan"),
        ({"plan_only": False}, goal_types.Stored("spec", "build"), "build"),
        # Build this plan in code from before clears plan_only and leaves the stop: the goal builds.
        ({"plan_only": False}, goal_types.Stored("spec", "plan"), "build"),
        # A stop the type does not offer is its last stage.
        ({"plan_only": False}, goal_types.Stored("watch", "review"), "build"),
    ],
)
def test_plan_only_decides_whether_a_goal_stops_after_its_plan_and_the_stored_stop_does_the_rest(goal, kept, stop):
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
        # A goal that only plans stays in plan once its plan is approved, until Build this plan.
        ({"status": "paused", "plan_approved_at": "2026-12-01", "plan_only": True}, "plan"),
        # Under way, stalled, out of budget or met with no approved plan: a goal made before plans needed approval,
        # past its plan. Met means Muxxy did the work.
        ({"status": "active", "plan_approved_at": None}, "build"),
        ({"status": "stalled", "plan_approved_at": None}, "build"),
        ({"status": "budget_exhausted", "plan_approved_at": None}, "build"),
        ({"status": "met", "plan_approved_at": None}, "build"),
        # A goal that only plans did its work once its plan was made.
        ({"status": "met", "plan_approved_at": None, "plan_only": True}, "plan"),
        # Canceled with no approved plan: it never got past its plan.
        ({"status": "canceled", "plan_approved_at": None}, "plan"),
        ({"status": "canceled", "plan_approved_at": "2026-12-01"}, "build"),
    ],
)
def test_a_goals_stage_is_the_one_its_status_and_plan_say_when_it_stores_none(goal, stage):
    assert goal_types.stage_from(goal, goal_types.Stored("spec")) == stage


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


@pytest.mark.db
def test_a_goal_with_no_stored_type_gets_it_worked_out_from_its_fields_and_its_saved_spec():
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    with db.connect(autocommit=True) as conn:
        made = {
            "issues": goal_rows.insert(conn, by),
            "spec": goal_rows.insert(conn, by, modality="feature"),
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
        }
        specs.save(conn, made["spec"], "exports-prd.md", "Export the data.", by, specs.Lives(specs.UPLOAD))
        found = {name: goal_types.of(conn, store.get(conn, goal_id)).name for name, goal_id in made.items()}
        for name, goal_id in made.items():
            if name != "describe-stored":
                agrees(conn, store.get(conn, goal_id), found[name])

    assert found == {
        "issues": "issues",
        "spec": "spec",
        "describe": "describe",
        "watch": "watch",
        "self_healing": "self_healing",
        "describe-stored": "describe",
    }


@pytest.mark.db
def test_the_startup_pass_stores_the_type_of_each_goal_from_before_once_and_keeps_a_stored_one():
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    with db.connect(autocommit=True) as conn:
        made = {
            "issues": goal_rows.insert(conn, by),
            "spec": goal_rows.insert(conn, by, modality="feature"),
            "describe": goal_rows.insert(conn, by, label=None, modality="feature"),
            "watch": goal_rows.insert(conn, by, watch=Jsonb(WATCH)),
            "self_healing": goal_rows.insert(
                conn,
                by,
                status="canceled",
                label=HEALTH,
                watch=Jsonb(WATCH),
                audience=owners.SYSADMIN,
                owner=owners.SYSTEM,
            ),
            # Its fields make it an issues goal, and the type it stores stays.
            "describe-stored": goal_rows.insert(conn, by, goal_type="describe"),
        }
        specs.save(conn, made["spec"], "exports-prd.md", "Export the data.", by, specs.Lives(specs.UPLOAD))

    assert goal_types.store_worked_out() >= 5

    with db.connect() as conn:
        found = {name: goal_types.stored(conn, goal_id).goal_type for name, goal_id in made.items()}
    assert found == {
        "issues": "issues",
        "spec": "spec",
        "describe": "describe",
        "watch": "watch",
        "self_healing": "self_healing",
        "describe-stored": "describe",
    }
    assert goal_types.store_worked_out() == 0, "every goal stores its type now"


@pytest.mark.db
def test_the_planner_serves_every_goal_type_in_the_order_new_goal_offers_them(world):  # noqa: F811
    client, *_ = world

    served = client.get("/v1/goals/types", headers=OPERATOR)

    assert served.status_code == 200, served.text
    types = served.json()["types"]
    assert [t["name"] for t in types] == ["issues", "spec", "describe", "watch", "self_healing"]
    assert types[1] == {
        "name": "spec",
        "label": "A document",
        "says": said.GOAL_TYPE_CARDS["spec"][1],
        "stages": ["review", "improve", "plan", "build"],
        "may_stop_after": ["review", "improve", "plan", "build"],
        "sysadmin": False,
    }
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
    planned_only = _feature(client, plan_only=True)

    made = (issues, described, specced, planned_only)
    assert [(*kept(g["id"]), g["plan_only"]) for g in made] == [
        ("issues", "build", False),
        ("describe", "build", False),
        ("spec", "build", False),
        ("describe", "plan", True),
    ]
    # The goal's row as the routes serve it leaves the type and the stop out: only goal_types reads them. Its stage is
    # the one goal_types works out, in place of the stored column.
    with db.connect() as conn:
        for goal in made:
            for row in (goal, client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()):
                assert not {"goal_type", "stops_after"} & set(row)
                assert row["stage"] == goal_types.stage_from(
                    store.get(conn, goal["id"]), goal_types.stored(conn, store.get(conn, goal["id"])["id"])
                )
    with db.connect() as conn:
        for goal in made:
            agrees(conn, goal, str(kept(goal["id"])[0]))
    # Nothing works out a stage for a new goal yet: the module says it from the goal's status.
    with db.connect() as conn:
        assert (
            goal_types.stage_from(
                store.get(conn, described["id"]), goal_types.stored(conn, store.get(conn, described["id"])["id"])
            )
            == "plan"
        )


@pytest.mark.db
def test_an_issues_goal_and_a_describe_goal_stop_after_the_stage_sent_and_an_older_pages_plan_only(world):  # noqa: F811
    client, *_ = world
    issues = client.post(
        "/v1/goals",
        json={"statement": "Fix bugs", "repos": [REPO], "label": _label(), "start": False, "stops_after": "plan"},
        headers=OPERATOR,
    ).json()
    described = _feature(client, stops_after="plan")
    built = _feature(client, stops_after="build")
    older = _feature(client, plan_only=True)

    made = (issues, described, built, older)
    assert [(*kept(g["id"]), g["stop"], g["plan_only"]) for g in made] == [
        ("issues", "plan", "plan", True),
        ("describe", "plan", "plan", True),
        ("describe", "build", "build", False),
        ("describe", "plan", "plan", True),
    ]
    refused = client.post(
        "/v1/goals",
        json={"statement": "Add exports", "repos": [REPO], "modality": "feature", "stops_after": "review"},
        headers=OPERATOR,
    )
    assert refused.status_code == 422 and "can't stop after its review stage" in refused.text


@pytest.mark.db
def test_a_new_watching_goal_stores_the_watch_type_and_builds(api, budgets_stop):  # noqa: F811
    goal = _made(api, _label())

    assert (*kept(goal["id"]), goal["plan_only"]) == ("watch", "build", False)
    with db.connect() as conn:
        agrees(conn, goal, "watch")


@pytest.mark.db
def test_build_this_plan_moves_the_stop_to_build_with_plan_only_cleared(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client, plan_only=True)
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    approved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    with db.connect() as conn:
        assert goal_types.stage_from(approved, goal_types.stored(conn, approved["id"])) == "plan", (
            "it stopped after its plan"
        )

    built = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert built.status_code == 200, built.text
    goal = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert (goal["status"], *kept(goal["id"]), goal["plan_only"]) == ("active", "describe", "build", False)
    assert "stops_after" not in goal
    with db.connect() as conn:
        assert (
            goal_types.stops_after(conn, goal),
            goal_types.stage_from(goal, goal_types.stored(conn, goal["id"])),
        ) == ("build", "build")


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
        # Stopped after its plan, approved and paused: planned, as plan_only said.
        (
            {"status": "paused", "plan_approved_at": "2026-12-01", "plan_only": True},
            goal_types.Stored("spec"),
            "planned",
        ),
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
    return {**goal, **{k: v for k, v in dataclasses.asdict(kept).items() if k != "has_spec"}}


def test_a_spec_goal_from_before_its_review_and_improve_stages_is_served_only_the_stages_it_runs():
    before = {"id": "g-1", "status": "planning", "goal_type": "spec", "stops_after": None, "stage": None}
    since = {**before, "stage": goal_types.REVIEW, "status": goal_types.REVIEWING}

    served = goal_types.as_served(before)

    assert (served["stages"], served["stage"]) == (["plan", "build"], "plan"), "no Review or Improve it never ran"
    assert goal_types.as_served(since)["stages"] == ["review", "improve", "plan", "build"]
    assert goal_types.as_served({**since, "stage": goal_types.PLAN, "status": "planning"})["stages"][:2] == [
        "review",
        "improve",
    ], "a goal that moved on from its review stores its stage"
