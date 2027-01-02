"""The needs the planner serves at /v1/needs: who is asked, and what each need says. These tests need Postgres.
The checks that every page reads this one list live in test_needs.py, with no database, so the console's own
check runs them.
"""

import asyncio
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, kept, passes, remote
from meta_harness.config import catalog, model_alerts, replacements
from meta_harness.config import store as config_store
from meta_harness.planner import actions, store
from meta_harness.supervisor import moves, rules
from meta_harness.supervisor.remedies import raise_limit

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


@pytest.fixture
def world():
    from meta_harness.planner.service import create_app

    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, WritingTracker(), tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tasks


def _mine(client, goal_id: str) -> list[dict]:
    return [n for n in client.get("/v1/needs", headers=OPERATOR).json()["needs"] if n["goal_id"] == goal_id]


def test_a_plan_waiting_for_approval_needs_the_operator_everywhere_at_once(world):
    """The Overview's report said a plan waited for approval while the list under it, the tile and the goal's
    own badge said nothing needed anyone: each had its own rules."""
    client, events, tasks = world
    goal = _feature(client, statement="Add exports")
    assert _mine(client, goal["id"]) == [], "a plan still being drafted needs nobody"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]["state"] == "held"

    _planned(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    [need] = _mine(client, goal["id"])
    assert (need["action"], need["asks"], need["goal"]) == ("approve_plan", "Approve the plan", "Add exports")
    assert need["what"] == "The plan is ready, with 2 new tasks. None of its tasks start until you approve it."
    assert need["key"] == f"approve_plan:{goal['id']}"
    # The goal's own badge, its panel and the Overview's report rows say the same, from the same list.
    standing = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]
    assert (standing["state"], standing["reason"]) == ("needs_you", need["what"])
    assert standing["need"] == {"action": "approve_plan", "key": need["key"]}, "the line draws its button"
    panel = client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()["needs"]
    assert [n["action"] for n in panel] == ["approve_plan"]

    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert not [n for n in _mine(client, goal["id"]) if n["action"] == "approve_plan"], "approved: asked no more"


def _ended(client: TestClient, name: str) -> None:
    """Waits until the work the app started in the background under this name (passes.once) has ended. The wait
    runs on the app's own event loop, where that work runs."""

    async def ended() -> None:
        await asyncio.gather(*passes.running(name))

    client.portal.call(ended)


def _late(tasks: FakeTasks, task: dict, situation: str) -> dict:
    """The task as the Task API serves it once the step the Task Manager claimed is 3 minutes late, its record still
    naming the Task Manager (moves.served). It replaces the Task API's row of the task, or adds one."""
    record = {"owner": "supervisor", "situation": situation, "reason": situation, "ask": None, "moves": []}
    record |= {"since": "2026-11-23T10:00:00+00:00", "checked_at": "2026-11-23T10:05:00+00:00"}
    task = {"id": f"t-{uuid.uuid4().hex[:12]}", "external_ref": f"mh:i-{uuid.uuid4().hex[:6]}", **task}
    tasks.tasks[task["id"]] = task = {**task, "standing": moves.served(record, task)}
    return task


def test_a_task_whose_raise_or_retry_ran_out_needs_the_operator_in_a_goal_and_with_none(world):
    """Each task's page says it is up to the person now. Needs you lists both, and the goal says it needs them."""
    client, events, tasks = world
    goal = _feature(client, statement="Add exports")
    _planned(client, events, tasks, goal, [draft("store")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    # Approving starts the goal's first sweep in the background, which makes the issue's task and links it. The
    # task is the sweep's to link: one linked by hand here was replaced when the sweep ended later.
    _ended(client, "start of a goal")
    with db.connect(autocommit=True) as conn:
        [link] = store.links(conn, goal["id"])
    made = tasks.get(link["task_id"])
    manager = {"raising": False, "says": raise_limit.NOT_RAISED}
    held = {**made, "status": "running", "waiting_on": "budget", "budget_request": {"for": "task", "manager": manager}}
    held = _late(tasks, held, "budget_hold_raise")
    retry = {"coming": False, "says": "", "until": None, "reason": rules.NOT_RETRIED}
    failed = {"title": "Import", "goal_id": None, "status": "failed", "pr_url": None, "retry": retry}
    failed = _late(tasks, {**failed, "status_reason": "TaskFailed: every candidate failed (3 runs)"}, "retry_due")

    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]

    found = {(need["action"], need["task_id"], need["goal_id"]) for need in needs}
    assert ("open_task", held["id"], goal["id"]) in found
    assert ("retry", failed["id"], "") in found
    standing = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]
    # The goal's banner reads the same list: nothing moves, and it needs the person for the held task.
    assert (standing["state"], standing["reason"]) == (
        "needs_you",
        "nothing in it is moving, and it needs you for 1 thing",
    )


