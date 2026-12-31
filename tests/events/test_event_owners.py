"""A console user reads the events of their own goals only (docs/technical-design.md, "Users", owners.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.events import store
from meta_harness.events.client import new_event
from meta_harness.events.service import create_app
from meta_harness.events.types import WINS

from .test_event_service import AUTH, KEYS, _service_key, migrated  # noqa: F401
from meta_harness import work
import goal_rows

pytestmark = pytest.mark.db


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _for(user: str) -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {**AUTH, "X-MH-Actor": user, "X-MH-Role": "user"}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


@pytest.fixture
def anas():
    """A goal of Ana's with one task, and four events: about the goal, about its task, a report of hers, and
    one about no goal. Returns (ana, the run id every event carries, the goal's id)."""
    ana, run, goal, task = (
        _user("ana"),
        f"run-{uuid.uuid4().hex[:8]}",
        f"g-{uuid.uuid4().hex[:12]}",
        f"t-{uuid.uuid4().hex[:12]}",
    )
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, ana, goal_id=goal)
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'davecthomas/meta-harness', 'bug', "
            "%s, 0, 'A task', 'Do it.', '[]', 'queued')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", goal),
        )
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        events = [
            new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": goal}),
            new_event("debug_ping", "test", {"n": 2}, run_id=run, task_id=task),
            new_event("debug_ping", "test", {"n": 3, "owner": ana}, run_id=run),
            new_event("debug_ping", "test", {"n": 4}, run_id=run),
        ]
        assert http.post("/v1/events", json={"events": events}).status_code == 200
    return ana, run, goal


def _seen(http, run: str, headers: dict) -> list[int]:
    found = http.get(f"/v1/events?run_id={run}", headers=headers).json()["events"]
    return sorted(e["payload"]["n"] for e in found)


def test_a_user_reads_the_events_of_their_own_goal_and_another_user_reads_none_of_them(anas):
    ana, run, goal = anas
    with TestClient(create_app(service_keys=KEYS)) as http:
        assert _seen(http, run, _for(ana)) == [1, 2, 3], "her goal's, her task's and her own report; not the rest"
        assert _seen(http, run, _for(_user("bo"))) == []
        assert _seen(http, run, AUTH) == [1, 2, 3, 4], "a service's own read is of every event"
        # Naming another user's goal finds nothing either.
        asked = http.get(f"/v1/events?goal_id={goal}", headers=_for(_user("bo"))).json()["events"]
        assert asked == []


def test_the_live_stream_reads_for_the_user_it_was_opened_by(anas):
    ana, run, _ = anas
    with db.connect(autocommit=True) as conn:
        with work.current().seen_by(ana).run():
            hers = store.read(conn, {"run_id": run}, 0, 100)
        with work.current().seen_by(_user("bo")).run():
            his = store.read(conn, {"run_id": run}, 0, 100)
    assert len(hers) == 3 and his == []


def test_an_admin_reads_every_goals_events_and_the_deployments_own_and_none_of_a_users_own(anas):
    """A sysadmin reads every user's goal while their work reads widely (owners.may_read): its events and its tasks'.
    An event that is one person's own, such as their Overview report, stays theirs."""
    ana, run, _ = anas
    admin = _user("admin")
    with TestClient(create_app(service_keys=KEYS)) as http:
        assert _seen(http, run, {**AUTH, "X-MH-Actor": admin, "X-MH-Role": "admin"}) == [1, 2, 4], (
            "Ana's goal's and its task's, and the event about no goal: not her own report"
        )
        assert _seen(http, run, {**_for(ana), "X-MH-Role": "admin"}) == [1, 2, 3, 4]
    # Work that changes something reads only the goals the admin may change: nothing of Ana's.
    with db.connect(autocommit=True) as conn, work.Work.as_user(admin, admin=True).run():
        assert sorted(e["payload"]["n"] for e in store.read(conn, {"run_id": run}, 0, 100)) == [4]


