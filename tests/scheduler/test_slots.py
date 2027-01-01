"""The slot each sandbox holds, which only an admission pass gives a waiting run, and each minute's demand
(scheduler/slots.py)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jsonschema
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from temporalio.testing import ActivityEnvironment

from meta_harness import clients, db, local_repos, outside, remote
from meta_harness.events.types import by_key
from meta_harness.run_service import routing, sandbox, slot_activities, workflows
from meta_harness.run_service.workflows import run_timeout
from meta_harness.scheduler import servers, slots
from meta_harness.scheduler.admission import set_draining
from meta_harness.scheduler.client import SchedulerClient, Slot
from meta_harness.scheduler.service import create_app

from .test_admission import Events, Goals, Tasks, _admission, migrated, repo  # noqa: F401
from .test_holds import _hold

pytestmark = pytest.mark.db

GB = 1024**3


@pytest.fixture(autouse=True)
def nothing_recorded(repo):  # noqa: F811
    """Each test starts with no slot, no demand and no task in flight: a pass counts every one."""
    with db.connect(autocommit=True) as conn:
        for table in ("sandbox_slot", "demand_minute", "repo_area_lock", "server"):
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
    app = create_app(admission, operator_keys={}, service_keys={"svc-key": "service"})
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


def test_a_runs_slot_is_recorded_from_its_ask_to_its_release_and_a_second_release_changes_nothing(scheduler):
    run_id = f"t-{uuid.uuid4().hex[:8]}:run-1"

    assert scheduler.ask_slot(run_id, "t-1", "wf-1", 6 * GB) == Slot(True), "a Lease step's ask is given at once"
    asked = _slot(run_id)
    assert (asked["task_id"], asked["workflow_id"], asked["sandbox_limit_bytes"]) == ("t-1", "wf-1", 6 * GB)
    assert asked["given_at"] == asked["asked_at"] and asked["released_at"] is None
    assert scheduler.ask_slot(run_id, "t-1", "wf-1", 6 * GB) == Slot(True)
    again = _slot(run_id)
    assert again == {**asked, "given_at": again["given_at"]} and again["given_at"] > asked["given_at"], (
        "a retried Lease attempt asks again: the row says when the sandbox last started"
    )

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


def test_each_change_of_who_has_or_waits_for_a_slot_is_told_once(goals):
    """A pass gives the free slots, and only these events wake it for them."""
    events = Events()
    admission, _ = _admission(Tasks(), goals, events=events)
    app = create_app(admission, operator_keys={}, service_keys={"svc-key": "service"})
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.repo_area_lock (task_id, repo, area, expires_at) "
            "VALUES ('t-1', 'test/r', '', 'infinity')"
        )

    def told() -> list[tuple[str, dict[str, Any]]]:
        found = [(kind, payload) for kind, payload, task_id in events.emitted if task_id is None]
        for kind, payload in found:
            jsonschema.validate(payload, by_key()[(kind, 1)].json_schema)
        events.emitted.clear()
        return found

    with TestClient(app, headers={"Authorization": "Bearer svc-key"}) as client:

        def ask(run_id: str) -> None:
            client.post("/v1/slots", json={"run_id": run_id, "task_id": "t-1", "may_wait": True}).raise_for_status()

        def release(run_id: str) -> None:
            client.post(f"/v1/slots/{run_id}/release", json={}).raise_for_status()

        ask("t-1:run-1")
        assert told() == [("sandbox_slot_asked", {"run_id": "t-1:run-1", "waits": True})]
        ask("t-1:run-1")
        assert told() == [], "its workflow asks again every 10 minutes"
        release("t-1:run-1")
        assert told() == [("sandbox_slot_freed", {"server": None})], "it waits no more"

        client.post("/v1/slots", json={"run_id": "t-2-base"}).raise_for_status()
        assert told() == [("sandbox_slot_asked", {"run_id": "t-2-base", "waits": False})]
        for _ in range(2):
            release("t-2-base")
        assert told() == [("sandbox_slot_freed", {"server": "control"})], "a second release frees nothing"

        servers.add("mh-server-1", "10.10.1.2")
        client.post("/v1/slots", json={"run_id": "t-3-base"}).raise_for_status()
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE scheduler.sandbox_slot SET server = 'mh-server-1' WHERE run_id = 't-3-base'")
        told()
        for _ in range(2):
            client.post(
                "/v1/slots/t-3-base/start-failed", json={"why": "docker run failed", "servers_fault": False}
            ).raise_for_status()
        assert told() == [("sandbox_slot_freed", {"server": "mh-server-1"})]


async def test_a_pass_tells_who_holds_and_waits_for_a_task_sandbox_only_when_it_changed(repo):  # noqa: F811
    tasks, events = Tasks(), Events()
    admission, started = _admission(tasks, events=events, max_running=1)

    async def told() -> list[dict[str, Any]]:
        events.emitted.clear()
        await admission.pass_once()
        found = [payload for kind, payload, _ in events.emitted if kind == "sandboxes_changed"]
        for payload in found:
            jsonschema.validate(payload, by_key()[("sandboxes_changed", 1)].json_schema)
        return found

    assert await told() == [{"alive": 0, "waiting": 0, "in_flight": 0, "slots": 1}], "a pass after a start tells it"
    assert await told() == []
    first = tasks.add(repo, priority=1)
    assert await told() == [{"alive": 1, "waiting": 0, "in_flight": 1, "slots": 1}]
    second = tasks.add(repo)
    assert await told() == [{"alive": 1, "waiting": 1, "in_flight": 1, "slots": 1}]
    # As many as before, and another task's.
    tasks.tasks[first]["status"] = "ready"
    third = tasks.add(repo)
    assert await told() == [{"alive": 1, "waiting": 1, "in_flight": 1, "slots": 1}]
    assert started == [first, second] and third not in started


def test_a_release_of_a_run_that_had_no_slot_is_no_error(scheduler):
    scheduler.release_slot("t-old:run-1", GB)
    assert slots.release("t-old:run-1") == (False, False, None)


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


@pytest.fixture
def longest(monkeypatch) -> float:
    """The most minutes a slot may be held after its sandbox started, on profiles of this test, whose longest run
    takes longer than a check of the base branch."""
    profiles: dict[str, dict[str, Any]] = {"short": {"max_minutes": 5}, "long": {"max_minutes": 40}, "none": {}}
    monkeypatch.setattr(routing, "profiles", lambda: profiles)
    monkeypatch.setattr(workflows, "BASE_CHECKS_TIMEOUT", timedelta(minutes=20))
    return run_timeout(profiles["long"]).total_seconds() / 60 + slots.GRACE_MINUTES


async def test_a_slot_of_no_task_is_freed_past_the_longest_run_and_not_before(repo, longest):  # noqa: F811
    admission, _ = _admission(Tasks())
    slots.ask("t-1-base")
    _age("t-1-base", longest - 1)
    await admission.pass_once()
    assert _slot("t-1-base")["released_at"] is None

    _age("t-1-base", 2)
    await admission.pass_once()
    assert _slot("t-1-base")["released_at"] is not None


async def test_a_base_checks_slot_is_kept_for_as_long_as_the_check_may_take(repo, monkeypatch):  # noqa: F811
    """A check of the base branch may take longer than any run, and its sandbox is alive for all of it."""
    profiles: dict[str, dict[str, Any]] = {"short": {"max_minutes": 5}}
    monkeypatch.setattr(routing, "profiles", lambda: profiles)
    check = workflows.BASE_CHECKS_TIMEOUT.total_seconds() / 60
    assert check > run_timeout(profiles["short"]).total_seconds() / 60 + slots.GRACE_MINUTES
    admission, _ = _admission(Tasks())
    slots.ask("t-1-base")
    _age("t-1-base", check + slots.GRACE_MINUTES - 1)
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
    slots.ask(f"{first}:run-1", first, may_wait=True)
    slots.ask(f"{first}:run-2", first, may_wait=True)
    slots.ask(f"{first}-base", first)
    slots.ask(f"{smoke}:run-1", smoke, may_wait=True)
    await admission.pass_once()

    found = _demand()
    assert found == {"alive": 2, "waiting": 2, "in_flight": 1, "slots": 1, "by_sandbox": True}, (
        "one run and one queued task wait for a slot. The paused goal's task waits for its goal, and the smoke task "
        "and its sandbox are not counted"
    )

    # The rest of the minute is quieter.
    tasks.tasks[first]["status"] = "ready"
    tasks.tasks[second]["status"] = "canceled"
    await admission.pass_once()
    assert _demand() == found


def test_one_minutes_row_keeps_the_larger_of_each_figure():
    with db.connect() as conn:
        assert slots.record_demand(conn, queued=3, in_flight=1, limit=None) is True
        assert slots.record_demand(conn, queued=1, in_flight=4, limit=12) is False, "one transaction is one minute"
        slots.record_demand(conn, queued=0, in_flight=0, limit=None)
        rows = conn.execute("SELECT alive, waiting, in_flight, slots FROM scheduler.demand_minute").fetchall()
    assert rows == [(0, 3, 4, 12)]


def _days(since: datetime) -> list[tuple[Any, ...]]:
    """Each day's demand since then: how many minutes wanted a sandbox, the most alive and the most waiting."""
    with db.connect(autocommit=True) as conn:
        rows = slots.demand_by_day(conn, since, datetime.now(UTC) + timedelta(days=1))
    return [
        (day, recorded, len(minutes or []), max(alive or [0]), max(waiting or [0]))
        for day, recorded, _, _, minutes, alive, waiting in sorted(rows)
    ]


