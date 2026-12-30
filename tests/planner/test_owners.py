"""A console user sees and acts on their own goals only (docs/technical-design.md, "Users", src/meta_harness/owners.py)."""

import re
from datetime import datetime, timezone
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, kept, owners
from meta_harness.planner import activity
from meta_harness.planner import service as planner_service
from meta_harness.planner.service import create_app
from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401
from meta_harness import work
import goal_rows

pytestmark = pytest.mark.db
OPERATOR = {"Authorization": "Bearer op-key"}


def _as(user: str) -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": user}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture
def console():
    """The planner as the edge reaches it (a service key that names the user) and as an operator's key does."""
    app = create_app(
        Events(),
        FakeTracker(),
        FakeTasks(),
        operator_keys={"op-key": "dave"},
        service_keys={"svc": "console"},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client
    work.Work.from_request(None).begin()


def _goal(client, headers: dict, statement: str = "Add exports.") -> dict:
    made = client.post(
        "/v1/goals", json={"statement": statement, "repos": [REPO], "label": _label(), "start": False}, headers=headers
    )
    assert made.status_code == 201, made.text
    return made.json()


def test_the_owner_of_a_goal_is_its_creator_and_only_they_may_see_it():
    goal = {"owner": "Ana@Example.com", "created_by": "someone-else", "repos": [REPO]}
    assert owners.owner_of(goal) == "ana@example.com"
    with work.Work.as_user("ana@example.com").run():
        assert owners.may_change(goal)
    for role in ("user", "muxxy_dev", "admin"):
        with work.Work.as_user("bo@example.com", role).run():
            assert not owners.may_read(goal), f"another person's goal is none of a {role}'s"
    # A goal from before owners were recorded is its creator's.
    with work.Work.as_user("ana@example.com").run():
        assert owners.may_change({"owner": None, "created_by": "ana@example.com", "repos": [REPO]})


def test_a_user_sees_their_own_goal_and_another_user_sees_no_such_goal(console):
    ana, bo = _user("ana"), _user("bo")
    goal = _goal(console, _as(ana))

    assert goal["owner"] == ana
    assert console.get(f"/v1/goals/{goal['id']}", headers=_as(ana)).status_code == 200
    assert goal["id"] in [g["id"] for g in console.get("/v1/goals?limit=1000", headers=_as(ana)).json()["goals"]]

    other = console.get(f"/v1/goals/{goal['id']}", headers=_as(bo))
    assert other.status_code == 404 and other.json()["detail"] == "no such goal", "the same as a goal that never was"
    listed = console.get("/v1/goals?limit=1000", headers=_as(bo)).json()
    assert listed["goals"] == [] and listed["total"] == 0


def test_a_user_cannot_change_cancel_or_plan_another_users_goal(console):
    ana, bo = _user("ana"), _user("bo")
    goal = _goal(console, _as(ana))
    path = f"/v1/goals/{goal['id']}"

    assert console.patch(path, json={"statement": "Mine now."}, headers=_as(bo)).status_code == 404
    for action in ("pause", "resume", "cancel", "approve", "replan"):
        assert console.post(f"{path}/{action}", json={}, headers=_as(bo)).status_code == 404, action
    assert console.get(path, headers=_as(ana)).json()["statement"] == "Add exports."


def test_search_finds_only_the_users_own_goals(console):
    ana, bo = _user("ana"), _user("bo")
    word = f"zebra{uuid.uuid4().hex[:8]}"
    goal = _goal(console, _as(ana), f"Add the {word} report.")

    assert goal["id"] in console.get(f"/v1/search?q={word}", headers=_as(ana)).text
    assert goal["id"] not in console.get(f"/v1/search?q={word}", headers=_as(bo)).text


def test_an_operators_key_and_a_services_own_work_read_every_goal(console):
    ana = _user("ana")
    goal = _goal(console, _as(ana))

    assert console.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).status_code == 200
    # A service's own call names no user.
    assert console.get(f"/v1/goals/{goal['id']}", headers={"Authorization": "Bearer svc"}).status_code == 200


def test_no_route_of_the_planner_shows_or_changes_another_users_goal(console):
    """Every route, asked by another user: one that names the goal answers as if it did not exist, and none
    answers with the goal's id or its words. A new route that reads a goal some other way fails here."""
    ana, bo = _user("ana"), _user("bo")
    word = f"walrus{uuid.uuid4().hex[:8]}"
    goal = _goal(console, _as(ana), f"Count every {word}.")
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
                leaked.append(f"{method} {path} answered {answer.status_code} for a goal that is not the user's")
    assert leaked == [], "\n".join(leaked)


