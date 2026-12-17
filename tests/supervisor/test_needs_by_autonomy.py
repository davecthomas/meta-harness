# Created by the meta-harness in run t-b6972bb4aaac:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A need's button is decided in planner/actions.py: an issue the issue builder could not make ready as its goal
took it in (gaps) asks nobody at any level, since Muxxy tries again itself (taking_in.py). One too large for one run
that Muxxy did not split asks the person to split it or run it."""

import pytest

from meta_harness.planner import actions

GAPS = {
    "ref": "mh:i-1",
    "state": "open",
    "task_id": None,
    "held_reason": "Muxxy could not check its size: busy. It tries again at 10:20 UTC",
    "held_kind": "gaps",
}
LARGE = {
    "ref": "mh:i-2",
    "state": "open",
    "task_id": None,
    "held_reason": "it is too large for one run, and Muxxy could not split it: busy. Press Split, or Run as one task",
    "held_kind": "size",
}


def _goal(autonomy: str) -> dict:
    return {"id": "g-1", "status": "active", "autonomy": autonomy, "label": "mh:x"}


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_an_issue_muxxy_could_not_make_ready_asks_nobody_and_one_it_did_not_split_asks_the_person(autonomy):
    asked = [need["ref"] for need in actions.for_goal(_goal(autonomy), [GAPS, LARGE], [])]
    assert asked == ["mh:i-2"]


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_a_model_picked_need_on_an_issue_muxxy_makes_ready_itself_is_dropped(autonomy):
    need = {"what": "Look.", "ref": "mh:i-1", "action": "open_issue"}
    assert actions.actionable([need], _goal(autonomy), [GAPS], []) == []
