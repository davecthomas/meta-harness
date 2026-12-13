"""The Scale and cost page's model: each machine type's run slots and cost from the last 7 days' costs."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import db, migrations, said
from meta_harness.config import kinds
from meta_harness.config import store as config_store
from meta_harness.costs import machine, scale, store


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def clean(monkeypatch):
    with db.connect(autocommit=True) as conn:
        for table in ("daily_cost", "machine_size", "run_span"):
            conn.execute(f"DELETE FROM costs.{table}")
    # A sandbox of 6 GB and its database of 2: 8 GB a run. The task policy names no system_parallel, so System
    # health keeps the scheduler's default of 2 slots.
    monkeypatch.setattr(scale, "_profiles", lambda: {"lean": {"resources": {"memory_gb": 6}}})
    _policy(monkeypatch, {})


def _policy(monkeypatch, named: dict) -> None:
    """The task policy the page reads, with what it names for System health's slots. Every other kind is read as
    the store has it."""
    read = config_store.current_document

    def current(kind: str) -> dict:
        return {"max_parallel": 10, **named} if kind == "task_policy" else read(kind)

    monkeypatch.setattr(config_store, "current_document", current)


class Events:
    def emit(self, *args, **kwargs):
        return "1"


def _week(conn) -> None:
    """Dec 1 to Dec 7: $60 of AI a day, and a bill of $50 of Compute Engine and $2 of storage a day. Dec 8's bill is
    still coming in. The VM ran on e2-standard-32 and moved to n2-standard-48 on Dec 4. Three user tasks ran at once
    on Dec 5."""
    costs = []
    for n in range(7):
        day = date(2026, 12, 1) + timedelta(days=n)
        costs += [
            store.Cost(day=day, source="model", item="task", usd=Decimal("60")),
            store.Cost(day=day, source="cloud", item="Compute Engine", usd=Decimal("50")),
            store.Cost(day=day, source="cloud", item="Cloud Storage", usd=Decimal("2")),
        ]
    costs.append(store.Cost(day=date(2026, 12, 8), source="cloud", item="Compute Engine", usd=Decimal("9")))
    store.record(conn, costs)
    machine.add(conn, Events(), machine.Size("e2-standard-32", 12), datetime(2026, 11, 1, tzinfo=UTC), None, "x")
    machine.add(
        conn,
        Events(),
        machine.Size("n2-standard-48", 14),
        datetime(2026, 12, 4, 17, 37, tzinfo=UTC),
        machine.Size("e2-standard-32", 12),
        "x",
    )
    for n, (start, end) in enumerate([("10:00", "11:30"), ("10:15", "10:45"), ("10:20", "12:00"), ("13:00", "14:00")]):
        conn.execute(
            "INSERT INTO costs.run_span (run_id, workflow, first_at, last_at) VALUES (%s, 1, %s, %s)",
            (f"t-{n}:run-1", f"2026-12-05T{start}:00Z", f"2026-12-05T{end}:00Z"),
        )


def test_each_size_costs_the_weeks_other_spending_and_its_own_machine(clean):
    with db.connect(autocommit=True) as conn:
        _week(conn)
        found = scale.model(conn, date(2026, 12, 9), lambda first, last: 4)

    # The 7 days end at the bill's last full day, Dec 7: Dec 8's is still coming in.
    assert (found["from"], found["to"]) == ("2026-12-01", "2026-12-07")
    # Everything but the VM: the AI and the bill apart from Compute Engine, whatever the VM ran at.
    other = Decimal(420 + 14) / 7
    assert found["other_per_day"] == round(float(other), 2)
    sizes = {s["machine_type"]: s for s in found["sizes"]}
    highmem = sizes["e2-highmem-16"]
    per_day = other + Decimal("0.7231") * 24
    assert highmem["per_month"] == round(float(per_day * Decimal("30.4")), 2)
    assert highmem["per_task"] == round(float(per_day * 7 / 4), 2)
    # 98% of 128 GiB less 16 for the services, over 8 a run, less one for a deploy's smoke task.
    assert (highmem["slots"], highmem["user_slots"]) == (12, 10)
    assert found["busiest"] == {"at": "2026-12-05T10:00:00+00:00", "tasks": 3}
    assert sizes["e2-highmem-8"]["slots"] == 4 and sizes["e2-highmem-8"]["waits"] == 1
    assert highmem["waits"] == 0
    assert found["current"] == {"machine_type": "n2-standard-48", "slots": 14} and sizes["n2-standard-48"]["current"]
    assert [s["slots"] for s in found["sizes"]] == sorted(s["slots"] for s in found["sizes"])
    assert found["compute_engine_usd"] == 350.0 and found["ai_usd"] == 420.0 and found["delivered"] == 4


def test_a_task_policy_that_names_no_system_parallel_keeps_the_schedulers_slots_on_every_size(clean):
    with db.connect(autocommit=True) as conn:
        _week(conn)
        found = scale.model(conn, date(2026, 12, 9), lambda first, last: 4)

    assert found["system_slots"] == kinds.system_parallel({}) == 2
    assert all(s["user_slots"] == max(s["slots"] - 2, 0) for s in found["sizes"])


def test_a_task_policy_that_names_its_system_parallel_keeps_that_many(clean, monkeypatch):
    _policy(monkeypatch, {"system_parallel": 0})
    with db.connect(autocommit=True) as conn:
        _week(conn)
        found = scale.model(conn, date(2026, 12, 9), lambda first, last: 4)

    assert found["system_slots"] == 0
    assert all(s["user_slots"] == s["slots"] for s in found["sizes"])


def test_with_no_task_delivered_there_is_no_cost_per_task(clean):
    with db.connect(autocommit=True) as conn:
        _week(conn)
        found = scale.model(conn, date(2026, 12, 9), lambda first, last: None)
    assert all(s["per_task"] is None for s in found["sizes"])


def test_the_price_list_is_checked_entry_by_entry():
    assert scale.check(scale.seed()) == []
    bad = {
        "region": "",
        "machines": [
            {"machine_type": "e2-highmem-16", "vcpus": 16, "memory_gib": 128, "usd_per_hour": "0.72"},
            {"machine_type": "e2-highmem-16", "vcpus": 0, "memory_gib": 1.5, "usd_per_hour": "free"},
        ],
    }
    assert scale.check(bad) == [
        "region needs the Google Cloud region the prices are for, such as us-central1",
        "machines.2.machine_type needs a machine type no other entry has",
        "machines.2.vcpus needs the machine's CPUs, a whole number from 1 to 1000",
        "machines.2.memory_gib needs the machine's memory in GiB, a whole number from 1 to 12000",
        "machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0",
    ]


def test_only_an_admin_sees_the_model(clean):
    admin = {"yes": True}
    app = FastAPI()
    said.install_scrubber(app)
    scale.register(app, lambda: admin["yes"], lambda first, last: 1)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/v1/costs/scale").status_code == 200
        admin["yes"] = False
        refused = client.get("/v1/costs/scale")
    assert refused.status_code == 403 and "only an admin" in refused.text
