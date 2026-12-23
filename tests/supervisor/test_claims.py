"""A step the Task Manager says it is taking gives a person its moves back once its 2 minutes pass.

While the Task Manager is about to raise a held task's limit, or retry a task that failed on a problem outside it,
the task's page says so and offers none of the person's moves for that step. Once the claim's window passes with the
step untaken, the page says "it is up to you now". The served moves read the same answer (moves.claim_passed), so
the buttons come back at that moment, whoever the Task Manager's record says has the task. These run without
Postgres."""

from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import budget_request, said
from meta_harness.planner import yolo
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
    """The Task Manager's raise and retry, and the planner's YOLO step, all give a person the step back after the
    same 2 minutes, by the one rule."""
    assert raise_limit.RAISES_WITHIN == rules.STARTS_WITHIN == moves.CLAIMED_FOR == timedelta(minutes=2)
    for window in (raise_limit.RAISES_WITHIN, rules.STARTS_WITHIN, yolo.STARTS_WITHIN):
        assert window is moves.CLAIMED_FOR, "each reads the one window, so none can drift from it"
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


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_raise_3_minutes_late_is_a_persons_with_the_claims_sentence(monkeypatch, autonomy):
    """Every reader of who has the task reads the served owner (Needs you, the goal's standing, the Task Manager's
    panel and the step), so the record's owner, the Task Manager, would have hidden the task from them all."""
    served = _served_hold(monkeypatch, timedelta(minutes=3), autonomy)
    assert (served["owner"], served["step"]["owner"]) == ("operator", "operator")
    assert served["reason"] == raise_limit.NOT_RAISED and not served["ask"]
    assert served["said"]["text"] == raise_limit.NOT_RAISED
    assert served["panel"]["opening"] == said.PANEL_OPENS["operator"]
    assert served["panel"]["said"]["text"] == raise_limit.NOT_RAISED


@pytest.mark.parametrize("autonomy", LEVELS)
def test_a_budget_hold_stays_the_task_managers_while_it_is_raising_the_limit(monkeypatch, autonomy):
    served = _served_hold(monkeypatch, timedelta(seconds=30), autonomy)
    assert (served["owner"], served["step"]["owner"]) == ("supervisor", "supervisor")
    assert served["reason"] != raise_limit.NOT_RAISED and not served.get("claim_passed")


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
    assert served["owner"] == "supervisor" and served["situation"] == "retry_due"
    assert served["retry"]["coming"] is True
    assert served["moves"] == ["cancel"] and served["recommended"] is None


@pytest.mark.parametrize("autonomy", ("standard", "full", "yolo"))
def test_a_retry_not_made_within_2_minutes_brings_retry_back(autonomy):
    facts = Facts("failed", failure="transient", retry_due=True, autonomy=autonomy)
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=2, seconds=1)), facts)
    assert served["retry"]["reason"] == rules.NOT_RETRIED
    assert served["moves"] == ["retry", "cancel"]
    assert served["recommended"] == "retry"


@pytest.mark.parametrize("autonomy", ("standard", "full", "yolo"))
def test_a_retry_3_minutes_late_is_a_persons_with_the_claims_sentence(autonomy):
    facts = Facts("failed", failure="transient", retry_due=True, autonomy=autonomy)
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=3)), facts)
    assert (served["owner"], served["step"]["owner"]) == ("operator", "operator")
    assert served["reason"] == rules.NOT_RETRIED
    assert served["said"]["text"] == served["panel"]["said"]["text"] == rules.NOT_RETRIED
    assert served["panel"]["opening"] == said.PANEL_OPENS["operator"]


@pytest.mark.parametrize("autonomy", ("standard", "full", "yolo"))
def test_a_failed_task_stays_the_task_managers_while_it_is_retrying_it(autonomy):
    facts = Facts("failed", failure="transient", retry_due=True, autonomy=autonomy)
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=1)), facts)
    assert served["owner"] == "supervisor" and served["situation"] == "retry_due"


def test_a_claim_that_ran_out_is_read_from_the_task_as_it_stands_when_the_record_is_a_pass_behind():
    """The Task Manager's passes stopped before the task failed, so its record still says the task runs. The claim
    is read from the task, so the task is a person's at once, and nothing waits for a pass that may never come."""
    task = _failed(rules.RETRY_WAITS[0] + timedelta(minutes=3))
    old = _standing(Facts("running", workflow="running"), checked_at=NOW - timedelta(hours=1))
    assert moves.behind(old, task)
    task = {**task, "retry": rules.retry_coming(task, NOW, enabled=True, failure="transient")}
    served = moves.served(old, task)
    assert served is not None and served["owner"] == "operator" and served["moves"] == ["retry", "cancel"]
    assert not moves.behind(served, task), "the served owner is the task's as it stands now"


def test_retry_comes_back_when_the_task_manager_never_got_past_the_wait():
    """Its passes stopped before the wait ended, so its record still says it waits: the page still says the retry
    did not come, and Retry is served with it."""
    facts = Facts("failed", failure="transient", retry_due=False, retry_at=NOW.isoformat())
    served = _served_failed(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=5)), facts)
    assert served["situation"] == "retry_waiting"
    assert served["moves"] == ["retry", "cancel"]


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
    assert served is not None and served["moves"] == [] and served["owner"] == "outside"
    assert moves.has_it(standing, task) == "outside"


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
