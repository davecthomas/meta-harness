"""What the Scale and cost page reads of the VM beside each size's cost: the sandboxes in use (GET
/v1/costs/scale/now), and each day's demand with the size it calls for, the memory the runs used and the VM's resizes
(GET /v1/costs/scale)."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from meta_harness import db, migrations
from meta_harness.costs import machine, restart, scale, sizing, vm_use
from meta_harness.scheduler import admission, slots

from .test_sizing import record

pytestmark = pytest.mark.db

GB = 1024**3
NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
TABLES = (
    "scheduler.demand_minute",
    "scheduler.sandbox_slot",
    "scheduler.task_hold",
    "scheduler.repo_area_lock",
    "costs.size_plan",
    "costs.machine_size",
    "costs.size_ask",
)


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def conn(monkeypatch):
    # A sandbox of 6 GB and its database of 2: 8 GB a run.
    monkeypatch.setattr(scale, "_profiles", lambda: {"lean": {"resources": {"memory_gb": 6}}})
    monkeypatch.setattr(sizing, "rule", lambda: sizing.Rule(minutes=10, repeat_days=2, days=28))
    monkeypatch.setattr(vm_use.store, "max_parallel", lambda: 12)
    with db.connect(autocommit=True) as conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        yield conn
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        admission.set_draining(False, "test", None)


class Events:
    """The scheduler's drain events, as the event service gives them."""

    def __init__(self, *switches: tuple[datetime, str]) -> None:
        self.rows = [{"time_utc": at.isoformat(), "payload": {"mode": mode}} for at, mode in switches]
        self.asked: list[dict[str, Any]] = []

    def emit(self, *args: Any, **fields: Any) -> str:
        return "e"

    def read(self, from_position: int, limit: int, before_position: int | None = None, **filters: str) -> dict:
        self.asked.append(filters)
        return {"events": self.rows}


def _slot(
    conn: Any,
    run_id: str,
    asked_at: datetime,
    given: bool = True,
    released: bool = False,
    peak: int | None = None,
    database: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO scheduler.sandbox_slot (run_id, task_id, workflow_id, asked_at, given_at, released_at, "
        "sandbox_limit_bytes, sandbox_peak_bytes, database_peak_bytes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            run_id,
            run_id,
            run_id,
            asked_at,
            asked_at if given else None,
            asked_at if released else None,
            6 * GB,
            peak,
            database,
        ),
    )


def _answer(conn: Any, events: Any = None, now: datetime = NOW) -> dict[str, Any]:
    return scale.answer(conn, now, lambda first, last: 4, events)


def test_now_is_the_slot_table_the_queue_and_the_drain(conn):
    at = datetime.now(UTC)
    _slot(conn, "r-1", at)
    _slot(conn, "r-2", at)
    _slot(conn, "r-3", at, released=True)
    _slot(conn, "r-4", at - timedelta(minutes=4), given=False)
    for task, kind in (("t-1", "system_parallel"), ("t-2", "overlap")):
        conn.execute(
            "INSERT INTO scheduler.task_hold (task_id, kind, reason, detail, since, last_checked) "
            "VALUES (%s, %s, 'x', '{}', now() - interval '1 minute', now())",
            (task, kind),
        )
    found = vm_use.now(conn)
    assert found["sandboxes"] == slots.held(conn) == 2 and found["limit"] == 12
    assert found["waiting"] == 2, "the run with no slot and the task held for the limit; an overlap wants no sandbox"
    assert found["longest_wait_since"] == (at - timedelta(minutes=4)).isoformat(), "the page counts it up from there"
    assert found["tasks_in_flight"] == 0 and found["drain"] is None

    admission.set_draining(True, "deploy", "a deploy replaces the VM")
    drain = vm_use.now(conn)["drain"]
    assert (drain["by"], drain["why"], drain["until"]) == ("deploy", "a deploy replaces the VM", None)
    assert drain["since"]


