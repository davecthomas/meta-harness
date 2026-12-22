"""The planner's watch finds a change that no event announced, and tells the pages and passes of it
(events/announced.py `watch`)."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from meta_harness import migrations, problems
from meta_harness.events import announced
from meta_harness.events.announced import GOAL, LINK, TASK

import goal_rows

pytestmark = pytest.mark.db


class _Log:
    """The event log: what the watch reads, and what it records."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.reads: list[str] = []

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        event = {"position": len(self.events) + 1, "event_type": event_type, "payload": payload or {}, **fields}
        self.events.append(event)
        return str(event["position"])

    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict[str, Any]:
        types = filters.get("event_type", "").split(",")
        if before_position is None:
            self.reads.append(filters["event_type"])
        found = [e for e in self.events if e["position"] > from_position and e["event_type"] in types][:limit]
        return {"events": found, "latest_position": len(self.events)}

    def found(self) -> list[dict[str, Any]]:
        return [event["payload"] for event in self.events if event["event_type"] == announced.FOUND]


@pytest.fixture
def log() -> _Log:
    return _Log()


@pytest.fixture(autouse=True)
def no_reading_kept(conn: psycopg.Connection) -> Iterator[None]:
    migrations.apply(conn)
    announced.forget()
    yield
    announced.forget()


def _issue(conn: psycopg.Connection, goal_id: str) -> str:
    ref = f"github:o/r#{int(uuid.uuid4().hex[:8], 16)}"
    conn.execute(
        "INSERT INTO planner.issue_link (ref, goal_id, repo, state, depends_on) VALUES (%s, %s, 'o/r', 'open', '{}')",
        (ref, goal_id),
    )
    return ref


def _task(conn: psycopg.Connection, goal_id: str) -> str:
    task_id = "t-" + uuid.uuid4().hex[:12]
    conn.execute(
        "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, description, "
        "acceptance_checks, status) VALUES (%s, 'planner', %s, 'o/r', 'bug', %s, 2, 't', 'd', '[]', 'queued')",
        (task_id, task_id, goal_id),
    )
    return task_id


def _hold(conn: psycopg.Connection, ref: str) -> None:
    conn.execute("UPDATE planner.issue_link SET held_kind = 'size' WHERE ref = %s", (ref,))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if "none of its events came" in record.getMessage()]


def test_the_first_turn_only_takes_a_reading(conn, log, caplog):
    _hold(conn, _issue(conn, goal_rows.insert(conn, "dave")))
    assert announced.watch(log) == [] and log.events == [] and log.reads == []
    assert announced.watch(log) == [] and log.reads == [], "nothing changed, so no event is looked for"
    assert _warnings(caplog) == []


def test_a_change_its_event_announced_reports_nothing(conn, log, caplog):
    goal_id = goal_rows.insert(conn, "dave")
    ref, task_id = _issue(conn, goal_id), _task(conn, goal_id)
    announced.watch(log)

    _hold(conn, ref)
    log.emit("issue_held", {"ref": ref, "goal_id": goal_id, "held_kind": "size"})
    conn.execute("UPDATE tasks.task SET status = 'running' WHERE id = %s", (task_id,))
    log.emit("task_status_changed", {"from": "queued", "to": "running"}, task_id=task_id)
    conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (goal_id,))
    log.emit("goal_changed", {"goal_id": goal_id})
    for _ in range(3):
        assert announced.watch(log) == []
    assert log.found() == [] and _warnings(caplog) == []
    assert log.reads == ["goal_changed,goal_met,issue_held,issue_released,task_status_changed"], "one read, once"


def test_an_event_that_arrives_a_turn_late_reports_nothing(conn, log):
    goal_id = goal_rows.insert(conn, "dave")
    ref = _issue(conn, goal_id)
    announced.watch(log)
    _hold(conn, ref)
    assert announced.watch(log) == []
    log.emit("issue_held", {"ref": ref, "goal_id": goal_id, "held_kind": "size"})
    assert announced.watch(log) == [] and announced.watch(log) == []
    assert log.found() == []