def test_the_migration_gives_every_earlier_goal_an_owner_and_changes_nothing_when_run_again():
    creator, admin, service_made = (
        _user("creator"),
        f"aaa-{uuid.uuid4().hex[:6]}@example.com",
        "g-" + uuid.uuid4().hex[:8],
    )
    by_user = "g-" + uuid.uuid4().hex[:8]
    migration = (Path(planner_service.__file__).parent / "migrations" / "0050_goal_owner.sql").read_text()
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by, invited_at) VALUES "
            "(%s, 'user', 'active', 'test', now()), (%s, 'admin', 'active', 'test', now() - interval '100 years')",
            (creator, admin),
        )
        for goal_id, made_by in ((by_user, creator.upper()), (service_made, "planner")):
            goal_rows.insert(
                conn,
                made_by,
                goal_id=goal_id,
                status="paused",
                statement="Old work.",
                repos=[REPO],
                label=_label(),
                owner=None,
            )
        before = conn.execute("SELECT count(*) FROM planner.goal").fetchone()[0]

        conn.execute(migration)
        conn.execute(migration)

        found = dict(
            conn.execute("SELECT id, owner FROM planner.goal WHERE id = ANY(%s)", ([by_user, service_made],)).fetchall()
        )
        assert found == {by_user: creator, service_made: admin}, "a user's goal stays theirs; any other is the admin's"
        assert conn.execute("SELECT count(*) FROM planner.goal").fetchone()[0] == before, "no goal is lost"
        assert conn.execute("SELECT count(*) FROM planner.goal WHERE owner IS NULL").fetchone()[0] == 0
        conn.execute("DELETE FROM planner.goal WHERE id = ANY(%s)", ([by_user, service_made],))
        conn.execute("DELETE FROM planner.console_user WHERE email = ANY(%s)", ([creator, admin],))


def test_each_user_has_their_own_overview_report_and_an_operators_key_has_its_own():
    """A report is model-written text about goals, kept between visits: one kept for everyone would show a
    user another user's work."""
    from meta_harness.planner import overview

    every = overview.Overviews(Events(), FakeTasks())
    with work.current().seen_by("ana@example.com").run():
        anas = every.mine()
        assert every.mine() is anas and anas.owner == "ana@example.com"
    with work.current().seen_by("bo@example.com").run():
        assert every.mine() is not anas and every.mine().owner == "bo@example.com"
    assert every.mine().owner is None, "an operator's key names no user"


def test_a_report_in_the_event_log_is_read_only_by_its_owner():
    from meta_harness.planner import overview

    events = Events()
    events.emit(overview.EVENT, {"headline": "Ana's goals are moving.", "owner": "ana@example.com", "usd_cost": "0.01"})
    events.emit(overview.EVENT, {"headline": "From before owners.", "usd_cost": "0.02"})

    def loaded(owner):
        one = overview.Overview(events, FakeTasks(), owner=owner)
        one.load()
        return (one.latest or {}).get("headline")

    assert loaded("ana@example.com") == "Ana's goals are moving."
    assert loaded("bo@example.com") is None
    assert loaded(None) == "From before owners."


def test_a_users_goal_needs_their_own_github_connection_and_a_repo_their_account_can_push_to(console, monkeypatch):
    """A goal works on GitHub as its creator. The repo registry alone opens no repo to a console user: without
    this, any user could run goals in a registered repo through the shared App, whatever their own access."""
    from meta_harness import acting, github_user
    from meta_harness.planner import reach

    ana = _user("ana")
    connected: set[str] = set()
    monkeypatch.setattr(github_user, "settings", lambda: object())
    monkeypatch.setattr(acting, "connected", lambda who: who in connected)
    monkeypatch.setattr(acting, "set_for", lambda goal_id, who: None)

    async def offered(who, transport=None):
        return {"repos": [{"name": "ana/her-own", "access": "write"}, {"name": "ana/read-only", "access": "read"}]}

    monkeypatch.setattr(reach, "offered", offered)

    def create(repo: str):
        body = {"statement": "Add exports.", "repos": [repo], "label": _label(), "start": False}
        return console.post("/v1/goals", json=body, headers=_as(ana))

    refused = create(REPO)
    assert refused.status_code == 409 and "connect your GitHub account first" in refused.json()["detail"]

    connected.add(ana)
    assert create(REPO).status_code == 422, "in the registry, and not one her account can push to"
    assert create("ana/read-only").status_code == 422
    made = create("ana/her-own")
    assert made.status_code == 201 and made.json()["repos"] == ["ana/her-own"] and made.json()["acts_as"] == ana

    # An operator's key works from the registry, as before.
    body = {"statement": "Add exports.", "repos": [REPO], "label": _label(), "start": False}
    assert console.post("/v1/goals", json=body, headers=OPERATOR).status_code == 201


