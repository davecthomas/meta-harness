"""The Scale and cost page's model: what Muxxy costs and runs with each number of added servers, from the last 7 days'
costs, the servers there are and the limit."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from meta_harness import db, migrations
from meta_harness.costs import added, fleet, restart, scale, sizing, store

from .added_servers import LARGE, NOW, SMALL, one_main_server, there, wants
from .test_added import saved  # noqa: F401 - a fixture

TODAY = date(2026, 12, 9)
A_MONTH = Decimal("30.4")
# Everything but the servers, per day: $60 of AI and $2 of storage.
OTHER = Decimal(62)
# The main server's machine at its hourly price, with no disk recorded, and an added server's machine and disk.
MAIN_COST, SERVER_COST = Decimal("527.57"), Decimal("278.82")


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def conn(saved: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:  # noqa: F811
    """The main server alone, which runs 12, after a week from Dec 1 to Dec 7: $60 of AI a day, and a bill of $50 of
    Compute Engine and $2 of storage a day. Dec 8's bill is still coming in."""
    monkeypatch.setattr(restart, "own_repo", lambda: ("octo/muxxy", ""))
    with one_main_server() as conn:
        conn.execute("DELETE FROM costs.daily_cost")
        costs = [store.Cost(day=date(2026, 12, 8), source="cloud", item="Compute Engine", usd=Decimal("9"))]
        for n in range(7):
            day = date(2026, 12, 1) + timedelta(days=n)
            costs += [
                store.Cost(day=day, source="model", item="task", usd=Decimal("60")),
                store.Cost(day=day, source="cloud", item="Compute Engine", usd=Decimal("50")),
                store.Cost(day=day, source="cloud", item="Cloud Storage", usd=Decimal("2")),
            ]
        store.add(conn, "model", costs, 0)
        yield conn
        conn.execute("DELETE FROM costs.daily_cost")


def _model(conn: psycopg.Connection, wanted: int | None = None, tasks: int | None = 4) -> dict[str, Any]:
    return scale.model(conn, TODAY, lambda first, last: tasks, fleet.read(conn, NOW), wanted)


def _one_is_dearer(conn: psycopg.Connection, prices: dict[str, Any]) -> None:
    """Two servers are there, and the second, which runs 3 tasks, has a machine type that costs more for as many."""
    prices["machines"].append({"machine_type": LARGE, "vcpus": 8, "memory_gib": 64, "usd_per_hour": "0.5241"})
    there(conn, "mh-server-1")
    there(conn, "mh-server-2", runs=3)
    conn.execute("UPDATE scheduler.server SET machine_type = %s WHERE name = 'mh-server-2'", (LARGE,))


def test_each_number_of_servers_costs_the_weeks_other_spending_and_those_servers(conn, saved):  # noqa: F811
    saved["advanced"][added.SETTING] = 900
    found = _model(conn, wanted=1)

    # The 7 days end at the bill's last full day, Dec 7: Dec 8's is still coming in.
    assert (found["from"], found["to"]) == ("2026-12-01", "2026-12-07")
    assert (found["ai_usd"], found["cloud_usd"], found["compute_engine_usd"]) == (420.0, 364.0, 350.0)
    model = found["by_servers"]
    # The bill's Compute Engine cost is what the servers of those days cost, so no number counts it.
    assert model["other_per_month"] == float(OTHER * A_MONTH) == 1884.8
    for n, row in enumerate(model["rows"]):
        servers = MAIN_COST + n * SERVER_COST
        assert row == {
            "servers": n,
            "slots": 12 + 7 * n,
            "servers_per_month": float(servers),
            "per_month": float(servers + OTHER * A_MONTH),
            "per_task": round(float((servers / A_MONTH + OTHER) * 7 / 4), 2),
        }
    assert len(model["rows"]) == 4, "the $900 limit holds 3 servers at $278.82"
    assert model["now"] == model["rows"][0] and model["pick"] == 1 and model["unpriced"] == ""