def test_with_nothing_waiting_no_wait_began(conn):
    found = vm_use.now(conn)
    assert (found["sandboxes"], found["waiting"], found["longest_wait_since"]) == (0, 0, None)
    # The page reads it on its own, so the slow answer is not worked out at every task's change.
    assert "now" not in _answer(conn)


def test_a_days_entry_is_the_demand_the_rule_reads(conn):
    machine.add(conn, Events(), machine.Size("e2-highmem-16", 12), NOW - timedelta(days=60), None, "x")
    record(conn, date(2026, 12, 4), 12, 2, minutes=12)
    record(conn, date(2026, 12, 10), 11, 4)
    sizing.keep(conn, sizing.work_out(conn, NOW)[0])
    answer = _answer(conn)
    demand = answer["demand"]
    assert len(demand["days"]) == demand["days_read"] == 28 and demand["days_recorded"] == 2
    [fourth] = [day for day in demand["days"] if day["day"] == "2026-12-04"]
    assert fourth == {
        "day": "2026-12-04",
        "recorded": True,
        "demand": 14,
        "alive": 12,
        "waiting": 2,
        "slots": 12,
        "waited_minutes": 12,
    }
    assert demand["days"][0] == {
        "day": "2026-11-13",
        "recorded": False,
        "demand": 0,
        "alive": 0,
        "waiting": 0,
        "slots": None,
        "waited_minutes": 0,
    }
    assert (demand["spare_percent"], demand["slots_with_spare"]) == (0, 14)
    assert demand["slots_needed"] == 14 and demand["came_from"] == ["2026-12-04", "2026-12-10"]
    assert (demand["minutes"], demand["repeat_days"]) == (10, 2)

    plan = answer["plan"]
    assert plan["case"] == "larger" and plan["slots_needed"] == 14
    [picked] = [size for size in answer["sizes"] if size["machine_type"] == plan["machine_type"]]
    assert picked["slots"] >= 14
    # Every field the page read before is still there.
    assert {"sizes", "current", "busiest", "from", "to", "other_per_day", "delivered"} <= set(answer)


def test_with_nothing_recorded_there_is_no_plan_and_no_resize(conn):
    answer = _answer(conn)
    assert answer["plan"] is None and answer["resizes"] == []
    assert answer["demand"]["days_recorded"] == 0 and answer["demand"]["came_from"] == []
    assert answer["memory"] == {"runs": 0, "most_bytes": None, "kept_bytes": 8 * GB, "at_limit": 0}


def test_memory_counts_the_runs_with_a_peak_and_those_at_their_limit(conn):
    _slot(conn, "r-1", NOW, released=True, peak=2 * GB, database=GB)
    _slot(conn, "r-2", NOW, released=True, peak=6 * GB)
    _slot(conn, "r-3", NOW)
    _slot(conn, "r-4", NOW - timedelta(days=40), released=True, peak=6 * GB, database=2 * GB)
    assert _answer(conn)["memory"] == {"runs": 2, "most_bytes": 6 * GB, "kept_bytes": 8 * GB, "at_limit": 1}


