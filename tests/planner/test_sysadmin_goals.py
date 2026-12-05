"""Sysadmin goals: made by Muxxy's own code for a problem it logged, owned by `system`, and seen only by a
sysadmin (docs/specs/system-health.md, owners.py, health/goals.py)."""

import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners
from meta_harness.health import goals as health_goals
from meta_harness.health import rules
from meta_harness.health.settings import Settings
from meta_harness.planner import store
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user, with their role."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    owners.ask_as(None)


@pytest.fixture
def tracker():
    return FakeTracker()


@pytest.fixture
def console(tracker):
    app = create_app(
        Events(), tracker, FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client


def _settings(**changed) -> Settings:
    """System health's settings as a sysadmin saved them, on, with GitHub as the tracker."""
    chosen = {
        "suggestions": True, "file_issues": "ask", "auto_start": "off", "tracker": "", "project": "",
        "issue_type": "Bug", "label": "muxxy-sysadmin-system-health", "assignee": "", "repo": REPO,
        "lines": rules.Lines(), "goal_budget": Decimal("25"), "goal_budget_mode": "block",
        "monthly_budget": Decimal("200"), "starts_per_day": 3, "autonomy": "standard", "auto_merge": False,
    }  # fmt: skip
    return Settings(**{**chosen, **changed})


def _problem(word: str) -> str:
    """A kept problem whose message holds the word, with two sightings in the week. Returns its signature."""
    signature = f"meta_harness.test:{uuid.uuid4().hex}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, priority, state, "
            "first_seen, last_seen) VALUES (%s, 'planner', 'meta_harness.test', 'ERROR', %s, 'defect', 'high', "
            "'filed', now() - interval '2 hours', now())",
            (signature, f"the {word} could not be read"),
        )
        for position, count in ((1, 3), (2, 4)):
            conn.execute(
                "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
                "VALUES (%s, %s, now(), 'planner', 'ERROR', %s)",
                (signature, position, count),
            )
    return signature


def _sysadmin_goal(word: str, tracker: FakeTracker) -> dict:
    """A sysadmin goal for a new problem, not started, holding an issue the tracker knows."""
    signature = _problem(word)
    ref = tracker.add(REPO, _number(), labels=[])
    chosen = _settings()
    with db.connect(autocommit=True) as conn:
        return health_goals.create(conn, signature, ref, chosen, start=False)


def test_a_sysadmin_goal_is_systems_holds_the_problems_issue_and_names_its_signature():
    word = f"walrus{uuid.uuid4().hex[:8]}"
    events = Events()
    signature = _problem(word)
    ref = f"github:{REPO}#{_number()}"
    chosen = _settings(auto_merge=True, project="VL", assignee="dave")
    with db.connect(autocommit=True) as conn:
        goal = health_goals.create(conn, signature, ref, chosen, events=events, start=False)
        links = store.links(conn, goal["id"])

    assert goal["owner"] == owners.SYSTEM and goal["created_by"] == owners.SYSTEM
    assert goal["audience"] == owners.SYSADMIN and goal["source"] == [health_goals.SOURCE, signature]
    # Coherent: merging by itself is System health's auto_merge setting, read when a pull request is ready.
    assert goal["autonomy"] == "standard" and goal["auto_merge"] is False
    assert goal["tracker_settings"] == {"project": "VL", "assignee": "dave"}
    assert goal["max_usd"] == "25.00" or Decimal(goal["max_usd"]) == Decimal("25")
    assert word in goal["statement"] and goal["label"] is None
    assert [(link["ref"], link["picked"]) for link in links] == [(ref, True)]
    assert [kind for kind, _ in events.events] == ["goal_created", "issue_added"]


