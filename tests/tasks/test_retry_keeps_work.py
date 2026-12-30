"""A retry after a failure that was not the work's goes on from the work the last run kept.

The send-back decides where the task's next workflow picks up, by whose the failure was (supervisor/failures.py
goes_on): the Task Manager's retry after Muxxy's own failure or an outside system that came back, a person's Retry,
and a recovery of a task whose workflow ended. A failure of the work starts again from the base.
"""

import pytest

from meta_harness.supervisor import failures

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

# How the run workflow records a run Muxxy took up again until it gave up (run_service/workflows.py).
SYSTEM_DOWN = {
    "reason": "run 1 on harness:pi-lean/claude:sonnet stopped on Muxxy's side, and Muxxy took it up again 5 times",
    "reason_kind": "run_system_down",
    "reason_facts": {"run": 1, "cause": "TimeoutError"},
}
# Every model failed: the provider's failure, which the Task Manager retries once the provider is back.
PROVIDER_DOWN = {
    "reason": "TaskFailed: every candidate failed (3 runs)",
    "reason_kind": "every_candidate_failed",
    "reason_facts": {"runs": 3},
}
# The run stopped at its turn limit: the work's own.
OUT_OF_TURNS = {
    "reason": "run 1 on harness:pi-lean/claude:sonnet ended for good: ended ERROR (max_turns)",
    "reason_kind": "run_ended_for_good",
    "reason_facts": {"run": 1, "cause": "max_turns"},
}
# The work needs another change merged first: it was done on a base without that change.
NEEDS_WORK = {
    "reason": "run 1 needs work that is not on the base branch yet: the tasks client",
    "reason_kind": "needs_work",
    "reason_facts": {"run": 1},
}


def _failed(api, failure: dict, task_id: str = "") -> str:  # noqa: F811 - the fixture
    if not task_id:
        task_id = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()["id"]
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    failed = api.post(f"/v1/tasks/{task_id}/status", json={"status": "failed", **failure}, headers=_as(SERVICE_KEY))
    assert failed.status_code == 200, failed.text
    return task_id


def _drive(api, task_id: str, **extra) -> dict:  # noqa: F811 - the fixture
    body = {"action": "retry", "why": "the task failed because of a problem outside it", "spent_usd": "1", **extra}
    answer = api.post(f"/v1/tasks/{task_id}/drive", json=body, headers=_as(SERVICE_KEY))
    assert answer.status_code == 202, answer.text
    return answer.json()


def _retry(api, task_id: str, **body) -> dict:  # noqa: F811 - the fixture
    answer = api.post(f"/v1/tasks/{task_id}/retry", json=body, headers=_as(CALLER_KEY))
    assert answer.status_code == 202, answer.text
    return answer.json()


def test_the_task_managers_retry_after_muxxys_own_failure_goes_on_from_the_kept_work(api, events):  # noqa: F811
    task_id = _failed(api, SYSTEM_DOWN)

    retried = _drive(api, task_id)

    assert (retried["status"], retried["resume"]) == ("queued", failures.GOES_ON)
    assert retried["reason_kind"] is None, "the send-back clears the failure, so the resume value says where to go on"
    driven = [p for kind, p, f in events.events if kind == "task_driven" and f.get("task_id") == task_id]
    assert driven[-1]["resume"] == failures.GOES_ON


def test_a_retry_after_an_outside_system_came_back_goes_on_from_the_kept_work(api):  # noqa: F811
    # retry_after_outside sends the task back as none of its tries (remedies/drive.py UNCOUNTED_SITUATIONS).
    task_id = _failed(api, PROVIDER_DOWN)

    retried = _drive(api, task_id, counted=False)

    assert retried["resume"] == failures.GOES_ON and retried["drives"] == 0


def test_a_persons_retry_of_a_task_that_failed_outside_its_work_goes_on_from_the_kept_work(api, events):  # noqa: F811
    task_id = _failed(api, SYSTEM_DOWN)

    retried = _retry(api, task_id)

    assert (retried["status"], retried["resume"], retried["resume_by"]) == ("queued", failures.GOES_ON, "operator")
    said = [p for kind, p, f in events.events if kind == "task_retried" and f.get("task_id") == task_id]
    assert said[-1]["resume"] == failures.GOES_ON


def test_a_retry_after_the_works_own_failure_starts_from_the_base(api, events):  # noqa: F811
    for failure in (OUT_OF_TURNS, NEEDS_WORK):
        task_id = _failed(api, failure)
        assert _retry(api, task_id)["resume"] is None, failure["reason_kind"]
        task_id = _failed(api, failure, task_id)
        assert _drive(api, task_id)["resume"] is None, failure["reason_kind"]
        # The event says where a start goes on from only when it goes on: its schema takes no null, and the event
        # service drops what its schema refuses.
        told = [p for kind, p, f in events.events if kind == "task_driven" and f.get("task_id") == task_id]
        assert [sorted(p) for p in told] == [["action", "drives", "why"]], failure["reason_kind"]


def test_a_retry_on_a_stronger_model_tries_the_task_afresh(api):  # noqa: F811
    task_id = _failed(api, SYSTEM_DOWN)
    assert _retry(api, task_id, complexity="high")["resume"] is None
    task_id = _failed(api, SYSTEM_DOWN, task_id)
    assert _drive(api, task_id, complexity="high")["resume"] is None


def test_a_retry_of_a_task_with_a_pull_request_still_resumes_at_its_review(api):  # noqa: F811
    task_id = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()["id"]
    _failed(api, {**SYSTEM_DOWN, "pr_url": "https://github.com/o/r/pull/9"}, task_id)

    assert _retry(api, task_id)["resume"] == "review"


def test_a_task_whose_workflow_ended_is_recovered_to_go_on_from_the_kept_work(api):  # noqa: F811
    task_id = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()["id"]
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))

    recovered = api.post(
        f"/v1/tasks/{task_id}/recover",
        json={"why": "its RunTask workflow ended without ending the task", "spent_usd": "1"},
        headers=_as(SERVICE_KEY),
    ).json()

    assert (recovered["status"], recovered["resume"]) == ("queued", failures.GOES_ON)


def test_only_a_send_back_that_starts_afresh_marks_when_the_tasks_current_work_began(api):  # noqa: F811
    # A retry goes on only from a run that ended after the mark (run_service/resume_activities.py resume_state).
    task_id = _failed(api, SYSTEM_DOWN)
    assert _retry(api, task_id)["work_began_at"] is None, "it goes on from the work its last run kept"

    _failed(api, SYSTEM_DOWN, task_id)
    began = _retry(api, task_id, complexity="high")["work_began_at"]
    assert began is not None, "a stronger model tries the task afresh"

    _failed(api, SYSTEM_DOWN, task_id)
    assert _drive(api, task_id)["work_began_at"] == began, "the Task Manager's retry goes on from the same work"
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    recovered = api.post(
        f"/v1/tasks/{task_id}/recover",
        json={"why": "its RunTask workflow ended without ending the task", "spent_usd": "1"},
        headers=_as(SERVICE_KEY),
    ).json()
    assert recovered["work_began_at"] == began, "a recovery goes on from the same work too"

    _failed(api, {**SYSTEM_DOWN, "pr_url": "https://github.com/o/r/pull/9"}, task_id)
    assert _retry(api, task_id)["work_began_at"] == began, "back through its review, at its pull request"
    _failed(api, SYSTEM_DOWN, task_id)
    restarted = api.post(f"/v1/tasks/{task_id}/restart", headers=_as(CALLER_KEY)).json()
    assert restarted["work_began_at"] > began, "a start over begins new work from the base"
