"""A sysadmin reads every user's goal, and changes only the goals they may change (owners.py, docs/technical-design.md,
"Users"): the Goals page lists every user's goals with their owner, Only mine lists their own, and a goal they may
not change is served with no move."""

import re
import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, work
from meta_harness.planner import goal_moves
from meta_harness.planner.service import create_app
from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": user, "X-MH-Role": role}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture
def edge():
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client
    work.Work.from_request(None).begin()


def _goal(client, headers: dict, statement: str = "Add exports.") -> dict:
    made = client.post(
        "/v1/goals", json={"statement": statement, "repos": [REPO], "label": _label(), "start": False}, headers=headers
    )
    assert made.status_code == 201, made.text
    return made.json()


def _listed(client, headers: dict, query: str = "") -> dict[str, dict]:
    return {g["id"]: g for g in client.get(f"/v1/goals?limit=1000{query}", headers=headers).json()["goals"]}


def _row(goal_id: str) -> dict:
    """The goal as stored, every column."""
    with db.session(work.Work.for_deployment("a test's look at a goal"), autocommit=True) as conn:
        cur = conn.execute("SELECT * FROM planner.goal WHERE id = %s", (goal_id,))
        names = [c.name for c in cur.description or []]
        found = cur.fetchone()
    assert found is not None
    return dict(zip(names, found))