def test_a_change_with_no_event_is_reported_once_at_the_next_turn(conn, log, caplog):
    goal_id = goal_rows.insert(conn, "dave")
    ref, task_id = _issue(conn, goal_id), _task(conn, goal_id)
    # An event of the same kind that names another issue, and one from before the reading, announce nothing.
    log.emit("issue_held", {"ref": ref, "goal_id": goal_id, "held_kind": "size"})
    announced.watch(log)
    _hold(conn, ref)
    conn.execute("UPDATE tasks.task SET status = 'failed' WHERE id = %s", (task_id,))
    log.emit("issue_held", {"ref": ref + "1", "goal_id": goal_id, "held_kind": "size"})

    assert announced.watch(log) == [] and log.found() == [] and _warnings(caplog) == []
    assert {(change.field.table, change.row) for change in announced.watch(log)} == {(LINK, ref), (TASK, task_id)}

    assert log.found() == [
        {
            "table": LINK,
            "field": "held_kind",
            "row": ref,
            "missing": ["issue_released", "issue_held"],
            "goal_id": goal_id,
            "ref": ref,
        },
        {
            "table": TASK,
            "field": "status",
            "row": task_id,
            "missing": ["task_status_changed"],
            "goal_id": goal_id,
            "task_id": task_id,
        },
    ]
    assert [event.get("task_id") for event in log.events[-2:]] == [None, task_id]
    assert all(event["tags"] == {"goal_id": goal_id} for event in log.events[-2:])
    held, _ = _warnings(caplog)
    assert ref in held.getMessage() and "held_kind" in held.getMessage() and "issue_held" in held.getMessage()
    assert problems.reportable(held) and problems.mark(held) == problems.DEFECT

    assert announced.watch(log) == [] and len(_warnings(caplog)) == 2, "each change is told once"


def test_a_row_that_ended_is_read_once_more(conn, log):
    goal_id = goal_rows.insert(conn, "dave")
    ref, task_id = _issue(conn, goal_id), _task(conn, goal_id)
    announced.watch(log)

    conn.execute("UPDATE tasks.task SET status = 'closed' WHERE id = %s", (task_id,))
    conn.execute("UPDATE planner.goal SET status = 'met' WHERE id = %s", (goal_id,))
    conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE ref = %s", (ref,))
    announced.watch(log)
    # Changes to a task that is over and to an issue of a goal that ended are nobody's to act on.
    conn.execute("UPDATE tasks.task SET status = 'canceled' WHERE id = %s", (task_id,))
    conn.execute("UPDATE planner.issue_link SET dropped = true WHERE ref = %s", (ref,))

    told = {(change.field.table, change.field.column) for change in announced.watch(log)}
    assert told == {(TASK, "status"), (GOAL, "status"), (LINK, "state")}
    assert announced.watch(log) == []


def test_an_issue_another_goal_took_is_announced_by_that_goals_event(conn, log):
    first, second = goal_rows.insert(conn, "dave"), goal_rows.insert(conn, "dave")
    ref = _issue(conn, first)
    _hold(conn, ref)
    announced.watch(log)
    conn.execute("UPDATE planner.issue_link SET goal_id = %s, held_kind = NULL WHERE ref = %s", (second, ref))
    log.emit("issue_added", {"ref": ref, "goal_id": second})
    assert announced.watch(log) == [] and announced.watch(log) == []


def test_a_log_that_cannot_be_read_loses_no_change(conn, log, monkeypatch):
    goal_id = goal_rows.insert(conn, "dave")
    ref = _issue(conn, goal_id)
    announced.watch(log)
    _hold(conn, ref)
    read = log.read

    def down(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("the event service is down")

    monkeypatch.setattr(log, "read", down)
    with pytest.raises(RuntimeError):
        announced.watch(log)
    monkeypatch.setattr(log, "read", read)
    announced.watch(log)
    assert [change.row for change in announced.watch(log)] == [ref]
