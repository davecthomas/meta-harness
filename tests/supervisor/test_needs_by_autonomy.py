# Created by the meta-harness in run t-b6972bb4aaac:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A need's button is decided in planner/actions.py, at the goal's autonomy: at Assertive and YOLO an issue held
for its gaps runs as it is (aside.runs_anyway), so no need asks the person to split it or run it. A large one stays
asked: auto_split.py hides its buttons while Muxxy splits it, and offers them again when that split is late."""

import pytest

from meta_harness.planner import actions

GAPS = {"ref": "mh:i-1", "state": "open", "task_id": None, "held_reason": "the goal is strict: no paths"}
LARGE = {"ref": "mh:i-2", "state": "open", "task_id": None, "held_reason": "sized large: 4 areas"}


def _goal(autonomy: str) -> dict:
    return {"id": "g-1", "status": "active", "autonomy": autonomy, "label": "mh:x"}


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_an_issue_held_for_its_gaps_is_the_persons_only_where_the_goal_asks(autonomy):
    asked = [need["ref"] for need in actions.for_goal(_goal(autonomy), [GAPS, LARGE], [])]
    if autonomy in ("full", "yolo"):
        assert asked == ["mh:i-2"]
    else:
        assert asked == ["mh:i-1", "mh:i-2"]


@pytest.mark.parametrize("autonomy", ["full", "yolo"])
def test_a_model_picked_need_on_an_issue_muxxy_runs_itself_is_dropped(autonomy):
    need = {"what": "Look.", "ref": "mh:i-1", "action": "open_issue"}
    assert actions.actionable([need], _goal(autonomy), [GAPS], []) == []
    assert [n["action"] for n in actions.actionable([need], _goal("standard"), [GAPS], [])] == ["split_or_run"]
