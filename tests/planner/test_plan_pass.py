"""A planning goal's turn in the planner's pass: what it waits on, and that a goal left alone starts nothing.

A goal with a saved plan was once planned again at every pass, and its review never started (VL-15333). No
test left a planning goal alone for several passes, so these do, for each state such a goal rests in.
"""

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from meta_harness import db
from meta_harness.config import kinds
from meta_harness.config import store as config_store
from meta_harness.planner import (
    muxxy_health,
    needs,
    plan_pass,
    plan_review,
    planning,
    planning_spend,
    plans,
    review_run,
    yolo,
)

from .test_plan_review import ORDER, _goal, _plan, is_plan_review
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import _feature, _planned, draft
from .test_planning import world  # noqa: F401

CLEAN = {"verdict": "clean", "summary": "", "findings": []}


@pytest.fixture
def yolo_offered(monkeypatch):
    """The sysadmin offers YOLO, which a deployment does not until they allow it."""
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: (
            {**current(kind), "autonomy_modes": list(kinds.AUTONOMY_MODES)} if kind == "task_policy" else current(kind)
        ),
    )


def _passes(client, times: int = 1) -> None:
    """The planner's pass over the planning goals this test made, as its sweep runs it. The database keeps the
    goals of the tests before this one, whose tasks this test's task service never had."""
    state = client.app.state
    for _ in range(times):
        mine = [g for g in state.planning_goals() if g["id"] in _MADE]
        asyncio.run(state.each(mine, state.plan_turn, "turn of its plan", state.in_planning))


# The goals the running test made, which its passes are for.
_MADE: set[str] = set()


@pytest.fixture(autouse=True)
def _only_this_tests_goals():
    _MADE.clear()
    yield
    _MADE.clear()


def _made(client, **fields) -> dict:
    goal = _feature(client, **fields)
    _MADE.add(goal["id"])
    return goal


def _planning_tasks(tasks, goal: dict) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]


def _seen(events, tasks, goal: dict) -> tuple[int, list[str]]:
    """How many tasks the goal has and the events recorded: what a pass that does nothing leaves as it was. That a
    planner's first turn tells how Muxxy itself is doing (muxxy_health.py) is no work on the goal, so it is left out."""
    recorded = [kind for kind in events.types() if kind != muxxy_health.CHANGED]
    return len([t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]]), recorded


def _review_task(tasks, goal: dict) -> dict:
    return next(t for t in _planning_tasks(tasks, goal) if is_plan_review(t) and t["status"] == "queued")


def _review_ends(events, task: dict, review: dict | None, status: str = "closed") -> None:
    if review is not None:
        events.emit("review_submitted", review, task_id=task["id"])
    task["status"] = status


def test_a_planning_goal_waits_on_one_thing_named_from_its_records():
    goal = {"status": "planning", "plan_task_id": None}
    plan = {"version": 1}

    assert plan_pass.waits_on({**goal, "status": "active"}, plan, review_run.NONE, False) == plan_pass.NOT_PLANNING
    assert plan_pass.waits_on({**goal, "plan_task_id": "t-1"}, plan, review_run.DUE, False) == plan_pass.DRAFT
    assert plan_pass.waits_on(goal, None, review_run.NONE, False) == plan_pass.FIRST_RUN
    assert plan_pass.waits_on(goal, None, review_run.NONE, True) == plan_pass.CHOICE
    assert plan_pass.waits_on(goal, plan, review_run.DUE, False, approving=True) == plan_pass.APPROVING
    assert plan_pass.waits_on(goal, plan, review_run.RUNNING, False) == plan_pass.REVIEWING
    assert plan_pass.waits_on(goal, plan, review_run.DUE, False) == plan_pass.REVIEW_DUE
    for stands in (review_run.NONE, review_run.UNFINISHED, review_run.BLOCKED, review_run.PASSED):
        assert plan_pass.waits_on(goal, plan, stands, False) == plan_pass.DECISION
    # A goal with a plan never waits on a first run, whatever else is empty: that is what planned one again.
    assert plan_pass.STARTS_FIRST_RUN == (plan_pass.FIRST_RUN, plan_pass.CHOICE)
    assert {plan_pass.waits_on(goal, plan, s, c) for s in ("", "due", "running") for c in (True, False)}.isdisjoint(
        plan_pass.STARTS_FIRST_RUN
    )


