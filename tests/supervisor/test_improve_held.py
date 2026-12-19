"""A document's fix whose pull request changes other files too waits on its owner, at every level of autonomy
(run_service/document_fix.py, planner/document_improve.py). The fix of a reviewing goal's document is seen through
its merge as an active goal's task is, so Chill and Standard leave the merge to the person, and Assertive and YOLO
merge it once its checks and review pass."""

import pytest

from meta_harness import said
from meta_harness.planner.store import MERGES_ITSELF
from meta_harness.run_service.document_fix import HELD_WORDS
from meta_harness.supervisor import failures, loop, moves
from meta_harness.supervisor.rules import Facts, decide
from meta_harness.tasks import kinds

HELD = (
    f"{HELD_WORDS}: it fixes the document docs/exports.md and changes src/app.py too. Muxxy merges a document's "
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

    held = decide(_ready(merges_itself, held=failures.HELD_IMPROVE))
    assert (held.owner, held.situation, held.action, held.kind) == (
        "operator",
        "improve_merge_held",
        "",
        "improve_merge_held",
    )
    assert "press Merge on the task's page" in held.ask


def test_the_hold_is_read_from_the_kind_the_run_recorded_and_its_first_step_is_merge():
    task = {"status": "ready", "status_reason": HELD, "reason_kind": "improve_held", "reason_facts": {}}
    assert failures.of(task).held == failures.HELD_IMPROVE
    assert failures.HELD_KINDS[failures.HELD_IMPROVE] == "improve_held"
    assert moves.ranked("improve_merge_held", _ready(True, held=failures.HELD_IMPROVE)) == (
        "merge",
        "open_pull_request",
    )
    assert "improve_held" in said.RUN_KINDS and "improve_merge_held" in said.DECISION_KINDS


def test_a_merge_held_for_an_operator_is_read_from_its_kind_or_before_kinds_from_its_words():
    words = "review passed; held for an operator: it changes deploy/"
    assert (
        failures.of({"status": "ready", "status_reason": words, "reason_kind": "held_for_operator"}).held == "operator"
    )
    assert failures.from_words(words).held == failures.HELD_OPERATOR
    assert failures.from_words(HELD).held == "", "a document's fix's hold is read only from its recorded kind"


def test_a_goal_that_is_not_reviewing_is_read_as_it_stands():
    """The fix of a reviewing goal's document is read as active (tests/planner/test_document_improve.py)."""
    fix = {"id": "t-2", "kind": kinds.DOCUMENT_FIX}
    assert loop._goal_state({"id": "g-2", "status": "active"}, {"id": "t-2"}) == "active"
    assert loop._goal_state({"id": "g-3", "status": "paused"}, fix) == "paused"
    assert loop._goal_state({"id": "g-4", "status": "reviewing"}, fix) == "active"
    assert loop._goal_state({"id": "g-5", "status": "reviewing"}, {"id": "t-5", "kind": ""}) == "reviewing"
    assert loop._goal_state(None, fix) == "none"
