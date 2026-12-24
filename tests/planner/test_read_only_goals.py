"""Goals a role may read but not change (docs/technical-design.md, "Users"; access_levels.py).

A Muxxy dev reads the goals Muxxy runs on itself and the goals the devs share on Muxxy's own repo, and an admin reads
the devs' goals there and approves their changes. Every write a reader sends is refused with who can make it, and a
person who may not read a goal still finds no such goal.
"""

import urllib.parse
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners, work
from meta_harness.planner import goals as making
from meta_harness.planner import muxxy_devs, store
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _no_title, _number, migrated, registry  # noqa: F401
import goal_rows
from read_only import NAMES, READ_ONLY, SYSADMIN_DOES_IT, example, person, url

pytestmark = pytest.mark.db

# The writes with a check of their own, besides the change load: Stop, and the cancel of a goal's tasks on Muxxy's own
# repo, which a sysadmin makes to a goal they may not change (access_levels.STOPPERS, owners.may_stop). A Muxxy dev
# gets 403 from each in its own words. tests/planner/test_sysadmin_stop.py and test_cancel_tasks.py hold the rest. A look
# at a task's issue before it starts is one that only Muxxy's own services ask for (planner/refresh.py).
OWN_CHECK = {
    ("POST", "/v1/goals/{goal_id}/stop"),
    ("POST", "/v1/goals/{goal_id}/cancel-tasks"),
    ("POST", "/v1/refresh/{task_id}"),
}


def _as(user: str, role: str = "user") -> dict:
    """The headers the edge sends for a signed-in console user, with their role."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


@pytest.fixture
def tracker():
    return FakeTracker()


@pytest.fixture
def tasks():
    return FakeTasks()


@pytest.fixture
def console(tracker, tasks):
    app = create_app(
        Events(), tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client


def _system_goal(tracker: FakeTracker) -> tuple[dict, str]:
    """A goal Muxxy runs on itself, holding one issue. Returns the goal and the issue's ref."""
    ref = tracker.add(REPO, _number(), labels=[])
    new = store.NewGoal(
        statement=f"Fix what System health found ({uuid.uuid4().hex[:6]})", repos=[REPO], label=None, start=False,
        audience=owners.SYSADMIN, owner=owners.SYSTEM,
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        goal, _ = making.make(conn, owners.SYSTEM, new, [(ref, REPO)])
    return goal, ref


def _task_of(tasks: FakeTasks, goal_id: str, ref: str, status: str = "ready") -> dict:
    """A task of the goal with a pull request, as the Task API answers it."""
    task = tasks.create(
        external_ref=ref, repo=REPO, goal_id=goal_id, title="Fix it", task_type="bug", description="Do it."
    )
    task.update(status=status, pr_url=f"https://github.com/{REPO}/pull/{_number() % 10_000}")
    return task


def test_a_muxxy_dev_reads_a_system_goal_and_changes_nothing_of_it(console, tracker):
    goal, _ = _system_goal(tracker)
    dev, user = person("muxxy_dev"), person("user")

    page = console.get(f"/v1/goals/{goal['id']}", headers=_as(dev, "muxxy_dev"))
    assert page.status_code == 200, page.text
    assert page.json()["access"] == "read"
    assert page.json()["moves"] == [], "a reader is offered no move"
    assert goal["id"] in [
        g["id"] for g in console.get("/v1/goals?limit=1000", headers=_as(dev, "muxxy_dev")).json()["goals"]
    ]
    assert console.get(f"/v1/goals/{goal['id']}", headers=_as(user)).status_code == 404
    # Where its money went, as its tasks spent it, is the goal's to read too.
    assert console.get(f"/v1/goals/{goal['id']}/spend", headers=_as(dev, "muxxy_dev")).status_code == 200
    assert console.get(f"/v1/goals/{goal['id']}/spend", headers=_as(user)).status_code == 404

    refused = console.patch(f"/v1/goals/{goal['id']}", json={"max_usd": 1}, headers=_as(dev, "muxxy_dev"))
    assert refused.status_code == 403
    assert refused.json()["detail"] == f"{READ_ONLY} change it. {SYSADMIN_DOES_IT}"
    # A sysadmin still changes it, and is told it is theirs to change.
    admin = person("admin")
    assert console.get(f"/v1/goals/{goal['id']}", headers=_as(admin, "admin")).json()["access"] == "change"


def test_a_muxxy_dev_reads_a_system_goals_rows_under_the_row_rules_and_a_user_reads_none(tracker):
    goal, _ = _system_goal(tracker)
    dev, user = person("muxxy_dev"), person("user")
    task = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, 'A task', "
            "'Do it.', '[]', 'queued')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", REPO, goal["id"]),
        )
        conn.execute(
            "INSERT INTO costs.daily_cost (day, source, item, goal_id, operator, usd) VALUES "
            "(current_date, 'model', %s, %s, %s, 1.25)",
            (uuid.uuid4().hex, goal["id"], owners.SYSTEM),
        )

    def counts(who: str, role: str) -> tuple[int, ...]:
        with db.session(work.Work.from_request(who, role), autocommit=True) as conn:
            return tuple(
                conn.execute(f"SELECT count(*) FROM {table} WHERE goal_id = %s", (goal["id"],)).fetchone()[0]
                for table in ("tasks.task", "costs.daily_cost", "planner.issue_link")
            ) + (conn.execute("SELECT count(*) FROM planner.goal WHERE id = %s", (goal["id"],)).fetchone()[0],)

    assert counts(dev, "muxxy_dev") == (1, 1, 1, 1)
    assert counts(user, "user") == (0, 0, 0, 0)