def test_a_goal_whose_plan_waits_for_approval_is_never_planned_again_by_the_pass(world):  # noqa: F811
    """The regression itself: its plan was saved by the page's read, and each pass after that started a new
    planning run."""
    client, events, _, tasks = world
    goal = _made(client, autonomy="full")
    shown = _planned(client, events, tasks, goal, [draft("store")])
    assert shown["decision"]["state"] == "ready" and shown["planning_task_id"] is None
    assert plan_pass.now(_goal(client, goal)) == plan_pass.DECISION
    before = _seen(events, tasks, goal)

    _passes(client, 3)

    assert _seen(events, tasks, goal) == before, "a plan that waits for its owner starts nothing"
    assert len(_planning_tasks(tasks, goal)) == 1 and _plan(client, goal)["plan"]["version"] == 1


def test_a_goal_still_being_planned_is_left_to_its_planning_task(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client)
    assert plan_pass.now(_goal(client, goal)) == plan_pass.DRAFT
    before = _seen(events, tasks, goal)

    _passes(client, 3)

    assert _seen(events, tasks, goal) == before


def test_a_goal_whose_first_planning_run_never_started_gets_one_and_only_one(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client)
    # As a start that failed leaves it: planning, with no plan and no planning task.
    lost = _planning_tasks(tasks, goal)[0]
    del tasks.tasks[lost["id"]]
    with db.connect(autocommit=True) as conn:
        plans.set_plan_task(conn, goal["id"], None)
    assert plan_pass.now(_goal(client, goal)) == plan_pass.FIRST_RUN
    assert plan_pass.first_run_missing(_goal(client, goal))

    _passes(client, 3)

    started = _planning_tasks(tasks, goal)
    assert len(started) == 1 and _goal(client, goal)["plan_task_id"] == started[0]["id"]
    # It ends with a plan, and from then on the goal has one: nothing starts another.
    _planned(client, events, tasks, goal, [draft("store")])
    _passes(client, 3)
    assert len([t for t in _planning_tasks(tasks, goal) if not is_plan_review(t)]) == 1


def test_a_plan_that_cannot_be_approved_waits_for_its_owner_and_is_not_planned_again(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="ask", adversarial_review=True)
    # A planning run that drafted nothing saves a plan with no tasks and why.
    shown = _planned(client, events, tasks, goal, [])
    assert shown["plan"] is not None and shown["decision"]["state"] != "ready"
    before = _seen(events, tasks, goal)

    _passes(client, 3)

    assert _seen(events, tasks, goal) == before


def test_a_plan_the_pages_read_saved_is_reviewed_at_the_next_pass_and_then_rests(world):  # noqa: F811
    """The plan's page saves an ended planning task's plan. The pass then started a new planning run before the
    review had its turn, so with the page open no plan was ever reviewed."""
    client, events, _, tasks = world
    goal = _made(client, autonomy="ask", adversarial_review=True)
    shown = _planned(client, events, tasks, goal, [draft("store"), draft("api")])
    assert "about to check this version" in shown["decision"]["says"]
    assert plan_pass.now(_goal(client, goal)) == plan_pass.REVIEW_DUE

    _passes(client)

    review = _review_task(tasks, goal)
    assert review["external_ref"] == f"plan-review:{goal['id']}:1"
    assert plan_pass.now(_goal(client, goal)) == plan_pass.REVIEWING
    assert "is checking the plan" in _plan(client, goal)["decision"]["says"]
    before = _seen(events, tasks, goal)
    _passes(client, 3)
    assert _seen(events, tasks, goal) == before, "a running review is waited for, and nothing else starts"

    # It ends clean: the pass reads it, and the plan waits for its owner with nothing more started.
    _review_ends(events, review, CLEAN)
    _passes(client)
    done = _plan(client, goal)
    assert done["review"]["state"] == "done" and done["decision"]["buttons"][0]["action"] == "approve_plan"
    before = _seen(events, tasks, goal)
    _passes(client, 3)
    assert _seen(events, tasks, goal) == before
    assert len(_planning_tasks(tasks, goal)) == 2, "one planning run and one review"