def test_the_model_reads_the_costs_the_limit_and_the_task_sandboxes_the_rest_of_the_page_reads(conn, saved):  # noqa: F811
    saved["advanced"][added.SETTING] = 1200
    _one_is_dearer(conn, saved[scale.KIND])
    wants(conn, 30)
    kept = fleet.read(conn, NOW)
    assert kept
    sizing.keep(conn, sizing.work_out(conn, kept, sizing.rule()))
    found = scale.answer(conn, NOW, lambda first, last: 4)

    model, box, plan = found["by_servers"], found["autoscale"], found["plan"]
    assert model["now"]["servers"] == 2 and model["now"] == model["rows"][2]
    assert model["now"]["servers_per_month"] == box["usd_per_month"]
    assert model["now"]["slots"] == box["can_run"] == 26
    more = model["rows"][3]["servers_per_month"] - model["now"]["servers_per_month"]
    assert round(more, 2) == box["server"]["usd_per_month"] and box["room_for_one"]
    assert len(model["rows"]) - 1 == box["up_to"] == plan["servers_allowed"]
    assert (plan["servers_wanted"], model["pick"]) == (4, 3), "the limit holds one fewer than the work needs"


def test_the_first_server_to_go_is_the_first_the_model_leaves_out(conn, saved):  # noqa: F811
    saved["advanced"][added.SETTING] = 1200
    _one_is_dearer(conn, saved[scale.KIND])
    left = _model(conn)["by_servers"]["rows"][1]
    assert left["servers_per_month"] == float(MAIN_COST + Decimal("397.38")), "the one with tasks stays"


@pytest.mark.parametrize(
    ("limit", "rows", "pick"),
    # The two servers there cost $557.64.
    [(300, [0, 1], 1), (0, [0], 0), ("unreadable", [0, 1, 2], 2)],
)
def test_the_model_stops_at_what_the_limit_allows_and_still_says_what_there_is(conn, saved, limit, rows, pick):  # noqa: F811
    saved["advanced"][added.SETTING] = -5 if limit == "unreadable" else limit
    there(conn, "mh-server-1")
    there(conn, "mh-server-2")
    model = _model(conn, wanted=4)["by_servers"]
    assert [row["servers"] for row in model["rows"]] == rows
    assert (model["now"]["servers"], model["now"]["slots"]) == (2, 26)
    assert model["pick"] == pick, "Muxxy has no more than the limit allows, whatever the work needs"


def test_with_nothing_to_say_what_the_work_needs_the_model_names_no_pick(conn):
    assert scale.answer(conn, NOW, lambda first, last: 4)["by_servers"]["pick"] is None


def test_with_no_task_delivered_there_is_no_cost_per_task(conn):
    assert all(row["per_task"] is None for row in _model(conn, tasks=None)["by_servers"]["rows"])


def test_a_server_with_no_price_leaves_the_model_out_and_is_named(conn, saved):  # noqa: F811
    machines = saved[scale.KIND]["machines"]
    saved[scale.KIND]["machines"] = [m for m in machines if m["machine_type"] != "e2-highmem-16"]
    model = _model(conn, wanted=1)["by_servers"]
    assert (model["rows"], model["now"], model["unpriced"]) == ([], None, "e2-highmem-16")
    saved[scale.KIND]["machines"] = machines
    there(conn, "mh-server-1")
    conn.execute("UPDATE scheduler.server SET machine_type = 'z9-huge-1' WHERE name = 'mh-server-1'")
    assert _model(conn)["by_servers"]["unpriced"] == "z9-huge-1"
    # A type that left the list still has the price Muxxy ships with.
    conn.execute("UPDATE scheduler.server SET machine_type = %s WHERE name = 'mh-server-1'", (SMALL,))
    saved[scale.KIND]["machines"] = [m for m in machines if m["machine_type"] != SMALL]
    assert _model(conn)["by_servers"]["now"]["servers_per_month"] == float(MAIN_COST + SERVER_COST)


def test_while_what_the_main_server_runs_is_not_known_there_is_no_model(conn):
    conn.execute("DELETE FROM costs.machine_size")
    found = scale.answer(conn, datetime(2026, 12, 9, tzinfo=UTC), lambda first, last: 4)
    assert found["by_servers"] is None and found["ai_usd"] == 420.0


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
