"""The slot each sandbox holds and each minute's demand (scheduler/slots.py): a record that starts and stops nothing."""

import uuid
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from meta_harness import db, local_repos, remote
from meta_harness.run_service import routing
from meta_harness.scheduler import slots
from meta_harness.scheduler.admission import set_draining
from meta_harness.scheduler.client import SchedulerClient
from meta_harness.scheduler.service import create_app

from .test_admission import Events, Goals, Tasks, _admission, migrated, repo  # noqa: F401
from .test_holds import _hold

pytestmark = pytest.mark.db

GB = 1024**3


@pytest.fixture(autouse=True)
def nothing_recorded(repo):  # noqa: F811
    """Each test starts with no slot, no demand and no task in flight: a pass counts every one."""
    with db.connect(autocommit=True) as conn:
        for table in ("sandbox_slot", "demand_minute", "repo_area_lock"):
            conn.execute(f"DELETE FROM scheduler.{table}")


def _slot(run_id: str) -> dict[str, Any]:
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM scheduler.sandbox_slot WHERE run_id = %s", (run_id,)).fetchone()
    assert row is not None, f"{run_id} has no slot"
    return row


def _demand() -> dict[str, Any]:
    """The largest of each figure recorded in the test, whose passes may fall in two minutes."""
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            "SELECT max(alive) AS alive, max(waiting) AS waiting, max(in_flight) AS in_flight, max(slots) AS slots, "
            "bool_or(by_sandbox) AS by_sandbox FROM scheduler.demand_minute"
        ).fetchone()
    assert row is not None
    return row


def _age(run_id: str, minutes: float) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.sandbox_slot SET asked_at = asked_at - make_interval(secs => %s), "
            "given_at = given_at - make_interval(secs => %s) WHERE run_id = %s",
            (minutes * 60, minutes * 60, run_id),
        )


@pytest.fixture
def scheduler():
    """The run service's client, on the scheduler's own routes."""
    admission, _ = _admission(Tasks(), events=Events())
    app = create_app(admission, interval=0, operator_keys={}, service_keys={"svc-key": "service"})
    with TestClient(app) as served:

        def forward(request: httpx.Request) -> httpx.Response:
            answer = served.request(
                request.method, request.url.raw_path.decode(), content=request.content, headers=dict(request.headers)
            )
            return httpx.Response(
                answer.status_code, content=answer.content, headers={"content-type": "application/json"}
            )

        client = SchedulerClient(base_url="http://scheduler.test", api_key="svc-key")
        client.http = remote.connect_sync(
            "scheduler", client.base_url, remote.bearer("svc-key"), transport=httpx.MockTransport(forward)
        )
        yield client


def test_a_runs_slot_is_recorded_from_its_ask_to_its_release_and_a_second_of_either_changes_nothing(scheduler):
    run_id = f"t-{uuid.uuid4().hex[:8]}:run-1"

    assert scheduler.ask_slot(run_id, "t-1", "wf-1", 6 * GB) is True, "every ask is given at once"
    asked = _slot(run_id)
    assert (asked["task_id"], asked["workflow_id"], asked["sandbox_limit_bytes"]) == ("t-1", "wf-1", 6 * GB)
    assert asked["given_at"] == asked["asked_at"] and asked["released_at"] is None
    assert scheduler.ask_slot(run_id, "t-1", "wf-1", 6 * GB) is True
    assert _slot(run_id) == asked, "a retried Lease attempt asks again"

    scheduler.release_slot(run_id, 3 * GB, GB)
    released = _slot(run_id)
    assert released["released_at"] >= asked["asked_at"]
    assert (released["sandbox_peak_bytes"], released["database_peak_bytes"]) == (3 * GB, GB)
    scheduler.release_slot(run_id)
    assert _slot(run_id) == released, "the container is gone by the second release, so it has no peaks to send"


def test_a_run_that_starts_another_sandbox_after_its_release_holds_its_slot_again(scheduler):
    """A base check tried again starts a new sandbox under the same run id."""
    scheduler.ask_slot("t-1-base")
    scheduler.release_slot("t-1-base", 2 * GB)
    first = _slot("t-1-base")

    scheduler.ask_slot("t-1-base")
    again = _slot("t-1-base")
    assert again["released_at"] is None and again["asked_at"] > first["asked_at"] and again["task_id"] is None

    scheduler.release_slot("t-1-base", GB)
    assert _slot("t-1-base")["sandbox_peak_bytes"] == 2 * GB, "the most the run used, over both sandboxes"


def test_a_release_of_a_run_that_had_no_slot_is_no_error(scheduler):
    scheduler.release_slot("t-old:run-1", GB)
    assert slots.release("t-old:run-1") is False


def test_a_caller_with_no_key_of_a_service_or_operator_is_refused(scheduler):
    scheduler.http.http.headers["Authorization"] = "Bearer other"
    with pytest.raises(remote.Refused) as raised:
        scheduler.ask_slot("t-1:run-1")
    assert raised.value.status == 401


async def test_a_slot_is_freed_once_its_task_is_no_longer_in_flight_and_a_late_release_adds_the_peaks(repo):  # noqa: F811
    tasks = Tasks()
    task_id = tasks.add(repo)
    admission, started = _admission(tasks)
    await admission.pass_once()
    assert started == [task_id]
    run_id = f"{task_id}:run-1"
    slots.ask(run_id, task_id)

    await admission.pass_once()
    assert _slot(run_id)["released_at"] is None, "its task is in flight"

    tasks.tasks[task_id]["status"] = "failed"
    await admission.pass_once()
    freed = _slot(run_id)
    assert freed["released_at"] is not None and freed["sandbox_peak_bytes"] is None

    slots.release(run_id, GB)
    late = _slot(run_id)
    assert late["released_at"] == freed["released_at"] and late["sandbox_peak_bytes"] == GB


