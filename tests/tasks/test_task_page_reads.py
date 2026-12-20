"""What a task's own page says the Task Manager is about to do, read with the task's goal.

A failed task's page says whether the Task Manager is about to retry it (`retry`), and a budget hold whether it is
about to raise the task's limit (`budget_request.manager`). Each reads the task's goal and other records. They only
help a person decide, so a read that fails never takes the page down: the page shows the task and its buttons. Once
such a step is 2 minutes late, the task's moves give it back to the person (moves.claim_passed).
"""

import logging
import uuid
from datetime import timedelta

import goal_rows
import pytest

from meta_harness import budget_request, db
from meta_harness.supervisor import rules, standing
from meta_harness.supervisor.remedies import raise_limit
from meta_harness.supervisor.rules import Decision

from .test_task_service import (  # noqa: F401 - fixtures
    SERVICE_KEY,
    _as,
    _failed_since,
    _task,
    api,
    events,
    migrated,
)

pytestmark = pytest.mark.db

# Every model failed: a failure on the system's side, which the Task Manager retries once its wait has passed.
OUTAGE = "TaskFailed: every candidate failed (3 runs)"
# A reason no rule reads: the check looks for what a model read in it, which the ledger kept.
UNREAD = "the sandbox lost its disk in a way no rule names"
NOTHING_COMING = {"coming": False, "says": "", "until": None, "reason": ""}


def _goal(status: str = "active", autonomy: str = "standard") -> str:
    goal_id = f"g-{uuid.uuid4().hex[:8]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, "op@example.com", goal_id=goal_id, label=f"mh:{goal_id}", autonomy=autonomy)
        if status != "active":
            conn.execute("UPDATE planner.goal SET status = %s WHERE id = %s", (status, goal_id))
    return goal_id