def test_an_ask_and_the_change_it_led_to_are_one_resize(conn):
    small, vm, large = (
        machine.Size("e2-highmem-8", 4),
        machine.Size("e2-highmem-16", 12),
        machine.Size("n2-highmem-32", 28),
    )
    machine.add(conn, Events(), vm, NOW - timedelta(days=200), None, "x")
    machine.add(conn, Events(), small, NOW - timedelta(days=30), vm, "a deploy")
    restart.ask(conn, "e2-highmem-16", "ada", NOW - timedelta(days=9))
    restart.ask(conn, "n2-highmem-32", "ada", NOW - timedelta(days=8))
    done = NOW - timedelta(days=8) + timedelta(minutes=9)
    machine.add(conn, Events(), large, done, small, "x")
    restart.settle(conn, "n2-highmem-32", done)
    restart.ask(conn, "e2-highmem-8", "bo", NOW - timedelta(hours=1))
    # An ask for the servers that hold only task sandboxes resizes nothing, so it is not among them.
    restart.ask_servers(conn, {"mh-server-1": "e2-highmem-8"}, "ada", NOW - timedelta(minutes=30))
    events = Events(
        # A drain whose end has no record, then the resize's own, which ends as the VM boots.
        (done - timedelta(days=1), "drain"),
        (done - timedelta(minutes=5), "drain"),
        (done - timedelta(minutes=1), "off"),
        (NOW - timedelta(days=2), "drain"),
        (NOW - timedelta(days=2) + timedelta(minutes=30), "off"),
    )

    found = _answer(conn, events)["resizes"]
    said = [
        (r["machine_type"], r["from_machine_type"], r["asked_by"], r["outcome"], r["stopped_seconds"]) for r in found
    ]
    assert said == [
        ("e2-highmem-8", "n2-highmem-32", "bo", None, None),
        ("n2-highmem-32", "e2-highmem-8", "ada", "done", 240),
        ("e2-highmem-16", "e2-highmem-8", "ada", "replaced", None),
        ("e2-highmem-8", "e2-highmem-16", None, "done", None),
    ]
    assert found[1]["at"] == done.isoformat()
    assert events.asked[0]["event_type"] == "kill_switch_changed"


def test_who_asked_for_a_resize_is_told_only_to_a_reader_of_the_users(conn, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meta_harness import access_levels, owners

    vm, small = machine.Size("e2-highmem-16", 12), machine.Size("e2-highmem-8", 4)
    now = datetime.now(UTC)
    machine.add(conn, Events(), vm, now - timedelta(days=60), None, "x")
    machine.add(conn, Events(), small, now - timedelta(days=3), vm, "a deploy")
    restart.ask(conn, "e2-highmem-16", "ada@example.com", now - timedelta(hours=1))
    app = FastAPI()
    scale.register(app, lambda: "pat@example.com", lambda first, last: 1)
    reads: dict[str, bool] = {}
    monkeypatch.setattr(owners, "reads_area", lambda area: reads[area])
    with TestClient(app) as client:
        reads[access_levels.USERS] = True
        told = client.get("/v1/costs/scale").json()["resizes"]
        reads[access_levels.USERS] = False
        untold = client.get("/v1/costs/scale").json()["resizes"]

    assert [r.get("asked_by", "left out") for r in told] == ["ada@example.com", None]
    # A person asked for the first, so their name is left out. Nobody asked for the second, and it still says so.
    assert [r.get("asked_by", "left out") for r in untold] == ["left out", None]
    assert [{**r, "asked_by": None} for r in untold] == [{**r, "asked_by": None} for r in told]


def test_auto_scaling_is_no_person_so_every_viewer_is_told_it_asked():
    from meta_harness.costs import resizes

    entries = [{"asked_by": restart.AUTO, "tries": 0}, {"asked_by": "ada@example.com", "tries": 1}, {"asked_by": None}]
    assert resizes.unnamed(entries) == [{"asked_by": restart.AUTO, "tries": 0}, {"tries": 1}, {"asked_by": None}]


def test_the_resizes_are_listed_while_the_event_service_does_not_answer(conn):
    class Down(Events):
        def read(self, *args: Any, **filters: Any) -> dict:
            raise RuntimeError("the event service did not answer")

    machine.add(conn, Events(), machine.Size("e2-highmem-16", 12), NOW - timedelta(days=60), None, "x")
    machine.add(
        conn, Events(), machine.Size("e2-highmem-8", 4), NOW - timedelta(days=3), machine.Size("e2-highmem-16", 12), "x"
    )
    [only] = _answer(conn, Down())["resizes"]
    assert only["outcome"] == "done" and only["stopped_seconds"] is None
