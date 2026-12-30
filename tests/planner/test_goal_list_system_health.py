# Created by Muxxy in run t-dadaae804b2e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""GET /v1/goals takes a System health filter: only whoever reads those goals may ask for them, and `false` leaves them
out."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners, work
from meta_harness.planner import goals as making
from meta_harness.planner import store
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

NOT_SHOWN = "Only a sysadmin or a Muxxy dev can see System health goals. List your own goals instead."


def _as(role: str) -> dict:
    return {
        "Authorization": "Bearer edge-key",
        "X-MH-Actor": f"root-{uuid.uuid4().hex[:6]}@example.com",
        "X-MH-Role": role,
    }


@pytest.fixture
def edge():
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client
    work.Work.from_request(None).begin()


@pytest.fixture
def goals(edge):
    """A System health goal and a person's goal, by id."""
    headers = _as("admin")
    made = edge.post(
        "/v1/goals",
        json={"statement": "Add exports.", "repos": [REPO], "label": _label(), "start": False},
        headers=headers,
    )
    assert made.status_code == 201, made.text
    new = store.NewGoal(
        statement="Fix the problem the planner logged.", repos=[REPO], label=None, start=False,
        audience=owners.SYSADMIN, owner=owners.SYSTEM,
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        health, _ = making.make(conn, owners.SYSTEM, new, [])
    return {"health": health["id"], "person": made.json()["id"]}


def _ids(edge, query: str, role: str = "admin") -> tuple[set[str], int]:
    answer = edge.get(f"/v1/goals?limit=1000{query}", headers=_as(role))
    assert answer.status_code == 200, answer.text
    body = answer.json()
    return {g["id"] for g in body["goals"]}, body["total"]


@pytest.mark.parametrize("sort", ["", "&sort=created", "&sort=cost", "&sort=user"])
def test_true_answers_only_system_health_goals_and_counts_only_them(edge, goals, sort) -> None:
    ids, total = _ids(edge, f"&system_health=true{sort}")
    assert goals["health"] in ids and goals["person"] not in ids
    assert total == len(ids)


@pytest.mark.parametrize("sort", ["", "&sort=cost"])
def test_false_leaves_them_out_and_no_filter_answers_both(edge, goals, sort) -> None:
    ids, total = _ids(edge, f"&system_health=false{sort}")
    assert goals["person"] in ids and goals["health"] not in ids
    assert total == len(ids)
    both, _ = _ids(edge, sort)
    assert {goals["health"], goals["person"]} <= both


def test_a_muxxy_dev_who_reads_them_gets_only_system_health_goals_for_true(edge, goals) -> None:
    ids, total = _ids(edge, "&system_health=true", "muxxy_dev")
    assert goals["health"] in ids and goals["person"] not in ids
    assert total == len(ids)


def test_a_user_who_reads_none_of_them_may_not_ask_for_true(edge, goals) -> None:
    answer = edge.get("/v1/goals?system_health=true", headers=_as("user"))
    assert answer.status_code == 403
    assert answer.json()["detail"] == NOT_SHOWN


def test_a_person_may_still_ask_for_false(edge, goals) -> None:
    ids, _ = _ids(edge, "&system_health=false", "user")
    assert goals["health"] not in ids


def test_the_goal_lists_entry_takes_a_status_choice_and_system_health(edge) -> None:
    entry = next(e for e in edge.get("/v1/spoken").json()["entries"] if e["path"] == "/v1/goals")
    assert entry["takes"]["status"]["kind"] == "choice" and entry["takes"]["system_health"]["kind"] == "switch"
    assert entry["takes"]["mine"]["kind"] == "switch"
    assert any("System health goals" in phrase for phrase in entry["phrases"])
