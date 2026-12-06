"""Deleting canceled goals takes them out of the goal lists a person sees, and Undo brings them back."""

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner.service import create_app

from .test_planner import (  # noqa: F401 - the fixtures these tests run on
    OPERATOR,
    REPO,
    Events,
    FakeTasks,
    FakeTracker,
    _label,
    _no_title,
    migrated,
    registry,
)

pytestmark = pytest.mark.db


# A user of their own, so deleting their canceled goals touches no other test's goals.
CLEANER = {"Authorization": "Bearer cleaner-key"}


@pytest.fixture
def api():
    app = create_app(
        Events(),
        FakeTracker(),
        FakeTasks(),
        operator_keys={"op-key": "dave", "cleaner-key": "cleaner@example.com"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client


def _made(api: TestClient) -> str:
    body = {"statement": "A.", "repos": [REPO], "label": _label(), "start": False}
    return api.post("/v1/goals", json=body, headers=CLEANER).json()["id"]


def _listed(api: TestClient, status: str) -> set[str]:
    return {g["id"] for g in api.get(f"/v1/goals?status={status}&limit=500", headers=CLEANER).json()["goals"]}


def test_deleting_canceled_goals_takes_only_those_out_of_the_lists_and_undo_brings_them_back(api):
    canceled, kept = _made(api), _made(api)
    assert api.post(f"/v1/goals/{canceled}/cancel", json={}, headers=CLEANER).status_code == 200

    deleted = api.delete("/v1/goals?status=canceled", headers=CLEANER)

    assert deleted.status_code == 200 and canceled in deleted.json()["deleted"]
    assert kept not in deleted.json()["deleted"]
    assert canceled not in _listed(api, "canceled") and kept in _listed(api, "paused")

    restored = api.post("/v1/goals/restore", json={"goal_ids": [canceled]}, headers=CLEANER)
    assert restored.json()["restored"] == [canceled]
    assert canceled in _listed(api, "canceled")


def test_only_canceled_goals_can_be_deleted(api):
    refused = api.delete("/v1/goals?status=met", headers=CLEANER)
    assert refused.status_code == 422 and "only canceled goals" in refused.json()["detail"]
