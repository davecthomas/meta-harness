"""A console user reads the events of their own goals only (docs/specs/multi-user.md, owners.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.events import store
from meta_harness.events.client import new_event
from meta_harness.events.service import create_app

from .test_event_service import AUTH, KEYS, _service_key, migrated  # noqa: F401
from meta_harness import work

pytestmark = pytest.mark.db


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _for(user: str) -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {**AUTH, "X-MH-Actor": user, "X-MH-Role": "user"}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


@pytest.fixture
def anas():
    """A goal of Ana's with one task, and four events: about the goal, about its task, a report of hers, and
    one about no goal. Returns (ana, the run id every event carries, the goal's id)."""
    ana, run, goal, task = (
        _user("ana"),
        f"run-{uuid.uuid4().hex[:8]}",
        f"g-{uuid.uuid4().hex[:12]}",
        f"t-{uuid.uuid4().hex[:12]}",
    )
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.goal (id, created_by, owner, statement, repos, label, modality, modality_source, "
            "status) VALUES (%s, %s, %s, 'Work.', %s, %s, 'fix', 'operator', 'active')",
            (goal, ana, ana, ["davecthomas/meta-harness"], f"mh:test-{uuid.uuid4().hex[:6]}"),
        )
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'davecthomas/meta-harness', 'bug', "
            "%s, 0, 'A task', 'Do it.', '[]', 'queued')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", goal),
        )
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        events = [
            new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": goal}),
            new_event("debug_ping", "test", {"n": 2}, run_id=run, task_id=task),
            new_event("debug_ping", "test", {"n": 3, "owner": ana}, run_id=run),
            new_event("debug_ping", "test", {"n": 4}, run_id=run),
        ]
        assert http.post("/v1/events", json={"events": events}).status_code == 200
    return ana, run, goal


def _seen(http, run: str, headers: dict) -> list[int]:
    found = http.get(f"/v1/events?run_id={run}", headers=headers).json()["events"]
    return sorted(e["payload"]["n"] for e in found)


def test_a_user_reads_the_events_of_their_own_goal_and_another_user_reads_none_of_them(anas):
    ana, run, goal = anas
    with TestClient(create_app(service_keys=KEYS)) as http:
        assert _seen(http, run, _for(ana)) == [1, 2, 3], "her goal's, her task's and her own report; not the rest"
        assert _seen(http, run, _for(_user("bo"))) == []
        assert _seen(http, run, AUTH) == [1, 2, 3, 4], "a service's own read is of every event"
        # Naming another user's goal finds nothing either.
        asked = http.get(f"/v1/events?goal_id={goal}", headers=_for(_user("bo"))).json()["events"]
        assert asked == []


def test_the_live_stream_reads_for_the_user_it_was_opened_by(anas):
    ana, run, _ = anas
    with db.connect(autocommit=True) as conn:
        with work.current().seen_by(ana).run():
            hers = store.read(conn, {"run_id": run}, 0, 100)
        with work.current().seen_by(_user("bo")).run():
            his = store.read(conn, {"run_id": run}, 0, 100)
    assert len(hers) == 3 and his == []


def test_an_admin_also_reads_the_deployments_own_events_and_still_none_of_another_users(anas):
    ana, run, _ = anas
    admin = {**AUTH, "X-MH-Actor": _user("admin"), "X-MH-Role": "admin"}
    with TestClient(create_app(service_keys=KEYS)) as http:
        assert _seen(http, run, admin) == [4], "the event about no goal, and nothing of Ana's"
        assert _seen(http, run, {**_for(ana), "X-MH-Role": "admin"}) == [1, 2, 3, 4]


def test_a_health_goal_started_event_is_a_sysadmins_alone():
    """System health's start of a sysadmin goal names the goal, so only a sysadmin reads it (owners.event_clause)."""
    run, goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.goal (id, created_by, owner, statement, repos, label, modality, modality_source, "
            "status, audience) VALUES (%s, 'system', 'system', 'Fix it.', %s, NULL, 'fix', 'operator', 'active', "
            "'sysadmin')",
            (goal, ["davecthomas/meta-harness"]),
        )
    started = {"signature": "meta_harness.planner:abc", "goal_id": goal, "ref": "jira:VL-9", "by": "root@example.com"}
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        event = new_event("health_goal_started", "test", started, run_id=run, tags={"goal_id": goal})
        assert http.post("/v1/events", json={"events": [event]}).status_code == 200
        sysadmin = {**AUTH, "X-MH-Actor": _user("root"), "X-MH-Role": "admin"}
        seen = http.get(f"/v1/events?run_id={run}", headers=sysadmin).json()["events"]
        assert [e["payload"]["goal_id"] for e in seen] == [goal]
        assert http.get(f"/v1/events?run_id={run}", headers=_for(_user("ana"))).json()["events"] == []


def test_a_health_problem_change_with_no_goal_is_a_sysadmins_alone():
    """A System health move that names no goal (health/verifying.py) is about no goal: only an admin, the sysadmin,
    reads it, and no other console user does (owners.event_clause)."""
    run = f"run-{uuid.uuid4().hex[:8]}"
    changed = {"signature": "meta_harness.planner:abc", "state": "filed", "from": "fixing", "reason": "x"}
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        event = new_event("health_problem_changed", "test", changed, run_id=run)
        assert http.post("/v1/events", json={"events": [event]}).status_code == 200
        sysadmin = {**AUTH, "X-MH-Actor": _user("root"), "X-MH-Role": "admin"}
        assert [e["event_type"] for e in http.get(f"/v1/events?run_id={run}", headers=sysadmin).json()["events"]] == [
            "health_problem_changed"
        ]
        assert http.get(f"/v1/events?run_id={run}", headers=_for(_user("ana"))).json()["events"] == []