@contextmanager
def _real_events():
    """The planner over the real event service's access rules: an EventClient whose HTTP goes to that app. This
    closes the client before the app stops: a send its outbox still ran would hold the app's exit forever."""
    from meta_harness.events.client import EventClient, new_event
    from meta_harness.events.service import create_app as events_app

    events_key = {"ev-key": "planner"}
    app = events_app(service_keys=events_key)
    with TestClient(app, headers={"Authorization": "Bearer ev-key"}) as http:
        reader = EventClient(base_url="http://events.test")
        reader.http = remote.SyncRemote("events", http)
        reader.append(
            [
                new_event(
                    "service_problem",
                    "planner",
                    {
                        "service": "tasks",
                        "level": "ERROR",
                        "count": 2,
                        "signature": f"sig-{uuid.uuid4().hex}",
                        "message": "could not read the thing",
                    },
                ),
                new_event(
                    "settings_checked",
                    "planner",
                    {
                        "service": f"svc-{uuid.uuid4().hex[:6]}",
                        "defaulted": [{"setting": "MH_X", "value": "z", "default": "5", "fix": "Set MH_X to a number"}],
                    },
                ),
            ]
        )
        try:
            yield reader
        finally:
            reader.close()


@pytest.fixture
def edge(migrated):  # noqa: F811
    from meta_harness.planner.service import create_app

    with _real_events() as reader:
        app = create_app(
            reader, WritingTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"},
            sweep_seconds=0, titler=_no_title,
        )  # fmt: skip
        with TestClient(app) as client:
            yield client


def _as(who: str, role: str) -> dict:
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": who, "X-MH-Role": role}


def _actions(client, who: str, role: str) -> set[str]:
    response = client.get("/v1/needs", headers=_as(who, role))
    assert response.status_code == 200
    return {n["action"] for n in response.json()["needs"]}


def test_a_sysadmin_sees_bad_settings_and_another_user_does_not_and_a_logged_problem_is_no_need(edge):
    # A service's logged error is listed on the Health page, never as a need (docs/technical-design.md).
    admin = _actions(edge, "root@example.com", "admin")
    assert "fix_setting" in admin and "fix_problem" not in admin
    assert not {"fix_problem", "fix_setting"} & _actions(edge, "ana@example.com", "user")


