# Created by the meta-harness in run t-1b8ad40860cc:run-2 on harness:pi-lean/claude:claude-sonnet-5-5.

"""An issue waiting for a plan that Muxxy makes by itself offers no Plan again (actions.lifts_itself)."""

import pytest

from meta_harness.planner import actions, progress

LINK = {
    "ref": "mh:i-1",
    "repo": "o/r",
    "state": "open",
    "held_reason": "This issue joined the goal after its plan was approved.",
    "held_kind": "after_plan",
}


def _goal(autonomy: str, watch: dict | None) -> dict:
    return {"id": "g-1", "status": "active", "autonomy": autonomy, "watch": watch}


def _card(goal: dict) -> dict:
    (row,) = progress.issues_progress([dict(LINK)], [], [], (), goal)
    return row


@pytest.mark.parametrize("autonomy", ["chill", "standard", "assertive", "yolo"])
def test_a_watching_goals_new_issue_offers_no_plan_again(autonomy):
    goal = _goal(autonomy, {"label": "muxxy"})

    assert actions.lifts_itself(goal, LINK)
    card = _card(goal)
    assert card["held_buttons"] == []
    assert card["held_said"]["text"].startswith("Muxxy is planning this issue.")


def test_a_yolo_goal_that_watches_nothing_offers_no_plan_again_and_does_not_say_press_it():
    goal = _goal("yolo", None)

    card = _card(goal)

    assert actions.lifts_itself(goal, LINK)
    assert card["held_buttons"] == []
    assert "Press Plan again" not in card["held_said"]["text"]


@pytest.mark.parametrize("autonomy", ["chill", "standard"])
def test_a_goal_that_asks_and_watches_nothing_keeps_plan_again(autonomy):
    goal = _goal(autonomy, None)

    card = _card(goal)

    assert not actions.lifts_itself(goal, LINK)
    assert card["held_buttons"] != []
    assert "Press Plan again" in card["held_said"]["text"]