def test_a_muxxy_dev_reads_another_devs_goal_on_muxxys_repo_and_an_admin_approves_it(console, tasks, monkeypatch):
    """The goals the devs share: on Muxxy's own repo, owned by another Muxxy dev. A dev reads it, untrusted, and an
    admin reads it and may approve its merge, and changes nothing else of it."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO.lower())
    owner, dev, admin, user = person("muxxy_dev"), person("muxxy_dev"), person("admin"), person("user")
    with db.connect(autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owner, repos=[REPO], label=None)

    shown = console.get(f"/v1/goals/{goal_id}", headers=_as(dev, "muxxy_dev"))
    assert shown.status_code == 200, shown.text
    assert shown.json()["access"] == "read", "a Muxxy dev approves only once trusted, and no one is yet"
    assert console.get(f"/v1/goals/{goal_id}", headers=_as(user)).status_code == 404
    assert shown.json()["moves"] == [], "a reader is offered no move"
    as_admin = console.get(f"/v1/goals/{goal_id}", headers=_as(admin, "admin"))
    assert as_admin.status_code == 200 and as_admin.json()["access"] == "approve"
    assert as_admin.json()["moves"] == ["stop", "cancel_tasks"], "a sysadmin stops a running goal they may not change"
    assert console.get(f"/v1/goals/{goal_id}", headers=_as(owner, "muxxy_dev")).json()["access"] == "change"

    refused = console.post(f"/v1/goals/{goal_id}/pause", headers=_as(admin, "admin"))
    assert refused.status_code == 403
    assert refused.json()["detail"] == f"{READ_ONLY} change it. Only its owner, {owner}, can do that. Ask them."
    # The same goal on another repo is none of a dev's. A sysadmin reads it on its own page, as every user's goal, and
    # a change of it finds no such goal (access_levels.WHILE_READING).
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "acme/another")
    assert console.get(f"/v1/goals/{goal_id}", headers=_as(dev, "muxxy_dev")).status_code == 404
    as_admin = console.get(f"/v1/goals/{goal_id}", headers=_as(admin, "admin"))
    assert as_admin.status_code == 200 and as_admin.json()["access"] == "read"
    assert console.post(f"/v1/goals/{goal_id}/pause", headers=_as(admin, "admin")).status_code == 404


def test_a_sysadmin_stops_a_goal_the_devs_share_and_a_dev_reading_it_cannot(console, monkeypatch):
    """A sysadmin must be able to halt any user's work: they stop a goal the devs share, which they may approve and
    not change (owners.may_stop). A dev who reads it gets 403, and the goal runs on until the sysadmin stops it."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO.lower())
    owner, dev, admin = person("muxxy_dev"), person("muxxy_dev"), person("admin")
    with db.connect(autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owner, repos=[REPO], label=None)
    reason = {"reason": "It works on the wrong branch."}

    assert console.post(f"/v1/goals/{goal_id}/stop", json=reason, headers=_as(dev, "muxxy_dev")).status_code == 403
    with db.connect(autocommit=True) as conn:
        assert store.get(conn, goal_id)["status"] == "active"
    stopped = console.post(f"/v1/goals/{goal_id}/stop", json=reason, headers=_as(admin, "admin"))
    assert stopped.status_code == 200, stopped.text
    with db.connect(autocommit=True) as conn:
        assert store.get(conn, goal_id)["status"] == "paused"
    assert console.get(f"/v1/goals/{goal_id}", headers=_as(admin, "admin")).json()["moves"] == ["cancel_tasks"], (
        "stopped once"
    )


