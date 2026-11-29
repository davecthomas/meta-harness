"""The sysadmin's user statistics: counts of each user's use, and nothing of their work (planner/sysadmin.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


def test_the_sysadmin_sees_each_users_counts_and_a_regular_user_is_refused():
    ana, admin = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"admin-{uuid.uuid4().hex[:6]}@example.com"
    word = f"walrus{uuid.uuid4().hex[:8]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by, last_sign_in_at) VALUES "
            "(%s, 'user', 'active', 'test', now()), (%s, 'admin', 'active', 'test', now())",
            (ana, admin),
        )
        conn.execute(
            "INSERT INTO planner.user_key (email, provider, credential_ref, hint) VALUES (%s, 'openai', 'ref', 'WXYZ')",
            (ana,),
        )
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        body = {"statement": f"Count every {word}.", "repos": [REPO], "label": _label(), "start": False}
        goal = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
                "description, acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, 'A task', "
                "'Do it.', '[]', 'running')",
                (f"t-{uuid.uuid4().hex[:12]}", f"ref-{uuid.uuid4().hex[:8]}", REPO, goal["id"]),
            )
            conn.execute(
                "INSERT INTO costs.daily_cost (day, source, item, goal_id, operator, usd) VALUES "
                "(current_date, 'model', %s, %s, %s, 2.50)",
                (uuid.uuid4().hex, goal["id"], ana),
            )

        refused = client.get("/v1/sysadmin/users", headers=_as(ana))
        assert refused.status_code == 403

        seen = client.get("/v1/sysadmin/users", headers=_as(admin, "admin"))
        assert seen.status_code == 200, seen.text
        hers = next(u for u in seen.json()["users"] if u["email"] == ana)
        assert (hers["goals"], hers["open_goals"], hers["tasks"], hers["running_tasks"]) == (1, 1, 1, 1)
        assert hers["spent_usd"] == "2.50" and hers["key_providers"] == ["openai"] and hers["last_sign_in_at"]
        assert seen.json()["totals"]["running_tasks"] >= 1
        assert word not in seen.text and goal["id"] not in seen.text, "counts only: nothing of her work"
