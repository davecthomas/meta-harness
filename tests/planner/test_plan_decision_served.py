"""The plan's decision carries everything a page draws about the plan: its buttons at each autonomy, which review
findings block, whether a review is offered again, and an approved plan's Plan again. No page works these out."""

import pytest

from meta_harness.planner import actions, review_run, yolo

AUTONOMY = ("ask", "standard", "full", "yolo")
PLAN = {"version": 2, "drafts": [{"draft_id": "a"}], "invalid": []}
OPEN_BLOCKING = {"id": "r1-1", "status": "open", "severity": "blocking", "says": "a problem"}
OPEN_ADVICE = {"id": "r1-2", "status": "open", "severity": "advice", "says": "a thought"}
FIXED = {"id": "r1-3", "status": "fixed", "severity": "blocking", "says": "was wrong"}
REVISED = {"id": "r1-4", "status": "revised", "severity": "advice", "says": "was unclear"}
DISMISSED = {"id": "r1-5", "status": "dismissed", "severity": "blocking", "says": "not a problem"}


def _goal(autonomy: str, status: str = "planning", **more: object) -> dict:
    return {"id": "g-1", "status": status, "autonomy": autonomy, "plan_task_id": None, **more}


def _actions(decision: dict) -> list[str]:
    return [button["action"] for button in decision["buttons"]]