def test_the_planner_passes_the_role_on_for_an_admin_and_for_another_user(monkeypatch):
    from meta_harness import owners
    from meta_harness.planner.service import create_app

    seen: list[dict] = []

    class Spy(Events):
        def read(self, *args, **kwargs):
            seen.append(owners.for_headers())
            return super().read(*args, **kwargs)

    app = create_app(
        Spy(), WritingTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        client.get("/v1/needs", headers=_as("root@example.com", "admin"))
        admin_seen, seen[:] = list(seen), []
        client.get("/v1/needs", headers=_as("ana@example.com", "user"))
        ana_seen, seen[:] = list(seen), []
        client.get("/v1/needs", headers=_as("dev@example.com", "muxxy_dev"))
    assert admin_seen and all(h == {"X-MH-For": "root@example.com", "X-MH-For-Admin": "1"} for h in admin_seen)
    assert ana_seen and all(h == {"X-MH-For": "ana@example.com"} for h in ana_seen)
    assert seen and all(h == {"X-MH-For": "dev@example.com", "X-MH-For-Role": "muxxy_dev"} for h in seen)


def test_an_unreadable_event_service_is_said_to_a_sysadmin_only():
    from meta_harness.planner.service import create_app

    class Broken(Events):
        def read(self, *args, **kwargs):
            raise RuntimeError("down")

    app = create_app(
        Broken(), WritingTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        served = client.get("/v1/needs", headers=_as("root@example.com", "admin")).json()["needs"]
        # System health's needs come from its own table, which other tests may leave rows in: these are the
        # event service's.
        events = [n for n in served if n["action"] != "check_health"]
        assert [(n["action"], n["title"]) for n in events] == [("check_events", "Cannot read settings reports")]
        assert client.get("/v1/needs", headers=_as("ana@example.com", "user")).json()["needs"] == []


def test_a_sysadmin_reads_another_users_goal_and_is_asked_nothing_about_it(edge):
    """A sysadmin reads every user's goal (owners.may_read), and what needs them is about the goals they may change. The
    one move such a goal offers them is Stop (goal_moves.stoppable), which no need asks for."""
    from .test_planning import REPO

    body = {"statement": "Add exports", "repos": [REPO], "modality": "feature"}
    made = edge.post("/v1/goals", json=body, headers=_as("ana@example.com", "user"))
    assert made.status_code == 201, made.text
    root = _as("root@example.com", "admin")

    read = edge.get(f"/v1/goals/{made.json()['id']}", headers=root)
    assert read.status_code == 200 and read.json()["moves"] == ["stop"]
    assert all(n["goal_id"] != made.json()["id"] for n in edge.get("/v1/needs", headers=root).json()["needs"])
    assert edge.get(f"/v1/goals/{made.json()['id']}", headers=_as("bo@example.com", "user")).status_code == 404


def _grants(client, who: str, role: str, acts_as: str) -> list[dict]:
    """The GitHub permission needs served to this person for the connection of `acts_as`."""
    served = client.get("/v1/needs", headers=_as(who, role)).json()["needs"]
    return [n for n in served if n["action"] == "grant_github" and n["signature"] == f"github_scope:{acts_as}:workflow"]


def test_the_github_permission_need_is_served_only_to_the_person_whose_connection_lacks_it(edge, monkeypatch):
    """Anyone who could read the goal was offered Give the permission, which connects the GitHub account of the
    person who presses it. For anyone but the person the goal acts as, it changed nothing and the need stayed."""
    from meta_harness import acting, db, github_user

    from .test_github_connection import KEY
    from .test_planning import REPO

    tag = uuid.uuid4().hex[:8]
    ana, bob, root, sam = (f"{name}-{tag}@example.com" for name in ("ana", "bob", "root", "sam"))
    body = {"statement": "Change the CI workflow", "repos": [REPO], "modality": "feature"}
    made = edge.post("/v1/goals", json=body, headers=_as(ana, "user"))
    assert made.status_code == 201, made.text
    goal_id = made.json()["id"]
    # Each connection lacks the workflow permission.
    for name, value in zip(github_user.ENV, ("cid", "shh", KEY), strict=True):
        monkeypatch.setenv(name, value)
    with db.connect(autocommit=True) as conn:
        for who in (ana, bob, root, sam):
            conn.execute(
                "INSERT INTO planner.github_connection (identity, scopes, state, token) "
                "VALUES (%s, 'repo', 'connected', 'x')",
                (who,),
            )

    acting.set_for(goal_id, ana)
    [need] = _grants(edge, ana, "user", ana)
    assert (need["goal_id"], need["asks"]) == (goal_id, "Give a GitHub permission")

    # The goal now acts as bob's connection: its owner cannot give bob's permission, and is not asked to.
    acting.set_for(goal_id, bob)
    assert _grants(edge, ana, "user", bob) == []

    # A sysadmin goal every admin reads, acting as one admin's connection: only that admin is asked.
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET owner = 'system', created_by = 'system', audience = 'sysadmin' WHERE id = %s",
            (goal_id,),
        )
    acting.set_for(goal_id, root)
    assert [n["goal_id"] for n in _grants(edge, root, "admin", root)] == [goal_id]
    assert _grants(edge, sam, "admin", root) == []


def test_an_admins_needs_read_system_health_once_between_two_health_events_and_a_user_is_not_served_them(
    edge, monkeypatch
):
    import time

    from meta_harness import kept
    from meta_harness.health import store as health_store

    kept.reset()
    kept._heard = time.monotonic()
    reads = []
    listed = health_store.listed

    def counting(*args, **kwargs):
        reads.append(1)
        return listed(*args, **kwargs)

    monkeypatch.setattr(health_store, "listed", counting)
    for _ in range(3):
        _actions(edge, "root@example.com", "admin")
    assert len(reads) == 1
    kept.drop("health")  # what a health event does
    _actions(edge, "root@example.com", "admin")
    assert len(reads) == 2
    _actions(edge, "ana@example.com", "user")
    assert len(reads) == 2, "a user's needs hold no part of System health"
    _actions(edge, "root@example.com", "admin")
    assert len(reads) == 2, "a user's read dropped nothing of the admin's"
    kept.drop("config")  # what a save of System health's settings or the task policy does
    _actions(edge, "root@example.com", "admin")
    assert len(reads) == 3
    kept.reset()


def test_a_person_held_issues_card_names_the_step_from_its_held_reason():
    from meta_harness import said

    named = said.held_served("Needs a person: Register the DevFlow repository with this goal.", "person")
    assert "register the DevFlow repository with this goal" in named["text"]
    bare = said.held_served("Needs a person:", "person")
    assert bare["text"] == said.held_text("person")


def _invited_ago(hours: int, email: str, sent: bool = False) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user WHERE email = %s", (email,))
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by, invited_at, invite_sent_at) "
            "VALUES (%s, 'user', 'invited', 'root@example.com', now() - make_interval(hours => %s), "
            "CASE WHEN %s THEN now() END)",
            (email, hours, sent),
        )