def _recorded(minute: datetime, alive: int, waiting: int, last: tuple[int, int] | None) -> None:
    """A minute a pass recorded, and what the last pass in it found."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.demand_minute "
            "(minute, alive, waiting, in_flight, slots, by_sandbox, last_alive, last_waiting) "
            "VALUES (%s, %s, %s, 0, 12, true, %s, %s)",
            (minute, alive, waiting, *(last or (None, None))),
        )


def test_a_day_in_which_nothing_changed_has_the_demand_that_held_through_it():
    """No pass runs then, so no row is written, and a day with no record would keep a server nobody needs."""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    noon = today - timedelta(days=3) + timedelta(hours=12)
    _recorded(noon, alive=5, waiting=1, last=(2, 1))
    _recorded(today - timedelta(hours=1), alive=2, waiting=1, last=(0, 0))
    found = _days(today - timedelta(days=4))
    assert found[:3] == [
        ((today - timedelta(days=3)).date(), True, 12 * 60, 5, 1),
        ((today - timedelta(days=2)).date(), True, 24 * 60, 2, 1),
        ((today - timedelta(days=1)).date(), True, 23 * 60 + 1, 2, 1),
    ]
    assert found[3] == (today.date(), True, 0, 0, 0), "today wanted none so far, which is a record too"
    # Asked only for the days after the row, which still holds.
    assert _days(today - timedelta(days=2))[0] == found[1]


def test_a_minute_recorded_by_the_scheduler_from_before_this_holds_for_itself_alone():
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    _recorded(today - timedelta(days=2), alive=5, waiting=0, last=None)
    assert _days(today - timedelta(days=3)) == [((today - timedelta(days=2)).date(), True, 1, 5, 0)]


def test_a_new_minute_begins_with_what_the_last_one_left():
    """Two task sandboxes ran until a moment ago, so this minute wanted them as well."""
    with db.connect() as conn:
        now = conn.execute("SELECT date_trunc('minute', now())").fetchone()
        assert now is not None
        conn.execute(
            "INSERT INTO scheduler.demand_minute "
            "(minute, alive, waiting, in_flight, by_sandbox, last_alive, last_waiting) VALUES (%s, 4, 0, 4, true, 2, 0)",
            (now[0] - timedelta(minutes=7),),
        )
        assert slots.demand_since(conn) == now[0] - timedelta(minutes=6), "after the minute that wanted 4"
        slots.record_demand(conn, queued=0, in_flight=0, limit=12)
        row = conn.execute(
            "SELECT alive, last_alive FROM scheduler.demand_minute ORDER BY minute DESC LIMIT 1"
        ).fetchone()
        assert row == (2, 0) and slots.demand_since(conn) is None, "nothing is wanted now"
        slots.record_demand(conn, queued=3, in_flight=0, limit=12)
        assert slots.demand_since(conn) == now[0] + timedelta(minutes=1), "the minutes after this one want 3"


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
    assert _demand() == {"alive": 1, "waiting": 0, "in_flight": 1, "slots": 1, "by_sandbox": True}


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


# --- a slot is a sandbox: a run waits for one, and only a pass gives it -------------------------------------------


@pytest.fixture
def goals():
    """Two people's goals, each running."""
    found = Goals()
    for name in ("ana", "bo"):
        found.goals[f"g-{name}"] = {"status": "active", "max_usd": None, "owner": f"{name}@example.com"}
    return found


