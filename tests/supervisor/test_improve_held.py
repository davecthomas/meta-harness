"""A document's fix whose pull request changes other files too waits on its owner, at every level of autonomy
(run_service/document_fix.py, planner/document_improve.py). The fix of a reviewing goal's document is seen through
its merge as an active goal's task is, so Chill and Standard leave the merge to the person, and Assertive and YOLO
merge it once its checks and review pass."""

import pytest

from meta_harness import said
from meta_harness.planner import document_improve
from meta_harness.planner.store import MERGES_ITSELF
from meta_harness.run_service.document_fix import IMPROVE_HELD
from meta_harness.supervisor import failures, moves
from meta_harness.supervisor.rules import Facts, decide

HELD = (
    f"{IMPROVE_HELD}: it fixes the document docs/exports.md and changes src/app.py too. Muxxy merges a document's "
    "fix only when it changes the document alone. Read the change, then use Merge on the task's page."
)


def _ready(auto_merge: bool, **facts) -> Facts:
    return Facts("ready", pull="open", goal="active", auto_merge=auto_merge, mergeable="clean", **facts)


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_a_fix_that_merges_by_itself_at_its_level_is_merged_and_a_held_one_never_is(autonomy):
    merges_itself = autonomy in MERGES_ITSELF
    assert merges_itself is (autonomy in ("full", "yolo")), "Assertive and YOLO merge; Chill and Standard do not"

    clean = decide(_ready(merges_itself))
    assert (clean.owner, clean.action) == (("supervisor", "merge") if merges_itself else ("operator", ""))

    held = decide(_ready(merges_itself, improve_held=True))
    assert (held.owner, held.situation, held.action, held.kind) == (
        "operator",
        "improve_merge_held",
        "",
        "improve_merge_held",
    )
    assert "press Merge on the task's page" in held.ask


def test_the_hold_is_read_from_the_runs_words_and_its_first_step_is_merge():
    read = failures.from_words(HELD)
    assert read.improve_held and not read.held_for_operator
    assert moves.ranked("improve_merge_held", _ready(True, improve_held=True)) == ("merge", "open_pull_request")
    assert "improve_held" in said.RUN_KINDS and "improve_merge_held" in said.DECISION_KINDS


def test_a_goal_that_is_not_reviewing_is_read_as_it_stands():
    """The fix of a reviewing goal's document is read as active (tests/planner/test_document_improve.py)."""
    assert document_improve.goal_state({"id": "g-2", "status": "active"}, {"id": "t-2"}) == "active"
    assert document_improve.goal_state({"id": "g-3", "status": "paused"}, {"id": "t-3"}) == "paused"
    assert document_improve.goal_state(None, {"id": "t-4"}) == "none"