def _running_in(api, goal_id: str) -> str:  # noqa: F811 - the fixture
    task = api.post("/v1/tasks", json={**_task(max_usd="10.00"), "goal_id": goal_id}, headers=_as(SERVICE_KEY))
    assert task.status_code == 201, task.text
    api.post(f"/v1/tasks/{task.json()['id']}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    return task.json()["id"]


def _running_alone(api) -> str:  # noqa: F811 - the fixture
    """A running task of no goal."""
    task = api.post("/v1/tasks", json=_task(max_usd="10.00"), headers=_as(SERVICE_KEY))
    assert task.status_code == 201, task.text
    api.post(f"/v1/tasks/{task.json()['id']}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    return task.json()["id"]


def _failed_alone(api) -> str:  # noqa: F811 - the fixture
    """A task of no goal that failed 6 minutes ago, once the first wait before a retry has passed."""
    return _failed_in(api, None)


def _failed_in(api, goal_id: str | None, reason: str = OUTAGE) -> str:  # noqa: F811 - the fixture
    """A task of the goal, or of none, that failed 6 minutes ago, once the first wait before a retry has passed."""
    task_id = _running_in(api, goal_id) if goal_id else _running_alone(api)
    failed = api.post(
        f"/v1/tasks/{task_id}/status", json={"status": "failed", "reason": reason}, headers=_as(SERVICE_KEY)
    )
    assert failed.status_code == 200, failed.text
    _failed_since(task_id, timedelta(minutes=6))
    return task_id


def _read(api, task_id: str):  # noqa: F811 - the fixture
    return api.get(f"/v1/tasks/{task_id}", headers=_as(SERVICE_KEY))


def _fails(what: str):
    def read(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"the {what} could not be read")

    return read


def _warned(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    [warned] = [r for r in caplog.records if r.name == "meta_harness.tasks" and r.levelno == logging.WARNING]
    assert warned.problem == "defect" and warned.exc_info
    return warned


def test_a_failed_task_says_a_retry_is_coming_only_while_its_goal_lets_the_task_manager_retry(api):  # noqa: F811
    """The goal's status and level reach the rule: a retry is coming for an active goal that does not ask first,
    and not for a paused goal or for one that asks first."""
    assert _read(api, _failed_in(api, _goal())).json()["retry"]["coming"] is True
    assert _read(api, _failed_in(api, _goal(status="paused"))).json()["retry"] == NOTHING_COMING
    assert _read(api, _failed_in(api, _goal(autonomy="ask"))).json()["retry"] == NOTHING_COMING


@pytest.mark.parametrize("unread", ["ledger", "goal", "task policy"])
def test_a_failed_tasks_page_loads_when_the_retry_check_cannot_read_what_it_needs(
    api,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    unread: str,
) -> None:
    """A read that fails answers 200 with nothing coming, so Retry shows. System health hears of it. The ledger is
    where the model's reading of a failure no rule reads is kept: unread, the failure reads as the task's own."""
    from meta_harness.config import store as config_store
    from meta_harness.planner import store as goal_store
    from meta_harness.supervisor import ledger

    task_id = _failed_in(api, _goal(), UNREAD if unread == "ledger" else OUTAGE)
    where = {
        "ledger": (ledger, "finding"),
        "goal": (goal_store, "get"),
        "task policy": (config_store, "current_document"),
    }
    monkeypatch.setattr(*where[unread], _fails(unread))
    caplog.set_level(logging.WARNING, logger="meta_harness.tasks")

    answer = _read(api, task_id)

    assert answer.status_code == 200, answer.text
    assert answer.json()["retry"] == NOTHING_COMING
    said = _warned(caplog).getMessage()
    if unread == "ledger":
        assert said == f"task {task_id}: Muxxy could not look up how a model read its failure"
    else:
        assert said == f"task {task_id}: whether the Task Manager retries it could not be read"


def test_a_failure_a_model_read_as_the_systems_is_served_with_that_reading_and_its_retry_is_coming(api):  # noqa: F811
    """t-84f739f8995d's kind of record: a run the blocked tool ended, from a harness image that named no wall. Once
    the model that reads failures read it as the system's, every read of the task serves that reading: its card, its
    moves and the retry the Task Manager claims all follow it."""
    from meta_harness import said
    from meta_harness.supervisor import explain, failures, ledger

    reason = 'run 1 ended blocked: every bash call returns only "..."; it needs a sandbox whose tools answer'
    task_id = _running_in(api, _goal())
    body = {"status": "failed", "reason": reason, "reason_kind": "sandbox_blocked", "reason_facts": {"run": 1}}
    assert api.post(f"/v1/tasks/{task_id}/status", json=body, headers=_as(SERVICE_KEY)).status_code == 200
    _failed_since(task_id, timedelta(minutes=6))
    unread = _read(api, task_id).json()
    assert failures.MODEL_READ not in unread and unread["retry"] == NOTHING_COMING
    ledger.write(
        {
            "task_id": task_id,
            "goal_id": unread["goal_id"],
            "situation": "failure_unclear",
            "remedy": ledger.DIAGNOSE,
            "try": 1,
            "of": 1,
            "because": said.capped(reason),
            "outcome": "done",
            "did": "read its failure as a problem outside it",
            "next": "it is retried like any other failure from outside it",
            "error": None,
            "finding": failures.TRANSIENT,
        }
    )

    read = _read(api, task_id).json()

    assert read[failures.MODEL_READ] == failures.TRANSIENT
    assert read["retry"]["coming"] is True
    assert failures.of(read).cause == "sandbox_broke" and explain.diagnose(read)["kind"] == "sandbox_broke"


def test_a_budget_hold_keeps_its_buttons_when_its_goal_cannot_be_read(
    api,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Whether the Task Manager raises the limit reads the goal. When that fails, the hold asks as before."""
    from meta_harness.planner import store as goal_store

    task_id = _running_in(api, _goal())
    reason = budget_request.hold_reason("fix run 4", "2.5", budget_request.task_why("0.75", "10"))
    held = {"status": "running", "reason": reason, "waiting_on": "budget"}
    assert api.post(f"/v1/tasks/{task_id}/status", json=held, headers=_as(SERVICE_KEY)).status_code == 200
    monkeypatch.setattr(goal_store, "get", _fails("goal"))
    caplog.set_level(logging.WARNING, logger="meta_harness.tasks")

    answer = _read(api, task_id)

    assert answer.status_code == 200, answer.text
    asked = answer.json()["budget_request"]
    assert (asked["for"], asked["to_usd"]) == ("task", "12.00") and "manager" not in asked
    said = _warned(caplog).getMessage()
    assert said == f"task {task_id}: whether the Task Manager raises its limit could not be read"


def _listed(api, goal_id: str, task_id: str) -> dict:  # noqa: F811 - the fixture
    """The task's row in its goal's list of tasks."""
    found = api.get(f"/v1/tasks?goal_id={goal_id}", headers=_as(SERVICE_KEY)).json()["tasks"]
    [row] = [task for task in found if task["id"] == task_id]
    return row


def _record(task_id: str, decision: Decision) -> None:
    """The Task Manager's record of the task, as its pass saves it."""
    with db.connect(autocommit=True) as conn:
        standing.save(conn, task_id, decision)


def test_a_retry_not_made_within_2_minutes_is_retry_on_the_tasks_page_and_in_every_list(api):  # noqa: F811
    """The Task Manager's record says it retries the task. Once its 2 minutes pass with no retry, the page says it is
    up to the person now, and the task's read and its list row serve Retry with that sentence."""
    goal_id = _goal()
    task_id = _failed_in(api, goal_id)
    _record(task_id, Decision("supervisor", "retry_due", "it failed outside", action="retry", kind="retry_due"))
    coming = _read(api, task_id).json()
    assert coming["retry"]["coming"] is True and coming["standing"]["moves"] == ["cancel"]

    _failed_since(task_id, timedelta(minutes=8))
    late = _read(api, task_id).json()
    assert late["retry"]["reason"] == rules.NOT_RETRIED
    assert late["standing"]["moves"] == ["retry", "cancel"] and late["standing"]["recommended"] == "retry"
    listed = _listed(api, goal_id, task_id)
    assert listed["retry"] == late["retry"] and listed["standing"]["moves"] == ["retry", "cancel"]


def test_a_raise_not_made_within_2_minutes_brings_the_holds_answers_back_on_every_page(api):  # noqa: F811
    """The Task Manager's record says it raises the held task's limit. Once its 2 minutes pass with no raise, the
    hold says it is up to the person now, and its answers are served with that sentence."""
    goal_id = _goal()
    task_id = _running_in(api, goal_id)
    reason = budget_request.hold_reason("fix run 4", "2.5", budget_request.task_why("0.75", "10"))
    held = {"status": "running", "reason": reason, "waiting_on": "budget"}
    assert api.post(f"/v1/tasks/{task_id}/status", json=held, headers=_as(SERVICE_KEY)).status_code == 200
    _record(task_id, Decision("supervisor", "budget_hold_raise", "it may be raised", action="raise_limit"))
    raising = _read(api, task_id).json()
    assert raising["budget_request"]["manager"]["raising"] is True
    assert raising["standing"]["moves"] == ["cancel"]

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET updated_at = now() - interval '3 minutes' WHERE id = %s", (task_id,))
    late = _read(api, task_id).json()
    assert late["budget_request"]["manager"] == {"raising": False, "says": raise_limit.NOT_RAISED}
    assert late["standing"]["moves"] == ["raise_task_budget", "end_task", "cancel"]
    assert late["standing"]["recommended"] == "raise_task_budget"
    assert _listed(api, goal_id, task_id)["standing"]["moves"] == late["standing"]["moves"]


def _owned_by(api, owner: str) -> set[str]:  # noqa: F811 - the fixture
    """The ids of the tasks the Task API lists as this owner's, as Needs you and the Tasks page read them."""
    found = api.get(f"/v1/tasks?has_it={owner}&limit=1000", headers=_as(SERVICE_KEY)).json()
    assert found["total"] == len(found["tasks"])
    return {task["id"] for task in found["tasks"]}


@pytest.mark.parametrize("goal", [True, False])
def test_a_task_whose_raise_or_retry_ran_out_is_listed_as_the_operators_in_a_goal_and_with_none(api, goal):  # noqa: F811
    """Their records still name the Task Manager. Once its 2 minutes pass with the step untaken, each task's page
    says it is up to the person, so the list of what waits on them has it too, and the Task Manager's list does not.
    Needs you reads that list for the tasks of no goal."""
    goal_id = _goal() if goal else None
    held_id = _running_in(api, goal_id) if goal_id else _running_alone(api)
    reason = budget_request.hold_reason("fix run 4", "2.5", budget_request.task_why("0.75", "10"))
    held = {"status": "running", "reason": reason, "waiting_on": "budget"}
    assert api.post(f"/v1/tasks/{held_id}/status", json=held, headers=_as(SERVICE_KEY)).status_code == 200
    _record(held_id, Decision("supervisor", "budget_hold_raise", "it may be raised", action="raise_limit"))
    failed_id = _failed_in(api, goal_id) if goal_id else _failed_alone(api)
    _record(failed_id, Decision("supervisor", "retry_due", "it failed outside", action="retry", kind="retry_due"))
    claimed = {held_id, failed_id}
    assert not claimed & _owned_by(api, "operator") and claimed <= _owned_by(api, "supervisor"), "claims hold"

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET updated_at = now() - interval '3 minutes' WHERE id = %s", (held_id,))
    _failed_since(failed_id, timedelta(minutes=8))

    mine = _owned_by(api, "operator")
    assert claimed <= mine and not claimed & _owned_by(api, "supervisor")
    for task_id in claimed:
        assert _read(api, task_id).json()["standing"]["owner"] == "operator"
