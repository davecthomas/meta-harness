"""A console user sees and acts on only the tasks of their own goals (docs/technical-design.md, "Users", owners.py)."""

import re
import uuid

import pytest

from meta_harness import db, owners
from meta_harness.supervisor import standing
from meta_harness.supervisor.rules import Decision

from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
from meta_harness import work
import goal_rows

pytestmark = pytest.mark.db


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _for(user: str) -> dict:
    """The headers the edge sends for a signed-in console user: who they are and their role."""
    return {**_as(SERVICE_KEY), "X-MH-Actor": user, "X-MH-Role": "user"}


def _goal_of(owner: str) -> str:
    goal_id = "g-" + uuid.uuid4().hex[:12]
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, owner, goal_id=goal_id)
    return goal_id


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _made(api, owner: str, **fields) -> dict:  # noqa: F811
    made = api.post("/v1/tasks", json=_task(goal_id=_goal_of(owner), **fields), headers=_as(SERVICE_KEY))
    assert made.status_code in (200, 201), made.text
    return made.json()


def test_a_user_reads_the_tasks_of_their_own_goal_and_another_user_reads_no_such_task(api):  # noqa: F811
    ana, bo = _user("ana"), _user("bo")
    task = _made(api, ana)

    assert api.get(f"/v1/tasks/{task['id']}", headers=_for(ana)).status_code == 200
    other = api.get(f"/v1/tasks/{task['id']}", headers=_for(bo))
    assert other.status_code == 404 and other.json()["detail"] == "no such task"

    assert task["id"] in [t["id"] for t in api.get("/v1/tasks?limit=200", headers=_for(ana)).json()["tasks"]]
    theirs = api.get("/v1/tasks?limit=200", headers=_for(bo)).json()
    assert theirs["tasks"] == [] and theirs["total"] == 0


def test_a_task_with_no_goal_is_no_console_users_and_a_services_own_call_reads_every_task(api):  # noqa: F811
    loose = api.post("/v1/tasks", json=_task(), headers=_as(SERVICE_KEY)).json()

    assert api.get(f"/v1/tasks/{loose['id']}", headers=_for(_user("ana"))).status_code == 404
    assert api.get(f"/v1/tasks/{loose['id']}", headers=_as(SERVICE_KEY)).status_code == 200


def test_no_route_of_the_task_service_shows_or_changes_another_users_task(api):  # noqa: F811
    """Every route, asked by another user: one that names the task answers as if it did not exist, and none
    answers with the task's id or its words. A new route that reads a task some other way fails here."""
    ana, bo = _user("ana"), _user("bo")
    word = f"walrus{uuid.uuid4().hex[:8]}"
    task = _made(api, ana, title=f"Count every {word}")
    leaked: list[str] = []
    for route in api.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1/"):
            continue
        url = re.sub(r"\{[^}]+\}", "1", path.replace("{task_id}", task["id"]))
        for method in sorted(getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}):
            body = None if method in ("GET", "DELETE") else {}
            answer = api.request(method, url, json=body, headers=_for(bo))
            if task["id"] in answer.text or word in answer.text:
                leaked.append(f"{method} {path} answered with the task")
            elif "{task_id}" in path and answer.status_code < 400:
                leaked.append(f"{method} {path} answered {answer.status_code} for a task that is not the user's")
    assert leaked == [], "\n".join(leaked)
    assert api.get(f"/v1/tasks/{task['id']}", headers=_for(ana)).json()["status"] == task["status"], "untouched"


def test_performance_adds_up_only_the_runs_of_the_users_own_tasks(api, events):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    ana, bo = _user("ana"), _user("bo")
    task = _made(api, ana)
    now = datetime.now(UTC)
    for kind, payload, hours_ago in (
        ("run_prompt", {"run_id": "r1", "kind": "task"}, 2),
        ("attempt_finished", {"tier": "standard", "spent_usd": "1.50"}, 1),
    ):
        events.emit(
            kind,
            payload,
            task_id=task["id"],
            run_id="r1",
            position=hours_ago,
            time_utc=(now - timedelta(hours=hours_ago)).isoformat(),
        )

    hers = api.get("/v1/performance?days=1", headers=_for(ana)).json()
    his = api.get("/v1/performance?days=1", headers=_for(bo)).json()

    assert hers["tasks"] == 1 and his["tasks"] == 0
    # The first record is each user's own too: the Performance page's Records start note shows it to them.
    assert hers["first_record"] == (now - timedelta(hours=2)).date().isoformat() and his["first_record"] is None
    assert api.get("/v1/performance?days=1", headers=_as(SERVICE_KEY)).json()["tasks"] >= 1