def test_a_user_reads_a_repo_with_their_own_github_access_and_the_registry_alone_opens_none(console, monkeypatch):
    """A registered repo's issues and labels were read for any user through the GitHub App, connected or not."""
    from meta_harness import acting, github_user
    from meta_harness.planner import reach

    ana = _user("ana")
    connected: set[str] = set()
    monkeypatch.setattr(github_user, "settings", lambda: object())
    monkeypatch.setattr(acting, "connected", lambda who: who in connected)

    async def offered(who, transport=None):
        return {"repos": [{"name": "ana/read-only", "access": "read"}]}

    monkeypatch.setattr(reach, "offered", offered)

    # In the registry, and not one her account reaches: with no connection, and with one.
    assert console.get(f"/v1/labels?repo={REPO}", headers=_as(ana)).status_code == 404
    connected.add(ana)
    assert console.get(f"/v1/labels?repo={REPO}", headers=_as(ana)).status_code == 404
    assert console.get(f"/v1/repos/{REPO}/checks", headers=_as(ana)).status_code == 404
    # One she can read is hers to read.
    assert console.get("/v1/labels?repo=ana/read-only", headers=_as(ana)).status_code != 404
    # The repos the GitHub App is installed on are a sysadmin's to list.
    listed = console.get("/v1/repos/available", headers={**_as(ana), "X-MH-Role": "user"})
    assert listed.status_code == 403
    # An operator's key reads the registry, as before.
    assert console.get(f"/v1/labels?repo={REPO}", headers=OPERATOR).status_code != 404


