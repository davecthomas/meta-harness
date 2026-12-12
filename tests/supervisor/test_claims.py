"""A step the Task Manager says it is taking gives a person its moves back once its 2 minutes pass.

While the Task Manager is about to raise a held task's limit, or retry a task that failed on a problem outside it,
the task's page says so and offers none of the person's moves for that step. Once the claim's window passes with the
step untaken, the page says "it is up to you now". The served moves read the same answer (moves.claim_passed), so
the buttons come back at that moment, whoever the Task Manager's record says has the task. These run without
Postgres."""

from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import budget_request
from meta_harness.supervisor import moves, rules
from meta_harness.supervisor.remedies import raise_limit
from meta_harness.supervisor.rules import Facts, decide, over

LEVELS = ("ask", "standard", "full", "yolo")
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
OUTAGE = "TaskFailed: every candidate failed (3 runs)"


def _standing(facts: Facts, checked_at: datetime = NOW) -> dict:
    """The Task Manager's record of a task in these facts, as its pass saves it."""
    decision = decide(facts)
    return {
        "owner": decision.owner,
        "situation": decision.situation,
        "reason": decision.reason,
        "moves": list(decision.moves),
        "over": over(decision.owner, decision.situation),
        "system": decision.system,
        "checked_at": checked_at.isoformat(),
    }


def test_every_claim_has_one_window():
    assert raise_limit.RAISES_WITHIN == rules.STARTS_WITHIN == moves.CLAIMED_FOR == timedelta(minutes=2)
    began = NOW - moves.CLAIMED_FOR
    assert moves.claim_holds(began + timedelta(seconds=1), NOW)
    assert not moves.claim_holds(began, NOW), "the claim ends as its 2 minutes do"
    assert moves.claim_holds(None, NOW), "a claim with no known start has not run out"
    assert moves.claim_ends(began) == NOW and moves.claim_ends(None) is None


# A task held at its own spend limit, which the Task Manager may raise.
def _held(since: timedelta) -> dict:
    reason = budget_request.hold_reason("fix run 4", "2.5", budget_request.task_why("0.75", "10"))
    return {
        "id": "t-hold",
        "status": "running",
        "waiting_on": "budget",
        "status_reason": reason,
        "max_usd": "10.00",
        "task_type": "issue",
        "updated_at": (NOW - since).isoformat(),
    }


def _served_hold(monkeypatch: pytest.MonkeyPatch, since: timedelta, autonomy: str) -> dict:
    """The hold as the Task API serves it: its budget request with what the Task Manager's raise says
    (raise_limit.for_page), then its standing's moves from the same task."""
    monkeypatch.setattr(raise_limit, "will_raise", lambda task, goal: True)
    task = _held(since)
    task["budget_request"] = {"for": "task", "manager": raise_limit.for_page(task, None, NOW)}
    facts = Facts("running", workflow="running", goal="active", waiting_on="budget", raise_left=True, autonomy=autonomy)
    standing = _standing(facts)
    assert (standing["owner"], standing["situation"]) == ("supervisor", "budget_hold_raise")
    served = moves.served(standing, task, autonomy)
    assert served is not None
    return {**served, "manager": task["budget_request"]["manager"]}


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_budget_hold_offers_no_answer_while_the_task_manager_is_raising_its_limit(monkeypatch, autonomy):
    served = _served_hold(monkeypatch, timedelta(seconds=30), autonomy)
    assert served["manager"]["raising"] is True
    assert served["moves"] == ["cancel"], "a person may still stop the task"
    assert served["recommended"] is None


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_raise_not_made_within_2_minutes_brings_the_holds_answers_back(monkeypatch, autonomy):
    served = _served_hold(monkeypatch, timedelta(minutes=2, seconds=1), autonomy)
    assert served["manager"] == {"raising": False, "says": raise_limit.NOT_RAISED}
    assert served["moves"] == ["raise_task_budget", "end_task", "cancel"]
    assert served["recommended"] == "raise_task_budget"