def test_a_review_that_finds_what_blocks_sends_the_planner_back_once_and_reviews_the_result(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="ask", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store"), draft("api")])
    _passes(client)
    _review_ends(events, _review_task(tasks, goal), {"verdict": "changes", "summary": "Order.", "findings": [ORDER]})

    _passes(client)

    revising = _plan(client, goal)
    revision = tasks.tasks[revising["planning_task_id"]]
    assert revision["external_ref"].endswith(":1:review1") and planning_spend.is_unasked(revision)
    before = _seen(events, tasks, goal)
    _passes(client, 3)
    assert _seen(events, tasks, goal) == before, "the revision is waited for"

    # The revised plan is saved by the page's read, as in production, and its review starts at the next pass.
    _planned(client, events, tasks, goal, [draft("api", ("store",))])
    _passes(client)
    again = _review_task(tasks, goal)
    assert again["external_ref"] == f"plan-review:{goal['id']}:2"
    _review_ends(events, again, {**CLEAN, "previous": [{"id": "r1-1", "fixed": True}]})
    _passes(client, 3)

    done = _plan(client, goal)
    assert done["review"]["rounds"] == 2 and done["review"]["counts"]["open"] == 0
    assert done["decision"]["buttons"][0]["action"] == "approve_plan"
    kinds_of = sorted("review" if is_plan_review(t) else "plan" for t in _planning_tasks(tasks, goal))
    assert kinds_of == ["plan", "plan", "review", "review"], "a plan, its review, one revision and its review"


def test_a_yolo_goals_plan_is_reviewed_then_approved_with_no_step_asked_of_its_owner(world, yolo_offered):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="yolo", adversarial_review=True)
    assert _goal(client, goal)["adversarial_review"] is True
    shown = _planned(client, events, tasks, goal, [draft("store")])
    # Nothing of what Muxxy does itself is offered or said: the page draws no decision for it.
    assert shown["decision"]["quiet"] is True and shown["decision"]["buttons"] == []
    assert "link" not in shown["decision"] and shown["decision"]["review_button"] is None
    assert shown["decision"]["starts"] == "starts once Muxxy has approved the plan"

    _passes(client)

    review = _review_task(tasks, goal)
    reviewing = _plan(client, goal)
    assert reviewing["review"]["state"] == "running" and reviewing["status"] == "planning"
    assert reviewing["decision"]["quiet"] is True and "link" not in reviewing["decision"]
    _passes(client, 2)
    assert _goal(client, goal)["status"] == "planning", "never approved while its review runs"

    _review_ends(events, review, CLEAN)
    _passes(client)

    assert _goal(client, goal)["status"] == "active", "reviewed clean, so Muxxy approved it"
    assert [e[1]["action"] for e in events.events if e[0] == "plan_step_taken"] == ["approve_plan"]
    assert len(_planning_tasks(tasks, goal)) == 2, "one planning run and one review, and no more"


