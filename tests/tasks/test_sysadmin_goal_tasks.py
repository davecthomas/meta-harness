"""A sysadmin goal's tasks are a sysadmin's alone: no other user reads them through any route of the task
service (docs/specs/system-health.md, owners.py)."""

import re
import uuid

import pytest

from meta_harness import db, owners

from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
from meta_harness import work

pytestmark = pytest.mark.db


def _for(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user: who they are and their role."""
    return {**_as(SERVICE_KEY), "X-MH-Actor": user, "X-MH-Role": role}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _sysadmin_task(api, title: str) -> dict:  # noqa: F811
    goal_id = "g-" + uuid.uuid4().hex[:12]
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.goal (id, created_by, owner, statement, repos, label, modality, modality_source, "
            "status, audience) VALUES (%s, %s, %s, 'Fix it.', %s, NULL, 'fix', 'operator', 'active', %s)",
            (goal_id, owners.SYSTEM, owners.SYSTEM, ["davecthomas/meta-harness"], owners.SYSADMIN),
        )
    made = api.post("/v1/tasks", json=_task(goal_id=goal_id, title=title), headers=_as(SERVICE_KEY))
    assert made.status_code in (200, 201), made.text
    return made.json()


def test_no_route_of_the_task_service_shows_a_sysadmin_goals_task_to_anyone_but_a_sysadmin(api):  # noqa: F811
    word = f"walrus{uuid.uuid4().hex[:8]}"
    task = _sysadmin_task(api, f"Count every {word}")
    bo = f"bo-{uuid.uuid4().hex[:6]}@example.com"
    leaked: list[str] = []
    for route in api.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1/"):
            continue
        url = re.sub(r"\{[^}]+\}", "1", path.replace("{task_id}", task["id"]))
        for method in sorted(getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}):
            body = None if method in ("GET", "DELETE") else {}
            answer = api.request(method, url, json=body, headers=_for(bo))
            if task["id"] in answer.text or word in answer.text:
                leaked.append(f"{method} {path} answered with the task")
            elif "{task_id}" in path and answer.status_code < 400:
                leaked.append(f"{method} {path} answered {answer.status_code} for a sysadmin goal's task")
    assert leaked == [], "\n".join(leaked)
    for name in (owners.SYSTEM, "System"):
        assert api.get(f"/v1/tasks/{task['id']}", headers=_for(name)).status_code == 403

    sysadmin = _for(f"admin-{uuid.uuid4().hex[:6]}@example.com", "admin")
    assert api.get(f"/v1/tasks/{task['id']}", headers=sysadmin).status_code == 200
    assert task["id"] in [
        t["id"] for t in api.get(f"/v1/tasks?goal_id={task['goal_id']}", headers=sysadmin).json()["tasks"]
    ]