class Told:
    """The workflows an admission told of a slot, in order."""

    def __init__(self) -> None:
        self.given: list[tuple[str, str]] = []
        self.fails = False

    async def __call__(self, workflow_id: str, run_id: str) -> None:
        if self.fails:
            raise RuntimeError("Temporal did not answer")
        self.given.append((workflow_id, run_id))


async def _in_flight(tasks: Tasks, admission: Any, started: list[str], repo_name: str, goal_id: str = "") -> str:
    """A task the admission started, whose first run held its slot and ended: it is between its runs."""
    task_id = tasks.add(repo_name, goal_id=goal_id or None)
    await admission.pass_once()
    assert task_id in started
    _run(task_id, 1)
    slots.release(f"{task_id}:run-1")
    return task_id


def _run(task_id: str, number: int) -> bool:
    """A task's run asks as its workflow does. Whether it has its slot."""
    return slots.ask(f"{task_id}:run-{number}", task_id, task_id, may_wait=True)["given_at"] is not None


def _given(task_id: str, number: int) -> bool:
    return _slot(f"{task_id}:run-{number}")["given_at"] is not None


async def test_a_run_of_a_task_in_flight_waits_while_every_slot_is_in_use_and_is_told_once_one_frees(repo, goals):  # noqa: F811
    tasks, told = Tasks(), Told()
    admission, started = _admission(tasks, goals, max_running=1, tell_given=told)
    fixing = await _in_flight(tasks, admission, started, repo, "g-ana")
    busy = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    assert _run(busy, 1) is True, "a started task's first run takes over the slot it started with"

    assert _run(fixing, 2) is False
    await admission.pass_once()
    assert not _given(fixing, 2) and told.given == []

    slots.release(f"{busy}:run-1")
    await admission.pass_once()
    assert _given(fixing, 2) and told.given == [(fixing, f"{fixing}:run-2")]
    assert _run(fixing, 2) is True, "an ask after a lost word finds the slot given"
    await admission.pass_once()
    assert len(told.given) == 1


