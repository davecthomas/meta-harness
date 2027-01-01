"""Auto-scaling: the planner's pass over the servers that hold only task sandboxes. It settles, asks, replaces and
starts deploys, with auto-scaling on or off, never past the limit and never at the cost of a running task."""

import asyncio
import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import jsonschema
import psycopg
import pytest

from meta_harness import code_hosts, db, migrations
from meta_harness.costs import added, autoscale, fleet, machine, restart, sizing
from meta_harness.events import types
from meta_harness.scheduler import servers

from .added_servers import (
    HOUR,
    KINDS,
    MINUTE,
    NOW,
    SMALL,
    Planner,
    asks,
    deploy_ends,
    deploy_takes,
    ends,
    gone,
    holds,
    one_main_server,
    recorded,
    there,
    wants,
)

pytestmark = pytest.mark.db

ONE, TWO, THREE = "mh-server-1", "mh-server-2", "mh-server-3"
DAY = timedelta(hours=24)


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    with one_main_server() as conn:
        yield conn


@pytest.fixture
def planner(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Planner:
    return Planner(monkeypatch)


def _sizes(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    """Each size recorded: the main server's machine type, what all the servers hold, and the added ones' names."""
    rows = conn.execute("SELECT machine_type, slots, servers FROM costs.machine_size ORDER BY changed_at").fetchall()
    return [(kind, slots, sorted(added or {})) for kind, slots, added in rows]


def _stands(conn: psycopg.Connection, planner: Planner) -> autoscale.Standing:
    found = fleet.read(conn, planner.now)
    assert found is not None
    return autoscale.standing(found, sizing.kept(conn), sizing.rule())


# What production does once this is deployed: auto-scaling is on, with the main server alone, which holds 12.


def test_production_adds_no_server_while_the_main_one_holds_the_demand_and_its_spare(conn, planner):
    planner.spare = 15
    wants(conn, 10)
    for _ in range(4):
        assert planner.turn(after=DAY) == ""
    assert asks(conn) == [] and planner.deploys == []


def test_production_cancels_an_open_ask_to_resize_the_main_server_and_no_deploy_takes_it(conn, planner):
    conn.execute(
        "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by, when_quiet) VALUES (%s, 'n2-highmem-32', %s, true)",
        (NOW - HOUR, restart.AUTO),
    )
    wants(conn, 10)
    assert planner.turn() == ""
    [row] = conn.execute("SELECT machine_type, outcome, tries FROM costs.size_ask").fetchall()
    assert row == ("n2-highmem-32", "canceled", 0)
    assert deploy_takes(conn, NOW) is None and planner.deploys == []


@pytest.mark.parametrize("sandboxes", [0, 1, 3, 10])
def test_production_never_makes_the_main_server_smaller(conn, planner, sandboxes):
    """The rule before this picked a smaller machine for this demand, which restarts the main server."""
    wants(conn, sandboxes)
    planner.turn()
    planner.turn(after=DAY)
    assert conn.execute("SELECT count(*) FROM costs.size_ask").fetchone() == (0,)
    assert planner.deploys == [] and _sizes(conn) == [("e2-highmem-16", 12, [])]


def test_production_adds_one_server_when_the_demand_calls_for_it_and_leaves_the_main_one_alone(conn, planner):
    """11 task sandboxes and 15% more is 13, one more than the main server holds. The $300 limit holds one server."""
    planner.spare = 15
    wants(conn, 11, days=7)
    assert planner.turn() == "adding"
    assert asks(conn) == [([ONE], "auto-scaling", None)]
    # The deploy is given no machine type, so it keeps the main server's.
    assert planner.deploys == [{}]
    [event] = planner.sent("vm_size_planned")
    assert (event["machine_type"], event["from_machine_type"]) == ("e2-highmem-16", "e2-highmem-16")
    assert (event["slots"], event["from_slots"], event["waits"]) == (19, 12, "adding")

    # However much the work wants, the limit holds.
    wants(conn, 60)
    assert planner.turn(after=MINUTE) == "adding"
    assert deploy_takes(conn, planner.now) == {ONE: SMALL}
    there(conn, ONE)
    assert planner.turn(after=10 * MINUTE) == "limit"
    planner.turn(after=3 * DAY)
    assert asks(conn) == [([ONE], "auto-scaling", "done")] and len(planner.deploys) == 1
    assert _sizes(conn) == [("e2-highmem-16", 12, []), ("e2-highmem-16", 19, [ONE])]


# When the pass runs with no event.


def _due(planner: Planner) -> timedelta:
    left = autoscale.until_due()
    assert left is not None
    return timedelta(seconds=round(left))


def test_with_nothing_open_the_plan_waits_for_the_next_day_and_for_demand_to_have_held(conn, planner):
    assert planner.turn() == "" and _due(planner) == 6 * HOUR, "the next UTC day, from 18:00"
    # The demand as a pass left it a minute ago. 10 minutes of it make a level.
    conn.execute(
        "INSERT INTO scheduler.demand_minute (minute, alive, waiting, in_flight, slots, by_sandbox, last_alive, "
        "last_waiting) VALUES (%s, 3, 0, 3, 12, true, 3, 0)",
        (NOW - MINUTE,),
    )
    planner.turn()
    assert _due(planner) == 9 * MINUTE
    planner.turn(after=9 * MINUTE)
    assert _due(planner) == 6 * HOUR - 9 * MINUTE, "that turn had it, so it counts no more"


def test_while_a_deploy_may_run_for_an_ask_the_plan_looks_every_five_minutes(conn, planner):
    """Google Cloud tells Muxxy nothing of the servers a deploy makes or deletes, and no event says that it is over."""
    planner.spare = 15
    wants(conn, 11, days=7)
    assert planner.turn() == "adding" and _due(planner) == 5 * MINUTE
    assert deploy_takes(conn, planner.now) == {ONE: SMALL}
    there(conn, ONE)
    planner.turn(after=10 * MINUTE)
    assert asks(conn) == [([ONE], "auto-scaling", "done")] and _due(planner) == 5 * MINUTE, "its last steps still run"
    deploy_ends(planner.now)
    planner.turn(after=MINUTE)
    assert _due(planner) > HOUR


def test_a_server_that_is_not_ready_is_looked_at_once_it_has_been_so_for_half_an_hour(conn, planner):
    wants(conn, 3)
    there(conn, ONE, "not_ready", since=NOW - 10 * MINUTE)
    recorded(conn, ONE)
    planner.on = False
    planner.turn()
    assert _due(planner) == 20 * MINUTE
    planner.turn(after=20 * MINUTE)
    assert _due(planner) != timedelta(0), "its time has come, and the turn had it"


# With the switch off.


def test_with_auto_scaling_off_nothing_is_asked_for_whatever_the_work_needs(conn, planner):
    planner.on = False
    wants(conn, 14)
    assert planner.turn() == "off_more"
    there(conn, ONE)
    recorded(conn, ONE)
    wants(conn, 3)
    assert planner.turn(after=DAY) == "off_less"
    assert asks(conn) == [] and planner.deploys == []


# Adding.


def test_a_server_is_added_while_tasks_run_and_no_run_is_waited_for(conn, planner):
    holds(conn, "control", "r-1")
    wants(conn, 14, days=7)
    assert planner.turn() == "adding"
    assert planner.deploys == [{}] and deploy_takes(conn, planner.now) == {ONE: SMALL}
    row = conn.execute("SELECT draining FROM scheduler.kill_switch WHERE id = 1").fetchone()
    assert not (row and row[0]), "and no drain keeps a task from starting"


def test_an_ask_is_done_once_its_servers_are_ready_and_no_deploy_takes_it_again(conn, planner):
    wants(conn, 14, days=7)
    planner.turn()
    assert deploy_takes(conn, planner.now) == {ONE: SMALL}
    there(conn, ONE, "starting", since=planner.now)
    assert planner.turn(after=5 * MINUTE) == "adding", "it is there, and not ready"
    assert planner.sent("machine_size_changed") == []

    there(conn, ONE)
    assert planner.turn(after=5 * MINUTE) == ""
    assert asks(conn) == [([ONE], "auto-scaling", "done")]
    assert _sizes(conn)[-1] == ("e2-highmem-16", 19, [ONE])
    [event] = planner.sent("machine_size_changed")
    assert event == {
        "changed_at": planner.now.isoformat(),
        "machine_type": "e2-highmem-16",
        "slots": 19,
        "servers": {ONE: {"machine_type": SMALL, "slots": 7}},
        "from_machine_type": "e2-highmem-16",
        "from_slots": 12,
        "from_servers": {},
        "asked_by": "auto-scaling",
        "usd_per_month": 821.39,
        "from_usd_per_month": 542.57,
    }
    jsonschema.validate(event, types.by_key()[("machine_size_changed", 3)].json_schema)
    # A task policy that allowed all 12 goes on allowing all there are.
    assert planner.policies == [(12, 19)]

    # Merge after merge, the deploys keep the servers there are, and the ask stays done.
    for n in range(5):
        assert deploy_takes(conn, planner.now + n * HOUR) is None
    planner.turn(after=DAY)
    assert asks(conn) == [([ONE], "auto-scaling", "done")] and len(planner.sent("machine_size_changed")) == 1


def test_the_servers_are_recorded_once_all_that_were_asked_for_are_ready(conn, planner):
    planner.limit = 1500
    wants(conn, 26, days=7)
    planner.turn()
    assert deploy_takes(conn, planner.now) == {ONE: SMALL, TWO: SMALL}
    there(conn, ONE)
    there(conn, TWO, "starting", since=planner.now)
    assert planner.turn(after=5 * MINUTE) == "adding"
    assert planner.sent("machine_size_changed") == [] and _sizes(conn) == [("e2-highmem-16", 12, [])]
    there(conn, TWO)
    planner.turn(after=5 * MINUTE)
    [event] = planner.sent("machine_size_changed")
    assert (event["from_slots"], event["slots"], event["asked_by"]) == (12, 26, "auto-scaling")


def test_the_deploy_of_a_merge_applies_an_open_ask_before_muxxys_own(conn, planner):
    wants(conn, 14, days=7)
    planner.github = code_hosts.CodeHostError("GitHub POST answered 502", True, 502)
    assert planner.turn() == "add_waits"
    assert _stands(conn, planner).after == NOW + DAY
    assert deploy_takes(conn, NOW + HOUR) == {ONE: SMALL}, "a merge an hour later"
    there(conn, ONE, since=NOW + HOUR)
    assert planner.turn(after=2 * HOUR) == "" and len(planner.deploys) == 1


def test_a_deploy_that_failed_is_said_to_add_the_server_no_longer(conn, planner):
    """The page went on saying that a deploy added it for hours after that deploy had ended."""
    wants(conn, 14, days=7)
    assert planner.turn() == "adding"
    deploy_takes(conn, NOW + 5 * MINUTE)
    planner.now = NOW + 20 * MINUTE
    assert planner.stands() == "adding"
    deploy_ends(planner.now)
    assert planner.stands() == "add_waits" and _stands(conn, planner).after == NOW + 5 * MINUTE + DAY


def test_a_turn_waits_for_the_size_the_planner_started_on(conn, planner):
    """Or the first turn after the main server was resized would count with what it held before."""
    wants(conn, 14, days=7)

    async def start() -> None:
        async def size() -> None:
            await asyncio.sleep(0.05)
            larger = machine.Size("n2-highmem-32", 28)
            await asyncio.to_thread(machine.write, conn, larger, NOW - HOUR, machine.last(conn), "planner")

        await autoscale.turn(planner.events, asyncio.create_task(size()))

    asyncio.run(start())
    assert planner.deploys == [] and asks(conn) == []


# At most one deploy started by Muxxy itself in 24 hours.


def test_muxxy_starts_no_second_deploy_in_a_day_for_more_servers_or_after_a_restart(conn, planner, monkeypatch):
    planner.limit = 1500
    wants(conn, 14, days=7)
    planner.turn()
    deploy_takes(conn, planner.now)
    there(conn, ONE)
    # The work now calls for one more. A planner that has just started knows of the last deploy from the database.
    wants(conn, 26, days=7)
    fresh = Planner(monkeypatch, limit=1500)
    assert fresh.turn(after=HOUR) == "add_waits"
    assert asks(conn)[-1] == ([ONE, TWO], "auto-scaling", None) and fresh.deploys == []
    assert _stands(conn, fresh).after == NOW + DAY
    assert fresh.turn(after=22 * HOUR + 59 * MINUTE) == "add_waits" and fresh.deploys == []
    assert fresh.turn(after=MINUTE) == "adding" and fresh.deploys == [{}]


def test_a_deploy_github_would_not_start_counts_and_is_tried_again_a_day_later(conn, planner, caplog):
    wants(conn, 14, days=7)
    planner.github = code_hosts.CodeHostError("GitHub POST answered 502", True, 502)
    with caplog.at_level(logging.WARNING, logger="meta_harness.costs"):
        planner.turn()
        planner.turn(after=HOUR)
    assert [r.message for r in caplog.records] == [
        "could not start a deploy for the added servers: GitHub POST answered 502"
    ]
    assert len(planner.deploys) == 1 and asks(conn) == [([ONE], "auto-scaling", None)]
    planner.github = None
    planner.turn(after=23 * HOUR)
    assert len(planner.deploys) == 2


def test_a_deploy_muxxy_does_not_know_its_repo_for_counts_and_is_tried_again_a_day_later(
    conn, planner, caplog, monkeypatch
):
    wants(conn, 14, days=7)
    with monkeypatch.context() as unknown, caplog.at_level(logging.WARNING, logger="meta_harness.costs"):
        unknown.setattr(restart, "own_repo", lambda: ("", "Muxxy's own repo is not known"))
        assert planner.turn() == "add_waits", "no deploy runs"
        planner.turn(after=HOUR)
    assert [r.getMessage() for r in caplog.records] == [
        "auto-scaling could not start a deploy: Muxxy's own repo is not known"
    ]
    assert planner.turn(after=22 * HOUR) == "add_waits" and planner.deploys == []
    assert planner.turn(after=HOUR) == "adding" and planner.deploys == [{}]


# Removing.


def _two_servers(conn: psycopg.Connection, runs: tuple[int, int] = (0, 0)) -> None:
    there(conn, ONE, runs=runs[0])
    there(conn, TWO, runs=runs[1])
    recorded(conn, ONE, TWO)


def test_a_server_is_removed_once_every_day_is_recorded_and_the_others_hold_the_work(conn, planner):
    planner.limit = 1500
    _two_servers(conn)
    wants(conn, 14, days=27)
    assert planner.turn() == "days"
    assert asks(conn) == [] and planner.deploys == []

    wants(conn, 20)
    assert planner.turn(after=MINUTE) == "", "the main server and one more hold 19"
    wants(conn, 19)
    assert planner.turn(after=MINUTE) == "removing_now"
    assert asks(conn) == [([ONE], "auto-scaling", None)], "of two with as many runs, the newest goes"


def test_the_server_with_the_fewest_runs_goes_gets_no_new_run_and_the_deploy_waits_until_it_holds_none(conn, planner):
    planner.limit = 1500
    _two_servers(conn, runs=(1, 3))
    wants(conn, 14)
    assert planner.turn() == "removing"
    assert asks(conn) == [([TWO], "auto-scaling", None)]
    going = conn.execute("SELECT name FROM scheduler.server WHERE emptying_at IS NOT NULL").fetchall()
    assert going == [(ONE,)]
    # No deploy starts, and the deploy of a merge leaves the server where it is. Neither counts as a try.
    for _ in range(3):
        wants(conn, 14, today=(planner.now + DAY).date())
        assert planner.turn(after=DAY) == "removing"
        assert deploy_takes(conn, planner.now) is None
    assert planner.deploys == [] and _stands(conn, planner).tasks == 1
    assert conn.execute("SELECT tries FROM costs.size_ask").fetchone() == (0,)

    ends(conn, ONE)
    assert planner.turn(after=MINUTE) == "removing_now"
    assert planner.deploys == [{}] and deploy_takes(conn, planner.now) == {TWO: SMALL}
    gone(conn, ONE)
    assert planner.turn(after=MINUTE) == ""
    assert _sizes(conn)[-1] == ("e2-highmem-16", 19, [TWO])
    [event] = planner.sent("machine_size_changed")
    assert (event["slots"], event["from_slots"], sorted(event["from_servers"])) == (19, 26, [ONE, TWO])


def test_the_server_that_goes_stays_the_same_while_the_runs_on_each_change(conn, planner):
    planner.limit = 1500
    _two_servers(conn, runs=(1, 2))
    wants(conn, 14)
    planner.turn()
    ends(conn, TWO)
    planner.turn(after=HOUR)
    assert asks(conn) == [([TWO], "auto-scaling", None)]


def test_a_removal_the_work_no_longer_allows_is_canceled_and_the_server_takes_runs_again(conn, planner):
    planner.limit = 1500
    _two_servers(conn, runs=(1, 1))
    wants(conn, 14)
    planner.turn()
    wants(conn, 26)
    assert planner.turn(after=HOUR) == ""
    assert asks(conn) == [([ONE], "auto-scaling", "canceled")]
    assert conn.execute("SELECT count(*) FROM scheduler.server WHERE emptying_at IS NOT NULL").fetchone() == (0,)
    assert planner.deploys == []


# The limit.


def test_auto_scaling_adds_no_more_than_the_limit_holds(conn, planner):
    planner.limit = 600
    wants(conn, 60)
    planner.turn()
    assert asks(conn) == [([ONE, TWO], "auto-scaling", None)], "two cost $557.64, and the work needs seven"
    planner.limit = 0
    planner.turn(after=HOUR)
    assert asks(conn)[-1][2] == "canceled" and deploy_takes(conn, planner.now) is None


@pytest.mark.parametrize("on", [True, False])
def test_a_limit_set_below_what_the_servers_cost_removes_servers_until_they_fit(conn, planner, on):
    planner.on, planner.limit = on, 1500
    _two_servers(conn, runs=(2, 1))
    wants(conn, 26)
    assert planner.turn() == "" and asks(conn) == []
    planner.limit = 300
    assert planner.turn(after=MINUTE) == "removing"
    assert asks(conn) == [([ONE], "auto-scaling", None)], "the one with the fewest runs goes"
    assert planner.deploys == [], "and its run ends first"
    ends(conn, TWO)
    assert planner.turn(after=MINUTE) == "removing_now" and planner.deploys == [{}]


def test_a_limit_lowered_after_a_person_asked_keeps_their_ask_within_it(conn, planner):
    planner.on, planner.limit = False, 600
    restart.ask_servers(conn, {ONE: SMALL, TWO: SMALL}, "ada", NOW, when_quiet=True)
    planner.limit = 300
    assert deploy_takes(conn, NOW) is None, "a deploy that reads it before the pass does adds nothing"
    planner.turn(after=MINUTE)
    assert asks(conn) == [([ONE, TWO], "ada", "replaced"), ([ONE], "ada", None)]
    assert planner.deploys == [{}], "it stays the person's, so its deploy starts at once"


def test_the_raise_offered_is_the_next_hundred_that_holds_the_work_and_none_past_the_most(conn, planner):
    """Five servers cost $1,394.10 and six $1,672.92, and a sysadmin sets no more than $1,500."""
    planner.on, planner.limit = False, 0
    wants(conn, 12 + 5 * 7)
    assert planner.turn() == "limit"
    assert autoscale.served(conn, planner.now)["raise_to"] == 1400
    needed = {"more": 5, "limit": 0.0, "raise_to": 1400, "usd_per_month": 1394.1, "autoscale": False}
    assert autoscale.needs(conn, planner.now)["limit"] == needed
    wants(conn, 12 + 5 * 7 + 1)
    assert planner.turn(after=MINUTE) == "limit"
    assert autoscale.served(conn, planner.now)["raise_to"] is None
    assert autoscale.needs(conn, planner.now)["limit"] is None, "with no amount to offer, no need"


def test_a_limit_or_a_price_that_cannot_be_read_adds_no_server_and_removes_none(conn, planner, monkeypatch):
    there(conn, ONE)
    recorded(conn, ONE)
    for found in (added.Budget(None, KINDS[SMALL], KINDS), added.Budget(added.Decimal(1500), KINDS[SMALL], {})):
        monkeypatch.setattr(added, "budget", lambda: found)
        wants(conn, 60)
        planner.turn(after=HOUR)
    assert asks(conn) == [] and planner.deploys == []


# A server that is not ready for half an hour.


@pytest.mark.parametrize("on", [True, False])
def test_a_server_not_ready_for_half_an_hour_is_replaced_at_the_same_cost_whatever_the_switch(conn, planner, on):
    planner.on = on
    wants(conn, 14)
    there(conn, ONE, "not_ready", since=NOW - 29 * MINUTE)
    recorded(conn, ONE)
    assert planner.turn() == "" and asks(conn) == []
    assert planner.turn(after=MINUTE) == "adding"
    assert asks(conn) == [([TWO], "auto-scaling", None)], "one server for the other, within the $300 limit"
    found = _stands(conn, planner)
    assert (found.goes, found.comes) == ((ONE,), (TWO,))
    assert deploy_takes(conn, planner.now) == {TWO: SMALL}
    there(conn, TWO)
    gone(conn, ONE)
    assert planner.turn(after=10 * MINUTE) == "" and _sizes(conn)[-1] == ("e2-highmem-16", 19, [TWO])


def test_a_replacement_counts_toward_the_one_deploy_in_a_day_and_waits_for_the_runs_on_it(conn, planner):
    planner.limit = 1500
    wants(conn, 26, days=7)
    there(conn, ONE)
    recorded(conn, ONE)
    planner.turn()
    assert planner.deploys == [{}] and deploy_takes(conn, planner.now) == {ONE: SMALL, TWO: SMALL}
    there(conn, TWO)
    planner.turn(after=10 * MINUTE)
    there(conn, ONE, "not_ready", since=NOW, runs=1)
    assert planner.turn(after=HOUR) == "replacing"
    found = _stands(conn, planner)
    assert (found.goes, found.comes, found.after) == ((ONE,), (THREE,), NOW + DAY) and len(planner.deploys) == 1
    assert planner.turn(after=DAY) == "replacing" and len(planner.deploys) == 1, "a run is still on it"
    ends(conn, ONE)
    planner.turn(after=MINUTE)
    assert len(planner.deploys) == 2 and asks(conn)[-1] == ([TWO, THREE], "auto-scaling", None)


def test_a_server_that_is_well_again_is_not_replaced(conn, planner):
    wants(conn, 14)
    planner.github = code_hosts.CodeHostError("GitHub POST answered 502", True, 502)
    there(conn, ONE, "not_answering", since=NOW - HOUR)
    recorded(conn, ONE)
    assert planner.turn() == "replacing"
    conn.execute(
        "UPDATE scheduler.server SET ready = true, why = '', answered_at = now(), silent_since = NULL, silent_at = NULL "
        "WHERE name = %s",
        (ONE,),
    )
    servers.tell_changes(planner.events)
    assert planner.turn(after=MINUTE) == ""
    assert asks(conn) == [([TWO], "auto-scaling", "canceled")]


# A server somebody deleted on Google Cloud.


def test_a_server_deleted_by_hand_is_recorded_as_gone_and_asked_for_again_with_a_new_number(conn, planner):
    wants(conn, 14)
    there(conn, ONE)
    recorded(conn, ONE)
    assert planner.turn() == ""
    gone(conn, ONE)
    assert planner.turn(after=MINUTE) == "adding"
    assert _sizes(conn)[-1] == ("e2-highmem-16", 12, [])
    [event] = planner.sent("machine_size_changed")
    assert event["asked_by"] == "", "nobody asked for it"
    assert asks(conn) == [([TWO], "auto-scaling", None)]


def test_a_half_made_server_a_person_deleted_is_made_again_by_the_next_deploy_while_its_ask_is_open(conn, planner):
    wants(conn, 14)
    planner.turn()
    deploy_takes(conn, planner.now)
    there(conn, ONE, "starting", since=NOW)
    gone(conn, ONE)
    # The ask is still open, so the next deploy makes it again.
    planner.turn(after=HOUR)
    assert asks(conn) == [([ONE], "auto-scaling", None)] and deploy_takes(conn, planner.now) == {ONE: SMALL}


# Failing.


def _fails(conn: psycopg.Connection, planner: Planner) -> None:
    """Three deploys take the ask, and none brings the servers to it."""
    for _ in range(restart.MAX_TRIES):
        assert deploy_takes(conn, planner.now) is not None
        planner.now += HOUR
        deploy_ends(planner.now)


def test_a_server_no_deploy_could_add_is_not_asked_for_again_until_try_again(conn, planner, caplog):
    wants(conn, 14, days=7)
    planner.turn()
    with caplog.at_level(logging.ERROR, logger="meta_harness.costs"):
        _fails(conn, planner)
        assert deploy_takes(conn, planner.now) is None, "no fourth deploy takes it"
        assert planner.turn(after=MINUTE) == "failed"
    [said] = [r.getMessage() for r in caplog.records]
    assert said.startswith("3 deploys could not bring the added servers to what was asked for: mh-server-1 at")
    for _ in range(3):
        assert planner.turn(after=DAY) == "failed"
    assert asks(conn) == [([ONE], "auto-scaling", "failed")] and len(planner.deploys) == 1
    assert _stands(conn, planner).tries == 3

    # The work needs it no more: there is nothing to try again.
    wants(conn, 9, days=7, today=planner.now.date())
    assert planner.turn(after=MINUTE) == ""


def test_a_server_that_never_got_ready_is_not_recorded_once_its_ask_failed(conn, planner):
    wants(conn, 14, days=7)
    planner.turn()
    there(conn, ONE, "starting", since=NOW)
    _fails(conn, planner)
    assert planner.turn(after=MINUTE) == "failed"
    assert _sizes(conn) == [("e2-highmem-16", 12, [])] and planner.sent("machine_size_changed") == []


def test_a_failed_add_stops_no_removal_the_limit_calls_for(conn, planner):
    planner.limit = 1500
    there(conn, ONE)
    recorded(conn, ONE)
    wants(conn, 26, days=7)
    planner.turn()
    _fails(conn, planner)
    assert planner.turn(after=MINUTE) == "failed"
    planner.limit = 0
    planner.turn(after=MINUTE)
    assert asks(conn)[-1] == ([], "auto-scaling", None)


def test_servers_that_are_there_after_the_last_try_make_the_ask_done(conn, planner):
    """The third deploy ran out of time while its server started, and the server got ready all the same."""
    wants(conn, 14, days=7)
    planner.turn()
    _fails(conn, planner)
    assert planner.turn(after=MINUTE) == "failed"
    there(conn, ONE)
    assert planner.turn(after=MINUTE) == ""
    assert asks(conn) == [([ONE], "auto-scaling", "done")] and _sizes(conn)[-1][2] == [ONE]


# A server's number, and one ask at a time.


def test_a_number_is_never_used_twice(conn, planner):
    planner.limit = 1500
    _two_servers(conn)
    gone(conn, TWO)
    recorded(conn, ONE, at=NOW - DAY)
    # Number 7 was asked for and never made.
    conn.execute(
        "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by, servers, settled_at, outcome) "
        "VALUES (%s, 'e2-highmem-16', 'ada', '{\"mh-server-7\": \"e2-highmem-8\"}', %s, 'canceled')",
        (NOW - DAY, NOW - DAY),
    )
    wants(conn, 26, days=7)
    planner.turn()
    assert asks(conn)[-1] == ([ONE, "mh-server-8"], "auto-scaling", None)


def test_the_same_ask_comes_out_of_each_turn(conn, planner):
    planner.limit = 1500
    wants(conn, 26)
    for _ in range(4):
        planner.turn(after=MINUTE)
    assert asks(conn) == [([ONE, TWO], "auto-scaling", None)]
    assert len(planner.sent("vm_size_planned")) == 1


def test_a_server_a_deploy_is_removing_is_not_asked_for_again_while_that_deploy_runs(conn, planner):
    planner.limit = 1500
    _two_servers(conn)
    wants(conn, 14)
    planner.turn()
    assert deploy_takes(conn, planner.now) == {ONE: SMALL}
    # The demand is back at once. The deploy that took the ask removes Server 2 all the same.
    wants(conn, 26)
    assert planner.turn(after=MINUTE) == "removing_now"
    assert asks(conn) == [([ONE], "auto-scaling", None)]
    gone(conn, TWO)
    planner.turn(after=5 * MINUTE)
    assert asks(conn)[-1] == ([ONE, THREE], "auto-scaling", None)


def test_a_person_turning_auto_scaling_off_cancels_muxxys_ask_and_leaves_a_persons(conn, planner):
    wants(conn, 14, days=7)
    planner.github = code_hosts.CodeHostError("GitHub POST answered 502", True, 502)
    planner.turn()
    planner.on = False
    assert planner.turn(after=MINUTE) == "off_more"
    assert asks(conn) == [([ONE], "auto-scaling", "canceled")]
    restart.ask_servers(conn, {ONE: SMALL}, "ada", planner.now)
    planner.turn(after=HOUR)
    assert asks(conn)[-1] == ([ONE], "ada", None)


def test_without_the_key_for_added_servers_none_is_asked_for(conn, planner, monkeypatch):
    from meta_harness import clients

    monkeypatch.setattr(clients, "has_servers_key", lambda: False)
    wants(conn, 60)
    planner.turn()
    assert asks(conn) == [] and planner.deploys == []


def test_with_the_main_servers_size_not_known_nothing_is_worked_out(conn, planner):
    conn.execute("DELETE FROM costs.machine_size")
    wants(conn, 60)
    assert planner.turn() == "" and asks(conn) == [] and sizing.kept(conn) is None
