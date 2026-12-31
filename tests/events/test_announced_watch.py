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
from meta_harness.health import scheduled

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


async def test_the_first_reading_after_a_restart_cannot_clear_a_missing_announcement(
    conn: psycopg.Connection, log: _Log
) -> None:
    ref = _issue(conn, goal_rows.insert(conn, "dave"))
    await announced.check(log)
    _hold(conn, ref)
    await announced.check(log)
    await announced.check(log)
    [failed] = [source for source in scheduled.coverage(conn) if source.name == announced.CHECK.name]
    assert failed.passed is False and failed.failures == 1
    announced.forget()
    await announced.check(log)
    assert failed in scheduled.coverage(conn)
    assert len(log.found()) == 1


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


# A task's stops: each is a row of its own, and what is noted on one is told by an event that names it.


def _stopped(conn: psycopg.Connection, task_id: str) -> str:
    """Stops the task, and returns the stop's id as its event names it."""
    conn.execute("UPDATE tasks.task SET status = 'failed', status_changed_at = now() WHERE id = %s", (task_id,))
    row = conn.execute(
        "INSERT INTO tasks.stop (task_id, status, at) SELECT id, status, status_changed_at FROM tasks.task "
        "WHERE id = %s RETURNING id::text",
        (task_id,),
    ).fetchone()
    assert row is not None
    return row[0]


def _goes_on(conn: psycopg.Connection, task_id: str) -> None:
    conn.execute("UPDATE tasks.task SET status = 'running', status_changed_at = now() WHERE id = %s", (task_id,))


def _press(conn: psycopg.Connection, stop: str, step: str = "edit_issue") -> None:
    conn.execute("UPDATE tasks.stop SET pressed_step = %s, pressed_at = now() WHERE id = %s", (step, stop))


def test_a_press_its_event_announced_and_a_second_stop_of_the_same_task_report_nothing(conn, log, caplog):
    task_id = _task(conn, goal_rows.insert(conn, "owner"))
    stop = _stopped(conn, task_id)
    announced.watch(log)
    _press(conn, stop)
    log.emit("task_stop_changed", {"stop": stop, "what": "pressed"}, task_id=task_id)
    assert announced.watch(log) == []

    # The task starts again and stops anew. The new stop has no press, and nothing took back the old one's.
    for status in ("running", "failed"):
        log.emit("task_status_changed", {"to": status}, task_id=task_id)
    _goes_on(conn, task_id)
    _stopped(conn, task_id)
    for _ in range(3):
        assert announced.watch(log) == []
    assert log.found() == [] and _warnings(caplog) == []


def test_a_press_with_no_event_is_found_once_and_names_its_task(conn, log, caplog):
    goal_id = goal_rows.insert(conn, "owner")
    pressed, other = _task(conn, goal_id), _task(conn, goal_id)
    stop, others = _stopped(conn, pressed), _stopped(conn, other)
    announced.watch(log)
    _press(conn, stop)
    # An event of another stop, and one of this task that is not of its stop, announce nothing of it.
    log.emit("task_stop_changed", {"stop": others, "what": "pressed"}, task_id=other)
    log.emit("task_status_changed", {"to": "failed"}, task_id=pressed)
    # And one of this stop that tells something else of it.
    log.emit("task_stop_changed", {"stop": stop, "what": "waits"}, task_id=pressed)

    assert announced.watch(log) == [], "its event may come a turn late"
    assert [(change.row, change.field.column) for change in announced.watch(log)] == [(stop, "pressed_step")]
    assert announced.watch(log) == [], "once"
    [event] = [event for event in log.events if event["event_type"] == announced.FOUND]
    assert event["payload"] == {
        "table": announced.STOP,
        "field": "pressed_step",
        "row": stop,
        "missing": ["task_stop_changed"],
        "goal_id": goal_id,
        "task_id": pressed,
    }
    assert event["task_id"] == pressed and len(_warnings(caplog)) == 1


def test_a_fix_marked_on_the_stop_before_a_cancel_is_watched_too(conn, log):
    task_id = _task(conn, goal_rows.insert(conn, "owner"))
    failed = _stopped(conn, task_id)
    _stopped(conn, task_id)
    announced.watch(log)
    conn.execute("UPDATE tasks.stop SET fixed_at = now() WHERE id = %s", (failed,))
    announced.watch(log)
    assert [(change.row, change.field.column) for change in announced.watch(log)] == [(failed, "fixed_at")]


@pytest.mark.parametrize(
    ("column", "what"), [("pressed_step", "pressed"), ("splitting_at", "splitting"), ("fixed_at", "fixed")]
)
def test_each_note_on_a_stop_is_announced_by_its_own_event(conn, log, column, what):
    stop = _stopped(conn, _task(conn, goal_rows.insert(conn, "owner")))
    announced.watch(log)
    value = "'edit_issue'" if column == "pressed_step" else "now()"
    conn.execute(f"UPDATE tasks.stop SET {column} = {value} WHERE id = %s", (stop,))
    log.emit("task_stop_changed", {"stop": stop, "what": what})
    announced.watch(log)
    assert announced.watch(log) == []


def test_a_press_made_just_before_its_task_starts_again_is_still_looked_for(conn, log):
    task_id = _task(conn, goal_rows.insert(conn, "owner"))
    stop = _stopped(conn, task_id)
    announced.watch(log)
    _press(conn, stop)
    _goes_on(conn, task_id)
    log.emit("task_status_changed", {"to": "running"}, task_id=task_id)
    announced.watch(log)
    assert [change.row for change in announced.watch(log)] == [stop]
    assert announced.watch(log) == []