def test_a_sysadmin_goal_refuses_full_and_yolo_and_a_problem_that_is_not_kept():
    signature = _problem("thing")
    for level in ("full", "yolo"):
        with pytest.raises(store.GoalError, match="standard"), db.connect(autocommit=True) as conn:
            chosen = _settings(autonomy=level)
            health_goals.create(conn, signature, f"github:{REPO}#{_number()}", chosen)
    with pytest.raises(store.GoalError, match="Health page"), db.connect(autocommit=True) as conn:
        chosen = _settings()
        health_goals.create(conn, "no-such-signature", f"github:{REPO}#{_number()}", chosen)
    off = _settings(enabled=False, off_because=("assignee is not set yet",))
    # The refusal says what to do: where the settings are, when the reason says nothing of it.
    remedied = "assignee is not set yet. Fix it under Configuration, System health"
    with pytest.raises(store.GoalError, match=remedied), db.connect(autocommit=True) as conn:
        health_goals.create(conn, signature, f"github:{REPO}#{_number()}", off)
    with pytest.raises(store.GoalError, match="names no repo"), db.connect(autocommit=True) as conn:
        health_goals.create(conn, signature, f"github:{REPO}#{_number()}", _settings(repo=""))


def test_a_sysadmin_goal_keeps_ask_or_standard_and_never_merges_by_itself_through_a_change(console, tracker):
    goal = _sysadmin_goal(f"heron{uuid.uuid4().hex[:8]}", tracker)
    with db.connect(autocommit=True) as conn:
        for change in ({"autonomy": "full"}, {"autonomy": "yolo"}, {"auto_merge": True}):
            with pytest.raises(store.GoalError, match="Configuration, System health"):
                store.update(conn, goal["id"], **change)
        assert store.update(conn, goal["id"], autonomy="ask")[0]["autonomy"] == "ask"
    sysadmin = _as(_user("admin"), "admin")
    for change in ({"autonomy": "full"}, {"auto_merge": True}):
        refused = console.patch(f"/v1/goals/{goal['id']}", json=change, headers=sysadmin)
        assert refused.status_code == 409 and "System health" in refused.json()["detail"], refused.text
    saved = console.get(f"/v1/goals/{goal['id']}", headers=sysadmin).json()
    assert (saved["autonomy"], saved["auto_merge"]) == ("ask", False)


def test_only_a_sysadmin_may_see_a_sysadmin_goal_whoever_its_owner_is():
    goal = {"owner": owners.SYSTEM, "audience": owners.SYSADMIN}
    assert owners.may_see("ana@example.com", goal, admin=True)
    assert not owners.may_see("ana@example.com", goal)
    assert not owners.may_see(owners.SYSTEM, goal), "not even a caller who names itself system"
    # A goal of a person's is its owner's, admin or not.
    assert not owners.may_see("ana@example.com", {"owner": "bo@example.com"}, admin=True)


def test_no_route_of_the_planner_shows_a_sysadmin_goal_to_anyone_but_a_sysadmin(console, tracker):
    """Every route, asked by a user who is not a sysadmin: none answers with the goal, and one that names the
    goal answers as if it did not exist. A sysadmin finds it in the list, in search and on its page."""
    word = f"narwhal{uuid.uuid4().hex[:8]}"
    goal = _sysadmin_goal(word, tracker)
    bo, admin = _user("bo"), _user("admin")
    leaked: list[str] = []
    for route in console.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1/"):
            continue
        names_goal = "{goal_id}" in path or "{id}" in path and path.startswith("/v1/goals/")
        url = re.sub(r"\{(goal_id|id)\}", goal["id"], path)
        url = re.sub(r"\{[^}]+\}", "x", url)
        for method in sorted(getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}):
            body = None if method in ("GET", "DELETE") else {}
            answer = console.request(method, url, json=body, headers=_as(bo))
            if goal["id"] in answer.text or word in answer.text:
                leaked.append(f"{method} {path} answered with the goal")
            elif names_goal and answer.status_code < 400:
                leaked.append(f"{method} {path} answered {answer.status_code} for a sysadmin goal")
    assert leaked == [], "\n".join(leaked)
    # No caller may name itself system, in any case.
    for name in (owners.SYSTEM, "System"):
        assert console.get(f"/v1/goals/{goal['id']}", headers=_as(name)).status_code == 403

    sysadmin = _as(admin, "admin")
    assert goal["id"] in [g["id"] for g in console.get("/v1/goals?limit=1000", headers=sysadmin).json()["goals"]]
    assert goal["id"] in console.get(f"/v1/search?q={word}", headers=sysadmin).text
    page = console.get(f"/v1/goals/{goal['id']}", headers=sysadmin)
    assert page.status_code == 200, page.text
    problem = page.json()["health_problem"]
    assert problem["signature"] == goal["source"][1] and word in problem["message"]
    assert (problem["kind"], problem["priority"], problem["state"], problem["week_count"]) == (
        "defect",
        "high",
        "filed",
        7,
    )


