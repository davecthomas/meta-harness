"""The run service's records on the task: a pull request is saved on the task the moment it opens."""

from unittest.mock import Mock

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness.run_service import budget_activities, task_activities
from meta_harness.run_service.shared import PublishedRecord, PublishResult, StatusReceipt, TaskStatusRequest
from meta_harness.tasks.client import TaskApiError


def _failed() -> TaskStatusRequest:
    return TaskStatusRequest(
        "t-1",
        "failed",
        reason_kind="run_system_down",
        reason_facts={"cause": "TimeoutError"},
        health_failure={
            "failure_id": "execution:1",
            "scoped_key": "worker:timeout",
            "cause": "TimeoutError",
            "final_attempt": 4,
        },
        attempt=2,
        status_revision=7,
    )


async def test_a_retry_after_a_lost_reply_confirms_only_the_same_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    tasks = Mock()
    monkeypatch.setattr(task_activities, "_tasks", lambda: tasks)
    tasks.set_status.side_effect = TaskApiError(409, "changed")
    block = {
        "failure_id": "execution:1",
        "scoped_key": "worker:timeout",
        "cause": "TimeoutError",
        "attempt": 2,
        "revision": 8,
        "task_id": "t-1",
    }
    tasks.health_impact.return_value = [block]
    assert await ActivityEnvironment().run(task_activities.set_task_status, _failed()) == StatusReceipt(2, 8)
    assert tasks.set_status.call_args.kwargs["health_impact"] == {
        "failure_id": "execution:1",
        "scoped_key": "worker:timeout",
        "cause": "TimeoutError",
        "attempt": 2,
        "revision": 7,
    }
    tasks.health_impact.assert_called_once_with(["t-1"])
    tasks.set_status.assert_called_once()


@pytest.mark.parametrize("change", [{"cause": None}, {"failure_id": "other"}, {"revision": 9}, {"attempt": 3}])
async def test_a_stale_failure_never_retries_with_a_newer_revision(
    monkeypatch: pytest.MonkeyPatch, change: dict
) -> None:
    tasks = Mock()
    monkeypatch.setattr(task_activities, "_tasks", lambda: tasks)
    tasks.set_status.side_effect = TaskApiError(409, "changed")
    tasks.health_impact.return_value = [
        {**_failed().health_failure, "task_id": "t-1", "attempt": 2, "revision": 8, **change}
    ]
    with pytest.raises(ApplicationError, match="changed") as refused:
        await ActivityEnvironment().run(task_activities.set_task_status, _failed())
    assert refused.value.non_retryable
    tasks.set_status.assert_called_once()


async def test_status_and_hold_receipts_only_go_to_workflows_that_requested_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tasks = Mock()
    tasks.set_status.return_value = {"status": "running", "retries": 2, "status_revision": 8}
    monkeypatch.setattr(task_activities, "_tasks", lambda: tasks)
    monkeypatch.setattr(budget_activities, "_tasks", lambda: tasks)
    run = ActivityEnvironment().run
    assert await run(task_activities.set_task_status, TaskStatusRequest("t-1", "running")) == "running"
    assert await run(budget_activities.budget_hold, budget_activities.BudgetHold("t-1", True, "wait")) is None
    moved = await run(task_activities.set_task_status, TaskStatusRequest("t-1", "running", attempt=2))
    assert moved == StatusReceipt(2, 8)
    tasks.set_status.return_value["status_revision"] = 9
    held = await run(budget_activities.budget_hold, budget_activities.BudgetHold("t-1", True, "wait", attempt=2))
    assert held == StatusReceipt(2, 9)