def _spend_keys(value: Any, at: str = "") -> list[str]:
    """Every field of an answer that carries spend (owners.SPEND_FIELD), by where it is."""
    if isinstance(value, dict):
        return [
            found
            for key, item in value.items()
            for found in ([f"{at}{key}"] if owners.SPEND_FIELD.search(str(key)) else [])
            + _spend_keys(item, f"{at}{key}.")
        ]
    if isinstance(value, list):
        return [found for index, item in enumerate(value) for found in _spend_keys(item, f"{at}{index}.")]
    return []


def _team_goal(tasks: FakeTasks, owner: str) -> str:
    """A goal on Muxxy's own repo that a Muxxy dev owns, with a budget, what it spent, a task and a day's cost."""
    with db.connect(autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owner, repos=[REPO], label=None, max_usd=10, spent_usd=3.5)
        conn.execute(
            "INSERT INTO costs.daily_cost (day, source, item, goal_id, operator, usd) VALUES "
            "(current_date, 'model', %s, %s, %s, 1.25)",
            (uuid.uuid4().hex, goal_id, owner),
        )
    _task_of(tasks, goal_id, f"github:{REPO}#{_number()}")
    return goal_id


def test_a_team_goals_spend_stays_its_owners_on_every_read(console, tasks, monkeypatch):
    """Spend stays the owner's on a goal the Muxxy devs share: another dev reads the goal, and no answer about it
    carries what it spent or may spend. Its owner sees all of it, and so does a sysadmin, who sees what every goal
    they read spent (access_levels.SPEND_HIDDEN)."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO.lower())
    owner, dev, admin = person("muxxy_dev"), person("muxxy_dev"), person("admin")
    goal_id = _team_goal(tasks, owner)

    mine = console.get(f"/v1/goals/{goal_id}", headers=_as(owner, "muxxy_dev")).json()
    assert {"spent_usd", "max_usd", "cost_usd", "budget_state"} <= set(mine)
    assert console.get(f"/v1/goals/{goal_id}/spend", headers=_as(owner, "muxxy_dev")).status_code == 200
    gets = [
        path for path, methods in console.app.openapi()["paths"].items() if "get" in methods and "{goal_id}" in path
    ]
    given = {"{goal_id}": goal_id, "{version}": "1"}
    for reader, role in ((dev, "muxxy_dev"),):
        shown = console.get(f"/v1/goals/{goal_id}", headers=_as(reader, role))
        assert shown.status_code == 200 and _spend_keys(shown.json()) == []
        listed = console.get("/v1/goals?limit=1000", headers=_as(reader, role)).json()["goals"]
        assert [_spend_keys(g) for g in listed if g["id"] == goal_id] == [[]]
        refused = console.get(f"/v1/goals/{goal_id}/spend", headers=_as(reader, role))
        assert refused.status_code == 403
        assert refused.json()["detail"] == f"Only the goal's owner sees what it spent. Ask its owner, {owner}."
        # No read that names the goal carries its spend (owners.spend_shown).
        carried = {}
        for path in gets:
            answer = console.get(url(path, given), headers=_as(reader, role))
            if answer.status_code == 200 and (found := _spend_keys(answer.json())):
                carried[path] = found
        assert carried == {}
    as_admin = console.get(f"/v1/goals/{goal_id}", headers=_as(admin, "admin")).json()
    assert {"spent_usd", "max_usd", "cost_usd", "budget_state"} <= set(as_admin)
    assert console.get(f"/v1/goals/{goal_id}/spend", headers=_as(admin, "admin")).status_code == 200

    def costs(who: str, role: str) -> int:
        with db.session(work.Work.from_request(who, role), autocommit=True) as conn:
            return conn.execute("SELECT count(*) FROM costs.daily_cost WHERE goal_id = %s", (goal_id,)).fetchone()[0]

    assert (costs(owner, "muxxy_dev"), costs(dev, "muxxy_dev"), costs(admin, "admin")) == (1, 0, 1)


def test_a_list_of_goals_the_devs_share_is_judged_in_one_read(monkeypatch):
    """owners.give reads whether each goal is the team's for the whole list at once, however many goals it holds, and
    whether the Muxxy dev asking is trusted once."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO.lower())
    devs = [person("muxxy_dev") for _ in range(4)]
    stranger = person("user")
    rows = [
        {"id": f"g-{n}", "owner": who, "created_by": who, "repos": [REPO]} for n, who in enumerate([*devs, stranger])
    ]
    opened = []
    real = db.session

    def counted(*args: Any, **kwargs: Any) -> Any:
        opened.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "session", counted)
    with work.Work.as_user(person("muxxy_dev"), "muxxy_dev").run():
        hidden = owners.give(rows)
    assert len(opened) == 2
    assert [row["access"] for row in rows] == ["read"] * 4 + ["none"]
    assert hidden == {f"g-{n}" for n in range(4)}
    opened.clear()
    with work.Work.as_user(person("admin"), "admin").run():
        assert not owners.give(rows), "a sysadmin sees what every goal they read spent"
    assert len(opened) == 1 and [row["access"] for row in rows] == ["approve"] * 4 + ["none"]


