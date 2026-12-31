"""Sysadmin goals: owned by `system`, and seen only by a sysadmin (docs/technical-design.md, owners.py). The
Self-healing system preset makes one (planner/self_healing.py); a goal System health made for one problem before
that goal fixed its issues runs to its end as any goal does (health/goals.py)."""

import pathlib
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

import meta_harness
from meta_harness import db, owners
from meta_harness.health import goals as health_goals
from meta_harness.planner import goals as making
from meta_harness.planner import store
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, _number, migrated, registry  # noqa: F401
from meta_harness import work

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user, with their role."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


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
    """A System health goal for a new problem, not started, holding an issue the tracker knows: one still open from
    before the Self-healing system goal fixed System health's issues, as System health made it."""
    signature = _problem(word)
    ref = tracker.add(REPO, _number(), labels=[])
    new = store.NewGoal(
        statement=f"Fix the problem the planner logged: the {word} could not be read", repos=[REPO], label=None,
        start=False, source=[health_goals.SOURCE, signature], audience=owners.SYSADMIN, owner=owners.SYSTEM,
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        goal, _ = making.make(conn, owners.SYSTEM, new, [(ref, REPO)])
    return goal


def test_only_the_self_healing_preset_makes_a_goal_owned_by_system():
    """System health starts no goal of its own: the Self-healing system preset is the one code that makes a goal
    owned by `system`, and the one that gives a goal the `sysadmin` audience (planner/self_healing.py)."""
    root = pathlib.Path(meta_harness.__file__).parent
    making_one = re.compile(r"owner=owners\.SYSTEM|audience=owners\.SYSADMIN|\(\s*conn,\s*owners\.SYSTEM\b")
    found = [
        (str(path.relative_to(root)), line.strip())
        for path in sorted(root.rglob("*.py"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if making_one.search(line)
    ]
    assert found == [
        ("planner/service.py", "new = dataclasses.replace(new, owner=owners.SYSTEM, audience=owners.SYSADMIN)")
    ]
    service = (root / "planner" / "service.py").read_text(encoding="utf-8")
    assert "        if healing:\n            # Owned by the system" in service, "only the preset's request takes it"


def test_a_sysadmin_goals_level_changes_as_any_goals_and_its_merging_follows(tracker):
    goal = _sysadmin_goal(f"heron{uuid.uuid4().hex[:8]}", tracker)
    with db.connect(autocommit=True) as conn:
        assert store.update(conn, goal["id"], autonomy="full")[0]["auto_merge"] is True
        assert store.update(conn, goal["id"], autonomy="ask")[0]["auto_merge"] is False


def test_only_a_sysadmin_changes_a_sysadmin_goal_and_a_muxxy_dev_reads_it_whoever_its_owner_is():
    goal = {"owner": owners.SYSTEM, "audience": owners.SYSADMIN, "repos": [REPO]}
    with work.Work.as_user("ana@example.com", "admin").run():
        assert owners.may_change(goal)
    with work.Work.as_user("ana@example.com", "muxxy_dev").run():
        assert owners.may_read(goal) and not owners.may_approve(goal) and not owners.may_change(goal)
    with work.Work.as_user("ana@example.com").run():
        assert not owners.may_read(goal)
    with work.Work.as_user(owners.SYSTEM).run():
        assert not owners.may_read(goal), "not even a caller who names itself system"
    # A goal of a person's is its owner's, admin or not, when it is on another repo than Muxxy's own.
    with work.Work.as_user("ana@example.com", "admin").run():
        assert not owners.may_read({"owner": "bo@example.com", "repos": [REPO]})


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


def test_the_overview_reads_a_sysadmin_goal_only_for_an_owner_who_is_an_admin_now(tracker: FakeTracker) -> None:
    from meta_harness.planner import overview, users

    admin = _user("admin")
    goal = _sysadmin_goal("report", tracker)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'planning' WHERE id = %s", (goal["id"],))
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'admin', 'active', 't')",
            (admin,),
        )
        with work.current().seen_by(admin, users.role_of(conn, admin)).run():
            assert goal["id"] in {row["id"] for row in overview.running_goals()}
        conn.execute("UPDATE planner.console_user SET role = 'user', muxxy_dev = true WHERE email = %s", (admin,))
        with work.current().seen_by(admin, users.role_of(conn, admin)).run():
            assert goal["id"] not in {row["id"] for row in overview.running_goals()}
        conn.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (admin,))
        with work.current().seen_by(admin, users.role_of(conn, admin)).run():
            assert goal["id"] not in {row["id"] for row in overview.running_goals()}


def test_the_deployments_keys_pay_for_a_sysadmin_goal(monkeypatch, tmp_path):
    from meta_harness.planner import user_keys_api

    monkeypatch.setenv("MH_USER_KEYS", f"file:{tmp_path}")
    assert user_keys_api.standing(owners.SYSTEM) == user_keys_api.DEPLOYMENT
    assert user_keys_api.resolve(owners.SYSTEM) is None