async def test_three_parallel_attempts_take_three_slots(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=3)
    task_id = tasks.add(repo, goal_id="g-ana")
    waiting = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    slots.release(f"{waiting}:run-1")
    slots.drop_kept(waiting)

    assert [_run(task_id, n) for n in (1, 2, 3)] == [True, False, False], "the first takes the slot kept for the task"
    await admission.pass_once()
    assert all(_given(task_id, n) for n in (1, 2, 3))
    with db.connect(autocommit=True) as conn:
        assert slots.held(conn) == 3
    later = tasks.add(repo, goal_id="g-ana")
    assert later in (await admission.pass_once()).held


async def test_a_new_persons_first_task_comes_before_another_persons_waiting_runs(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=2)
    first = await _in_flight(tasks, admission, started, repo, "g-ana")
    assert _run(first, 2) is False
    second = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    assert _given(first, 2) and second in started and _run(second, 1), "alone, Ana has both slots"

    assert _run(first, 3) is False
    new = tasks.add(repo, goal_id="g-bo")
    slots.release(f"{first}:run-2")
    result = await admission.pass_once()

    assert result.started == [new] and not _given(first, 3), "Bo holds no slot, and Ana holds one"


async def test_a_queued_task_that_cannot_be_looked_at_keeps_no_run_after_it_from_its_slot(repo, goals, monkeypatch):  # noqa: F811
    """Every run of a task in flight needs a pass for its slot, so one task's failure must not end the pass."""
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=3)
    holds = await _in_flight(tasks, admission, started, repo, "g-ana")
    assert _run(holds, 2) is False
    await admission.pass_once()
    assert _given(holds, 2), "Ana holds one slot"
    waits = await _in_flight(tasks, admission, started, repo, "g-ana")
    assert _run(waits, 2) is False
    broken = tasks.add(repo, goal_id="g-bo")
    whole = admission._goal_hold

    async def breaks(task: dict, *rest: Any) -> Any:
        if task["id"] == broken:
            raise RuntimeError("its goal's row could not be read")
        return await whole(task, *rest)

    monkeypatch.setattr(admission, "_goal_hold", breaks)
    result = await admission.pass_once()

    assert _given(waits, 2), "Bo holds no slot, so his task's turn came first, and the run after it has its slot"
    assert result.started == [] and "could not look at this task" in result.held[broken]
    with db.connect(autocommit=True) as conn:
        kind = conn.execute("SELECT kind FROM scheduler.task_hold WHERE task_id = %s", (broken,)).fetchone()
    assert kind == ("start_failed",)


