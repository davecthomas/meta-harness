"""A sysadmin's Stop of another user's goal (planner/goal_moves.py stop, docs/technical-design.md, "Users"): the one
change a sysadmin may make to a goal they may not change. It needs a reason, pauses the goal as its owner's pause
does, records who stopped it and why, tells the owner in a notice that stays until they close it, and the top of the
goal's page says the reason until the owner resumes it."""

import uuid

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

import goal_rows
from meta_harness import db, said, work
from meta_harness.planner import goal_moves
from meta_harness.planner.service import create_app
from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

DEPLOYMENT = work.Work.for_deployment("a test's look at goals")
REASON = "It spends far more than its issues need."


def _as(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": user, "X-MH-Role": role}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture
def world():
    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, FakeTracker(), tasks, operator_keys={}, service_keys={"edge-key": "edge"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tasks
    work.Work.from_request(None).begin()


def _running(owner: str, status: str = "active") -> str:
    """A goal of the owner's that has started and runs now."""
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        return goal_rows.insert(conn, owner, status=status, title="Export reports", started_at=sql.SQL("now()"))


def _status(goal_id: str) -> tuple[str, str | None]:
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        found = conn.execute(
            "SELECT status, sysadmin_stop_reason FROM planner.goal WHERE id = %s", (goal_id,)
        ).fetchone()
    assert found is not None
    return found[0], found[1]


def _stopped(events: Events, goal_id: str) -> list[dict]:
    return [
        e for e in events.stored.values() if e["event_type"] == "goal_changed" and e["payload"]["goal_id"] == goal_id
    ]


def test_a_sysadmins_stop_with_a_reason_pauses_another_users_running_goal_and_records_who_and_why(world):
    client, events, tasks = world
    ana, root = _user("ana"), _user("root")
    goal_id = _running(ana)
    running = tasks.create(title="Running", goal_id=goal_id, external_ref=f"x-{goal_id}")
    tasks.set_status(running["id"], "running")

    read = client.get(f"/v1/goals/{goal_id}", headers=_as(root, "admin")).json()
    assert read["moves"] == ["stop"], "Stop is the one move a sysadmin gets on another user's running goal"

    answer = client.post(f"/v1/goals/{goal_id}/stop", json={"reason": f"  {REASON}\n"}, headers=_as(root, "admin"))
    assert answer.status_code == 200, answer.text
    assert _status(goal_id) == ("paused", REASON)
    assert tasks.messages == [(running["id"], "pause")], "its tasks stop as at its owner's pause"
    [record] = _stopped(events, goal_id)
    assert record["actor"] == root, "who stopped it"
    assert record["payload"]["changes"] == {
        "status": {"from": "active", "to": "paused"},
        "sysadmin_stop_reason": {"from": None, "to": REASON},
    }, "and why"
    assert client.get(f"/v1/goals/{goal_id}", headers=_as(root, "admin")).json()["moves"] == [], "stopped once"


@pytest.mark.parametrize("reason", ["", "   \n "])
def test_a_stop_with_no_reason_gets_an_error_and_the_goal_keeps_running(world, reason):
    client, events, _ = world
    ana, root = _user("ana"), _user("root")
    goal_id = _running(ana)
    answer = client.post(f"/v1/goals/{goal_id}/stop", json={"reason": reason}, headers=_as(root, "admin"))
    assert answer.status_code == 422 and "write why" in answer.text
    assert _status(goal_id) == ("active", None)
    assert _stopped(events, goal_id) == []
    assert client.get("/v1/me/notices", headers=_as(ana)).json()["notices"] == [], "and its owner is told nothing"


def test_a_user_who_is_not_a_sysadmin_gets_no_stop_and_an_error_from_its_route(world):
    client, _, _ = world
    ana = _user("ana")
    goal_id = _running(ana)
    for role in ("user", "muxxy_dev"):
        assert "stop" not in client.get(f"/v1/goals/{goal_id}", headers=_as(ana, role)).json()["moves"]
        answer = client.post(f"/v1/goals/{goal_id}/stop", json={"reason": REASON}, headers=_as(ana, role))
        assert answer.status_code == 403, role
    assert _status(goal_id) == ("active", None)
    with work.Work.from_request(_user("bo"), "user", reading=True).run():
        assert goal_moves.stoppable({"id": goal_id, "owner": ana, "status": "active"}) is False


def test_a_sysadmin_pauses_their_own_goal_and_stops_only_another_users_that_runs(world):
    client, _, _ = world
    ana, root = _user("ana"), _user("root")
    mine = _running(root)
    assert "stop" not in client.get(f"/v1/goals/{mine}", headers=_as(root, "admin")).json()["moves"]
    assert client.post(f"/v1/goals/{mine}/stop", json={"reason": REASON}, headers=_as(root, "admin")).status_code == 409
    for status in ("reviewing", "planning"):
        assert client.get(f"/v1/goals/{_running(ana, status)}", headers=_as(root, "admin")).json()["moves"] == ["stop"]
    for status in ("paused", "stalled", "budget_exhausted", "met", "canceled"):
        goal_id = _running(ana, status)
        assert client.get(f"/v1/goals/{goal_id}", headers=_as(root, "admin")).json()["moves"] == [], status
        answer = client.post(f"/v1/goals/{goal_id}/stop", json={"reason": REASON}, headers=_as(root, "admin"))
        assert answer.status_code == 409, status
        assert _status(goal_id) == (status, None)


def test_the_owners_notice_holds_the_reason_shows_until_they_close_it_and_closing_marks_it_seen(world):
    client, _, _ = world
    ana, root = _user("ana"), _user("root")
    goal_id = _running(ana)
    assert client.post(f"/v1/goals/{goal_id}/stop", json={"reason": REASON}, headers=_as(root, "admin")).is_success

    def due() -> list[dict]:
        return [
            n for n in client.get("/v1/me/notices", headers=_as(ana)).json()["notices"] if n["kind"] == "goal_stopped"
        ]

    [notice] = due()
    assert notice["says"] == said.sysadmin_stopped(REASON)
    assert notice["says"] == f'The Muxxy sysadmin stopped this goal for this reason: "{REASON}"'
    assert (notice["label"], notice["link"], notice["celebrate"]) == ("Export reports", f"/goals/{goal_id}", False)
    assert due() == [notice], "a read shows it again: only a close marks it seen"
    assert client.get("/v1/me/notices", headers=_as(root, "admin")).json()["notices"] == [], "the owner's alone"

    left = client.post("/v1/me/notices/seen", json={"key": notice["key"]}, headers=_as(ana)).json()["notices"]
    assert notice["key"] not in {n["key"] for n in left} and due() == []
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        seen = conn.execute(
            "SELECT seen_at FROM planner.user_notice WHERE owner = %s AND key = %s", (ana, notice["key"])
        ).fetchone()
    assert seen is not None and seen[0] is not None


def test_the_goal_pages_top_line_holds_the_reason_while_it_stays_paused_and_the_owner_resumes_it(world):
    client, events, _ = world
    ana, root = _user("ana"), _user("root")
    goal_id = _running(ana)
    assert client.post(f"/v1/goals/{goal_id}/stop", json={"reason": REASON}, headers=_as(root, "admin")).is_success

    for who in (_as(ana), _as(root, "admin")):
        standing = client.get(f"/v1/goals/{goal_id}", headers=who).json()["standing"]
        assert standing["state"] == "sysadmin_stopped"
        assert standing["said"]["text"].startswith(said.sysadmin_stopped(REASON)), "the notice's own sentence"
    listed = {g["id"]: g for g in client.get("/v1/goals?limit=1000", headers=_as(ana)).json()["goals"]}
    assert listed[goal_id]["standing"]["state"] == "sysadmin_stopped", "every list shows the row the page shows"

    owned = client.get(f"/v1/goals/{goal_id}", headers=_as(ana)).json()
    assert owned["moves"][0] == "resume", "the owner resumes it as any paused goal"
    assert client.post(f"/v1/goals/{goal_id}/resume", headers=_as(ana)).is_success
    assert _status(goal_id) == ("active", None)
    standing = client.get(f"/v1/goals/{goal_id}", headers=_as(ana)).json()["standing"]
    assert standing["state"] != "sysadmin_stopped" and REASON not in standing["said"]["text"]
    resumed = _stopped(events, goal_id)[-1]["payload"]["changes"]
    assert resumed["sysadmin_stop_reason"] == {"from": REASON, "to": None}, "the resume ends the stop, on the record"

    # Paused again by its owner, it says nothing of the sysadmin.
    assert client.post(f"/v1/goals/{goal_id}/pause", headers=_as(ana)).is_success
    assert client.get(f"/v1/goals/{goal_id}", headers=_as(ana)).json()["standing"]["state"] == "held"


def test_a_second_stop_of_the_same_goal_is_told_again(world):
    client, _, _ = world
    ana, root = _user("ana"), _user("root")
    goal_id = _running(ana)
    for reason in (REASON, "It works on the wrong repo."):
        assert client.post(f"/v1/goals/{goal_id}/stop", json={"reason": reason}, headers=_as(root, "admin")).is_success
        assert client.post(f"/v1/goals/{goal_id}/resume", headers=_as(ana)).is_success
    told = [n["says"] for n in client.get("/v1/me/notices", headers=_as(ana)).json()["notices"]]
    assert told == [said.sysadmin_stopped(REASON), said.sysadmin_stopped("It works on the wrong repo.")]