def test_a_health_goal_started_event_is_a_sysadmins_alone():
    """System health's start of a sysadmin goal names the goal, so only a sysadmin reads it (owners.event_clause)."""
    run, goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, "system", goal_id=goal, statement="Fix it.", label=None, audience="sysadmin")
    started = {"signature": "meta_harness.planner:abc", "goal_id": goal, "ref": "jira:VL-9", "by": "root@example.com"}
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        event = new_event("health_goal_started", "test", started, run_id=run, tags={"goal_id": goal})
        assert http.post("/v1/events", json={"events": [event]}).status_code == 200
        sysadmin = {**AUTH, "X-MH-Actor": _user("root"), "X-MH-Role": "admin"}
        seen = http.get(f"/v1/events?run_id={run}", headers=sysadmin).json()["events"]
        assert [e["payload"]["goal_id"] for e in seen] == [goal]
        assert http.get(f"/v1/events?run_id={run}", headers=_for(_user("ana"))).json()["events"] == []


def test_a_health_problem_change_with_no_goal_is_a_sysadmins_alone():
    """A System health move that names no goal (health/verifying.py) is about no goal: only an admin, the sysadmin,
    reads it, and no other console user does (owners.event_clause)."""
    run = f"run-{uuid.uuid4().hex[:8]}"
    changed = {"signature": "meta_harness.planner:abc", "state": "filed", "from": "fixing", "reason": "x"}
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        event = new_event("health_problem_changed", "test", changed, run_id=run)
        assert http.post("/v1/events", json={"events": [event]}).status_code == 200
        sysadmin = {**AUTH, "X-MH-Actor": _user("root"), "X-MH-Role": "admin"}
        assert [e["event_type"] for e in http.get(f"/v1/events?run_id={run}", headers=sysadmin).json()["events"]] == [
            "health_problem_changed"
        ]
        assert http.get(f"/v1/events?run_id={run}", headers=_for(_user("ana"))).json()["events"] == []


# What changed: the stream a console asks for with shown=true (store.changed).

LINE = {"position", "event_id", "event_type", "time_utc", "task_id", "goal_id", "changes", "win"}


def _goal_with_a_task(owner: str) -> tuple[str, str]:
    goal, task = f"g-{uuid.uuid4().hex[:12]}", f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, owner, goal_id=goal)
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'davecthomas/meta-harness', 'bug', "
            "%s, 0, 'A task', 'Do it.', '[]', 'queued')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", goal),
        )
    return goal, task


def _record(*events: dict) -> None:
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        assert http.post("/v1/events", json={"events": list(events)}).status_code == 200


def _changed(run: str, user: str | None = None, admin: bool = False) -> list[dict]:
    with db.connect(autocommit=True) as conn, work.current().seen_by(user, "admin" if admin else "user").run():
        return store.changed(conn, {"run_id": run}, 0, 100)


def _read(run: str, user: str | None = None, admin: bool = False) -> list[dict]:
    with db.connect(autocommit=True) as conn, work.current().seen_by(user, "admin" if admin else "user").run():
        return store.read(conn, {"run_id": run}, 0, 100)


def test_what_changed_is_each_event_that_changes_something_with_its_kinds_its_task_and_its_goal():
    ana, run = _user("ana"), f"run-{uuid.uuid4().hex[:8]}"
    goal, task = _goal_with_a_task(ana)
    _record(
        new_event("plan_fix_dismissed", "test", {"goal_id": goal}, run_id=run, tags={"goal_id": goal}),
        # A run's own events name their task and not its goal.
        new_event("tool_call", "test", {}, run_id=run, task_id=task),
        new_event("task_unblocked", "test", {"ref": "mh:i-1"}, run_id=run, task_id=task),
        new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": goal}),
    )
    told = _changed(run)
    assert [(line["event_type"], line["changes"]) for line in told] == [
        ("plan_fix_dismissed", ["plan", "needs"]),
        ("task_unblocked", ["task"]),
    ], "a tool call and a ping change nothing a page shows"
    assert [(line["task_id"], line["goal_id"]) for line in told] == [(None, goal), (task, goal)], (
        "an event that names only its task is told with the task's goal"
    )
    assert all(set(line) == LINE for line in told), "no payload, tags or actor"
    assert _changed(run, ana) == told
    assert _changed(run, _user("bo")) == []


