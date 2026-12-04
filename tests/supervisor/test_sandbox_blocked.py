# Created by the meta-harness in run t-9244f03ac458:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A run the agent ended with its blocked tool is asked of a person once: no stronger model, no split."""

import pytest

from meta_harness import said
from meta_harness.supervisor import failures, moves
from meta_harness.supervisor.rules import SETS_ASIDE, Facts, decide

LEVELS = ("ask", "standard", "full", "yolo")
WHAT = "the sandbox refused api.example.com with a 403"
NEEDS = "egress to api.example.com"
BLOCKED = {
    "status": "failed",
    "status_reason": f"run 1 ended blocked: {WHAT}; it needs {NEEDS}",
    "reason_kind": "sandbox_blocked",
    "reason_facts": {"run": 1, "what": WHAT, "needs": NEEDS},
}
NOTHING = {
    "status": "failed",
    "status_reason": "run 1 finished, but pi changed nothing in o/r",
    "reason_kind": "nothing_changed",
    "reason_facts": {"run": 1},
}


def _facts(task: dict, autonomy: str) -> Facts:
    read = failures.of(task)
    return Facts(
        "failed",
        "none",
        "none",
        "active",
        "",
        False,
        True,
        False,
        autonomy=autonomy,
        failure=read.kind,
        permission=read.permission or "",
        blocked_what=task["reason_facts"].get("what", ""),
        blocked_needs=task["reason_facts"].get("needs", ""),
        stronger_left=True,
        split_left=True,
        drives_left=True,
        retry_due=True,
    )


def test_a_blocked_run_records_the_cause_sandbox_blocked_with_what_and_needs():
    read = failures.of(BLOCKED)
    assert read.cause == "sandbox_blocked" and read.known and read.kind == failures.PERMANENT
    assert read.permission == "sandbox" and read.outside is None and not read.restart
    assert failures.CAUSES["sandbox_blocked"].decision == "ask"


@pytest.mark.parametrize("level", LEVELS)
def test_a_blocked_run_asks_a_person_at_every_level_with_no_stronger_model_and_no_split(level):
    decision = decide(_facts(BLOCKED, level))
    assert (decision.owner, decision.situation, decision.kind) == (
        "operator",
        "needs_sandbox_change",
        "needs_sandbox_change",
    )
    assert not decision.action, "nothing the Task Manager runs: no retry, no stronger model, no split"
    assert decision.situation not in SETS_ASIDE
    assert decision.moves[:2] == ("edit_issue", "open_egress_setting")
    assert not {"retry_stronger", "split"} & set(decision.moves)
    assert set(decision.moves) <= set(moves.MOVES)


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("voice", [{"detail": d} for d in ("low", "medium", "high")])
def test_the_served_sentence_names_what_the_agent_needed(level, voice):
    decision = decide(_facts(BLOCKED, level))
    text = said.say("", voice, decision.kind, decision.facts).text
    assert NEEDS in text and said.leaks(text) == []
    if level in said.BRIEF_AT:
        assert NEEDS in said.brief("", voice, decision.kind, decision.facts)
    run = said.say(BLOCKED["status_reason"], voice, BLOCKED["reason_kind"], BLOCKED["reason_facts"]).text
    assert NEEDS in run and WHAT in run


@pytest.mark.parametrize("level", LEVELS)
def test_a_run_that_changed_nothing_without_blocked_is_still_permanent_and_not_asked_as_blocked(level):
    read = failures.of(NOTHING)
    assert (read.kind, read.cause, read.permission) == (failures.PERMANENT, "nothing_changed", None)
    decision = decide(_facts(NOTHING, level))
    assert decision.situation != "needs_sandbox_change"
