"""A failed task's card, step and tracker words follow the cause its record names, never its words.

A record whose cause the table knows (failures.CAUSES) is worded from that cause: the diagnosis it names, else the
cause's own sentence. The words of the reason choose a diagnosis only for a record with no cause the table knows. On
2026-12-16, a sandbox_blocked record whose reason held the word "sandbox" was worded as a system that stopped answering,
with Retry as its step, while the Task Manager asked a person to allow what the sandbox refused. Every page, event and
tracker comment says what the card says (said.stop, said.failure), so this holds them all.
"""

import pytest

from meta_harness import said
from meta_harness.supervisor import explain, failures

from .test_causes import KEPT, RECORDED
from .test_every_ending import STOPPED, STOPPED_SITES

# A reason whose words name every diagnosis the words can choose: a record of any cause carrying it is still worded
# from its cause.
EVERY_DIAGNOSIS = (
    "refused the run grant (503); the sandbox worker timed out (max_turns) after every candidate failed; pi changed "
    "nothing (cut_off); HarnessConfigError; spent its $5.00 spend limit; used its 3 fix rounds; got no verdict; "
    "review round 2 came back clean, but the pull request conflicts with its base"
)


def _records(cause: str) -> list[dict]:
    """Records of the cause as the workflows write them: its own example (tests/supervisor/test_causes.py RECORDED),
    the same with a reason whose words name every diagnosis, and, for a cause a run's end records under another kind,
    each such kind with its own words (tests/supervisor/test_every_ending.py)."""
    kind, reason = RECORDED[cause]
    facts = {**({} if cause == kind else {"cause": cause}), **KEPT.get(cause, {})}
    found = [
        {"status": "failed", "status_reason": reason, "reason_kind": kind, "reason_facts": facts},
        {"status": "failed", "status_reason": EVERY_DIAGNOSIS, "reason_kind": kind, "reason_facts": facts},
    ]
    if cause in STOPPED:
        for site, words in STOPPED_SITES.items():
            recorded = failures.reviewer_cause(cause) if "verdict" in site else cause
            found.append(
                {
                    "status": "failed",
                    "status_reason": words.format(detail=STOPPED[cause]),
                    "reason_kind": site,
                    "reason_facts": {"cause": recorded},
                }
            )
    return found


@pytest.mark.parametrize("cause", sorted(failures.CAUSES))
def test_every_cause_is_worded_from_itself_and_never_from_its_words(cause: str):
    for task in _records(cause):
        read = failures.of(task)
        assert read.known and read.cause in failures.CAUSES, task
        card = explain.diagnose(task)
        own = failures.CAUSES[read.cause].diagnosis
        assert card["kind"] in {read.cause, own} - {""}, (cause, task["status_reason"], card["kind"])
        words = failures.from_words(task["status_reason"]).diagnosis
        if words and words != own:
            assert card["kind"] != words, f"{cause}: worded as its words' {words}"


@pytest.mark.parametrize("cause", sorted(failures.CAUSES))
def test_every_cause_has_card_words_the_step_and_the_tracker_say_too(cause: str):
    for task in _records(cause):
        card = explain.diagnose(task)
        for part in ("summary", "cause", "fix"):
            assert card[part].strip(), (cause, part)
        assert not card["cause"].startswith("Muxxy recorded:"), f"{cause}: worded from its line"
        # The step's and the tracker's words, and the Task Manager's (rules._stop), are the card's.
        assert said.failure(task) == said.stop(card)
        if card["kind"] not in said.STOPS:
            assert said.failure(task) == (said._sentence(card["cause"]), said._sentence(card["fix"]))


def test_a_sandbox_that_refused_a_host_is_never_said_as_a_system_that_stopped_answering():
    """The words of t-84f739f8995d's kind of record: the reason names the sandbox, which the words read as Muxxy's
    infrastructure."""
    task = {
        "status": "failed",
        "status_reason": "run 1 ended blocked: the sandbox's egress proxy refused api.example.com; it needs egress to it",
        "reason_kind": "sandbox_blocked",
        "reason_facts": {"run": 1, "what": "the egress proxy refused api.example.com", "needs": "egress to it"},
    }
    # The words carry "sandbox", which once read as Muxxy's infrastructure too: the permission is the diagnosis.
    words = failures.from_words(task["status_reason"])
    assert (words.permission, words.diagnosis) == ("sandbox", "")
    for facts in ({**task["reason_facts"], "block": failures.REFUSED}, task["reason_facts"]):
        recorded = {**task, "reason_facts": facts}
        card = explain.diagnose(recorded)
        assert card["kind"] == "sandbox_blocked"
        assert said.failure(recorded)[0] != said.stopped("infrastructure")[0]
        assert "egress proxy refused api.example.com" in card["cause"]


def test_a_record_with_no_cause_the_table_knows_is_still_worded_by_its_words():
    for kind, facts in ((None, None), ("run_error", {}), ("run_error", {"cause": "SomethingNew"})):
        task = {"status": "failed", "status_reason": "the sandbox worker stopped", "reason_kind": kind}
        assert explain.diagnose({**task, "reason_facts": facts})["kind"] == "infrastructure"