def test_a_muxxy_dev_sees_a_system_goals_spend(console, tracker):
    goal, _ = _system_goal(tracker)
    shown = console.get(f"/v1/goals/{goal['id']}", headers=_as(person("muxxy_dev"), "muxxy_dev")).json()
    assert {"spent_usd", "max_usd", "cost_usd", "budget_state"} <= set(shown)


def test_a_user_made_a_muxxy_dev_reads_the_system_goals_on_their_next_request(console, tracker):
    goal, _ = _system_goal(tracker)
    someone = person("user")
    assert console.get(f"/v1/goals/{goal['id']}", headers=_as(someone)).status_code == 404
    listed = console.get("/v1/goals?limit=1000", headers=_as(someone)).json()["goals"]
    assert goal["id"] not in [g["id"] for g in listed]
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.console_user SET muxxy_dev = true WHERE email = %s", (someone,))
    # The edge sends the role it read for them (edge/directory.py), and nothing kept for them as a user is served.
    assert console.get(f"/v1/goals/{goal['id']}", headers=_as(someone, "muxxy_dev")).status_code == 200
    listed = console.get("/v1/goals?limit=1000", headers=_as(someone, "muxxy_dev")).json()["goals"]
    assert goal["id"] in [g["id"] for g in listed]


def test_a_system_goals_needs_never_reach_a_muxxy_dev(console, tracker, tasks):
    goal, ref = _system_goal(tracker)
    task = _task_of(tasks, goal["id"], ref)
    admin, dev = person("admin"), person("muxxy_dev")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'active', plan_approved_at = now() WHERE id = %s", (goal["id"],))
        conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task["id"], ref))
    theirs = console.get("/v1/needs", headers=_as(admin, "admin")).json()["needs"]
    assert [n for n in theirs if n.get("goal_id") == goal["id"]], "the sysadmin is asked to merge it"
    mine = console.get("/v1/needs", headers=_as(dev, "muxxy_dev")).json()
    assert [n for n in mine["needs"] if n.get("goal_id") == goal["id"]] == []
    assert [n for n in mine["waiting"] if n.get("goal_id") == goal["id"]] == []