async def test_a_persons_waiting_run_comes_before_their_queued_task(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=1)
    fixing = await _in_flight(tasks, admission, started, repo, "g-ana")
    assert _run(fixing, 2) is False
    queued = tasks.add(repo, priority=9, goal_id="g-ana")

    result = await admission.pass_once()

    assert _given(fixing, 2) and result.started == []
    assert result.held[queued] == "The only task sandbox is in use. This task starts when one is free."


async def test_tasks_in_flight_with_no_sandbox_alive_leave_every_slot_to_the_queue(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=12)
    for _ in range(12):
        await _in_flight(tasks, admission, started, repo, "g-ana")

    queued = tasks.add(repo, goal_id="g-ana")
    result = await admission.pass_once()

    assert result.started == [queued]
    assert _demand()["in_flight"] == 13


async def test_a_lease_steps_ask_is_given_when_every_slot_is_in_use_and_never_takes_the_kept_slot(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, _ = _admission(tasks, goals, max_running=1)
    task_id = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()

    base = slots.ask(f"{task_id}-base", task_id, task_id, 6 * GB)

    assert base["given_at"] is not None
    with db.connect(autocommit=True) as conn:
        assert slots.held(conn) == 2, "the check of the base branch, and the slot kept for the first run"
    assert _run(task_id, 1) is True, "the first run still finds its slot"
    # Its Lease step asks again, with the limit the workflow did not know, as the sandbox starts.
    given = _slot(f"{task_id}:run-1")
    slots.ask(f"{task_id}:run-1", task_id, task_id, 6 * GB)
    started = _slot(f"{task_id}:run-1")
    assert started == {**given, "sandbox_limit_bytes": 6 * GB, "given_at": started["given_at"]}
    assert started["given_at"] > given["given_at"]


async def test_a_run_of_a_task_the_scheduler_did_not_start_never_waits():
    assert _run("t-by-hand", 1) is True


async def test_a_slot_whose_worker_died_comes_back_once_its_task_ends(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=1)
    died = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    assert _run(died, 1) and _run(died, 2) is False
    queued = tasks.add(repo, goal_id="g-ana")
    assert queued in (await admission.pass_once()).held

    tasks.tasks[died]["status"] = "failed"
    assert (await admission.pass_once()).started == [queued]
    assert _slot(f"{died}:run-1")["released_at"] is not None
    with db.connect(autocommit=True) as conn:
        left = conn.execute("SELECT run_id FROM scheduler.sandbox_slot WHERE given_at IS NULL").fetchall()
    assert left == [], "its other run no longer waits"


async def _one_slot(tasks: Tasks, admission: Any, started: list[str], repo_name: str) -> tuple[str, str]:
    """Two tasks in flight with one slot between them. A run of the first holds it, and nothing released it, also when
    the run is over. A run of the second waits for it. Returns both run ids."""
    waits = await _in_flight(tasks, admission, started, repo_name, "g-bo")
    holds = tasks.add(repo_name, goal_id="g-ana")
    await admission.pass_once()
    assert _run(holds, 1) and _run(waits, 2) is False
    slots.ask(f"{holds}:run-1", holds, holds, 6 * GB)
    return f"{holds}:run-1", f"{waits}:run-2"


async def test_a_run_whose_release_was_lost_has_its_slot_given_back_by_its_workflow_and_the_next_run_gets_it(
    repo,  # noqa: F811
    goals,
    scheduler,
    monkeypatch,
):
    running: set[str] = set()

    async def is_running(run_id: str) -> bool:
        return run_id in running

    monkeypatch.setenv("MH_SERVICE_KEY", "svc-key")
    monkeypatch.setattr(clients, "scheduler", lambda: scheduler)
    monkeypatch.setattr(sandbox, "is_running", is_running)
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=1)
    lost, waits = await _one_slot(tasks, admission, started, repo)
    await admission.pass_once()
    assert _slot(lost)["released_at"] is None and _slot(waits)["given_at"] is None

    running.add(lost)
    await ActivityEnvironment().run(slot_activities.give_up_run_slot, lost)
    assert _slot(lost)["released_at"] is None, "a sandbox that could not be removed still uses its slot"

    running.clear()
    await ActivityEnvironment().run(slot_activities.give_up_run_slot, lost)
    await admission.pass_once()
    assert tasks.tasks[lost.split(":")[0]]["status"] == "running", "its task is still in flight"
    assert _slot(lost)["released_at"] is not None and _slot(waits)["given_at"] is not None


