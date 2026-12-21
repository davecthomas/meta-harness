"""A change to Muxxy's own repo that waits for whoever may approve it (run_service/change_gate.py), and one its approver
sent back (tasks/approval_api.py): each is a person's at every level of autonomy. The Task Manager makes no move on it,
sets nothing aside and spends no try."""

import pytest

from meta_harness import said
from meta_harness.planner import unstick_api
from meta_harness.supervisor import failures, loop, moves, rules
from meta_harness.supervisor.rules import Facts, decide

PULL = "https://github.com/acme/meta-harness/pull/7"
NEEDS = {"needs": "trusted", "why": "not_trusted"}
HOLDS = {
    failures.HELD_APPROVAL: ("merge_needs_approval", NEEDS),
    failures.HELD_SENT_BACK: ("change_sent_back", {"who": "pat@example.com"}),
}
# How the pull request may stand while it waits: none of it is the Task Manager's to act on.
STANDS = ("clean", "conflict", "checks_failed", "checks_pending", "blocked", "unknown")


def _facts(held: str, status: str = "ready", **facts) -> Facts:
    whole = {"pull": "open", "goal": "active", "mergeable": "clean", "approval": HOLDS[held][1], "number": 7}
    return Facts(status, held=held, **{**whole, **facts})


@pytest.mark.parametrize("held", HOLDS)
@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
@pytest.mark.parametrize("status", ["ready", "review_unresolved"])
def test_it_is_a_persons_at_every_level_and_the_task_manager_makes_no_move(held, autonomy, status):
    auto = autonomy in rules.ASKS_NOBODY
    for how in STANDS:
        for left in (True, False):
            for goal in ("active", "met", "none"):
                facts = _facts(
                    held, status, mergeable=how, autonomy=autonomy, auto_merge=auto, drives_left=left, goal=goal
                )
                asked = decide(facts)
                assert (asked.owner, asked.situation, asked.action) == ("operator", HOLDS[held][0], ""), (how, left)
    assert HOLDS[held][0] not in rules.SETS_ASIDE


def test_what_its_page_offers_is_its_approvers_or_its_owners_and_unstick_takes_neither():
    waits = moves.ranked("merge_needs_approval", _facts(failures.HELD_APPROVAL))
    assert waits == ("merge", "open_pull_request", "cancel")
    back = moves.ranked("change_sent_back", _facts(failures.HELD_SENT_BACK))
    assert back[0] == "edit_issue" and "start_over" in back and "merge" not in back
    assert back[0] not in unstick_api.STEPS


@pytest.mark.parametrize("kind", ["held_for_approval", "sent_back"])
def test_the_hold_is_read_from_the_kind_the_task_records_with_what_its_sentence_names(kind):
    facts = {"needs": "trusted", "why": "not_trusted", "who": "pat@example.com", "score": 71, "head": "c0"}
    task = {"status": "ready", "status_reason": "x", "reason_kind": kind, "reason_facts": facts}
    held = failures.of(task).held
    assert failures.HELD_KINDS[held] == kind and rules._HELD[held][0] in said.DECISION_KINDS
    kept = loop._approval(task)
    assert kept == {"needs": "trusted", "why": "not_trusted", "who": "pat@example.com"}, "no score is ever passed on"
    assert loop._approval({**task, "reason_kind": "held_for_operator"}) is None


@pytest.mark.parametrize(
    ("facts", "text"),
    [
        ({"needs": "sysadmin", "why": "new_dev"}, "waits for a sysadmin to approve it. A sysadmin reads a new"),
        (NEEDS, "waits for a sysadmin or a trusted Muxxy dev to approve it. Another person reads its author's"),
        ({"needs": "sysadmin", "why": "spot_check"}, "waits for a sysadmin to approve it. This is a spot check."),
        ({"needs": "sysadmin", "why": "new_dev", "yolo_ended": True}, "to approve it. YOLO ended: Muxxy's review"),
    ],
)
def test_its_sentence_names_who_may_approve_and_why_and_links_the_pull_request(facts, text):
    """The run's own record and the Task Manager's say the same, and at Assertive and YOLO the one sentence kept is the
    one that says who."""
    asked = decide(_facts(failures.HELD_APPROVAL, approval=facts))
    of_run = said.served("x", "held_for_approval", {**facts, "number": 7})
    for one in (said.served(asked.reason, asked.kind, asked.facts), of_run):
        said.link_pull(one, PULL)
        assert text in one["text"], one["text"]
        assert "%" not in one["text"] and "score" not in one["text"].lower()
        assert [ref["address"] for ref in one["refs"] if ref["type"] == "pull_request"] == [PULL]
    brief = said.served(asked.reason, asked.kind, asked.facts, "yolo")["text"]
    assert brief == f"Pull request #7 waits for {said.approvers(facts['needs'])} to approve it."