def test_a_yolo_goals_plan_is_never_approved_unreviewed_when_its_review_cannot_start(world, yolo_offered, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="yolo", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store")])
    # No reviewer of another model family than the planner's: the review cannot start.
    monkeypatch.setattr(plan_review, "reviewers", lambda: ["harness:pi-review/claude:claude-opus-5-5"])

    _passes(client, 3)

    shown = _plan(client, goal)
    assert shown["status"] == "planning" and shown["approved_at"] is None
    assert shown["review"]["state"] == "failed" and shown["review"]["started"] is False
    assert "no reviewer of another model family" in shown["review"]["summary"]
    assert [b["action"] for b in shown["asks"]["buttons"]] == ["review_plan", "approve_plan", "replan"]
    assert "Its review did not start, so no second model has checked this plan." in shown["asks"]["says"]
    assert not [e for e in events.events if e[0] == "plan_step_taken"]
    assert len(_planning_tasks(tasks, goal)) == 1, "no review task could be made, and no plan was made again"
    # Muxxy tried the review once and was refused: the plan is its owner's at once, with the buttons and why.
    assert yolo.tries(goal["id"], "review_plan") == 1
    assert "no reviewer of another model family" in yolo.failed(goal["id"], "review_plan", 1)
    decision = shown["decision"]
    assert "quiet" not in decision and "acts" not in decision
    assert decision["says"].startswith(yolo.COULD_NOT) and "Its review did not start" in decision["says"]
    assert [b["action"] for b in decision["buttons"]] == ["review_plan", "approve_plan", "replan"]
    assert [n["action"] for n in needs.by_id(goal["id"], tasks)[1]] == ["approve_plan"], "and it is asked of them"


def test_a_yolo_goal_whose_review_fails_tries_it_once_more_and_then_hands_the_plan_to_its_owner(world, yolo_offered):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="yolo", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store")])
    _passes(client)
    first = _review_task(tasks, goal)
    _review_ends(events, first, None, status="failed")

    # The planner reads the failed review, and Muxxy takes the plan's first button: the review, once more.
    _passes(client)
    second = _review_task(tasks, goal)
    assert second["id"] != first["id"] and planning_spend.is_unasked(second), "Muxxy's own run, counted as such"
    assert [e[1]["action"] for e in events.events if e[0] == "plan_step_taken"] == ["review_plan"]
    assert _plan(client, goal)["decision"]["quiet"] is True
    _review_ends(events, second, None, status="failed")
    _passes(client, 3)

    shown = _plan(client, goal)
    assert shown["status"] == "planning" and shown["approved_at"] is None, "never approved unreviewed"
    assert len(_planning_tasks(tasks, goal)) == 3, "one planning run and two reviews, and no more"
    decision = shown["decision"]
    assert "quiet" not in decision and decision["says"].startswith(yolo.STOPS["review_plan"])
    assert [b["action"] for b in decision["buttons"]] == ["review_plan", "approve_plan", "replan"]
    assert [n["action"] for n in needs.by_id(goal["id"], tasks)[1]] == ["approve_plan"]
    # Its owner asks for the review, and a clean one lets Muxxy approve the plan.
    assert client.post(f"/v1/goals/{goal['id']}/plan/review", headers=OPERATOR).status_code == 200
    _review_ends(events, _review_task(tasks, goal), CLEAN)
    _passes(client)
    assert _goal(client, goal)["status"] == "active"


def test_a_review_that_did_not_finish_is_offered_first_and_runs_again_on_the_same_version(world):  # noqa: F811
    """Review again on a version whose review failed was refused: the version already had a review."""
    client, events, _, tasks = world
    goal = _made(client, autonomy="ask", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store")])
    _passes(client)
    failed = _review_task(tasks, goal)
    _review_ends(events, failed, None, status="failed")
    _passes(client)

    shown = _plan(client, goal)
    assert shown["review"]["state"] == "failed" and shown["review"]["started"] is True
    assert plan_review.standing(_goal(client, goal), shown["plan"]) == review_run.UNFINISHED
    assert [b["action"] for b in shown["decision"]["buttons"]] == ["review_plan", "approve_plan", "replan"]
    assert shown["decision"]["buttons"][1]["label"] == "Approve without a review"
    assert "Its review did not finish, so no second model has checked this plan." in shown["decision"]["says"]
    assert shown["decision"]["review_button"] is None and shown["decision"]["review_again"] is None, "offered once"
    before = _seen(events, tasks, goal)
    _passes(client, 3)
    assert _seen(events, tasks, goal) == before, "the planner does not run a failed review again by itself"

    again = client.post(f"/v1/goals/{goal['id']}/plan/review", headers=OPERATOR)

    assert again.status_code == 200, again.text
    assert again.json()["review"]["state"] == "running" and again.json()["review"]["version"] == 1
    rerun = _review_task(tasks, goal)
    assert rerun["id"] != failed["id"]
    assert rerun["external_ref"] == f"plan-review-asked:{goal['id']}:1:after-{failed['id']}"
    _review_ends(events, rerun, CLEAN)
    _passes(client)
    done = _plan(client, goal)
    assert done["review"]["state"] == "done" and done["decision"]["buttons"][0]["action"] == "approve_plan"


def test_a_review_owed_that_has_not_started_in_time_reads_as_not_reviewed(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="ask", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store")])
    goal = _goal(client, goal)
    with db.connect(autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"])

    assert plan_review.standing(goal, plan) == review_run.DUE
    later = datetime.now(UTC) + timedelta(seconds=plan_review.DUE_SECONDS + 1)
    assert plan_review.standing(goal, plan, later) == review_run.UNFINISHED
    # A goal that asks for no review is owed none, however old its plan.
    assert plan_review.standing({**goal, "adversarial_review": False}, plan, later) == review_run.NONE


def test_resuming_a_paused_planning_goal_shows_the_plan_it_has_and_plans_nothing(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="full")
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).status_code == 200

    resumed = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "planning" and resumed.json()["plan_task_id"] is None
    assert len(_planning_tasks(tasks, goal)) == 1 and _plan(client, goal)["plan"]["version"] == 1


def test_no_planning_run_starts_for_a_goal_that_started_too_many_in_an_hour(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, autonomy="full")
    _planned(client, events, tasks, goal, [draft("store")])
    now = datetime.now(UTC)
    for n in range(planning_spend.MAX_RUNS_AN_HOUR):
        made = tasks.create(external_ref=f"plan:{goal['id']}:loop{n}", task_type="plan", goal_id=goal["id"])
        made.update(status="closed", created_at=(now - timedelta(minutes=n)).isoformat())

    assert "planning the goal over and over" in planning_spend.runaway(goal["id"], tasks)
    assert planning_spend.refusal(_goal(client, goal), planning.settings(), tasks, events) is not None
    # Whoever asks: a person's Plan again is refused too, with what to do. Its note is kept as a change, so that
    # answer says why no run started, and the next run takes the note in.
    asked = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "again"}, headers=OPERATOR)
    assert asked.status_code == 202 and "cancel the goal if it goes on, and report it" in asked.json()["said"][0]
    bare = client.post(f"/v1/goals/{goal['id']}/replan", headers=OPERATOR)
    assert bare.status_code >= 400 and "cancel the goal if it goes on, and report it" in bare.text
    with pytest.raises(plan_review.ReviewError, match="the plan was not reviewed: this goal started"):
        asyncio.run(
            plan_review.maybe_start(_goal(client, goal), _plan(client, goal)["plan"], tasks, events, asked_by="dave")
        )
    # Runs older than an hour are not counted.
    for task in tasks.tasks.values():
        if "loop" in task["external_ref"]:
            task["created_at"] = (now - timedelta(hours=2)).isoformat()
    assert planning_spend.runaway(goal["id"], tasks) is None


def test_every_start_of_a_planning_run_says_whether_the_planner_started_it_itself():
    """A run the planner started was once recorded as its owner's, so the limit on what planning spends without
    asking counted none of them. `unasked` has no default: each call says."""
    planner = Path(planning.__file__).parent
    missing = []
    for path in sorted(planner.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            named = isinstance(func, ast.Attribute) and func.attr == "start" and ast.unparse(func.value) == "planning"
            local = path.name == "planning.py" and isinstance(func, ast.Name) and func.id == "start"
            if (named or local) and not any(k.arg == "unasked" for k in node.keywords):
                missing.append(f"{path.name}:{node.lineno}")
    assert not missing, f"{missing}: say unasked=True for a run the planner starts itself, or unasked=False"


def test_a_yolo_plan_that_holds_nothing_for_its_owner_is_quiet_and_one_that_does_speaks(yolo_offered):
    goal = {"id": "g-quiet", "autonomy": "yolo", "status": "planning", "owner": "ana@example.com"}
    plan = {"version": 1}
    waits = {"state": "improving", "says": "A second model is checking the plan for problems.", "buttons": []}
    link = {"action": "approve_plan", "label": "Approve now"}
    review_button = {"action": "review_plan", "label": "Review this plan"}

    quiet = yolo.for_page(goal, plan, {**waits, "link": link, "review_button": review_button})
    assert quiet["quiet"] is True and "link" not in quiet and quiet["review_button"] is None

    # A question about a task that loosens a guard is asked at every autonomy.
    asks = yolo.for_page(goal, plan, {"state": "asks", "says": "Answer its question.", "buttons": []})
    assert "quiet" not in asks
    # A step it stopped at is its owner's: the budget.
    budget = {"state": "ready", "says": "3 tasks.", "buttons": [{"action": "raise_budget", "label": "Raise"}]}
    assert "quiet" not in yolo.for_page(goal, plan, budget) and yolo.for_page(goal, plan, budget)["buttons"]
    # With no plan yet there is nothing else on the page: it says the planner is writing one.
    assert "quiet" not in yolo.for_page(goal, None, {"state": "drafting", "says": "Writing.", "buttons": []})
    # Any other autonomy keeps its decision as it is.
    assert yolo.for_page({**goal, "autonomy": "full"}, plan, {**waits, "link": link})["link"] == link


def _empty_plan(goal_id: str) -> None:
    """A plan that leaves out its one issue and adds no task, as the planner saves it: refused as doing nothing."""
    issue = {"ref": "github:o/r#1", "repo": "o/r", "title": "t"}
    item = {"ref": issue["ref"], "decision": "leave_out", "reason": "Done.", "depends_on": [], "replaced_by": []}
    with db.connect(autocommit=True) as conn:
        plans.set_plan_task(conn, goal_id, None)
        plans.save(conn, goal_id, [], [plans.DOES_NOTHING], "planned", "planner", items=[item], issues=[issue])


def test_a_system_health_goal_whose_plan_does_nothing_keeps_the_reason_on_its_problem(world):  # noqa: F811
    from meta_harness.health import rules, verifying

    from .test_health_send import _clear, _filed, _row, health_goal

    # A System health goal still open from before the Self-healing system goal, planning, as one was made, and no
    # problem left by a test before this one on the same database.
    _clear()
    signature, ref = _filed()
    goal = health_goal(signature, ref)
    _empty_plan(goal["id"])

    why = plan_pass.empty_health_plan({**goal, "plan_task_id": None})

    assert why and "would do nothing" in why
    assert _row(signature)["fix_error"] == why
    # The planner then cancels the goal, and the next sweep sends the problem back to filed with that reason.
    from meta_harness.planner import store as planner_store

    with db.connect(autocommit=True) as conn:
        planner_store.update(conn, goal["id"], status="canceled")
    assert verifying.follow_tasks(None) == [signature]
    row = _row(signature)
    assert (row["state"], row["goal_ended_status"], row["fix_error"]) == (rules.FILED, "canceled", why)
    _clear()


def test_a_persons_goal_with_the_same_plan_still_asks_for_plan_again(world):  # noqa: F811
    client = world[0]
    goal = _made(client)
    _empty_plan(goal["id"])

    assert plan_pass.empty_health_plan(_goal(client, goal)) is None
    assert [n["action"] for n in needs.by_id(goal["id"], world[3])[1]] == ["fix_plan"]