# --- Every write route that names a goal, a task or an issue refuses a reader ---------------------------------------


def write_routes(app: Any) -> list[tuple[str, str, Any]]:
    """Every route of the app whose method is not GET and whose path names a goal, a task or an issue, with the
    smallest body its model takes: (method, path as the OpenAPI answer spells it, body or None)."""
    spec = app.openapi()
    parts = spec.get("components", {}).get("schemas", {})
    found = []
    for path, methods in sorted(spec["paths"].items()):
        if not any(name in path for name in NAMES):
            continue
        for method, operation in sorted(methods.items()):
            if method.upper() in ("GET", "HEAD", "OPTIONS"):
                continue
            content = (operation.get("requestBody") or {}).get("content", {}).get("application/json")
            body = example(content["schema"], parts) if content else None
            found.append((method.upper(), path, body))
    return found


def test_every_planner_write_that_names_a_goal_task_or_issue_refuses_a_muxxy_dev_reading_a_system_goal(
    console, tracker, tasks
):
    """A route added without its change check fails here: a Muxxy dev reads a goal Muxxy runs on itself, and every
    write naming it, its task or its issue answers 403 with who can make the change."""
    goal, ref = _system_goal(tracker)
    task = _task_of(tasks, goal["id"], ref)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.filing (key, repo, goal_id, ref, filed_at) VALUES (%s, %s, %s, %s, now())",
            (f"follow-ups:{uuid.uuid4().hex}", REPO, goal["id"], ref),
        )
    given = {
        "{goal_id}": goal["id"],
        "{id}": goal["id"],
        "{task_id}": task["id"],
        "{ref}": urllib.parse.quote(ref, safe=":/"),
    }
    dev = _as(person("muxxy_dev"), "muxxy_dev")
    routes = write_routes(console.app)
    assert len(routes) >= 50, "every write route is enumerated, from every module"
    wrong = []
    for method, path, body in routes:
        answer = console.request(method, url(path, given), json=body, headers=dev)
        detail = str(
            (answer.json() if answer.headers.get("content-type", "").startswith("application/json") else {}).get(
                "detail"
            )
        )
        said_why = (method, path) in OWN_CHECK or (READ_ONLY in detail and SYSADMIN_DOES_IT in detail)
        if answer.status_code != 403 or not said_why:
            wrong.append(f"{method} {path}: {answer.status_code} {answer.text[:200]}")
    assert wrong == [], "\n".join(wrong)
    # Nothing changed: the goal and its task are as they were.
    with db.connect(autocommit=True) as conn:
        assert store.get(conn, goal["id"])["status"] == goal["status"]
    assert tasks.tasks[task["id"]]["status"] == "ready" and tasks.messages == []


def test_every_planner_read_that_names_a_goal_answers_a_muxxy_dev_reading_a_system_goal(console, tracker, tasks):
    """A read never asks for change: no GET that names a goal the dev reads answers 403."""
    goal, ref = _system_goal(tracker)
    task = _task_of(tasks, goal["id"], ref)
    given = {"{goal_id}": goal["id"], "{id}": goal["id"], "{task_id}": task["id"], "{ref}": ref}
    dev = _as(person("muxxy_dev"), "muxxy_dev")
    spec = console.app.openapi()
    refused = []
    for path, methods in sorted(spec["paths"].items()):
        if "get" in methods and "{goal_id}" in path:
            answer = console.get(url(path, given), headers=dev)
            if answer.status_code == 403:
                refused.append(f"GET {path}: {answer.text[:200]}")
    assert refused == [], "\n".join(refused)
