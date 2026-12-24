"""The one rule for the task of an issue that leaves its goal (planner/membership.py end_task)."""

import pytest

from meta_harness import errors, shown
from meta_harness.planner import membership
from meta_harness.stop_steps import stops
from meta_harness.tasks.client import TaskApiError


class Tasks:
    """The Task API as end_task uses it: the cancels asked for, or a refusal."""

    def __init__(self, refuses: bool = False) -> None:
        self.canceled: list[tuple[str, str, str, str]] = []
        self.refuses = refuses

    def cancel(self, task_id: str, reason: str, actor: str, *, ended_by: stops.EndedBy) -> dict:
        if self.refuses:
            raise TaskApiError(503, "the Task API did not answer")
        self.canceled.append((task_id, reason, actor, ended_by))
        return {"id": task_id, "status": "canceled"}


@pytest.mark.parametrize("status", shown.CANCELABLE)
def test_a_task_that_has_not_ended_is_canceled_with_why_its_issue_left(status):
    tasks = Tasks()
    ended = membership.end_task(tasks, {"id": "t-1", "status": status}, "its issue was removed", "ops", stops.PERSON)
    assert ended == "t-1" and tasks.canceled == [("t-1", "its issue was removed", "ops", stops.PERSON)]


@pytest.mark.parametrize("status", ("closed", "canceled"))
def test_a_task_that_has_ended_keeps_its_status(status):
    tasks = Tasks()
    assert membership.end_task(tasks, {"id": "t-1", "status": status}, "why", "ops", stops.PERSON, "cancel") is None
    assert tasks.canceled == []


def test_a_live_task_with_an_open_pull_request_is_refused_kept_or_canceled_as_its_caller_says():
    task = {"id": "t-1", "status": "ready", "pr_url": "https://github.com/o/r/pull/1"}
    with pytest.raises(errors.NotNow, match="pull request"):
        membership.end_task(Tasks(), task, "why", "ops", stops.PERSON)
    kept = Tasks()
    assert membership.end_task(kept, task, "its issue was closed", "planner", "issue_closed", "keep") is None
    assert kept.canceled == []
    forced = Tasks()
    assert membership.end_task(forced, task, "why", "ops", stops.PERSON, "cancel") == "t-1"


def test_a_cancel_the_task_api_refuses_is_an_outside_error():
    with pytest.raises(errors.OutsideError, match="Try again"):
        membership.end_task(Tasks(refuses=True), {"id": "t-1", "status": "queued"}, "why", "ops", stops.PERSON)