@pytest.fixture
def yolo_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """YOLO is offered, and no step has been claimed yet: Muxxy is about to take the plan's first step."""
    monkeypatch.setattr(yolo, "allowed", lambda: True)
    monkeypatch.setattr(yolo, "taken_at", lambda goal_id, action, version: None)


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_a_ready_plan_is_the_owners_to_approve_below_yolo_and_muxxys_at_yolo(autonomy: str, yolo_on: None) -> None:
    goal = _goal(autonomy)
    decision = actions.plan_decision(goal, PLAN, review={"state": "failed", "version": 2, "findings": []})
    shown = yolo.for_page(goal, PLAN, decision)
    if autonomy == "yolo":
        # Muxxy approves it itself: no button, no review offered in its place, and the page says what it does.
        assert shown["buttons"] == [] and shown["acts"] == "approve_plan"
        assert shown["says"] == yolo.DOING["approve_plan"]
        assert shown["review_button"] is None and shown["review_again"] is None
    else:
        assert _actions(shown)[0] == "approve_plan", "approving is the owner's, and it is the recommended step"
        assert shown["review_again"]["action"] == "review_plan", "a review that did not finish is offered again"
        assert shown["review_button"]["label"] == "Review again"
        assert "acts" not in shown


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_a_plan_that_cannot_be_approved_is_replanned_by_its_owner_below_yolo_and_by_muxxy_at_yolo(
    autonomy: str, yolo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(actions, "invalid_said", lambda goal, plan: ["It is too big."])
    goal = _goal(autonomy)
    plan = {**PLAN, "invalid": ["too big"]}
    monkeypatch.setattr(yolo, "tries", lambda goal_id, action: 0)
    shown = yolo.for_page(goal, plan, actions.plan_decision(goal, plan))
    if autonomy == "yolo":
        assert shown["buttons"] == [] and shown["says"] == yolo.DOING["replan"], "no Plan again while Muxxy replans"
    else:
        assert _actions(shown) == ["replan"]


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_while_the_planner_drafts_the_note_says_what_happens_next_at_the_goals_autonomy(autonomy: str) -> None:
    goal = _goal(autonomy, plan_task_id="t-1")
    note = actions.plan_decision(goal, {**PLAN, "invalid": ["x"]})["note"]
    if autonomy == "yolo":
        assert note.startswith("Version 2 had problems, so Muxxy is planning again.")
        assert "Muxxy approves the plan itself" in note
    else:
        assert note.startswith("Version 2 stays below") and note.endswith("No task starts until you approve a plan.")
    assert actions.plan_decision(_goal(autonomy), PLAN)["note"] == "", "said only while the planner drafts"


def test_the_findings_are_grouped_as_the_page_draws_them_and_the_decision_is_about_those_that_block() -> None:
    review = {
        "state": "done",
        "version": 2,
        "counts": {"found": 5, "open": 2},
        "findings": [OPEN_BLOCKING, OPEN_ADVICE, FIXED, REVISED, DISMISSED],
    }
    assert review_run.groups(review["findings"]) == {
        "blocking": ["r1-1"],
        "advice": ["r1-2"],
        "fixed": ["r1-3", "r1-4"],
        "dismissed": ["r1-5"],
    }
    decision = actions.plan_decision(_goal("standard"), PLAN, review=review)
    # Legacy, for one release: a page on the bundle before the review served its own groups reads them here. A later
    # pull request removes the field and this assertion.
    assert decision["findings"] == {"blocking": ["r1-1"], "advice": ["r1-2"], "fixed": ["r1-3", "r1-4"]}
    assert _actions(decision)[:2] == ["fix_findings", "approve_plan"]
    assert decision["buttons"][0]["label"].startswith("Fix it"), "one finding blocks"
    assert decision["review_first"] is True, "a review with a problem open is read before the tasks"
    assert decision["review_button"] is None, "a finished review of this version is not offered again"
    settled = {**review, "counts": {"found": 1, "open": 0}, "findings": [FIXED]}
    assert actions.plan_decision(_goal("standard"), PLAN, review=settled)["review_first"] is False


def test_the_review_button_says_whether_this_version_was_reviewed() -> None:
    goal = _goal("standard")
    none = actions.plan_decision(goal, PLAN, review_usd="3.00")
    assert none["review_button"] == {"action": "review_plan", "label": "Review this plan (up to $3)"}
    older = actions.plan_decision(goal, PLAN, review={"state": "done", "version": 1, "findings": []})
    assert older["review_button"]["label"] == "Review this plan" and older["review_again"] is None
    running = actions.plan_decision(goal, PLAN, review={"state": "running", "version": 2, "findings": []})
    assert running["review_button"] is None and running["review_first"] is True
    canceled = actions.plan_decision(goal, PLAN, review={"state": "canceled", "version": 2, "findings": []})
    assert canceled["review_again"]["says"] == "The plan review did not finish, so this plan has not been reviewed."


@pytest.mark.parametrize("autonomy", AUTONOMY)
@pytest.mark.parametrize("status", ["active", "stalled"])
def test_an_approved_plan_of_a_goal_with_work_going_on_offers_plan_again_at_every_autonomy(
    autonomy: str, status: str, yolo_on: None
) -> None:
    # Muxxy plans again by itself only while a goal is planning: once it runs, planning again is the owner's.
    goal = _goal(autonomy, status, plan_approved_at="2026-12-01T10:00:00Z")
    shown = yolo.for_page(goal, PLAN, actions.plan_decision(goal, PLAN, planning_usd="4.00"))
    assert shown["state"] == "approved" and shown["planning"] is False
    assert shown["buttons"] == [{"action": "replan", "label": "Plan again (up to $4)"}]
    assert shown["review_button"] is None and shown["review_again"] is None


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_an_approved_plan_of_a_goal_that_only_planned_offers_plan_again_at_every_autonomy(
    autonomy: str, yolo_on: None
) -> None:
    # Its route takes it back to planning (goal_moves.replannable), so its owner need not send a change or build a
    # plan they no longer want to get a new one.
    goal = _goal(autonomy, "paused", stops_after="plan", plan_approved_at="2026-12-01T10:00:00Z")
    shown = yolo.for_page(goal, PLAN, actions.plan_decision(goal, PLAN, planning_usd="4.00"))
    assert shown["state"] == "approved" and shown["planning"] is False
    assert shown["buttons"] == [{"action": "replan", "label": "Plan again (up to $4)"}]


@pytest.mark.parametrize("status", ["met", "canceled", "paused", "budget_exhausted"])
def test_an_approved_plan_of_any_other_goal_offers_nothing(status: str) -> None:
    goal = _goal("standard", status, plan_approved_at="2026-12-01T10:00:00Z")
    assert actions.plan_decision(goal, PLAN)["buttons"] == []


SPEND_STOP = "planning has spent $5.00 of the $5 it may spend on this goal without asking"


def test_a_plan_yolo_stopped_at_serves_its_own_state_and_says_it_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Both places YOLO stops on the plan: a version it cannot approve or that stopped at a limit, and a review
    # that left serious problems open. Each waits for its owner, so neither says Muxxy is still at work.
    monkeypatch.setattr(actions, "invalid_said", lambda goal, plan: ["It is too big."])
    goal = _goal("yolo")
    review = {"state": "done", "version": 2, "counts": {"found": 1, "open": 1}, "findings": [OPEN_BLOCKING]}
    stops = [
        actions.plan_decision(goal, {**PLAN, "invalid": ["too big"]}, yolo_stop=SPEND_STOP),
        actions.plan_decision(goal, {**PLAN, "stopped_at": "turns"}, yolo_stop=SPEND_STOP),
        actions.plan_decision(goal, PLAN, review=review, yolo_stop=SPEND_STOP),
    ]
    for stop in stops:
        assert stop["state"] == "stopped"
        assert stop["says"] == f"YOLO stopped: {SPEND_STOP}."
        assert _actions(stop)[0] == "replan"


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_a_planner_task_that_has_not_started_still_serves_waiting(autonomy: str) -> None:
    # Muxxy is at work on it: the page says the AI is planning, and reads the plan again until the task starts.
    assert actions.plan_decision(_goal(autonomy), None)["state"] == "waiting"
    assert actions.plan_decision(_goal(autonomy), None, yolo_stop=SPEND_STOP)["state"] == "waiting"
