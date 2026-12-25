"""What the Scale and cost page reads of the servers beside its cost model: the sandboxes in use (GET
/v1/costs/scale/now), and each day's demand with the servers it calls for, the memory the runs used and the servers added
and removed (GET /v1/costs/scale)."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from meta_harness import db, migrations
from meta_harness.costs import fleet, machine, restart, scale, sizing, vm_use
from meta_harness.scheduler import admission, slots

from .test_sizing import record

pytestmark = pytest.mark.db

GB = 1024**3
MAIN, SMALL = machine.Size("e2-highmem-16", 12), "e2-highmem-8"
NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
TABLES = (
    "scheduler.demand_minute",
    "scheduler.sandbox_slot",
    "scheduler.task_hold",
    "scheduler.repo_area_lock",
    "scheduler.server",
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


def _answer(conn: Any, now: datetime = NOW) -> dict[str, Any]:
    return scale.answer(conn, now, lambda first, last: 4)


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
    machine.write(conn, MAIN, NOW - timedelta(days=60), None, "x")
    record(conn, date(2026, 12, 4), 12, 2, minutes=12)
    record(conn, date(2026, 12, 10), 11, 4)
    there = fleet.read(conn, NOW)
    assert there is not None
    sizing.keep(conn, sizing.work_out(conn, there, sizing.rule()))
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
    assert (plan["slots_needed"], plan["servers_wanted"], plan["servers_allowed"]) == (14, 1, 1)
    # A console from before added servers stops when this one is missing.
    assert answer["sizes"] == []


def test_with_nothing_recorded_there_is_no_plan_and_no_resize(conn):
    answer = _answer(conn)
    assert answer["plan"] is None and answer["resizes"] == []
    assert answer["demand"]["days_recorded"] == 0 and answer["demand"]["came_from"] == []
    assert answer["memory"] == {"runs": 0, "most_bytes": None, "kept_bytes": 8 * GB, "at_limit": 0}
    assert answer["headroom"] is None


def test_headroom_is_served_from_the_days_the_page_draws_and_the_limit_it_counts_against(conn, monkeypatch):
    # Before the 7 days the figure reads, so the demand chart draws it and headroom leaves it out.
    record(conn, date(2026, 12, 3), 11)
    record(conn, date(2026, 12, 9), 2, 1)
    record(conn, date(2026, 12, 10), 6)
    # Nine minutes of 12, a burst too short for the rule's ten.
    record(conn, date(2026, 12, 8), 12, minutes=9)
    answer = _answer(conn)
    assert max(day["demand"] for day in answer["demand"]["days"]) == 11
    # Six of the 12 that Task sandboxes in use counts against. All were free on the 8th, 75% on the 9th, 50% on the 10th.
    assert vm_use.now(conn)["limit"] == 12
    assert answer["headroom"] == {"percent": 50.0, "busiest": 6, "room": 12, "days": 7, "low": False, "per_day": -25.0}

    monkeypatch.setattr(sizing, "rule", lambda: sizing.Rule(minutes=10, repeat_days=2, days=28, spare_percent=150))
    assert _answer(conn)["headroom"]["low"] is True
    monkeypatch.setattr(vm_use.store, "max_parallel", lambda: 19)
    assert (_answer(conn)["headroom"]["room"], vm_use.now(conn)["limit"]) == (19, 19)


def test_memory_counts_the_runs_with_a_peak_and_those_at_their_limit(conn):
    _slot(conn, "r-1", NOW, released=True, peak=2 * GB, database=GB)
    _slot(conn, "r-2", NOW, released=True, peak=6 * GB)
    _slot(conn, "r-3", NOW)
    _slot(conn, "r-4", NOW - timedelta(days=40), released=True, peak=6 * GB, database=2 * GB)
    assert _answer(conn)["memory"] == {"runs": 2, "most_bytes": 6 * GB, "kept_bytes": 8 * GB, "at_limit": 1}


def _said(entry: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(entry[name] for name in ("added", "removed", "asked_by", "outcome", "slots"))


def test_an_ask_for_servers_is_listed_as_what_it_adds_and_removes_and_never_as_a_resize(conn):
    """One entry for an ask and the change it led to."""
    one, two = ({f"mh-server-{n}": SMALL for n in numbers} for numbers in ((1,), (1, 2)))
    machine.write(conn, MAIN, NOW - timedelta(days=60), None, "x")
    times = [NOW - timedelta(days=20 - n) for n in range(10)]

    def ask(at: datetime, wanted: dict[str, str], by: str, outcome: str | None, settled: datetime | None) -> None:
        conn.execute(
            "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by, servers, tries, outcome, settled_at) "
            "VALUES (%s, 'e2-highmem-16', %s, %s, 1, %s, %s)",
            (at, by, Jsonb(wanted), outcome, settled),
        )

    def there(at: datetime, wanted: dict[str, str]) -> None:
        size = MAIN.with_servers({name: machine.added(kind, 7) for name, kind in wanted.items()})
        machine.write(conn, size, at, machine.last(conn), "planner")

    ask(times[0], one, "ada", "done", times[1])
    there(times[1], one)
    ask(times[2], two, restart.AUTO, "failed", times[3])
    ask(times[4], {"mh-server-3": SMALL}, restart.AUTO, "done", times[5])
    there(times[5], {"mh-server-3": SMALL})
    # Somebody deleted that server on Google Cloud.
    there(times[6], {})
    ask(times[7], {}, "bo", "canceled", times[8])
    ask(times[9], {"mh-server-4": SMALL}, "bo", None, None)

    found = _answer(conn)["resizes"]
    assert [_said(entry) for entry in found] == [
        (["Server 4"], [], "bo", None, None),
        # Bo's ask for none, with none there, changed nothing, so it is not listed.
        ([], ["Server 3"], None, "done", 12),
        (["Server 3"], ["Server 1"], "auto-scaling", "done", 19),
        (["Server 2"], [], "auto-scaling", "failed", None),
        (["Server 1"], [], "ada", "done", 19),
    ]
    assert [entry["at"] for entry in found[1:3]] == [times[6].isoformat(), times[5].isoformat()]
    assert {(entry["machine_type"], entry["from_machine_type"]) for entry in found} == {("e2-highmem-16",) * 2}


def test_a_resize_of_the_main_server_from_before_keeps_its_machine_types(conn):
    small, large = machine.Size("e2-highmem-8", 4), machine.Size("n2-highmem-32", 28)
    machine.write(conn, MAIN, NOW - timedelta(days=200), None, "x")
    machine.write(conn, small, NOW - timedelta(days=30), MAIN, "a deploy")
    done = NOW - timedelta(days=8)
    for at, kind, by, outcome, settled in (
        (done - timedelta(days=1), "e2-highmem-16", "ada", "replaced", done - timedelta(minutes=9)),
        (done - timedelta(minutes=9), "n2-highmem-32", "ada", "done", done + timedelta(seconds=1)),
        (NOW - timedelta(hours=1), "e2-highmem-8", restart.AUTO, "canceled", NOW),
    ):
        conn.execute(
            "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by, outcome, settled_at) VALUES (%s, %s, %s, %s, %s)",
            (at, kind, by, outcome, settled),
        )
    machine.write(conn, large, done, small, "x")
    found = _answer(conn)["resizes"]
    assert [
        (entry["machine_type"], entry["from_machine_type"], entry["asked_by"], entry["outcome"]) for entry in found
    ] == [
        ("e2-highmem-8", "n2-highmem-32", "auto-scaling", "canceled"),
        ("n2-highmem-32", "e2-highmem-8", "ada", "done"),
        ("e2-highmem-16", "e2-highmem-8", "ada", "replaced"),
        ("e2-highmem-8", "e2-highmem-16", None, "done"),
    ]
    assert all(entry["added"] == entry["removed"] == [] for entry in found)
    assert found[1]["at"] == done.isoformat()


def test_who_asked_for_a_resize_is_told_only_to_a_reader_of_the_users(conn, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meta_harness import access_levels, owners

    now = datetime.now(UTC)
    machine.write(conn, MAIN, now - timedelta(days=60), None, "x")
    machine.write(conn, machine.Size("e2-highmem-8", 4), now - timedelta(days=3), MAIN, "a deploy")
    restart.ask_servers(conn, {"mh-server-1": SMALL}, "ada@example.com", now - timedelta(hours=1))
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