async def test_an_opened_pull_request_is_saved_on_the_running_task_before_its_event(monkeypatch):
    calls = []

    class Tasks:
        def set_status(self, task_id, status, reason=None, **fields):
            calls.append(("set_status", task_id, status, fields))
            return {"id": task_id, "status": status, "retries": 2, "status_revision": 9}

    monkeypatch.setattr(task_activities, "_tasks", lambda: Tasks())
    monkeypatch.setattr(
        task_activities.events, "emit", lambda kind, payload, **fields: calls.append(("emit", kind, payload["pr_url"]))
    )
    published = PublishResult(
        branch="mh/t-1",
        base="main",
        commit="abc",
        files=["README.md"],
        pr_url="https://github.com/o/r/pull/9",
        created=True,
    )

    recorded = await ActivityEnvironment().run(task_activities.record_published, PublishedRecord("t-1", published, 2))

    assert recorded == StatusReceipt(2, 9)
    assert calls == [
        ("set_status", "t-1", "running", {"pr_url": "https://github.com/o/r/pull/9", "head_sha": "abc"}),
        ("emit", "pull_request_opened", "https://github.com/o/r/pull/9"),
    ]


async def test_a_status_is_sent_with_where_its_pull_request_stands_once_it_has_one(monkeypatch):
    sent: list[dict] = []

    class Tasks:
        def set_status(self, task_id, status, reason=None, **fields):
            sent.append(fields)
            return {"id": task_id, "status": status}

    monkeypatch.setattr(task_activities, "_tasks", lambda: Tasks())
    stands = TaskStatusRequest("t-1", "review_unresolved", "its fixes are used up", pull_head="c6", work_sha="c5")

    await ActivityEnvironment().run(task_activities.set_task_status, stands)
    await ActivityEnvironment().run(task_activities.set_task_status, TaskStatusRequest("t-1", "failed", "it broke"))

    assert (sent[0]["pull_head"], sent[0]["work_sha"]) == ("c6", "c5")
    assert "pull_head" not in sent[1] and "work_sha" not in sent[1]


def test_no_task_runs_without_a_spend_limit_and_none_above_the_ceiling(monkeypatch):
    from decimal import Decimal

    from meta_harness.config import store as config_store
    from meta_harness.run_service.shared import DEFAULT_SPEND_LIMIT_USD, TASK_SPEND_CEILING_USD

    monkeypatch.setattr(config_store, "task_spend_ceiling", lambda: Decimal("100"))
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")
    assert task_activities._spend_limit({"max_usd": "25.00"}) == "25.00"
    assert task_activities._spend_limit({"max_usd": None}) == DEFAULT_SPEND_LIMIT_USD
    assert task_activities._spend_limit({"max_usd": "5000.00"}) == "100.00", "a limit above the ceiling is the ceiling"

    # Under track a task's own limit does not stop it, so the ceiling is its limit: never an open one.
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "track")
    assert task_activities._spend_limit({"max_usd": "25.00"}) == "100.00"
    assert task_activities._spend_limit({"max_usd": None}) == "100.00"
    monkeypatch.setattr(config_store, "task_spend_ceiling", lambda: Decimal("40"))
    assert task_activities._spend_limit({"max_usd": None}) == "40.00"
    assert TASK_SPEND_CEILING_USD == "100.00"


def test_the_ceiling_is_the_policys_or_the_default_and_never_opens_on_a_bad_read(monkeypatch):
    from decimal import Decimal

    from meta_harness.config import store as config_store

    def policy(document):
        monkeypatch.setattr(config_store, "current_document", lambda kind: document)

    policy({"max_task_usd": "250.00"})
    assert config_store.task_spend_ceiling() == Decimal("250.00")
    for document in (
        {},
        {"max_task_usd": None},
        {"max_task_usd": "lots"},
        {"max_task_usd": "-5"},
        {"max_task_usd": "Infinity"},
    ):
        policy(document)
        assert config_store.task_spend_ceiling() == Decimal("100.00"), document

    def unreadable(kind):
        raise RuntimeError("no database")

    monkeypatch.setattr(config_store, "current_document", unreadable)
    assert config_store.task_spend_ceiling() == Decimal("100.00")


def test_a_recovered_tasks_limit_is_what_it_has_left_of_its_own():
    assert task_activities._less_carried("10.00", {"spent_carried_usd": "0"}) == "10.00"
    assert task_activities._less_carried("10.00", {}) == "10.00"
    assert task_activities._less_carried("10.00", {"spent_carried_usd": "3.2500"}) == "6.75"
    assert task_activities._less_carried("10.00", {"spent_carried_usd": "12"}) == "0.00", "nothing left: it ends"
