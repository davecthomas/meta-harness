"""The newest activity of any age, read through the event service as the person who asks (`overview_activity.latest`)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import goal_rows
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, remote, work
from meta_harness.events.client import EventClient, new_event
from meta_harness.events.service import create_app
from meta_harness.planner import overview_activity as feed

from .test_planner import migrated  # noqa: F401 - fixture

pytestmark = pytest.mark.db

AUTH = {"Authorization": "Bearer key"}
NOW = datetime.now(UTC)


@pytest.fixture
def events() -> Iterator[EventClient]:
    """The planner's client of the real event service."""
    client = EventClient("http://events.test", source="test")
    with TestClient(create_app(service_keys={"key": "test"}), headers=AUTH) as http:
        client.http = remote.SyncRemote("events", http)
        yield client


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _goal(owner: str) -> tuple[str, str]:
    """A goal of this person's with one task: their ids."""
    task = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal = goal_rows.insert(conn, owner)
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'davecthomas/meta-harness', 'bug', "
            "%s, 0, 'A task', 'Do it.', '[]', 'closed')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", goal),
        )
    return goal, task


def _happened(events: EventClient, days_ago: int, kind: str, payload: dict, task: str | None = None) -> str:
    """Records that this happened so long ago, and returns the event's id."""
    event = new_event(kind, "test", payload, task_id=task, time_utc=(NOW - timedelta(days=days_ago)).isoformat())
    events.http.call("POST", "/v1/events", json={"events": [event]})
    return event["event_id"]


def _latest(events: EventClient, who: str, limit: int = 10, **held: str) -> list[str]:
    with work.Work.as_user(who).run():
        return [item["id"] for item in feed.latest(events, limit, **held)["items"]]


def test_a_person_gets_what_they_may_read_however_old_and_one_goals_or_one_tasks_alone(events: EventClient) -> None:
    ana, bo = _user("ana"), _user("bo")
    (first, its_task), (second, other_task), (bos, bos_task) = _goal(ana), _goal(ana), _goal(bo)
    closed = {"from": "running", "to": "closed"}
    met = _happened(events, 40, "goal_met", {"goal_id": first})
    ended = _happened(events, 30, "task_status_changed", closed, its_task)
    other_ended = _happened(events, 20, "task_status_changed", closed, other_task)
    other_met = _happened(events, 10, "goal_met", {"goal_id": second})
    his = [
        _happened(events, 2, "task_status_changed", closed, bos_task),
        _happened(events, 1, "goal_met", {"goal_id": bos}),
    ]

    assert _latest(events, ana) == [other_met, other_ended, ended, met]
    assert _latest(events, ana, 1) == [other_met]
    assert _latest(events, ana, goal_id=first) == [ended, met], "a goal's own, and its task's"
    assert _latest(events, ana, task_id=its_task) == [ended]
    assert _latest(events, bo) == his[::-1]
    assert _latest(events, ana, goal_id=bos) == _latest(events, ana, task_id=bos_task) == []
