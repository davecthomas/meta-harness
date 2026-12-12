"""A retry goes on only from the work of the task's current work, never from work an earlier send-back set aside.

A task sent back after a failure that was not the work's gets the resume value failures.GOES_ON, and its new
workflow goes on from the last coding run resume_state names. A send-back that starts the task afresh (a reopen, a
renew, a start over, a retry on a stronger model or after the work's own failure) begins new work. A recovery
before that work's first run still sets go_on, and found the run before the send-back: a reopened task went on
from the work of its pull request that had already merged. These tests drive the Task API's send-backs against the
task store and read resume_state against the run table. No model, gateway or GitHub is called.
"""

from collections.abc import Callable

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness.run_service import resume_activities
from meta_harness.supervisor import failures

from tasks.conftest import registry  # noqa: F401 - a fixture: the Task API takes repos from the registry
from tasks.test_retry_keeps_work import OUT_OF_TURNS, SYSTEM_DOWN, _drive, _failed, _retry
from tasks.test_task_service import (  # noqa: F401 - api, events and migrated are fixtures
    CALLER_KEY,
    SERVICE_KEY,
    _as,
    _reopen_body,
    _task,
    api,
    events,
    migrated,
)

pytestmark = pytest.mark.db

PR = "https://github.com/o/r/pull/12"
RECOVER = {"why": "its RunTask workflow ended without ending the task", "spent_usd": "1"}


@pytest.fixture
def kept(api, monkeypatch):  # noqa: F811 - the fixture
    """The run resume_state names for the task to go on from, with the task read through the Task API."""

    class Tasks:
        def get(self, task_id: str) -> dict:
            return api.get(f"/v1/tasks/{task_id}", headers=_as(SERVICE_KEY)).json()

    monkeypatch.setattr(resume_activities, "_tasks", lambda: Tasks())

    async def read(task_id: str) -> str:
        state = await ActivityEnvironment().run(resume_activities.resume_state, task_id)
        return state.last_run

    return read


def _ran(conn, task_id: str) -> str:
    """Records the task's next coding run, as the workflow does once the run ends (record_attempt)."""
    attempt = conn.execute("SELECT count(*) + 1 FROM run_service.run WHERE task_id = %s", (task_id,)).fetchone()[0]
    run_id = f"run-task-{task_id}:run-{attempt}"
    conn.execute(
        "INSERT INTO run_service.run (id, task_id, attempt_no, route_tier, candidate, harness_profile, model, "
        "decision, detail) VALUES (%s, %s, %s, 'standard', 'harness:pi-lean/claude:sonnet', 'pi-lean', "
        "'claude:sonnet', 'final', 'run_harness failed (TimeoutError)')",
        (run_id, task_id, attempt),
    )
    return run_id


def _new(api, by: str = CALLER_KEY) -> str:  # noqa: F811 - the fixture
    """A new task: a person's (CALLER_KEY), whom a retry is for, or the planner's (SERVICE_KEY), which it renews."""
    return api.post("/v1/tasks", json=_task(), headers=_as(by)).json()["id"]


def _recover(api, task_id: str) -> dict:  # noqa: F811 - the fixture
    """The Task Manager's recovery of a task the scheduler started, whose workflow ended or never was."""
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    recovered = api.post(f"/v1/tasks/{task_id}/recover", json=RECOVER, headers=_as(SERVICE_KEY))
    assert recovered.status_code == 200, recovered.text
    return recovered.json()


def _merged_and_reopened(api, conn) -> tuple[str, str]:  # noqa: F811 - the fixture
    """A task whose run opened a pull request that merged, reopened because its issue was opened again."""
    task_id = _new(api)
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    earlier = _ran(conn, task_id)
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "ready", "pr_url": PR}, headers=_as(SERVICE_KEY))
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "closed"}, headers=_as(SERVICE_KEY))
    ref = api.get(f"/v1/tasks/{task_id}", headers=_as(SERVICE_KEY)).json()["external_ref"]
    reopened = api.post(f"/v1/tasks/{task_id}/reopen", json=_reopen_body(ref), headers=_as(SERVICE_KEY))
    assert reopened.status_code == 200, reopened.text
    return task_id, earlier


async def test_a_reopened_task_recovered_before_its_first_run_starts_fresh(api, conn, kept):  # noqa: F811
    task_id, _ = _merged_and_reopened(api, conn)

    recovered = _recover(api, task_id)

    assert recovered["resume"] == failures.GOES_ON, "a recovery is Muxxy's failure, not the work's"
    assert await kept(task_id) == "", "the earlier run's work is on main already: the new work starts from the base"


async def test_a_reopened_task_that_failed_on_muxxys_side_goes_on_from_its_new_run(api, conn, kept):  # noqa: F811
    task_id, earlier = _merged_and_reopened(api, conn)
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    current = _ran(conn, task_id)
    _failed(api, SYSTEM_DOWN, task_id)

    assert _retry(api, task_id)["resume"] == failures.GOES_ON
    assert await kept(task_id) == current != earlier

    recovered = _recover(api, task_id)
    assert recovered["resume"] == failures.GOES_ON and await kept(task_id) == current


def _renewed(api, task_id: str) -> None:  # noqa: F811 - the fixture
    # The planner submits the issue again: a failed task is made over from its issue's current text.
    ref = api.get(f"/v1/tasks/{task_id}", headers=_as(SERVICE_KEY)).json()["external_ref"]
    renewed = api.post("/v1/tasks", json=_task(external_ref=ref, title="Renewed"), headers=_as(SERVICE_KEY))
    assert renewed.status_code == 200 and renewed.json()["resume"] is None, renewed.text


# Every send-back of a failed task with no pull request that starts it afresh, from the base, and whose task it is.
AFRESH: dict[str, tuple[str, Callable]] = {
    "a person's retry on a stronger model": (CALLER_KEY, lambda client, t: _retry(client, t, complexity="high")),
    "the Task Manager's retry on a stronger model": (
        CALLER_KEY,
        lambda client, t: _drive(client, t, complexity="high"),
    ),
    "a renew from the issue's current text": (SERVICE_KEY, _renewed),
}


@pytest.mark.parametrize(("by", "send_back"), AFRESH.values(), ids=AFRESH.keys())
async def test_a_task_sent_back_afresh_and_recovered_before_its_first_run_starts_fresh(
    api,  # noqa: F811 - the fixture
    conn,
    kept,
    by,
    send_back,
):
    task_id = _new(api, by)
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    _ran(conn, task_id)
    _failed(api, SYSTEM_DOWN, task_id)

    send_back(api, task_id)
    _recover(api, task_id)

    assert await kept(task_id) == "", "the send-back set the earlier run's work aside"


async def test_a_retry_after_the_works_own_failure_recovered_before_its_first_run_starts_fresh(
    api,  # noqa: F811 - the fixture
    conn,
    kept,
):
    task_id = _new(api)
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    _ran(conn, task_id)
    _failed(api, OUT_OF_TURNS, task_id)
    assert _retry(api, task_id)["resume"] is None

    _recover(api, task_id)

    assert await kept(task_id) == "", "the run's work was the failure: the retry was to start from the base"


async def test_a_task_never_sent_back_afresh_goes_on_from_its_last_run(api, conn, kept):  # noqa: F811
    task_id = _new(api)
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    first = _ran(conn, task_id)
    _failed(api, SYSTEM_DOWN, task_id)
    _retry(api, task_id)
    assert await kept(task_id) == first

    # Its retry's workflow ended before its first run: the recovery goes on from the same work.
    _recover(api, task_id)
    assert await kept(task_id) == first
