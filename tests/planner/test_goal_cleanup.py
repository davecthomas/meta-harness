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


def _delete(api: TestClient, ids: list[str], headers: dict = CLEANER):
    return api.request("DELETE", "/v1/goals", json={"goal_ids": ids}, headers=headers)


def _canceled(api: TestClient) -> str:
    goal = _made(api)
    assert api.post(f"/v1/goals/{goal}/cancel", json={}, headers=CLEANER).status_code == 200
    return goal


def test_deleting_the_picked_canceled_goals_keeps_the_rest_and_undo_brings_back_exactly_those(api):
    picked, also, keep = _canceled(api), _canceled(api), _canceled(api)

    deleted = _delete(api, [picked, also])

    assert deleted.status_code == 200
    assert sorted(deleted.json()["deleted"]) == sorted([picked, also]) and deleted.json()["left"] == {}
    assert _listed(api, "canceled") >= {keep} and not _listed(api, "canceled") & {picked, also}

    restored = api.post("/v1/goals/restore", json={"goal_ids": deleted.json()["deleted"]}, headers=CLEANER)
    assert sorted(restored.json()["restored"]) == sorted([picked, also])
    assert _listed(api, "canceled") >= {picked, also, keep}


def test_an_id_that_is_not_canceled_or_not_the_persons_is_left_and_named(api):
    canceled, open_goal = _canceled(api), _made(api)
    other = api.post(
        "/v1/goals", json={"statement": "B.", "repos": [REPO], "label": _label(), "start": False}, headers=OPERATOR
    ).json()["id"]
    api.post(f"/v1/goals/{other}/cancel", json={}, headers=OPERATOR)

    result = _delete(api, [canceled, open_goal, other, "g-none"]).json()

    assert result["deleted"] == [canceled]
    assert set(result["left"]) == {open_goal, other, "g-none"}
    assert "only canceled goals can be deleted" in result["left"][open_goal]
    assert other in {g["id"] for g in api.get("/v1/goals?status=canceled&limit=500", headers=OPERATOR).json()["goals"]}