async def test_a_slot_whose_every_release_was_lost_is_freed_past_the_longest_run_and_not_before(repo, goals, longest):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=1)
    lost, waits = await _one_slot(tasks, admission, started, repo)
    asked = _slot(waits)["asked_at"]

    _age(lost, longest - 1)
    await admission.pass_once()
    assert _slot(lost)["released_at"] is None and _slot(waits)["given_at"] is None

    _age(lost, 2)
    await admission.pass_once()
    assert tasks.tasks[lost.split(":")[0]]["status"] == "running", "its task is still in flight"
    assert _slot(lost)["released_at"] is not None and _slot(waits)["given_at"] is not None
    assert _slot(waits)["asked_at"] == asked


async def test_a_run_tried_again_keeps_its_slot_past_its_first_trys_bound(repo, goals, longest):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=1)
    run_id, waits = await _one_slot(tasks, admission, started, repo)
    task_id = run_id.split(":")[0]

    _age(run_id, longest - 1)
    slots.ask(run_id, task_id, task_id, 6 * GB)
    _age(run_id, longest - 1)
    await admission.pass_once()
    assert _slot(run_id)["released_at"] is None and _slot(waits)["given_at"] is None

    _run(task_id, 1)
    _age(run_id, 2)
    await admission.pass_once()
    assert _slot(run_id)["released_at"] is not None, "its workflow's ask starts no sandbox, so it adds no time"


async def test_a_drain_gives_no_slot_and_the_waiting_run_has_one_after_it(repo, goals):  # noqa: F811
    tasks, told = Tasks(), Told()
    admission, started = _admission(tasks, goals, tell_given=told)
    fixing = await _in_flight(tasks, admission, started, repo, "g-ana")
    about_to_run = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    queued = tasks.add(repo, goal_id="g-bo")
    assert _run(fixing, 2) is False
    set_draining(True, "deploy", "a deploy replaces the VM")
    try:
        result = await admission.pass_once()
        assert result.started == [] and queued in result.held
        assert not _given(fixing, 2) and told.given == []
        assert _run(about_to_run, 1) is False, "a task that has not started a sandbox starts none in a drain"
    finally:
        set_draining(False, "deploy", "the VM booted")

    # A scheduler started since, as on the new VM, finds the runs still waiting.
    after, started = _admission(tasks, goals, tell_given=told)
    await after.pass_once()
    assert started == [queued]
    assert {run_id for _, run_id in told.given} == {f"{fixing}:run-2", f"{about_to_run}:run-1"}