def test_a_late_raise_offers_no_answer_once_the_task_waits_on_it_no_more(monkeypatch):
    """The record is a pass behind: the hold was answered and the task runs on, so its form is gone at once."""
    monkeypatch.setattr(raise_limit, "will_raise", lambda task, goal: True)
    task = _held(timedelta(minutes=3))
    task["budget_request"] = {"for": "task", "manager": raise_limit.for_page(task, None, NOW)}
    facts = Facts("running", workflow="running", goal="active", waiting_on="budget", raise_left=True)
    served = moves.served(_standing(facts), {**task, "waiting_on": None})
    assert served is not None and served["moves"] == ["cancel"]


# A task that failed on a problem outside it, which the Task Manager retries once its first wait has passed.
def _failed(since: timedelta) -> dict:
    return {
        "id": "t-failed",
        "status": "failed",
        "status_reason": OUTAGE,
        "task_type": "issue",
        "status_changed_at": (NOW - since).isoformat(),
    }


def _served_failed(task: dict, facts: Facts) -> dict:
    """The failed task as the Task API serves it: what its retry says (rules.retry_coming), then its standing's
    moves from the same task."""
    task = {
        **task,
        "retry": rules.retry_coming(task, NOW, enabled=True, failure="transient", autonomy=facts.autonomy),
    }
    served = moves.served(_standing(facts), task, facts.autonomy)
    assert served is not None
    return {**served, "retry": task["retry"]}


@pytest.mark.parametrize("autonomy", ("standard", "full", "yolo"))
def test_a_failed_task_offers_no_retry_while_the_task_manager_is_retrying_it(autonomy):
    facts = Facts("failed", failure="transient", retry_due=True, autonomy=autonomy)
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=1)), facts)
    assert served["retry"]["coming"] is True
    assert served["moves"] == [] and served["recommended"] is None


@pytest.mark.parametrize("autonomy", ("standard", "full", "yolo"))
def test_a_retry_not_made_within_2_minutes_brings_retry_back(autonomy):
    facts = Facts("failed", failure="transient", retry_due=True, autonomy=autonomy)
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=2, seconds=1)), facts)
    assert served["retry"]["reason"] == rules.NOT_RETRIED
    assert served["moves"] == ["retry"], "a failed task has ended: no Cancel"
    assert served["recommended"] == "retry"


def test_retry_comes_back_when_the_task_manager_never_got_past_the_wait():
    """Its passes stopped before the wait ended, so its record still says it waits: the page still says the retry
    did not come, and Retry is served with it."""
    facts = Facts("failed", failure="transient", retry_due=False, retry_at=NOW.isoformat())
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=5)), facts)
    assert served["situation"] == "retry_waiting"
    assert served["moves"] == ["retry"]


def test_a_goal_that_asks_first_already_offers_retry_and_claims_none():
    facts = Facts("failed", failure="transient", retry_due=True, autonomy="ask")
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=3)), facts)
    assert served["retry"] == {"coming": False, "says": "", "until": None, "reason": ""}
    assert served["moves"][0] == "retry" and served["moves"].count("retry") == 1


def test_a_task_an_outside_system_holds_offers_nothing_whatever_its_claim_says():
    task = {**_failed(timedelta(hours=1)), "retry": {"coming": False, "says": "", "until": None, "reason": "late"}}
    standing = _standing(Facts("failed", failure="transient", retry_due=True, outside="github_api"))
    assert standing["owner"] == "outside"
    served = moves.served(standing, task)
    assert served is not None and served["moves"] == []


def test_only_a_record_that_may_claim_a_retry_has_it_read():
    failed = _failed(timedelta(minutes=8))
    mine = _standing(Facts("failed", failure="transient", retry_due=True))
    yours = _standing(Facts("failed", failure="permanent", drives_left=False))
    assert moves.may_claim_retry(mine, failed)
    assert moves.may_claim_retry(None, failed), "no record yet"
    assert not moves.may_claim_retry(yours, failed), "a person has it"
    behind = {**yours, "checked_at": (NOW - timedelta(minutes=9)).isoformat()}
    assert moves.may_claim_retry(behind, failed), "the record is a pass behind the task"
    assert not moves.may_claim_retry(mine, {**failed, "status": "queued"})
