"""A sysadmin goal's events are a sysadmin's alone (docs/specs/system-health.md, owners.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners
from meta_harness.events.client import new_event
from meta_harness.events.service import create_app

from .test_event_service import AUTH, KEYS, _service_key, migrated  # noqa: F401
from meta_harness import work

pytestmark = pytest.mark.db


def _for(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {**AUTH, "X-MH-Actor": user, "X-MH-Role": role}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def test_a_sysadmin_goals_events_reach_a_sysadmin_and_no_other_user():
    run, goal, task = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}", f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.goal (id, created_by, owner, statement, repos, label, modality, modality_source, "
            "status, audience) VALUES (%s, %s, %s, 'Fix it.', %s, NULL, 'fix', 'operator', 'active', %s)",
            (goal, owners.SYSTEM, owners.SYSTEM, ["davecthomas/meta-harness"], owners.SYSADMIN),
        )
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'davecthomas/meta-harness', 'bug', "
            "%s, 0, 'A task', 'Do it.', '[]', 'queued')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", goal),
        )
    with TestClient(create_app(service_keys=KEYS)) as http:
        sent = [
            new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": goal}),
            new_event("debug_ping", "test", {"n": 2, "goal_id": goal}, run_id=run),
            new_event("debug_ping", "test", {"n": 3}, run_id=run, task_id=task),
        ]
        assert http.post("/v1/events", json={"events": sent}, headers=AUTH).status_code == 200

        def seen(headers: dict) -> list[int]:
            found = http.get(f"/v1/events?run_id={run}", headers=headers).json()["events"]
            return sorted(e["payload"]["n"] for e in found)

        assert seen(_for(f"bo-{uuid.uuid4().hex[:6]}@example.com")) == []
        for name in (owners.SYSTEM, "System"):
            refused = http.get(f"/v1/events?run_id={run}", headers=_for(name))
            assert refused.status_code == 403, "no caller may name itself system"
        assert seen(_for(f"admin-{uuid.uuid4().hex[:6]}@example.com", "admin")) == [1, 2, 3]
        assert seen(AUTH) == [1, 2, 3]