def test_only_people_who_can_change_ai_models_get_the_model_needs_in_order_until_replaced(
    edge: TestClient, model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    retired = "claude:claude-opus-4-1"
    overdue = "google-gemini:gemini-2.5-pro"
    soon = "claude:claude-opus-4-5"
    active = "claude:claude-opus-5-5"
    document = {
        "allowed": [soon, active, overdue, retired],
        "router": {},
        "jobs": {"plan": {"models": [soon, overdue]}, "report": {"models": [retired, soon]}},
    }
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 23, tzinfo=UTC)
    monkeypatch.setattr(actions, "datetime", clock)
    monkeypatch.setattr(catalog, "datetime", clock)
    active_document = config_store.active_document
    monkeypatch.setattr(
        config_store, "active_document", lambda kind: (1, document) if kind == "ai_models" else active_document(kind)
    )

    headers = _as("root@example.com", "admin")
    served = edge.get("/v1/needs", headers=headers).json()["needs"]
    found = [n for n in served if n["action"] == "replace_model"]
    assert [n["key"] for n in found] == [f"replace_model:{name}" for name in (retired, overdue, soon)]
    assert {n["asks"] for n in found} == {"Replace the model"}
    assert [n["what"] for n in found] == [
        "claude-opus-4-1 no longer works. Report on work uses it.",
        "gemini-2.5-pro was due to stop working on Dec 1, 2026. Plan a goal uses it.",
        "claude-opus-4-5 stops working on Jan 22, 2027. Plan a goal and Report on work use it.",
    ]
    assert [n["title"] for n in found] == [
        offer.uses[0].model.name for offer in replacements.offers(document, model_catalog)
    ]
    assert "replace_model" not in _actions(edge, "ana@example.com", "user")
    assert "replace_model" not in _actions(edge, "dev@example.com", "muxxy_dev")

    document, _ = replacements.replace(document, {retired: active, overdue: active, soon: active}, model_catalog)
    kept.recorded("config_changed")
    assert not model_alerts.in_use()
    assert "replace_model" not in _actions(edge, "root@example.com", "admin")