def test_a_met_goal_a_merged_pull_request_and_a_live_change_are_told_as_wins_and_nothing_else_is():
    """The console's logo changes its camouflage at each line marked as a win, so each must reach the owner's stream."""
    ana, run = _user("ana"), f"run-{uuid.uuid4().hex[:8]}"
    goal, task = _goal_with_a_task(ana)
    merged = {"pr_url": "https://github.com/o/r/pull/1", "repo": "o/r", "head_sha": "a" * 40}
    _record(
        new_event("task_unblocked", "test", {"ref": "mh:i-1"}, run_id=run, task_id=task),
        new_event("pull_request_merged", "test", merged, run_id=run, task_id=task, schema_version=2),
        new_event("goal_changed", "test", {"goal_id": goal}, run_id=run, tags={"goal_id": goal}),
        new_event("goal_met", "test", {"goal_id": goal}, run_id=run, tags={"goal_id": goal}),
    )
    told = {line["event_type"]: line["win"] for line in _changed(run, ana)}
    assert told["pull_request_merged"] is True and told["goal_met"] is True
    assert not any(win for name, win in told.items() if name not in WINS)
    assert "goal_changed" in told


def test_a_merged_change_is_a_win_only_once_its_deploy_job_passed():
    """The checks after a merge say whether the change is live. Those of a repo with no deploy job say nothing of it,
    and a deploy that failed is no win."""
    ana, run = _user("ana"), f"run-{uuid.uuid4().hex[:8]}"
    _, task = _goal_with_a_task(ana)
    checks = {"merge_sha": "a" * 40, "state": "passed", "failed": [], "round": 1}
    for said in ({}, {"deploy_check": "deploy", "live": False}, {"deploy_check": "deploy", "live": True}):
        _record(new_event("merge_checks", "test", {**checks, **said}, run_id=run, task_id=task, schema_version=2))
    told = _changed(run, ana)
    assert [line["win"] for line in told] == [False, False, True]
    assert all(set(line) == LINE for line in told), "what made it a win is not sent"
    assert _changed(run, _user("bo")) == [], "another person's logo does not play at it"


def test_a_change_to_a_persons_own_account_reaches_that_person():
    ana, run = _user("ana"), f"run-{uuid.uuid4().hex[:8]}"
    _record(new_event("github_disconnected", "test", {}, run_id=run, actor=ana))
    assert [(line["event_type"], line["changes"]) for line in _changed(run, ana)] == [
        ("github_disconnected", ["account", "needs"])
    ]
    assert _changed(run, _user("bo")) == [], "another person's account is not theirs"
    assert _read(run, ana) == [], "the event itself is still no console user's to read"


def test_a_change_every_console_shows_reaches_every_user_and_tells_them_nothing_else():
    bo, run = _user("bo"), f"run-{uuid.uuid4().hex[:8]}"
    saved = {"kind": "limits", "version": 7, "origin": "console", "note": "the admin's own words"}
    _record(new_event("config_changed", "test", saved, run_id=run, actor=_user("admin")))
    told = _changed(run, bo)
    assert [(line["event_type"], line["changes"]) for line in told] == [("config_changed", ["config"])]
    assert set(told[0]) == LINE and "the admin's own words" not in str(told)
    assert _read(run, bo) == [], "the event, with its note, is an admin's alone"
    assert [e["payload"]["note"] for e in _read(run, _user("root"), admin=True)] == ["the admin's own words"]