def test_the_performance_rates_are_of_the_users_own_tasks_only(api, events):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    ana, bo = _user("ana"), _user("bo")
    today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    for n, (days_ago, usd) in enumerate(((3, "2.00"), (1, "4.00")), 1):
        task, ended = _made(api, ana), today - timedelta(days=days_ago)
        for step, (kind, payload, at) in enumerate(
            (
                ("run_prompt", {"run_id": f"r{n}", "kind": "task"}, ended - timedelta(hours=1)),
                ("attempt_finished", {"tier": "standard", "spent_usd": usd}, ended),
            )
        ):
            at_utc = at.isoformat()
            events.emit(kind, payload, task_id=task["id"], run_id=f"r{n}", position=2 * n + step, time_utc=at_utc)
    span = f"from={(today - timedelta(days=6)).date().isoformat()}&to={today.date().isoformat()}"

    hers = api.get(f"/v1/performance?{span}", headers=_for(ana)).json()["rates"]
    his = api.get(f"/v1/performance?{span}", headers=_for(bo)).json()["rates"]

    # $2 three days ago and $4 yesterday: rising $1 a day for her, and no trend for him, who has no tasks.
    assert hers["cost_per_task"] == 1.0
    assert set(his.values()) == {None}


def test_a_service_calling_for_a_user_gets_that_users_tasks_only(api):  # noqa: F811
    """The planner calls the task service inside a user's request: search, activity, a pull request's routes.
    It names the user it calls for, and the answer is theirs alone. With no name it read every user's."""
    ana, bo = _user("ana"), _user("bo")
    task = _made(api, ana, title=f"Zebra {uuid.uuid4().hex[:8]}")
    for_bo = {**_as(SERVICE_KEY), owners.FOR_USER: bo}
    for_ana = {**_as(SERVICE_KEY), owners.FOR_USER: ana}

    assert api.get(f"/v1/tasks/{task['id']}", headers=for_bo).status_code == 404
    assert api.get(f"/v1/tasks/{task['id']}", headers=for_ana).status_code == 200
    assert api.get("/v1/tasks?limit=200", headers=for_bo).json()["tasks"] == []
    # A service's own work names nobody, and still reads every task.
    assert api.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY)).status_code == 200
    # Calling for a user is not being the edge: a call only a service makes is still the service's.
    assert api.get("/v1/tasks/unnamed", headers=for_ana).status_code != 403


def test_the_clients_carry_the_asking_user_and_nothing_for_a_services_own_work(monkeypatch):
    import httpx

    from meta_harness import remote

    from meta_harness.events.client import EventClient
    from meta_harness.tasks.client import TaskClient

    seen: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append({k: v for k, v in request.headers.items() if k.startswith("x-mh-")})
        return httpx.Response(200, json={"events": [], "id": "t-1"})

    tasks = TaskClient(base_url="http://tasks.test", api_key="k")
    tasks.http = remote.SyncRemote(
        "tasks", httpx.Client(base_url="http://tasks.test", transport=httpx.MockTransport(answer))
    )
    reader = EventClient(base_url="http://events.test")
    reader.http = remote.SyncRemote(
        "events", httpx.Client(base_url="http://events.test", transport=httpx.MockTransport(answer))
    )

    tasks.get("t-1")
    reader.read(0, 1)
    with work.current().seen_by("Bo@Example.com").run():
        tasks.get("t-1")
        reader.read(0, 1)
    with work.current().seen_by("root@example.com", "admin").run():
        tasks.get("t-1")
    with work.current().seen_by("dev@example.com", "muxxy_dev").run():
        tasks.get("t-1")

    assert seen == [
        {},
        {},
        {"x-mh-for": "bo@example.com"},
        {"x-mh-for": "bo@example.com"},
        # The admin flag goes beside the role while a deploy runs code from before the role.
        {"x-mh-for": "root@example.com", "x-mh-for-admin": "1"},
        {"x-mh-for": "dev@example.com", "x-mh-for-role": "muxxy_dev"},
    ]


def test_the_edges_word_comes_before_a_services_and_an_admin_is_one_only_when_said():
    work.Work.from_request("ana@example.com", "user", "bo@example.com", "1").begin()
    assert (owners.asking(), owners.asking_admin()) == ("ana@example.com", False)
    work.Work.from_request(None, None, "bo@example.com", "1").begin()
    assert (owners.asking(), owners.asking_admin()) == ("bo@example.com", True)
    work.Work.from_request(None, None, None, "1").begin()
    assert (owners.asking(), owners.asking_admin()) == (None, False), "nobody named: no admin either"
    # A service that calls for a user names that user as the actor too: the user it calls for decides, with
    # their admin flag, which the actor alone lost.
    work.Work.from_request("bo@example.com", None, "bo@example.com", "1").begin()
    assert (owners.asking(), owners.asking_admin()) == ("bo@example.com", True)
    work.Work.from_request("supervisor", None, "bo@example.com", None).begin()
    assert owners.asking() == "bo@example.com", "a service's name never widens what its user reads"
    work.Work.from_request("supervisor", "user", None, None).begin()
    assert owners.asking() == "supervisor", "with a role it came from the edge, and is a console user"


