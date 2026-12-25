"""What the servers that hold only task sandboxes may cost: a server's cost per month, the machine type Muxxy picks, and
the one check of the limit that every way to add a server goes through."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from meta_harness import db, errors, migrations
from meta_harness.config import store as config
from meta_harness.costs import added, restart, scale
from meta_harness.scheduler import servers

SMALL = "e2-highmem-8"
ONE = {"mh-server-1": SMALL}
TWO = {"mh-server-1": SMALL, "mh-server-2": SMALL}
T0 = datetime(2026, 12, 24, 12, tzinfo=UTC)


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, Any]]:
    """The configuration as it is saved, by kind, for the test to change. A sandbox may use 6 GB."""
    kinds: dict[str, dict[str, Any]] = {"advanced": {}, scale.KIND: scale.seed()}

    def read(kind: str) -> dict[str, Any]:
        found = kinds[kind]
        if found.get("unreadable"):
            raise RuntimeError("no database")
        return found

    monkeypatch.setattr(config, "current_document", read)
    monkeypatch.setattr(scale, "_profiles", lambda: {"lean": {"resources": {"memory_gb": 6}}})
    return kinds


def test_a_server_costs_its_machine_and_its_disk_per_month(saved) -> None:
    assert scale.server_per_month(SMALL) == Decimal("278.82"), "$263.82 for the machine, and 150 GB at $0.10"
    del saved[scale.KIND][scale.DISK_KEY]
    assert scale.server_per_month(SMALL) == Decimal("278.82"), "a list saved before the field has the list price"
    saved[scale.KIND][scale.DISK_KEY] = "0.20"
    assert scale.server_per_month(SMALL) == Decimal("293.82")
    assert scale.server_per_month("e2-highmem-16", disk_gb=0) == Decimal("527.57")
    assert scale.server_per_month("z9-huge-1") is None


@pytest.mark.parametrize("price", ["free", "0", "-1", "11", True])
def test_the_disks_price_is_checked_as_the_list_is_saved(price: Any) -> None:
    [reason] = scale.check({**scale.seed(), scale.DISK_KEY: price})
    assert reason.startswith("disk_usd_per_gb_month needs the price of a GB of disk per month in dollars")


def test_the_disk_a_server_is_made_with_is_the_one_its_cost_counts() -> None:
    stack = (scale.PATH.parents[1] / "deploy/terraform/release/main.tf").read_text()
    server = stack.split('resource "google_compute_instance" "server"')[1]
    assert f"size = {scale.ADDED_DISK_GB}" in server and 'type = "pd-balanced"' in server


def test_a_new_server_has_the_lowest_price_per_task_sandbox_among_those_that_hold_one_to_eight(saved) -> None:
    kind = added.budget().kind
    assert kind and (kind.machine_type, kind.room, kind.usd_per_month) == (SMALL, 7, Decimal("278.82"))
    # A larger type costs less for each task sandbox, and holds too many runs to lose at once.
    listed = {"vcpus": 8, "memory_gib": 256, "usd_per_hour": "0.40"}
    saved[scale.KIND]["machines"].append({"machine_type": "x9-large-32", **listed})
    assert (added.budget().kind or kind).machine_type == SMALL
    saved[scale.KIND]["machines"].append({"machine_type": "x9-small-8", **listed, "memory_gib": 64})
    assert (added.budget().kind or kind).machine_type == SMALL, "$0.40 per hour for as many is more"
    saved[scale.KIND]["machines"][-1]["usd_per_hour"] = "0.30"
    assert (added.budget().kind or kind).machine_type == "x9-small-8"
    saved[scale.KIND]["machines"] = [{"machine_type": "x9-large-32", **listed}]
    assert added.budget().kind is None


def test_the_limit_starts_at_one_server_and_its_highest_holds_five(saved) -> None:
    assert added.budget().limit == 300 and added.budget().more({}) == 1 and added.budget().more(ONE) == 0
    saved["advanced"][added.SETTING] = 1500
    assert added.budget().more({}) == 5 and added.budget().more(TWO) == 3
    saved["advanced"][added.SETTING] = 0
    assert added.budget().more({}) == 0


def test_servers_go_in_the_order_given_until_the_rest_fit(saved) -> None:
    found = added.budget()
    assert found.fitting(TWO, ["mh-server-2", "mh-server-1"]) == ONE
    assert found.fitting(ONE, ["mh-server-1"]) == ONE
    saved["advanced"][added.SETTING] = 0
    assert added.budget().fitting(TWO, ["mh-server-2", "mh-server-1"]) == {}


@pytest.mark.parametrize("left", ["unreadable", "refused"])
def test_a_limit_that_cannot_be_read_adds_no_server_and_removes_none(saved, left: str) -> None:
    """Its default would be more than a sysadmin who saved $0 allows."""
    saved["advanced"] = {"unreadable": True} if left == "unreadable" else {added.SETTING: -5}
    found = added.budget()
    assert found.limit is None and found.more({}) == 0 and found.fitting(TWO, TWO) == TWO
    with pytest.raises(errors.SettingError, match="cannot read the most to spend") as refused:
        added.check(found, ONE, [])
    assert refused.value.fix_field == added.SETTING
    added.check(found, ONE, list(TWO))


def test_a_server_whose_type_left_machine_prices_still_counts(saved) -> None:
    saved[scale.KIND]["machines"] = [m for m in saved[scale.KIND]["machines"] if m["machine_type"] != SMALL]
    assert added.budget().cost(ONE) == Decimal("278.82"), "at the price Muxxy ships with"
    other = {"mh-server-1": "z9-huge-1"}
    assert added.budget().cost(other) is None and added.budget().more(other) == 0
    with pytest.raises(errors.SettingError, match="no price for z9-huge-1"):
        added.check(added.budget(), {**other, "mh-server-2": "e2-standard-16"}, list(other))
    added.check(added.budget(), {}, list(other))


# The check, where every ask is written down.


@pytest.fixture
def conn(saved) -> Iterator[psycopg.Connection]:
    try:
        with db.connect() as first:
            migrations.apply(first)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with db.connect(autocommit=True) as found:
        for table in ("costs.size_ask", "costs.machine_size", "scheduler.server", "scheduler.sandbox_slot"):
            found.execute(f"DELETE FROM {table}")
        yield found
        for table in ("costs.size_ask", "scheduler.server"):
            found.execute(f"DELETE FROM {table}")


def _asks(conn: psycopg.Connection) -> list[Any]:
    return [row[0] for row in conn.execute("SELECT servers FROM costs.size_ask ORDER BY asked_at").fetchall()]


@pytest.mark.db
def test_no_ask_is_written_down_for_more_than_the_limit(conn: psycopg.Connection, saved) -> None:
    with pytest.raises(added.OverLimit, match="2 more servers go over the \\$300 limit. Raise Most to spend on added"):
        restart.ask_servers(conn, {**TWO, "mh-server-3": SMALL}, "ada", T0)
    assert _asks(conn) == []
    restart.ask_servers(conn, ONE, "ada", T0)
    # Another beside the one asked for: an ask names every server, so a second one cannot pass the limit with the first.
    with pytest.raises(added.OverLimit, match="Another server goes over the \\$300 limit"):
        restart.ask_servers(conn, TWO, "ada", T0 + timedelta(seconds=1))
    servers.there_are({"mh-server-1": ("10.10.1.2", SMALL)})
    with pytest.raises(added.OverLimit):
        restart.ask_servers(conn, TWO, "ada", T0 + timedelta(seconds=2))
    assert _asks(conn) == [ONE]


@pytest.mark.db
def test_the_limit_holds_to_the_cent(conn: psycopg.Connection, saved, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server costs $278.82: a limit of a cent less than that holds none, and one of exactly that holds it."""
    found = added.budget()
    for limit, holds in (("278.81", False), ("278.82", True)):
        held = added.Budget(Decimal(limit), found.kind, found.kinds)
        monkeypatch.setattr(added, "budget", lambda held=held: held)
        assert (held.more({}), held.allows(ONE, [])) == (int(holds), holds)
        if holds:
            restart.ask_servers(conn, ONE, "ada", T0)
        else:
            with pytest.raises(added.OverLimit):
                restart.ask_servers(conn, ONE, "ada", T0)
    assert _asks(conn) == [ONE]


@pytest.mark.db
def test_servers_that_are_all_there_and_pass_the_limit_are_no_ask_either(conn: psycopg.Connection, saved) -> None:
    """A deploy makes a server again that was deleted by hand, so an ask for it could pass the limit."""
    servers.there_are({name: (f"10.10.1.{n}", SMALL) for n, name in enumerate([*TWO, "mh-server-3"], 2)})
    with pytest.raises(added.OverLimit):
        restart.ask_servers(conn, TWO, "ada", T0)
    restart.ask_servers(conn, ONE, "ada", T0)


@pytest.mark.db
def test_a_deploy_takes_no_ask_the_limit_no_longer_allows(conn: psycopg.Connection, saved) -> None:
    saved["advanced"][added.SETTING] = 600
    restart.ask_servers(conn, TWO, "ada", T0)
    saved["advanced"][added.SETTING] = 300
    assert restart.servers_for_deploy(conn, T0) is None
    assert conn.execute("SELECT tries, outcome FROM costs.size_ask").fetchone() == (0, None), "and it counts no try"
    saved["advanced"][added.SETTING] = 600
    assert restart.servers_for_deploy(conn, T0) == TWO
