"""A run the agent ended with its blocked tool, read by the wall it met.

Task t-84f739f8995d (issue VL-16367) failed on 2026-12-16: its sandbox broke, and every bash, read and ls call
answered only "...". The agent called blocked, as its guidelines say for output out of reach. The run service
recorded every blocked run as sandbox_blocked, which asks a person at every level of autonomy to edit the issue or
ask a sysadmin to allow something, while the task's card said a system stopped answering and to retry. A broken
sandbox is an outside failure a new run would likely pass.

Its record names no wall: the harness image of the day had no kind on the blocked tool. Such a record is read once by
the model that reads failures (failures.UNSETTLED): transient settles it as sandbox_broke, which Muxxy retries, and
permanent as sandbox_blocked, which asks a person. These tests replay that record through the Task Manager with a fake
model, at every level of autonomy, and check that the needs list, the card and the Task API read it the same way.
"""

from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import db, said
from meta_harness.planner import actions
from meta_harness.supervisor import diagnose, explain, failures, ledger, rules
from meta_harness.supervisor.loop import Supervisor
from meta_harness.tasks.service import with_reading
from meta_harness.tasks.store import MAX_DRIVES

from .test_loop import Events, Host, Tasks, Workflows, _goal, _standing, migrated  # noqa: F401 - migrated is a fixture

pytestmark = pytest.mark.db

WHAT = 'every bash, read and ls call returns only "..." in place of its output'
NEEDS = "a sandbox whose tools return their output"
# The record as the run service wrote it for t-84f739f8995d: the kind and the agent's words, and no `block` fact.
REASON = f"run 1 ended blocked: {WHAT}; it needs {NEEDS}"
FACTS = {"run": 1, "what": WHAT, "needs": NEEDS}
LEVELS = ("ask", "standard", "full", "yolo")
# What the Task Manager's card and step said of it then: a system stopped answering, retry it.
SAID_THEN = said.stopped("infrastructure")[0]


@pytest.fixture(autouse=True)
def clean():
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE supervisor.standing, supervisor.remedy")
    yield


def _record(**more: object) -> dict:
    return {
        "status": "failed",
        "status_reason": REASON,
        "reason_kind": "sandbox_blocked",
        "reason_facts": dict(FACTS),
        **more,
    }


def _reader(kind: str, asked: list[str]):
    async def diagnoser(reason: str) -> tuple[str, str, str, str]:
        asked.append(reason)
        return kind, "the sandbox's tools stopped answering", "claude:test-model", "0.0001"

    return diagnoser


def _goal_at(autonomy: str) -> str:
    goal_id = _goal("active")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET autonomy = %s WHERE id = %s", (autonomy, goal_id))
    return goal_id


async def _pass(kind: str, autonomy: str, *, since: timedelta = timedelta(minutes=10), **more: object):
    """One pass of the Task Manager over the record, its failure read by a fake model as kind."""
    tasks, events, asked = Tasks(), Events(), []
    now = datetime.now(UTC)
    task = tasks.add(
        "failed",
        goal_id=_goal_at(autonomy),
        status_changed_at=(now - since).isoformat(),
        **{key: value for key, value in _record().items() if key != "status"},
        **more,
    )
    await Supervisor(tasks, events, Workflows(), Host(), diagnoser=_reader(kind, asked)).pass_once(now)
    return tasks, task, asked


def test_the_record_alone_is_unread_and_its_reading_settles_it():
    unread = failures.of(_record())
    assert (unread.known, unread.cause, unread.permission, unread.outside) == (False, "", None, None)
    broke = failures.of(_record(**{failures.MODEL_READ: failures.TRANSIENT}))
    assert (broke.cause, broke.kind, broke.lift, broke.permission) == ("sandbox_broke", "transient", "retry", None)
    refused = failures.of(_record(**{failures.MODEL_READ: failures.PERMANENT}))
    assert (refused.cause, refused.kind, refused.permission) == ("sandbox_blocked", "permanent", "sandbox")
    assert refused.lift == failures.PERMISSION_LIFTS["sandbox"]
    # A record that names its wall needs no reading, whatever a reading says.
    named = _record(reason_facts={**FACTS, "block": failures.REFUSED}, **{failures.MODEL_READ: failures.TRANSIENT})
    assert failures.of(named).cause == "sandbox_blocked"