def test_a_goal_a_person_makes_has_no_audience_and_no_problem_row(console):
    ana = _user("ana")
    body = {"statement": "Add exports.", "repos": [REPO], "label": _label(), "start": False, "audience": "sysadmin"}
    made = console.post("/v1/goals", json=body, headers=_as(ana))
    assert made.status_code == 201, made.text
    assert made.json()["audience"] is None, "no route takes an audience from a person"
    assert "health_problem" not in console.get(f"/v1/goals/{made.json()['id']}", headers=_as(ana)).json()


def test_user_statistics_show_the_sysadmin_goals_on_their_own_line_and_in_no_users(console, tracker):
    word = f"okapi{uuid.uuid4().hex[:8]}"
    goal = _sysadmin_goal(word, tracker)
    admin = _user("admin")
    task = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'admin', 'active', 't')",
            (admin,),
        )
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, 'A task', "
            "'Do it.', '[]', 'running')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", REPO, goal["id"]),
        )
        before = console.get("/v1/sysadmin/users", headers=_as(admin, "admin")).json()["system"]
        conn.execute(
            "INSERT INTO costs.daily_cost (day, source, item, goal_id, operator, usd) VALUES "
            "(current_date, 'model', %s, %s, %s, 1.25)",
            (uuid.uuid4().hex, goal["id"], owners.SYSTEM),
        )
    seen = console.get("/v1/sysadmin/users", headers=_as(admin, "admin")).json()
    line = seen["system"]
    assert Decimal(line["spent_usd"]) - Decimal(before["spent_usd"]) == Decimal("1.25")
    assert line["goals"] >= 1 and line["open_goals"] >= 1 and line["tasks"] >= 1 and line["running_tasks"] >= 1
    assert owners.SYSTEM not in [u["email"] for u in seen["users"]], "system is no user"
    mine = next(u for u in seen["users"] if u["email"] == admin)
    assert (mine["goals"], mine["tasks"], mine["spent_usd"]) == (0, 0, "0.00")


def test_no_one_can_be_invited_or_sign_in_as_system():
    from meta_harness.edge.directory import Directory
    from meta_harness.planner import users

    with db.connect() as conn, pytest.raises(users.UserError, match="no user may have it"):
        users.invite(conn, "System", "admin", "test")
    first = Directory(None, "key", {owners.SYSTEM, "ana@example.com"}, set())
    assert first.allowed("ana@example.com") and not first.allowed(owners.SYSTEM)


def test_no_api_key_may_be_labeled_system():
    from meta_harness import auth

    for label in ("system", "SYSTEM", " System "):
        with pytest.raises(ValueError, match="no caller may have"):
            auth.parse_keys(f"{label}:secret-key")
    assert auth.parse_keys("dave:secret-key") == {"secret-key": "dave"}


def test_the_overview_reads_a_sysadmin_goal_only_for_an_owner_who_is_an_admin_now():
    from meta_harness.planner import overview

    admin = _user("admin")
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'admin', 'active', 't')",
            (admin,),
        )
        assert overview._is_admin(admin)
        conn.execute("UPDATE planner.console_user SET role = 'user' WHERE email = %s", (admin,))
    assert not overview._is_admin(admin), "a demoted admin's report leaves the sysadmin goals out"
    assert not overview._is_admin(None)


def test_the_deployments_keys_pay_for_a_sysadmin_goal(monkeypatch, tmp_path):
    from meta_harness.planner import user_keys_api

    monkeypatch.setenv("MH_USER_KEYS", f"file:{tmp_path}")
    assert user_keys_api.standing(owners.SYSTEM) == user_keys_api.DEPLOYMENT
    assert user_keys_api.resolve(owners.SYSTEM) is None