def test_the_task_managers_own_calls_reach_any_users_task(api):  # noqa: F811
    """On 2026-12-05 the Task Manager's raise of a held task's limit answered 404 twelve times in six hours.
    It names itself `supervisor`, and any actor was read as a console user, who owned no goal."""
    task = _made(api, _user("ana"))
    own = {**_as(SERVICE_KEY), "X-MH-Actor": "supervisor"}

    assert api.get(f"/v1/tasks/{task['id']}", headers=own).status_code == 200
    raised = api.post(f"/v1/tasks/{task['id']}/budget", json={"action": "raise", "max_usd": "9"}, headers=own)
    assert raised.status_code == 409, "it found the task, which is not held for budget"
    ended = api.post(f"/v1/tasks/{task['id']}/budget", json={"action": "end"}, headers=own)
    assert ended.status_code == 409
    assert api.post(f"/v1/tasks/{task['id']}/cancel", json={"reason": "its goal ended"}, headers=own).status_code < 300


def test_an_actor_with_no_role_that_is_no_service_is_held_to_their_own_goals(api):  # noqa: F811
    ana, bo = _user("ana"), _user("bo")
    task = _made(api, ana)

    assert api.get(f"/v1/tasks/{task['id']}", headers={**_as(SERVICE_KEY), "X-MH-Actor": bo}).status_code == 404
    named = {**_as(SERVICE_KEY), "X-MH-Actor": "supervisor", owners.FOR_USER: bo}
    assert api.get(f"/v1/tasks/{task['id']}", headers=named).status_code == 404
    as_user = {**_as(SERVICE_KEY), "X-MH-Actor": "supervisor", "X-MH-Role": "user"}
    assert api.get(f"/v1/tasks/{task['id']}", headers=as_user).status_code == 404


@pytest.mark.parametrize("move", ["merge", "retry", "restart"])
def test_a_service_under_its_own_name_makes_no_move_that_is_a_persons(api, move):  # noqa: F811
    """A person's retry, start over and merge begin a new count of what the task spent, and a person's merge
    approves a held change. The Task Manager has /drive for its own."""
    task = _made(api, _user("ana"))
    own = {**_as(SERVICE_KEY), "X-MH-Actor": "supervisor"}

    refused = api.post(f"/v1/tasks/{task['id']}/{move}", headers=own)
    assert refused.status_code == 403 and "/drive" in refused.json()["detail"]


def test_a_sysadmin_lists_their_own_tasks_and_reads_another_users_task_with_nothing_to_change(api):  # noqa: F811
    """A sysadmin's Tasks page holds their own work, a goal's Work tab and a task's page read any user's
    (inbound.reads_every_goal), and each task says whether its reader may change it (`mine`)."""
    ana, root = _user("ana"), _user("root")
    hers, mine = _made(api, ana), _made(api, root)
    sysadmin = {**_as(SERVICE_KEY), "X-MH-Actor": root, "X-MH-Role": "admin"}
    with db.connect(autocommit=True) as conn:
        # The Task Manager's record of her task, which serves a person its moves (moves.served).
        standing.save(
            conn, hers["id"], Decision("supervisor", "budget_hold_raise", "it may be raised", action="raise_limit")
        )

    listed = [t["id"] for t in api.get("/v1/tasks?limit=1000", headers=sysadmin).json()["tasks"]]
    assert mine["id"] in listed and hers["id"] not in listed, "the Tasks page: their own work"
    of_goal = api.get(f"/v1/tasks?goal_id={hers['goal_id']}", headers=sysadmin).json()["tasks"]
    assert [t["id"] for t in of_goal] == [hers["id"]], "her goal's Work tab"
    assert [t["mine"] for t in of_goal] == [False]

    read = api.get(f"/v1/tasks/{hers['id']}", headers=sysadmin)
    assert read.status_code == 200 and read.json()["mine"] is False, "her task's page, with no control"
    assert read.json()["standing"]["moves"] == [], "no move: no button"
    own = api.get(f"/v1/tasks/{hers['id']}", headers=_for(ana)).json()
    assert own["mine"] is True and "cancel" in own["standing"]["moves"], "her own page: every move"
    assert api.get(f"/v1/tasks/{mine['id']}", headers=sysadmin).json()["mine"] is True
    assert api.post(f"/v1/tasks/{hers['id']}/cancel", json={}, headers=sysadmin).status_code == 404
    assert api.get(f"/v1/tasks/{hers['id']}", headers=_for(ana)).json()["status"] == hers["status"]