def test_activity_reads_tasks_as_an_admin_for_a_sysadmin_and_as_the_user_for_anyone_else():
    """The task service lets an admin see tasks that belong to no goal, and only when the planner says the reader
    is one (X-MH-For-Admin): the edge's role reaches the planner's own reads of tasks. Activity lists every goal, so a
    sysadmin's read says it reads widely (X-MH-For-Reading, inbound.lists_every_goal) and a user's does not."""
    seen: list[dict] = []

    class Spy(FakeTasks):
        def page(self, *args, **kwargs):
            seen.append(owners.for_headers())
            return super().page(*args, **kwargs)

    app = create_app(
        Events(), FakeTracker(), Spy(), operator_keys={}, service_keys={"edge-key": "edge"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    edge = {"Authorization": "Bearer edge-key"}
    with TestClient(app) as client:
        assert (
            client.get(
                "/v1/activity", headers={**edge, "X-MH-Actor": "root@example.com", "X-MH-Role": "admin"}
            ).status_code
            == 200
        )
        admin_seen, seen[:] = list(seen), []
        assert (
            client.get(
                "/v1/activity", headers={**edge, "X-MH-Actor": "ana@example.com", "X-MH-Role": "user"}
            ).status_code
            == 200
        )
    assert admin_seen and all(
        h == {"X-MH-For": "root@example.com", "X-MH-For-Admin": "1", "X-MH-For-Reading": "1"} for h in admin_seen
    )
    assert seen and all(h == {"X-MH-For": "ana@example.com", "X-MH-For-Reading": "1"} for h in seen)


def _task(goal_id: str | None) -> dict:
    return {"id": f"t-{uuid.uuid4().hex[:8]}", "goal_id": goal_id, "mine": True}


def test_owned_tasks_keeps_only_the_asking_sysadmins_own_goals_tasks(migrated):  # noqa: F811
    me, other = _user("root"), _user("ana")
    with db.connect(autocommit=True) as conn:
        mine, theirs = goal_rows.insert(conn, me), goal_rows.insert(conn, other)
    tasks = [_task(mine), _task(theirs)]
    with work.Work.as_user(me, role="admin").run():
        assert owners.owned_tasks(tasks, me) == [tasks[0]]
    assert owners.owned_tasks(tasks, other.upper()) == [tasks[1]]


def test_owned_tasks_drops_muxxy_goals_goals_with_no_owner_and_tasks_of_no_goal(migrated):  # noqa: F811
    me = _user("root")
    with db.connect(autocommit=True) as conn:
        muxxy = goal_rows.insert(conn, me, audience="sysadmin")
        system = goal_rows.insert(conn, "system", audience="sysadmin", owner="system")
        ownerless = goal_rows.insert(conn, "planner", owner=None)
        kept = goal_rows.insert(conn, me)
    tasks = [_task(muxxy), _task(system), _task(ownerless), _task(None), _task(kept)]
    assert owners.owned_tasks(tasks, me) == [tasks[4]]


def _activity_app(task_rows: list[dict]):
    """The planner over a Task API that serves what the asker's work reads: every task while it reads widely, and
    otherwise only the tasks of the asker's own goals, as the real one does."""

    class Served(FakeTasks):
        def page(self, *args, **kwargs):
            page = super().page(*args, **kwargs)
            asker = owners.asking()
            if asker is None or owners.reads_every_goal():
                return page
            return {**page, "tasks": owners.owned_tasks(page["tasks"], asker)}

    fake = Served()
    for row in task_rows:
        fake.tasks[row["id"]] = row
    app = create_app(
        Events(), FakeTracker(), fake, operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    return TestClient(app)


def _with_pr(goal_id: str | None, repo: str) -> dict:
    task_id = f"t-{uuid.uuid4().hex[:8]}"
    return {
        "id": task_id, "goal_id": goal_id, "repo": repo, "title": "Work", "status": "ready",
        "created_at": datetime.now(timezone.utc).isoformat(), "pr_url": f"https://github.com/{repo}/pull/1",
    }  # fmt: skip


def _repos_in(client: TestClient, user: str, role: str, path: str = "/v1/activity", **params) -> set[str]:
    headers = {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}
    found = client.get(path, params={"tz": "UTC", **params}, headers=headers)
    assert found.status_code == 200, found.text
    return {r["repo"] for r in found.json()["repos"]}


def test_activity_reads_every_users_goals_for_a_sysadmin_and_only_theirs_with_mine(migrated):  # noqa: F811
    root, ana = _user("root"), _user("ana")
    with db.connect(autocommit=True) as conn:
        mine, theirs = goal_rows.insert(conn, root), goal_rows.insert(conn, ana)
        muxxy = goal_rows.insert(conn, root, audience="sysadmin")
    rows = [
        _with_pr(mine, "o/mine"),
        _with_pr(theirs, "o/theirs"),
        _with_pr(muxxy, "o/muxxy"),
        _with_pr(None, "o/none"),
    ]
    with _activity_app(rows) as client:
        # `mine=false` is the default: the sysadmin's read holds another user's task and Muxxy's own work.
        everything = {"o/mine", "o/theirs", "o/muxxy", "o/none"}
        assert _repos_in(client, root, "admin") == everything
        assert _repos_in(client, root, "admin", mine="true") == {"o/mine"}
        # A regular user sees only their own, with or without mine.
        assert _repos_in(client, ana, "user") == {"o/theirs"}
        assert _repos_in(client, ana, "user", mine="true") == {"o/theirs"}


def test_a_muxxy_dev_who_can_no_longer_read_a_goal_is_not_shown_what_was_kept_of_it(migrated):  # noqa: F811
    """They read teammates' goals, so the last answer may hold one they lost. Anyone else is served theirs at once."""
    dev, user = _user("dev"), _user("ana")
    with db.connect(autocommit=True) as conn:
        rows = [_with_pr(goal_rows.insert(conn, who), f"o/{role}") for role, who in (("dev", dev), ("user", user))]

    def lost(client: TestClient, who: str, role: str, row: dict, event_type: str) -> dict:
        """What they are shown once the task is no longer theirs to read, and an event of this type says so."""
        headers = {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}
        assert _repos_in(client, who, role) == {row["repo"]}
        goal_id, row["goal_id"] = row["goal_id"], None
        kept.recorded(event_type)
        found = client.get("/v1/activity", params={"tz": "UTC"}, headers=headers).json()
        row["goal_id"] = goal_id
        kept.recorded("task_created")
        return found

    with _activity_app(rows) as client:
        for event_type in activity.READERS_CHANGED_BY:
            found = lost(client, dev, "muxxy_dev", rows[0], event_type)
            assert found["repos"] == [] and "renewing" not in found, event_type
        found = lost(client, user, "user", rows[1], "pull_request_merged")
        assert [r["repo"] for r in found["repos"]] == ["o/user"] and found["renewing"] is True


def test_activity_serves_each_sysadmin_their_own_only_mine(migrated):  # noqa: F811
    one, two = _user("root"), _user("boss")
    with db.connect(autocommit=True) as conn:
        first, second = goal_rows.insert(conn, one), goal_rows.insert(conn, two)
    rows = [_with_pr(first, "o/first"), _with_pr(second, "o/second")]
    with _activity_app(rows) as client:
        for _ in range(2):
            assert _repos_in(client, one, "admin", mine="true") == {"o/first"}
            assert _repos_in(client, two, "admin", mine="true") == {"o/second"}
