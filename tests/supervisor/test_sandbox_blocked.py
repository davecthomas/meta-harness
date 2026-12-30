# Created by the meta-harness in run t-9244f03ac458:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A run the agent ended with its blocked tool because the sandbox refused what the work needs is asked of a person
once: no stronger model, no split. One whose sandbox broke is retried as any failure outside the task is."""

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
    "reason_facts": {"run": 1, "what": WHAT, "needs": NEEDS, "block": failures.REFUSED},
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


BROKE = {
    "status": "failed",
    "status_reason": 'run 1 stopped because its task sandbox stopped working: every call returns only "..."; it needs '
    "a sandbox whose tools answer",
    "reason_kind": "sandbox_broke",
    "reason_facts": {"run": 1, "what": 'every call returns only "..."', "needs": "a sandbox whose tools answer"},
}


@pytest.mark.parametrize("level", LEVELS)
def test_a_sandbox_that_broke_is_retried_without_asking_at_standard_and_above_and_offered_first_at_chill(level):
    read = failures.of(BROKE)
    assert (read.cause, read.kind, read.lift, read.permission) == ("sandbox_broke", failures.TRANSIENT, "retry", None)
    decision = decide(_facts(BROKE, level))
    if level == "ask":
        assert (decision.owner, decision.kind, decision.moves[0]) == ("operator", "asked_first", "retry")
    else:
        assert (decision.owner, decision.action, decision.situation) == ("supervisor", "retry", "retry_due")


@pytest.mark.parametrize("said_as", ["its task sandbox", "its sandbox"])
def test_a_record_without_its_cause_is_read_from_the_sentence_as_written_now_and_before(said_as):
    record = {"status": "failed", "status_reason": BROKE["status_reason"].replace("its task sandbox", said_as)}
    assert f"because {said_as} stopped working" in record["status_reason"]
    assert failures.of(record).kind == failures.TRANSIENT


def test_a_sandbox_that_broke_is_worded_as_its_own_stop_with_the_agents_words():
    from meta_harness.supervisor import explain

    card = explain.diagnose(BROKE)
    assert card["kind"] == "sandbox_broke"
    assert "its task sandbox stopped working" in card["cause"] and 'returns only "..."' in card["cause"]
    assert card["fix"] == explain.RETRY
    assert said.stop(card) == (card["cause"], card["fix"])