@pytest.mark.parametrize("autonomy", ["standard", "full", "yolo"])
async def test_read_as_the_systems_it_is_retried_without_asking(autonomy: str):
    tasks, task, asked = await _pass(failures.TRANSIENT, autonomy)

    assert asked == [REASON], "read once, by its reason"
    assert [(t, a) for t, a, *_ in tasks.driven] == [(task["id"], "retry")]
    [row] = [r for r in ledger.read(task_id=task["id"]) if r["remedy"] == ledger.DIAGNOSE]
    assert row["finding"] == failures.TRANSIENT


async def test_read_as_the_systems_at_chill_retry_is_offered_first():
    tasks, task, _ = await _pass(failures.TRANSIENT, "ask")

    assert tasks.driven == []
    asked = _standing(task["id"])
    assert (asked["owner"], asked["situation"], asked["moves"][0]) == ("operator", "retry_due", "retry")
    assert "needs_sandbox_change" not in asked["situation"]


@pytest.mark.parametrize("autonomy", LEVELS)
async def test_read_as_the_tasks_own_a_person_is_asked_for_the_sandbox_change(autonomy: str):
    tasks, task, _ = await _pass(failures.PERMANENT, autonomy)

    assert tasks.driven == []
    asked = _standing(task["id"])
    assert (asked["owner"], asked["situation"]) == ("operator", "needs_sandbox_change")
    assert asked["moves"][:2] == ["edit_issue", "open_egress_setting"]


async def test_read_as_the_systems_after_its_retries_a_person_is_asked_with_retry():
    tasks, task, _ = await _pass(failures.TRANSIENT, "standard", drives=MAX_DRIVES)

    assert tasks.driven == []
    asked = _standing(task["id"])
    assert (asked["owner"], asked["situation"], asked["moves"][0]) == ("operator", "failed_retries_used", "retry")


async def test_read_as_the_systems_long_ago_a_person_is_asked_with_retry():
    tasks, task, _ = await _pass(failures.TRANSIENT, "standard", since=rules.RETRY_WINDOW + timedelta(hours=1))

    assert tasks.driven == []
    asked = _standing(task["id"])
    assert (asked["owner"], asked["situation"], asked["moves"][0]) == ("operator", "failed_long_ago", "retry")


async def test_until_the_model_reads_it_it_waits_unread_and_asks_nobody():
    tasks, events = Tasks(), Events()
    now = datetime.now(UTC)
    task = tasks.add(
        "failed",
        goal_id=_goal_at("standard"),
        status_changed_at=(now - timedelta(minutes=10)).isoformat(),
        **{key: value for key, value in _record().items() if key != "status"},
    )

    async def unreachable(reason: str) -> tuple[str, str, str, str]:
        raise diagnose.DiagnoseError("the HTTP Gateway answered 503: busy")

    await Supervisor(tasks, events, Workflows(), Host(), diagnoser=unreachable).pass_once(now)

    assert tasks.driven == []
    assert (_standing(task["id"])["owner"], _standing(task["id"])["situation"]) == ("supervisor", "failure_unread")


@pytest.mark.parametrize(
    ("reading", "action", "label"),
    [(failures.TRANSIENT, "retry", None), (failures.PERMANENT, "open_task", "Edit the issue")],
)
async def test_the_needs_list_and_the_card_read_it_as_the_task_manager_does(reading: str, action: str, label: str):
    """At Chill both readings ask a person: the needs list offers what the Task Manager's ask offers first, served
    with the reading the Task API puts on the task (ledger.readings)."""
    _, task, _ = await _pass(reading, "ask")
    served = with_reading({key: value for key, value in task.items() if key != failures.MODEL_READ})
    assert served[failures.MODEL_READ] == reading, "the Task API serves the model's reading"
    served["standing"] = {**_standing(task["id"]), "checked_at": datetime.now(UTC).isoformat()}

    goal = {"id": task["goal_id"], "label": "mh:x", "status": "active", "autonomy": "ask"}
    [need] = actions.for_goal(goal, [{"ref": "mh:i-1", "state": "open", "task_id": task["id"]}], [served])
    assert need["action"] == action
    if label:
        assert need["asks"] == label

    card = explain.diagnose(served)
    assert card["kind"] == ("sandbox_broke" if reading == failures.TRANSIENT else "sandbox_blocked")
    assert WHAT.rstrip(".") in card["cause"]
    assert said.failure(served)[0] != SAID_THEN, "never worded as a system that stopped answering"


def test_a_record_the_model_has_not_read_gets_no_reading_from_the_task_api():
    task = with_reading({"id": "t-unread", **_record()})
    assert failures.MODEL_READ not in task and ledger.reading(task) == ""
    assert explain.diagnose(task)["kind"] == "sandbox_blocked"
    assert said.failure(task)[0] != SAID_THEN
