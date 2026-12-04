"""The Inbox's items that inform: decided on the server, a sysadmin's alone, never a need, gone once read
(planner/informs.py, docs/specs/system-health.md, Notifications)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import informs
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated  # noqa: F401

pytestmark = pytest.mark.db


def _as(who: str, role: str) -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}


ROOT = _as("root@example.com", "admin")
ANA = _as("ana@example.com", "user")


def _event(events: Events, event_type: str, payload: dict, at: datetime | None = None) -> None:
    events.emit(event_type, payload, time_utc=(at or datetime.now(UTC)).isoformat())


@pytest.fixture
def world(migrated) -> Iterator[tuple[TestClient, Events, str]]:  # noqa: F811
    signature = f"sig-{uuid.uuid4().hex}"
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, level, message, first_seen, last_seen, "
            "issue_url) VALUES (%s, 'planner', 'ERROR', 'could not write the update', %s, %s, %s)",
            (signature, now, now, "https://tracker.example/VL-1"),
        )
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        yield http, events, signature
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.health_problem WHERE signature = %s", (signature,))
        conn.execute("DELETE FROM planner.inbox_read WHERE operator IN ('root@example.com', 'ana@example.com')")


def _served(http: TestClient, who: dict) -> dict:
    response = http.get("/v1/needs", headers=who)
    assert response.status_code == 200, response.text
    return response.json()


def test_an_issue_filed_on_its_own_informs_a_sysadmin_with_its_link_and_is_no_need(world) -> None:
    http, events, signature = world
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "automatic"})
    # One a sysadmin filed by the button is theirs already: it informs nobody.
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "root@example.com"})
    served = _served(http, ROOT)
    assert [(i["kind"], i["title"], i["href"], i["to"]) for i in served["informs"]] == [
        ("issue_filed", "could not write the update", "https://tracker.example/VL-1", "")
    ]
    # Never counted, never a need.
    assert served["count"] == len(served["needs"])
    assert not {i["key"] for i in served["informs"]} & {n["key"] for n in served["needs"]}


def test_only_a_sysadmin_is_informed_or_marks_an_item_read(world) -> None:
    http, events, signature = world
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "automatic"})
    assert _served(http, ANA)["informs"] == []
    key = _served(http, ROOT)["informs"][0]["key"]
    assert http.post("/v1/sysadmin/informs/read", json={"keys": [key]}, headers=ANA).status_code == 403
    assert [i["key"] for i in _served(http, ROOT)["informs"]] == [key]


def test_an_item_read_leaves_that_sysadmins_inbox_alone(world) -> None:
    http, events, signature = world
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "automatic"})
    key = _served(http, ROOT)["informs"][0]["key"]
    marked = http.post("/v1/sysadmin/informs/read", json={"keys": [key]}, headers=ROOT)
    assert marked.status_code == 200 and marked.json() == {"read": 1}
    assert _served(http, ROOT)["informs"] == []
    other = _as("ops@example.com", "admin")
    assert [i["key"] for i in _served(http, other)["informs"]] == [key]


def test_a_goal_started_on_its_own_links_to_the_goal_and_one_a_sysadmin_started_informs_nobody(world) -> None:
    http, events, signature = world
    _event(events, "health_goal_started", {"signature": signature, "goal_id": "g-1", "by": "auto_start"})
    _event(events, "health_goal_started", {"signature": signature, "goal_id": "g-2", "by": "root@example.com"})
    assert [(i["kind"], i["to"]) for i in _served(http, ROOT)["informs"]] == [("goal_started", "/goals/g-1")]


def test_an_item_older_than_a_week_is_not_listed(world) -> None:
    http, events, signature = world
    old = datetime.now(UTC) - informs.KEPT - timedelta(hours=1)
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "automatic"}, old)
    assert _served(http, ROOT)["informs"] == []


def test_an_unreadable_event_service_informs_of_nothing_and_the_needs_still_say_why() -> None:
    class Broken(Events):
        def read(self, *args, **kwargs):
            raise RuntimeError("down")

    app = create_app(
        Broken(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        served = _served(http, ROOT)
    assert served["informs"] == []
    assert "check_events" in {n["action"] for n in served["needs"]}