def test_a_catalog_change_refreshes_every_console_but_only_admins_hear_the_model_notice() -> None:
    run = f"run-{uuid.uuid4().hex[:8]}"
    catalog = {"service_version": "3.3", "library_version": "4.22", "from_service_version": None}
    notice = {
        "model": "engine:old",
        "standing": "deprecated",
        "was": None,
        "sunset_date": None,
        "replacement": None,
        "used_by": ["Plan a goal"],
    }
    _record(
        new_event("model_catalog_changed", "planner", catalog, run_id=run),
        new_event("model_standing_changed", "planner", notice, run_id=run),
    )
    ana, admin = _user("ana"), _user("root")
    [change] = _changed(run, ana)
    assert set(change) == LINE
    assert (change["event_type"], change["changes"]) == ("model_catalog_changed", ["config", "needs"])
    assert _read(run, ana) == []
    assert [e["changes"] for e in _changed(run, admin, admin=True)] == [["config", "needs"], ["needs"]]
    assert [e["payload"] for e in _read(run, admin, admin=True)] == [catalog, notice]


def test_what_only_a_sysadmin_sees_is_told_to_a_sysadmin_alone():
    run = f"run-{uuid.uuid4().hex[:8]}"
    moved = {"signature": "meta_harness.planner:abc", "state": "filed", "from": "fixing", "reason": "x"}
    _record(new_event("health_problem_changed", "test", moved, run_id=run))
    assert [line["changes"] for line in _changed(run, _user("root"), admin=True)] == [["health", "needs"]]
    assert _changed(run, _user("ana")) == []


def test_a_first_sign_in_is_told_to_a_sysadmin_alone_and_not_to_the_new_user():
    """The edge reports the sign-in, and the planner records it (planner/users.py). Every sysadmin's console hears of
    it and reads it; the new user, and any other user, hears and reads nothing of it."""
    pat, run = _user("pat"), f"run-{uuid.uuid4().hex[:8]}"
    _record(new_event("user_first_sign_in", "test", {"email": pat, "first_name": "Pat"}, run_id=run, actor="edge"))
    assert [line["changes"] for line in _changed(run, _user("root"), admin=True)] == [["users", "needs"]]
    assert [e["payload"]["email"] for e in _read(run, _user("root"), admin=True)] == [pat]
    for user in (pat, _user("ana")):
        assert _changed(run, user) == [] and _read(run, user) == []


def test_a_task_stopped_in_a_users_goal_is_told_to_every_sysadmin_as_it_happens_and_to_no_user():
    """The Task Manager records it (supervisor/stops.py) naming the goal and its owner where the event service looks
    for neither, so a sysadmin's open console hears of it. The owner hears of the task's own standing."""
    ana, run = _user("ana"), f"run-{uuid.uuid4().hex[:8]}"
    goal, task = _goal_with_a_task(ana)
    stopped = {
        "task": task,
        "title": "Fix it",
        "goal": goal,
        "goal_owner": ana,
        "cause": "failed",
        "reason": "It failed.",
    }
    _record(new_event("task_stopped", "test", stopped, run_id=run, actor="supervisor"))
    assert [line["changes"] for line in _changed(run, _user("root"), admin=True)] == [["needs"]]
    assert _changed(run, ana) == [] and _changed(run, _user("bo")) == []


def test_a_notice_coming_due_is_told_to_its_person_alone():
    """A notice names its person as owner (planner/notices.py), so their console alone reads its notices again: no
    other user's, and no sysadmin's."""
    ana, run = _user("ana"), f"run-{uuid.uuid4().hex[:8]}"
    due = {"owner": ana, "kind": "first_merge", "key": "first_merge"}
    _record(new_event("user_notice_due", "test", due, run_id=run, actor="planner"))
    assert [line["changes"] for line in _changed(run, ana)] == [["notices"]]
    assert _changed(run, _user("bo")) == []
    assert _changed(run, _user("root"), admin=True) == []
