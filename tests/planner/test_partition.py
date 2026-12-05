"""What a security review of multi-user found open, each held shut here (docs/specs/multi-user.md, Owners).

The planner's routes that load a goal were held to its owner. These read by another path: a query of their
own, or a call to another service with nobody named.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.config import store as config_store
from meta_harness.planner import similar_goals
from meta_harness.planner.service import create_app
from meta_harness.supervisor import ledger

from .test_planner import OPERATOR, REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401
from meta_harness import work

pytestmark = pytest.mark.db


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _goal_of(owner: str, title: str = "Work") -> str:
    goal_id = "g-" + uuid.uuid4().hex[:12]
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.goal (id, created_by, owner, title, statement, repos, label, modality, "
            "modality_source, status) VALUES (%s, %s, %s, %s, 'Work.', %s, %s, 'fix', 'operator', 'active')",
            (goal_id, owner, owner, title, [REPO], f"mh:test-{uuid.uuid4().hex[:6]}"),
        )
    return goal_id


def test_new_goals_similar_goals_are_the_askers_own_and_never_another_users():
    ana, bo = _user("ana"), _user("bo")
    hers, his = _goal_of(ana, "Ana's secret launch"), _goal_of(bo, "Bo's work")

    with work.current().seen_by(bo).run():
        seen = {g["id"] for g in similar_goals.open_goals()}
        assert his in seen and hers not in seen
        assert similar_goals._sees(his) and not similar_goals._sees(hers)
    # The planner's own work, with nobody asking, still reads every open goal.
    assert {hers, his} <= {g["id"] for g in similar_goals.open_goals()}


def test_the_task_managers_record_is_read_for_the_askers_own_goals_only():
    ana, bo = _user("ana"), _user("bo")
    hers, his = _goal_of(ana), _goal_of(bo)
    for goal_id in (hers, his):
        ledger.write(
            {
                "task_id": f"t-{uuid.uuid4().hex[:12]}", "goal_id": goal_id, "situation": "failed", "remedy": "retry",
                "try": 1, "of": 2, "because": "it failed", "outcome": "done", "did": "retried it",
                "next": "it runs again", "error": None,
            }
        )  # fmt: skip

    with work.current().seen_by(bo).run():
        assert {r["goal_id"] for r in ledger.read(limit=500)} == {his}
        assert ledger.read(goal_id=hers) == [], "naming another user's goal answers nothing"
    assert {hers, his} <= {r["goal_id"] for r in ledger.read(limit=500)}


def test_turning_merging_on_cannot_reach_a_level_the_sysadmin_does_not_offer(monkeypatch):
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave@example.com"}, service_keys={},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: (
            {**current(kind), "autonomy_modes": ["ask", "standard"]} if kind == "task_policy" else current(kind)
        ),
    )
    with TestClient(app) as client:
        body = {"statement": "Fix bugs", "repos": [REPO], "label": _label(), "start": False}
        refused = client.post("/v1/goals", json={**body, "auto_merge": True}, headers=OPERATOR)
        assert refused.status_code == 422 and "full is not a level this deployment offers" in refused.json()["detail"]
        goal = client.post("/v1/goals", json=body, headers=OPERATOR).json()
        patched = client.patch(f"/v1/goals/{goal['id']}", json={"auto_merge": True}, headers=OPERATOR)
        assert patched.status_code == 422
        assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["auto_merge"] is False
