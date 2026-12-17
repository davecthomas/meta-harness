"""A stopped task's sentence says what stopped it, what would let it go on, and what Muxxy does now, and a wait
names the time Muxxy acts (VL-15038, docs/technical-design.md, "What Muxxy says")."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import said
from meta_harness.supervisor import moves, rules
from meta_harness.supervisor.rules import Facts, decide

TONE_DETAILS = [
    {"tone": tone, "detail": detail} for tone in said.voice_settings.TONES for detail in said.voice_settings.DETAILS
]


@pytest.mark.parametrize("stop", sorted(said.STOPS))
@pytest.mark.parametrize("kind", ["failed", "set_aside"])
def test_a_stopped_tasks_sentence_names_what_stopped_it_and_what_lets_it_go_on(kind: str, stop: str):
    found, goes_on = said.stopped(stop)
    for voice in TONE_DETAILS:
        text = said.say("", voice, kind, {"stop": stop}).text
        assert said.breaks(text) == [], (kind, stop, text)
        assert "set aside" not in text and "would fail" not in text
        # Two sentences at low detail, and each names the stop and the way on, in its own words.
        assert found.split()[1] in text and goes_on.split()[-1].rstrip(".") in text, (stop, text)


def test_a_failed_task_whose_stop_has_no_rule_says_muxxy_could_not_tell_why():
    text = said.say("", None, "failed", {"stop": "something_new"}).text
    assert text.startswith("The task failed, and Muxxy could not tell why")


def _failed(**changes) -> Facts:
    base = Facts("failed", goal="active", failure="permanent", stronger_left=False, split_left=False)
    return dataclasses.replace(base, **changes)


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_a_failed_task_names_its_diagnosis_and_no_move_is_recommended(autonomy: str):
    decision = decide(_failed(autonomy=autonomy, diagnosis="limit"))
    assert decision.facts.get("stop") == "limit"
    standing = {
        "owner": decision.owner,
        "situation": decision.situation,
        "moves": list(decision.moves),
        "reason": decision.reason,
    }
    served = moves.served(standing, {"status": "failed", "status_reason": "x"})
    assert served["recommended"] is None, (autonomy, decision.situation)


@pytest.mark.parametrize("kind", ["retry_waiting", "retry_waiting_review"])
def test_a_wait_names_the_clock_time_muxxy_acts_and_serves_it(kind: str):
    stopped = datetime(2026, 12, 3, 21, 10, tzinfo=UTC)
    at = (stopped + rules.RETRY_WAITS[1]).isoformat()
    review = kind == "retry_waiting_review"
    facts = Facts(
        "review_unresolved" if review else "failed",
        goal="active",
        failure="transient",
        pull="open" if review else "none",
        number=9 if review else 0,
        retry_at=at,
        drives_left=True,
    )
    decision = decide(facts)
    assert decision.kind == kind, decision
    served = said.served(decision.reason, decision.kind, decision.facts)
    assert "at 21:40 UTC" in served["text"] and served["until"] == at
    assert said.breaks(served["text"]) == []


def test_once_the_wait_has_passed_the_next_pass_says_what_happens_then():
    facts = Facts("failed", goal="active", failure="transient", drives_left=True, retry_due=True)
    assert decide(facts).kind == "retry_due"


def test_every_wait_the_rules_use_is_one_a_sentence_can_name():
    assert all(isinstance(wait, timedelta) for wait in rules.RETRY_WAITS)


@pytest.mark.parametrize("remedy", ["retry_stronger", "fix_again", "start_over"])
def test_no_remedy_says_it_will_ask_you(remedy: str):
    from meta_harness.supervisor.remedies.registry import REMEDIES

    assert "ask you" not in REMEDIES[remedy].next