@pytest.mark.parametrize(
    "waits",
    [{"waiting_on": "budget"}, {"reason_kind": "waiting_for_checks"}, {"reason_kind": "paused_with_goal"}],
)
async def test_a_task_that_waits_on_something_else_before_its_first_run_keeps_no_slot(repo, goals, waits):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=1)
    first, second = tasks.add(repo, priority=1, goal_id="g-ana"), tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    assert second in (await admission.pass_once()).held, "the first task is about to run"

    tasks.tasks[first].update(waits)
    assert (await admission.pass_once()).started == [second]
    assert _run(first, 1) is False, "its run waits its turn once it asks"


async def test_a_slot_kept_for_a_run_that_never_asks_is_freed(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, _ = _admission(tasks, goals, max_running=1)
    first, second = tasks.add(repo, priority=1, goal_id="g-ana"), tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    _age(first, slots.KEEP_MINUTES + 0.1)
    assert (await admission.pass_once()).started == [second]


async def test_a_task_that_does_not_start_keeps_no_slot(repo, goals):  # noqa: F811
    tasks = Tasks()
    admission, _ = _admission(tasks, goals, max_running=1)
    first, second = tasks.add(repo, priority=1, goal_id="g-ana"), tasks.add(repo, goal_id="g-ana")
    start = admission.start

    async def fails_once(task_id: str) -> None:
        if task_id == first:
            raise ValueError("the task names no harness profile")
        await start(task_id)

    admission.start = fails_once
    result = await admission.pass_once()
    assert result.started == [second] and "did not start" in result.held[first]


async def test_a_smoke_tasks_run_waits_for_no_slot_and_takes_none(repo, goals):  # noqa: F811
    tasks, told = Tasks(), Told()
    admission, started = _admission(tasks, goals, max_running=1, tell_given=told)
    smoke = tasks.add(str(local_repos.smoke_repo()))
    tasks.tasks[smoke]["task_type"] = "smoke"
    busy = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    assert sorted(started) == sorted([smoke, busy])
    assert _run(busy, 1) and _run(smoke, 1) and _run(smoke, 2) is False

    await admission.pass_once()

    assert told.given == [(smoke, f"{smoke}:run-2")]
    with db.connect(autocommit=True) as conn:
        assert slots.held(conn) == 1


async def test_a_run_whose_workflow_cannot_be_told_keeps_its_slot_and_the_pass_goes_on(repo, goals, caplog):  # noqa: F811
    tasks, told = Tasks(), Told()
    told.fails = True
    admission, started = _admission(tasks, goals, max_running=2, tell_given=told)
    fixing = await _in_flight(tasks, admission, started, repo, "g-ana")
    assert _run(fixing, 2) is False
    queued = tasks.add(repo, goal_id="g-ana")

    result = await admission.pass_once()

    assert result.started == [queued] and _run(fixing, 2) is True
    assert f"could not tell run {fixing}:run-2 that its sandbox slot is given" in caplog.text


async def test_a_waiting_run_gets_its_slot_while_a_system_is_down(repo, goals):  # noqa: F811
    """A run of a task in flight has always started then: the run takes itself up again after the outage."""
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=2)
    fixing = await _in_flight(tasks, admission, started, repo, "g-ana")
    assert _run(fixing, 2) is False
    queued = tasks.add(repo, goal_id="g-ana")

    async def health() -> outside.Health:
        return outside.Health({"model_provider": outside.State("model_provider", down=True, since=0.0)})

    admission.health = health
    result = await admission.pass_once()

    assert _given(fixing, 2)
    assert result.started == [] and result.held == {queued: outside.says("model_provider")}


def test_a_run_that_gives_up_its_wait_leaves_no_row(scheduler):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.repo_area_lock (task_id, repo, area, expires_at) "
            "VALUES ('t-1', 'test/wait', '', now() + interval '5 minutes')"
        )
    assert scheduler.ask_slot("t-1:run-2", "t-1", "t-1", may_wait=True) == Slot(False)
    scheduler.release_slot("t-1:run-2")
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM scheduler.sandbox_slot").fetchone() == (0,)