def test_what_the_servers_need_is_asked_of_every_sysadmin_until_it_is_done(edge, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from costs import added_servers

    def serves() -> dict[str, dict]:
        found = edge.get("/v1/needs", headers=_as("root@example.com", "admin")).json()["needs"]
        return {n["action"]: n for n in found if n["action"].startswith("servers_")}

    now = datetime.now(UTC)
    monkeypatch.setattr(added_servers, "NOW", now)
    with added_servers.one_main_server() as conn:
        planner = added_servers.Planner(monkeypatch, on=False)
        added_servers.wants(conn, 17, today=now.date())
        planner.turn()
        assert set(serves()) == {"servers_due"}
        need = serves()["servers_due"]
        assert (need["key"], need["add"]) == ("servers_due:add 1", 1)
        assert need["what"] == (
            "Work wanted 17 task sandboxes on 2 days, and the servers can run 12. "
            "One more server costs $279 more per month."
        )
        for who, role in (("ana@example.com", "user"), ("dev@example.com", "muxxy_dev")):
            assert not {a for a in _actions(edge, who, role) if a.startswith("servers_")}

        # The limit holds no server, whoever would add it.
        planner.limit = 200
        assert set(serves()) == {"servers_limit"}
        assert serves()["servers_limit"]["what"] == "Work needs 1 more server than the $200 limit allows."
        assert serves()["servers_limit"]["limit"] == 300
        served = serves()["servers_limit"]
        assert (served["more"], served["usd_per_month"], served["autoscale"]) == (1, 278.82, False)
        planner.limit = 300

        # With auto-scaling on Muxxy adds it, and asks only once three deploys could not.
        planner.on = True
        planner.turn()
        assert serves() == {}
        conn.execute("UPDATE costs.size_ask SET tries = 3, settled_at = %s, outcome = 'failed'", (now,))
        assert serves()["servers_failed"]["what"] == "Muxxy could not add a server in 3 deploys."
        for who, role in (("ana@example.com", "user"), ("dev@example.com", "muxxy_dev")):
            assert not {a for a in _actions(edge, who, role) if a.startswith("servers_")}

        added_servers.there(conn, "mh-server-1", since=now - timedelta(days=1))
        added_servers.recorded(conn, "mh-server-1", at=now - timedelta(hours=1))
        assert serves() == {}, "the servers hold the work"

        # With it off, a server the work no longer needs is for a sysadmin to remove.
        planner.on = False
        added_servers.wants(conn, 3, today=now.date())
        planner.turn()
        need = serves()["servers_due"]
        assert (need["key"], need["server"]) == ("servers_due:remove", "mh-server-1") and "add" not in need


def test_an_invite_unsent_after_a_day_is_asked_of_every_sysadmin_and_of_no_one_else(edge):
    email = f"late-{uuid.uuid4().hex[:6]}@example.com"
    fresh = f"fresh-{uuid.uuid4().hex[:6]}@example.com"
    try:
        _invited_ago(25, email)
        _invited_ago(23, fresh)
        served = client_needs = edge.get("/v1/needs", headers=_as("other-root@example.com", "admin")).json()["needs"]
        [need] = [n for n in served if n["action"] == "send_invite" and n["title"] == email]
        assert need["asks"] == "Email the invite" and need["key"] == f"send_invite:{email}"
        assert (
            need["what"]
            == f"{email} was invited more than a day ago. Muxxy has no record that the invite email went out."
        )
        assert not [n for n in client_needs if n["title"] == fresh]
        for who, role in (("ana@example.com", "user"), ("dev@example.com", "muxxy_dev")):
            assert "send_invite" not in _actions(edge, who, role)
        # Sending it ends the need.
        _invited_ago(25, email, sent=True)
        assert email not in [
            n["title"] for n in edge.get("/v1/needs", headers=_as("root@example.com", "admin")).json()["needs"]
        ]
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.console_user WHERE email = ANY(%s)", ([email, fresh],))
