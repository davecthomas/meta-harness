"""The servers on the Scale and cost page (costs/server_use.py, GET /v1/costs/scale/servers): how many task sandboxes
are in use on each, the task in each one, what waits for one, and who is told which."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners, work
from meta_harness.costs import server_use, vm_use
from meta_harness.planner.service import create_app
from meta_harness.run_service.shared import base_checks_id_for
from meta_harness.scheduler import slots

import goal_rows

from planner.test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated  # noqa: F401

pytestmark = pytest.mark.db

ONE = "mh-server-1"
TITLE = "Add a root README"
REPO = "ana/secret-repo"


class Tasks(FakeTasks):
    """The task service, which says whom each read was for."""

    def __init__(self) -> None:
        super().__init__()
        self.read_for: list[dict[str, str]] = []

    def add(self, goal_id: str | None) -> str:
        task_id = f"t-{uuid.uuid4().hex[:12]}"
        self.tasks[task_id] = {"id": task_id, "title": TITLE, "repo": REPO, "goal_id": goal_id, "status": "running"}
        return task_id

    def of_ids(self, task_ids: list[str]) -> list[dict[str, Any]]:
        """In the order the tasks were added, as the queue has them."""
        self.read_for.append(owners.for_headers())
        return [task for task in self.tasks.values() if task["id"] in task_ids]


@pytest.fixture(autouse=True)
def nothing_runs(migrated, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:  # noqa: F811
    monkeypatch.setenv("MH_MAX_SANDBOXES", "3")
    monkeypatch.setattr(vm_use.store, "max_parallel", lambda: 10)

    def clear() -> None:
        with db.connect(autocommit=True) as conn:
            for table in ("sandbox_slot", "task_hold", "repo_area_lock", "server"):
                conn.execute(f"DELETE FROM scheduler.{table}")

    clear()
    yield
    clear()
    work.Work.from_request(None).begin()


@pytest.fixture
def goals() -> dict[str, str]:
    """A goal of Ana's and one of Bo's."""
    with db.connect(autocommit=True) as conn:
        return {who: goal_rows.insert(conn, f"{who}-{uuid.uuid4().hex[:6]}@example.com") for who in ("ana", "bo")}


def _server(name: str, room: int = 7) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.server (name, machine_type, room, commit, ready, why, answered_at) "
            "VALUES (%s, 'e2-highmem-8', %s, '', false, 'the image us-docker.pkg.dev/acme/pi is not on it', now())",
            (name, room),
        )


def _slot(run_id: str, task_id: str | None, minutes: float, server: str | None = None, waits: bool = False) -> None:
    """A slot asked for and given `minutes` ago, or still asked for."""
    at = datetime.now(UTC) - timedelta(minutes=minutes)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.sandbox_slot (run_id, task_id, asked_at, given_at, server) "
            "VALUES (%s, %s, %s, %s, %s)",
            (run_id, task_id, at - timedelta(minutes=0 if waits else 30), None if waits else at, server),
        )


def _queued(task_id: str, minutes: float, kind: str = "system_parallel") -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.task_hold (task_id, kind, reason, detail, since, last_checked) "
            "VALUES (%s, %s, 'x', '{}', now() - make_interval(mins => %s), now())",
            (task_id, kind, minutes),
        )


def _ago(row: dict[str, Any]) -> int:
    """How many minutes ago the row says it began."""
    return round((datetime.now(UTC) - datetime.fromisoformat(row["since"])).total_seconds() / 60)


def test_each_task_sandbox_is_one_row_on_its_server_and_what_waits_is_what_the_tile_counts(goals):
    tasks = Tasks()
    twice, checks, waits, queued, other = (tasks.add(goals["ana"]) for _ in range(5))
    _server(ONE)
    _slot(f"{twice}:run-1", twice, 9)
    _slot(f"{twice}:run-2", twice, 3, ONE)
    _slot(base_checks_id_for(checks), checks, 5)
    _slot("b-1", None, 1)
    _slot(f"{waits}:run-2", waits, 4, waits=True)
    _queued(queued, 2)
    _queued(other, 2, kind="overlap")

    answer = server_use.with_tasks(tasks)

    main, one = answer["servers"]
    assert (main["name"], main["room"], main["in_use"]) == ("Main server", 3, 3)
    assert (one["name"], one["room"], one["in_use"], one["machine_type"]) == ("Server 1", 7, 1, "e2-highmem-8")
    assert [(r["run_id"], r["base_check"], r["task"] and r["task"]["id"], _ago(r)) for r in main["runs"]] == [
        (f"{twice}:run-1", False, twice, 9),
        (f"{checks}-base", True, checks, 5),
        ("b-1", False, None, 1),
    ], "from when each was given, not from when it was asked for"
    assert [(r["run_id"], r["task"]["id"]) for r in one["runs"]] == [(f"{twice}:run-2", twice)]
    assert [(r["run_id"], r["task"]["id"], _ago(r)) for r in answer["waiting"]] == [
        (f"{waits}:run-2", waits, 4),
        (queued, queued, 2),
    ], "a task that waits on something else as well is not in line"
    with db.connect(autocommit=True) as conn:
        tile = vm_use.now(conn)
    assert tile["sandboxes"] == sum(server["in_use"] for server in answer["servers"]) == 4
    assert tile["waiting"] == len(answer["waiting"])


def test_a_deploys_smoke_task_is_in_no_box_and_in_no_line(goals):
    tasks = Tasks()
    smoke = tasks.add(None)
    _slot(f"{smoke}:run-1", smoke, 1)
    _slot(f"{smoke}:run-2", smoke, 1, waits=True)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.repo_area_lock (repo, area, task_id, expires_at) VALUES (%s, '', %s, now())",
            (slots._smoke_repo(), smoke),
        )
    answer = server_use.with_tasks(tasks)
    assert answer["servers"][0]["in_use"] == 0 and answer["waiting"] == []


def test_what_waits_is_in_the_order_the_scheduler_starts_it(goals):
    """Whoever holds the fewest task sandboxes is next, and each one given counts before the next."""
    tasks = Tasks()
    held, ana_1, ana_2, ana_queued = (tasks.add(goals["ana"]) for _ in range(4))
    bo_run, bo_queued = (tasks.add(goals["bo"]) for _ in range(2))
    _slot(f"{held}:run-1", held, 60)
    _slot(f"{ana_1}:run-2", ana_1, 30, waits=True)
    _slot(f"{ana_2}:run-2", ana_2, 20, waits=True)
    _slot(f"{bo_run}:run-2", bo_run, 1, waits=True)
    _queued(ana_queued, 50)
    _queued(bo_queued, 1)

    line = [row["task"]["id"] for row in server_use.with_tasks(tasks)["waiting"]]

    assert line == [bo_run, ana_1, bo_queued, ana_2, ana_queued]


def test_only_a_reader_of_the_users_is_told_which_tasks_run_and_every_reader_how_each_server_stands(goals):
    tasks = Tasks()
    hers, his = tasks.add(goals["ana"]), tasks.add(goals["bo"])
    _server(ONE)
    _slot(f"{hers}:run-1", hers, 9, ONE)
    _slot(f"{his}:run-1", his, 4, waits=True)
    with db.connect(autocommit=True) as conn:
        [(ana,)] = conn.execute("SELECT owner FROM planner.goal WHERE id = %s", (goals["ana"],)).fetchall()
    parts: tuple[Any, ...] = (Events(), FakeTracker(), tasks)
    keys = {"operator_keys": {}, "service_keys": {"svc": "console"}}
    app = create_app(*parts, **keys, sweep_seconds=0, titler=_no_title)

    def read(role: str, who: str = "root@example.com") -> Any:
        headers = {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}
        answer = client.get("/v1/costs/scale/servers", headers=headers)
        assert answer.status_code == 200, answer.text
        return answer

    with TestClient(app) as client:
        told = read("admin").json()
        read_for = list(tasks.read_for)
        # Ana reads no task here, not even her own, and neither does a Muxxy dev.
        others = [read("user", ana), read("muxxy_dev")]

    [run] = told["servers"][1]["runs"]
    assert (run["task"]["title"], run["task"]["repo"], run["owner"]) == (TITLE, REPO, ana)
    assert [row["task"]["id"] for row in told["waiting"]] == [his]
    assert told["servers"][1]["why"] == "the image us-docker.pkg.dev/acme/pi is not on it"
    # The task service answers a sysadmin with every user's tasks only when the read says it is a wide one.
    assert read_for == [{"X-MH-For": "root@example.com", "X-MH-For-Admin": "1", "X-MH-For-Reading": "1"}]
    assert tasks.read_for == read_for, "nobody's tasks were read for the others"
    for other in others:
        assert other.json() == {
            "servers": [
                {"name": "Main server", "machine_type": "", "room": 3, "state": "ready", "in_use": 0},
                {"name": "Server 1", "machine_type": "e2-highmem-8", "room": 7, "state": "not_ready", "in_use": 1},
            ]
        }