async def test_a_slot_of_no_task_is_freed_past_the_longest_run_and_not_before(repo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routing, "profiles", lambda: {"short": {"max_minutes": 5}, "long": {"max_minutes": 40}})
    admission, _ = _admission(Tasks())
    slots.ask("t-1-base")
    _age("t-1-base", 49)
    await admission.pass_once()
    assert _slot("t-1-base")["released_at"] is None

    _age("t-1-base", 2)
    await admission.pass_once()
    assert _slot("t-1-base")["released_at"] is not None


async def test_a_minutes_demand_is_the_most_of_each_figure_and_leaves_smoke_out(repo):  # noqa: F811
    tasks, goals = Tasks(), Goals()
    goals.goals["g-paused"] = {"status": "paused", "max_usd": None}
    first, second = tasks.add(repo, priority=1), tasks.add(repo)
    tasks.add(repo, goal_id="g-paused")
    smoke = tasks.add(str(local_repos.smoke_repo()))
    tasks.tasks[smoke]["task_type"] = "smoke"
    admission, started = _admission(tasks, goals, max_running=1)
    await admission.pass_once()
    assert sorted(started) == sorted([first, smoke])
    slots.ask(f"{first}:run-1", first)
    slots.ask(f"{first}:run-2", first)
    slots.ask(f"{smoke}:run-1", smoke)
    await admission.pass_once()

    found = _demand()
    assert found == {"alive": 2, "waiting": 1, "in_flight": 1, "slots": 1, "by_sandbox": False}, (
        "the paused goal's task waits for its goal, and the smoke task and its sandbox are not counted"
    )

    # The rest of the minute is quieter.
    tasks.tasks[first]["status"] = "ready"
    tasks.tasks[second]["status"] = "canceled"
    await admission.pass_once()
    assert _demand() == found


def test_one_minutes_row_keeps_the_larger_of_each_figure():
    with db.connect() as conn:
        assert slots.record_demand(conn, waiting=3, in_flight=1, limit=None) is True
        assert slots.record_demand(conn, waiting=1, in_flight=4, limit=12) is False, "one transaction is one minute"
        slots.record_demand(conn, waiting=0, in_flight=0, limit=None)
        rows = conn.execute("SELECT alive, waiting, in_flight, slots FROM scheduler.demand_minute").fetchall()
    assert rows == [(0, 3, 4, 12)]


async def test_a_drain_records_the_limit_and_the_sandboxes_still_alive(repo):  # noqa: F811
    tasks = Tasks()
    running = tasks.add(repo)
    admission, _ = _admission(tasks, max_running=1)
    await admission.pass_once()
    slots.ask(f"{running}:run-1", running)
    tasks.add(repo)
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.demand_minute")
    set_draining(True, "deploy", "a deploy replaces the VM")
    try:
        await admission.pass_once()
    finally:
        set_draining(False, "deploy", "the VM booted")
    assert _demand() == {"alive": 1, "waiting": 0, "in_flight": 1, "slots": 1, "by_sandbox": False}


async def test_a_record_that_cannot_be_kept_stops_no_task_and_loses_no_hold(repo, monkeypatch, caplog):  # noqa: F811
    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the slot table is locked")

    monkeypatch.setattr(slots, "free_stale", broken)
    monkeypatch.setattr(slots, "record_demand", broken)
    tasks, events = Tasks(), Events()
    first, second = tasks.add(repo, priority=1), tasks.add(repo)
    admission, _ = _admission(tasks, events=events, max_running=1)

    result = await admission.pass_once()

    assert result.started == [first]
    hold = _hold(second)
    assert hold is not None and hold["kind"] == "system_parallel"
    assert [task_id for kind, _, task_id in events.emitted if kind == "task_held"] == [second]
    assert "the stale slots pass failed" in caplog.text and "the demand pass failed" in caplog.text


async def test_rows_older_than_90_days_are_deleted_once_a_day(repo):  # noqa: F811
    admission, _ = _admission(Tasks())

    def old_rows() -> list[str]:
        with db.connect(autocommit=True) as conn:
            minutes = conn.execute("SELECT 'demand' FROM scheduler.demand_minute WHERE alive = 7").fetchall()
            runs = conn.execute("SELECT run_id FROM scheduler.sandbox_slot ORDER BY run_id").fetchall()
        return [row[0] for row in (*minutes, *runs)]

    def keep_old_rows() -> None:
        """An old minute and an old slot, a slot of this week, and no row for the minute now, so a pass begins it."""
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM scheduler.demand_minute")
            conn.execute(
                "INSERT INTO scheduler.demand_minute (minute, alive, waiting, in_flight) "
                "VALUES (now() - interval '91 days', 7, 0, 0)"
            )
            conn.execute("DELETE FROM scheduler.sandbox_slot")
            conn.execute(
                "INSERT INTO scheduler.sandbox_slot (run_id, asked_at, given_at, released_at) VALUES "
                "('old', now() - interval '92 days', now() - interval '92 days', now() - interval '91 days'), "
                "('recent', now() - interval '89 days', now() - interval '89 days', now() - interval '89 days')"
            )

    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.pass_due WHERE name = 'old slots'")
    keep_old_rows()
    await admission.pass_once()
    assert old_rows() == ["recent"]

    keep_old_rows()
    await admission.pass_once()
    assert old_rows() == ["demand", "old", "recent"], "the next delete is a day later"
