"""The Overview resolves the events it reads against the current reader's records."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

import goal_rows
from meta_harness import db
from meta_harness.planner import store
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def test_a_private_merge_has_four_destinations_for_its_owner_and_none_for_another_reader() -> None:
    """Even if the event service sends a private event, the planner cannot resolve it for another reader."""
    owner = f"{uuid.uuid4().hex}@example.com"
    task = f"t-{uuid.uuid4().hex[:12]}"
    issue = f"mh:i-{uuid.uuid4().hex[:12]}"
    pull = "https://github.com/acme/shop/pull/41"
    with db.connect(autocommit=True) as conn:
        goal = goal_rows.insert(conn, owner, repos=["acme/shop"], title="Fix checkout")
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status, pr_url) VALUES "
            "(%s, 'planner', %s, 'acme/shop', 'bug', %s, 0, 'Check totals', 'Do it.', '[]', 'closed', %s)",
            (task, issue, goal, pull),
        )
        store.save_link(conn, issue, goal, "acme/shop", "closed", [], task_id=task)
    events = Events()
    events.emit(
        "pull_request_merged", {"pr_url": pull}, task_id=task, event_id="merge", time_utc=datetime.now(UTC).isoformat()
    )
    app = create_app(
        events, FakeTracker(), FakeTasks(), service_keys={"svc": "console"}, operator_keys={}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    path = "/v1/overview/activity"
    with TestClient(app, headers={"Authorization": "Bearer svc", "X-MH-Role": "user"}) as client:
        [merge] = client.get(path, headers={"X-MH-Actor": owner}).json()["items"]
        links = [part for part in merge["line"] + merge["context"] if isinstance(part, dict)]
        assert {link["kind"]: link["id"] for link in links} == {"pr": pull, "goal": goal, "task": task, "issue": issue}
        assert client.get(path, headers={"X-MH-Actor": "other@example.com"}).json() == {"items": [], "more": False}