@pytest.fixture
def named():
    """Ana's first name as she signed in with it, and the sysadmin's: the User column shows it."""
    ana, root = _user("ana"), _user("root")
    with db.session(work.Work.for_deployment("a test's users"), autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by, invited_at, first_name) VALUES "
            "(%s, 'user', 'active', 'test', now(), 'Ana'), (%s, 'admin', 'active', 'test', now(), NULL)",
            (ana, root),
        )
    yield ana, root
    with db.session(work.Work.for_deployment("a test's users"), autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user WHERE email = ANY(%s)", ([ana, root],))


def test_a_sysadmins_list_holds_every_users_goal_with_its_owner_and_only_mine_their_own(edge, named):
    ana, root = named
    bo = _user("bo")
    hers, his, mine = _goal(edge, _as(ana)), _goal(edge, _as(bo)), _goal(edge, _as(root, "admin"))

    every = _listed(edge, _as(root, "admin"))
    assert {hers["id"], his["id"], mine["id"]} <= set(every)
    assert (every[hers["id"]]["owner"], every[hers["id"]]["owner_name"]) == (ana, "Ana"), "her first name"
    assert (every[his["id"]]["owner"], every[his["id"]]["owner_name"]) == (bo, bo), "no name known: the email"
    assert every[mine["id"]]["owner"] == root

    only_mine = _listed(edge, _as(root, "admin"), "&mine=true")
    assert mine["id"] in only_mine and not {hers["id"], his["id"]} & set(only_mine)
    page = edge.get("/v1/goals?limit=1000&mine=true", headers=_as(root, "admin")).json()
    assert page["total"] == len(page["goals"]) == len(only_mine)

    # A user's list holds their own goals only, as before, and Only mine changes nothing for them.
    assert set(_listed(edge, _as(ana))) == {hers["id"]} == set(_listed(edge, _as(ana), "&mine=true"))
    # A Muxxy dev also reads the goals Muxxy runs on itself (access_levels.TABLE), and no other user's goal.
    devs = {g for g, row in _listed(edge, _as(bo, "muxxy_dev")).items() if row.get("audience") != "sysadmin"}
    assert devs == {his["id"]}, "a Muxxy dev reads no other user's goal"


def test_a_sysadmins_search_like_every_list_outside_one_goal_holds_their_own_work(edge):
    """Only the Goals page lists every user's goal for a sysadmin (inbound.lists_every_goal): Search, Activity and
    the Tasks page hold their own work."""
    ana, root = _user("ana"), _user("root")
    word = f"walrus{uuid.uuid4().hex[:8]}"
    hers = _goal(edge, _as(ana), f"Count every {word}.")
    assert edge.get(f"/v1/search?q={word}", headers=_as(root, "admin")).json()["goals"] == []
    assert [g["id"] for g in edge.get(f"/v1/search?q={word}", headers=_as(ana)).json()["goals"]] == [hers["id"]]
    assert hers["id"] in _listed(edge, _as(root, "admin")), "the Goals page lists it"


def test_a_sysadmin_reads_another_users_goal_its_spend_and_its_issues_and_is_offered_no_move(edge):
    ana, root = _user("ana"), _user("root")
    goal = _goal(edge, _as(ana))
    path = f"/v1/goals/{goal['id']}"

    owned = edge.get(path, headers=_as(ana)).json()
    assert owned["moves"] == goal_moves.for_goal(owned) and "change" in owned["moves"], "the owner gets every move"

    assert owned["mine"] is True
    read = edge.get(path, headers=_as(root, "admin"))
    assert read.status_code == 200 and read.json()["moves"] == [], "a sysadmin on another user's goal gets none"
    assert read.json()["mine"] is False
    assert read.json()["owner"] == ana
    for part in ("spend", "issues", "updates", "plan", "removed", "cancel-effects"):
        assert edge.get(f"{path}/{part}", headers=_as(root, "admin")).status_code == 200, part
    assert edge.get(f"{path}/updates", headers=_as(root, "admin")).json()["needs"] == [], "its needs are Ana's"
    # Another user still reads no such goal.
    assert edge.get(path, headers=_as(_user("bo"))).status_code == 404


def test_a_sysadmin_goal_offers_a_sysadmin_its_moves():
    system = {"id": "g-1", "status": "active", "owner": "system", "audience": "sysadmin", "max_usd": None}
    with work.Work.from_request("root@example.com", "admin", reading=True).run():
        assert goal_moves.moves(system) == goal_moves.for_goal(system)
        hers = {**system, "owner": "ana@example.com", "audience": None}
        assert goal_moves.moves(hers) == ["stop"], "another user's running goal offers only Stop (test_sysadmin_stop)"
        assert goal_moves.moves({**hers, "status": "paused"}) == []
    with work.Work.from_request("ana@example.com", "user", reading=True).run():
        assert goal_moves.moves({**system, "owner": "ana@example.com", "audience": None}) != []
        assert goal_moves.moves(system) == []


def test_a_change_by_a_sysadmin_to_another_users_goal_gets_an_error_and_changes_nothing(edge):
    ana, root = _user("ana"), _user("root")
    goal = _goal(edge, _as(ana))
    path = f"/v1/goals/{goal['id']}"
    before = _row(goal["id"])

    assert edge.patch(path, json={"statement": "Mine now."}, headers=_as(root, "admin")).status_code == 404
    for action in ("pause", "resume", "cancel", "approve", "replan", "reopen", "sweep"):
        assert edge.post(f"{path}/{action}", json={}, headers=_as(root, "admin")).status_code == 404, action
    assert edge.delete(path, headers=_as(root, "admin")).status_code >= 400
    assert _row(goal["id"]) == before, "the goal did not change"
    # The same requests are good ones: its owner's change goes through.
    assert edge.patch(path, json={"statement": "Add every export."}, headers=_as(ana)).status_code == 200


def test_no_route_of_the_planner_changes_another_users_goal_for_a_sysadmin(edge):
    """Every route that changes something, asked by a sysadmin about another user's goal: none succeeds, and the goal
    is as it was. A new route that changes a goal without its store's rule fails here. The one change a sysadmin may
    make, Stop, needs a reason and a goal that runs (test_sysadmin_stop.py): this goal, saved without starting, does
    not."""
    ana, root = _user("ana"), _user("root")
    goal = _goal(edge, _as(ana))
    before = _row(goal["id"])
    reached: list[str] = []
    for route in edge.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1/goals/{goal_id}") and not path.startswith("/v1/goals/{id}"):
            continue
        url = re.sub(r"\{(goal_id|id)\}", goal["id"], path)
        url = re.sub(r"\{[^}]+\}", "x", url)
        for method in sorted(getattr(route, "methods", set()) - {"GET", "HEAD", "OPTIONS"}):
            answer = edge.request(method, url, json=None if method == "DELETE" else {}, headers=_as(root, "admin"))
            if answer.status_code < 400:
                reached.append(f"{method} {path} answered {answer.status_code}")
    assert reached == [], "\n".join(reached)
    assert _row(goal["id"]) == before
