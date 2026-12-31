# Created by the meta-harness in run t-b6972bb4aaac:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A need's button is decided in planner/actions.py: an issue too large for one run asks nobody at any level while
Muxxy has a try left to split it (issue_standing.with_tries). One Muxxy did not split asks the person to split it or
run it."""

import pytest

from meta_harness.planner import actions, issue_standing

LARGE = {
    "ref": "mh:i-2",
    "state": "open",
    "task_id": None,
    "held_reason": "it is too large for one run, and Muxxy could not split it: busy. Press Split, or Run as one task",
    "held_kind": "size",
}
TRY_LEFT = {**LARGE, "ref": "mh:i-1", issue_standing.TRIES_AGAIN: ""}


def _goal(autonomy: str) -> dict:
    return {"id": "g-1", "status": "active", "autonomy": autonomy, "label": "mh:x"}


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_an_issue_muxxy_splits_itself_asks_nobody_and_one_it_did_not_split_asks_the_person(autonomy):
    asked = [need["ref"] for need in actions.for_goal(_goal(autonomy), [TRY_LEFT, LARGE], [])]
    assert asked == ["mh:i-2"]


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_a_model_picked_need_on_an_issue_muxxy_splits_itself_is_dropped(autonomy):
    need = {"what": "Look.", "ref": "mh:i-1", "action": "open_issue"}
    assert actions.actionable([need], _goal(autonomy), [TRY_LEFT], []) == []
