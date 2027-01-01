"""An ask for the servers that hold only task sandboxes: what each deploy takes of it, and what `mh deploy servers` prints
and records."""

import json
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from click.testing import CliRunner

from meta_harness import cli, clients, db, errors, migrations
from meta_harness.costs import added as limits
from meta_harness.costs import machine, restart
from meta_harness.scheduler import servers

from .test_sizing import Events

T0 = datetime(2026, 12, 8, 12, tzinfo=UTC)


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def conn():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM costs.size_ask")
        conn.execute("DELETE FROM costs.machine_size")
        yield conn


KINDS = {name: limits.Kind(name, 7, Decimal(300)) for name in ("e2-highmem-8", "n2-highmem-8")}
ONE, TWO = {"mh-server-1": "e2-highmem-8"}, {"mh-server-1": "e2-highmem-8", "mh-server-2": "n2-highmem-8"}


@pytest.fixture
def added(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> psycopg.Connection:
    """Two added servers, both there, beside the main one, which holds task sandboxes too. The limit on their cost holds
    five of either type (tests/costs/test_added.py has the limit's own tests)."""
    monkeypatch.setattr(limits, "budget", lambda: limits.Budget(Decimal(1500), KINDS["e2-highmem-8"], KINDS))
    conn.execute("DELETE FROM scheduler.server")
    conn.execute("DELETE FROM scheduler.sandbox_slot")
    conn.execute("INSERT INTO scheduler.server (name, address, room, ready) VALUES ('control', NULL, 2, true)")
    servers.there_are({"mh-server-1": ("10.10.1.2", "e2-highmem-8"), "mh-server-2": ("10.10.1.3", "n2-highmem-8")})
    return conn


def _going(conn: psycopg.Connection) -> list[str]:
    """The servers that get no new run, since a deploy is to remove them."""
    rows = conn.execute("SELECT name FROM scheduler.server WHERE emptying_at IS NOT NULL ORDER BY name").fetchall()
    return [name for (name,) in rows]


def _holds(conn: psycopg.Connection, server: str, run_id: str = "t-1:run-1") -> None:
    conn.execute(
        "INSERT INTO scheduler.sandbox_slot (run_id, server, asked_at, given_at) VALUES (%s, %s, now(), now())",
        (run_id, server),
    )


def test_with_no_ask_for_servers_a_deploy_is_told_to_keep_the_ones_there_are(added: psycopg.Connection) -> None:
    # A row from before added servers, for a machine type for the main one, says nothing of them.
    added.execute(
        "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by) VALUES (%s, 'e2-highmem-8', 'x')", (T0,)
    )
    assert restart.servers_for_deploy(added, T0) is None and restart.open_ask(added) is None
    assert added.execute("SELECT tries, outcome FROM costs.size_ask").fetchone() == (0, None)
    assert _going(added) == []


def test_each_deploy_brings_the_servers_asked_for_and_the_last_try_fails_the_ask(
    added: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    three = {**TWO, "mh-server-3": "e2-highmem-8"}
    restart.ask_servers(added, three, "ada", T0)
    assert [restart.servers_for_deploy(added, T0) for _ in range(restart.MAX_TRIES)] == [three] * 3
    with caplog.at_level(logging.ERROR):
        assert restart.servers_for_deploy(added, T0) is None
    assert "3 deploys could not bring the added servers to what was asked for: mh-server-1 at" in caplog.text
    outcome = added.execute("SELECT outcome, tries FROM costs.size_ask").fetchone()
    assert outcome == ("failed", 3)
    assert restart.servers_for_deploy(added, T0) is None


def test_an_ask_that_removes_a_server_stops_its_new_runs_at_once_and_waits_for_those_it_holds(
    added: psycopg.Connection,
) -> None:
    _holds(added, "mh-server-1", "t-2:run-1")
    _holds(added, "mh-server-2")
    restart.ask_servers(added, ONE, "ada", T0)
    assert _going(added) == ["mh-server-2"]
    assert restart.servers_for_deploy(added, T0) is None, "a run is on the server that goes"
    assert added.execute("SELECT tries, outcome FROM costs.size_ask").fetchone() == (0, None), "and that is no try"

    added.execute("UPDATE scheduler.sandbox_slot SET released_at = now() WHERE server = 'mh-server-2'")
    assert restart.servers_for_deploy(added, T0) == ONE, "the run on the server that stays holds nothing up"
    assert added.execute("SELECT tries FROM costs.size_ask").fetchone() == (1,)


def test_a_server_a_later_ask_keeps_gets_runs_again_and_so_does_one_whose_removal_failed(
    added: psycopg.Connection,
) -> None:
    restart.ask_servers(added, ONE, "ada", T0)
    restart.ask_servers(added, TWO, "ada", T0 + timedelta(minutes=1))
    assert _going(added) == []
    outcomes = added.execute("SELECT servers, outcome FROM costs.size_ask ORDER BY asked_at").fetchall()
    assert outcomes == [(ONE, "replaced"), (TWO, None)]

    restart.ask_servers(added, {}, "ada", T0 + timedelta(minutes=2))
    assert _going(added) == ["mh-server-1", "mh-server-2"]
    # An ask for none is an ask: the deploy removes them all. The main server is no part of any, and keeps its runs.
    assert [restart.servers_for_deploy(added, T0) for _ in range(restart.MAX_TRIES + 1)] == [{}, {}, {}, None]
    assert _going(added) == [], "nothing asks for them to go any more"


def test_an_ask_keeps_the_main_servers_machine_type_for_the_code_from_before_added_servers(
    added: psycopg.Connection,
) -> None:
    """A deploy that fails puts that code back. It reads the row as an ask for this machine type, which the main server
    runs, so it changes nothing."""
    machine.write(added, machine.Size("e2-highmem-16", 12), T0, None, "x")
    assert restart.ask_servers(added, ONE, "ada", T0 + timedelta(minutes=1)).machine_type == "e2-highmem-16"


def _is_there(conn: psycopg.Connection, ready: bool = True) -> None:
    """Both servers answered their last look, at the main server's commit."""
    conn.execute(
        "UPDATE scheduler.server SET ready = %s, commit = 'c1', why = '', room = 7, answered_at = now()", (ready,)
    )


def test_an_ask_whose_servers_are_there_is_done_and_no_deploy_takes_it_again(added: psycopg.Connection) -> None:
    restart.ask_servers(added, TWO, "ada", T0)
    assert restart.servers_for_deploy(added, T0) == TWO
    _is_there(added, ready=False)
    assert restart.settle(added, T0 + timedelta(minutes=5)) is None, "they are not ready"
    _is_there(added)
    assert restart.servers_for_deploy(added, T0 + timedelta(minutes=6)) is None, "the servers are as they should be"
    done = restart.settle(added, T0 + timedelta(minutes=7))
    assert done and (done.outcome, done.asked_by, done.tries) == ("done", "ada", 1)
    assert restart.settle(added, T0 + timedelta(minutes=8)) is None, "it is settled once"
    assert restart.servers_for_deploy(added, T0 + timedelta(days=1)) is None
    assert added.execute("SELECT tries, outcome FROM costs.size_ask").fetchone() == (1, "done")


def test_an_ask_that_removes_a_server_is_done_once_that_server_is_gone(added: psycopg.Connection) -> None:
    _is_there(added)
    restart.ask_servers(added, ONE, "ada", T0)
    assert restart.settle(added, T0) is None and restart.servers_for_deploy(added, T0) == ONE
    servers.remove("mh-server-2")
    done = restart.settle(added, T0 + timedelta(minutes=5))
    assert done and done.outcome == "done"


def test_a_server_a_running_deploy_removes_is_in_no_ask_until_that_deploy_is_over(added: psycopg.Connection) -> None:
    added.execute("UPDATE scheduler.server SET created_at = %s", (T0 - timedelta(days=9),))
    restart.ask_servers(added, ONE, "ada", T0)
    assert restart.servers_for_deploy(added, T0) == ONE
    soon = T0 + timedelta(minutes=5)
    with pytest.raises(errors.NotNow) as held:
        restart.ask_servers(added, TWO, "ada", soon)
    assert str(held.value).startswith("A deploy is removing Server 2 now.")
    # An ask that replaces it changes nothing of that: the deploy has read what to remove.
    restart.ask_servers(added, {**ONE, "mh-server-3": "e2-highmem-8"}, "ada", soon)
    with pytest.raises(errors.NotNow):
        restart.ask_servers(added, TWO, "ada", soon + timedelta(minutes=1))
    restart.over(added, T0 - timedelta(minutes=9), soon + timedelta(minutes=2))
    assert restart.ask_servers(added, TWO, "ada", soon + timedelta(minutes=3)).wanted == TWO


def test_a_deploy_that_never_said_it_was_over_is_once_the_longest_one_would_be(added: psycopg.Connection) -> None:
    """It was canceled by hand, or could not reach the main server at its end."""
    added.execute("UPDATE scheduler.server SET created_at = %s", (T0 - timedelta(days=9),))
    restart.ask_servers(added, ONE, "ada", T0)
    assert restart.servers_for_deploy(added, T0) == ONE
    last = T0 + restart.DEPLOY_MOST
    taken = restart.open_ask(added)
    assert taken and restart.under_way(taken, last - timedelta(minutes=1)) and not restart.under_way(taken, last)
    with pytest.raises(errors.NotNow):
        restart.ask_servers(added, TWO, "ada", last - timedelta(minutes=1))
    assert restart.ask_servers(added, TWO, "ada", last).wanted == TWO


def test_an_ask_fails_only_once_its_last_deploy_is_over(added: psycopg.Connection) -> None:
    restart.ask_servers(added, {**TWO, "mh-server-3": "e2-highmem-8"}, "ada", T0)
    for _ in range(restart.MAX_TRIES):
        assert restart.servers_for_deploy(added, T0)
    soon = T0 + timedelta(minutes=5)
    assert restart.settle(added, soon) is None and restart.open_ask(added), "the third deploy may still bring them"
    restart.over(added, T0, soon)
    assert restart.settle(added, soon) is None
    assert added.execute("SELECT outcome FROM costs.size_ask").fetchone() == ("failed",)


def test_a_deploy_that_ends_says_nothing_of_the_one_a_press_started_while_it_ran(added: psycopg.Connection) -> None:
    began, minute = T0, timedelta(minutes=1)
    asked = restart.mark_started(added, restart.ask_servers(added, {}, "ada", T0 + minute), T0 + minute)
    restart.over(added, began, T0 + 2 * minute)
    now = restart.open_ask(added)
    assert now and restart.under_way(now, T0 + 3 * minute), "its deploy waits its turn, and runs next"
    # That deploy began after the press, and failed before it read the ask.
    restart.over(added, T0 + 4 * minute, T0 + 9 * minute)
    now = restart.open_ask(added)
    assert now and now.asked_at == asked.asked_at and not restart.under_way(now, T0 + 10 * minute)
    # Muxxy still starts none by itself for a day, and a later deploy for it runs until it says so too.
    assert restart.next_start(added, now) == T0 + minute + restart.ONE_START_IN
    assert restart.servers_for_deploy(added, T0 + 11 * minute) == {}
    now = restart.open_ask(added)
    assert now and restart.under_way(now, T0 + 12 * minute)


def test_two_asks_close_together_never_pass_the_limit_between_them(
    added: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sysadmins press Add a server at the same moment. Each reads what is asked for under one lock (deciding), and
    an ask names every added server there may be, so the second is held to what the first left."""
    monkeypatch.setattr(limits, "budget", lambda: limits.Budget(Decimal(600), KINDS["e2-highmem-8"], KINDS))
    added.execute("DELETE FROM scheduler.server WHERE name <> 'control'")
    both, passed = threading.Barrier(2), []

    def press(n: int) -> None:
        with db.connect(autocommit=True) as conn:
            both.wait()
            with restart.deciding(conn):
                asked = restart.open_ask(conn)
                wanted = {**(asked.wanted if asked else ONE), f"mh-server-{n}": "e2-highmem-8"}
                time.sleep(0.05)
                try:
                    restart.ask_servers(conn, wanted, "ada", T0 + timedelta(seconds=n))
                    passed.append(n)
                except limits.OverLimit:
                    pass

    presses = [threading.Thread(target=press, args=(n,)) for n in (2, 3)]
    for one in presses:
        one.start()
    for one in presses:
        one.join()
    assert len(passed) == 1
    asked = restart.open_ask(added)
    assert asked and len(asked.wanted) == 2


@pytest.mark.parametrize("wanted", [{"mh-vm": "e2-highmem-8"}, {"mh-server-0": "e2-highmem-8"}, {"mh-server-1": "big"}])
def test_an_ask_for_servers_takes_only_what_a_deploy_can_make(
    added: psycopg.Connection, wanted: dict[str, str]
) -> None:
    with pytest.raises(errors.YoursToFix):
        restart.ask_servers(added, wanted, "ada", T0)
    assert added.execute("SELECT count(*) FROM costs.size_ask").fetchone() == (0,)


def _mh(*args: str) -> str:
    found = CliRunner().invoke(cli.main, ["deploy", "servers", *args])
    assert found.exit_code == 0, found.output
    return found.output


def test_the_deploys_command_prints_the_servers_asked_for_and_nothing_with_no_ask(added: psycopg.Connection) -> None:
    assert _mh() == ""
    restart.ask_servers(added, TWO, "ada", T0)
    assert json.loads(_mh()) == TWO
    assert added.execute("SELECT tries FROM costs.size_ask").fetchone() == (1,)
    restart.ask_servers(added, {}, "ada", T0 + timedelta(minutes=1))
    assert _mh() == "{}\n", "an ask for none is not the same as no ask"


def test_the_deploys_command_prints_the_key_each_servers_agent_is_called_with(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MH_SERVERS_KEY", "a secret of the main server's, long enough")
    keys = json.loads(_mh("--keys", "mh-server-1,mh-server-2"))
    assert keys == {name: clients.server_key(name) for name in ("mh-server-1", "mh-server-2")}


def test_the_deploys_command_records_that_it_is_over(added: psycopg.Connection) -> None:
    restart.ask_servers(added, TWO, "ada", T0)
    assert json.loads(_mh()) == TWO
    taken = restart.open_ask(added)
    assert taken and restart.under_way(taken, datetime.now(UTC))
    assert _mh("--over", "900") == "recorded: the deploy is over\n"
    now = restart.open_ask(added)
    assert now and not restart.under_way(now, datetime.now(UTC)) and now.tries == 1, "it takes no try"

    # A press 10 minutes ago started a deploy that waits its turn. One that began before the press says nothing of it.
    pressed = datetime.now(UTC) - timedelta(minutes=10)
    started = restart.mark_started(added, restart.ask_servers(added, {}, "ada", pressed), pressed)
    for seconds, runs in (("900", True), ("300", False)):
        _mh("--over", seconds)
        now = restart.open_ask(added)
        assert now and now.asked_at == started.asked_at and restart.under_way(now, datetime.now(UTC)) is runs


class Told(Events):
    """What the command told, and that it waited until that was sent."""

    def flush(self) -> bool:
        self.sent.append(("flushed", {}))
        return True

    def close(self, seconds: float) -> None:
        pass


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> Told:
    made = Told()
    monkeypatch.setattr(clients, "events", lambda source: made)
    return made


def test_the_deploys_command_records_which_servers_there_are_and_tells_the_scheduler(
    added: psycopg.Connection, told: Told
) -> None:
    restart.ask_servers(added, {"mh-server-1": "e2-highmem-8", "mh-server-3": "e2-highmem-8"}, "ada", T0)
    there = {
        "mh-server-1": {"address": "10.10.1.99", "machine_type": "x"},
        "mh-server-3": {"address": "10.10.1.4", "machine_type": "e2-highmem-8"},
    }
    assert _mh("--there", json.dumps(there)) == "recorded: mh-server-1, mh-server-3\n"
    rows = added.execute(
        "SELECT name, address, machine_type, removed_at IS NULL FROM scheduler.server WHERE name <> 'control' "
        "ORDER BY name"
    ).fetchall()
    assert rows == [
        ("mh-server-1", "10.10.1.2", "e2-highmem-8", True),
        ("mh-server-2", "10.10.1.3", "n2-highmem-8", False),
        ("mh-server-3", "10.10.1.4", "e2-highmem-8", True),
    ], "the one that was there is as it was, the one that is gone is removed, and the new one is added"
    states = [(payload["server"], payload["state"]) for kind, payload in told.sent if kind == "server_state_changed"]
    assert ("mh-server-3", "starting") in states and told.sent[-1] == ("flushed", {}), (
        "the scheduler looks at a new server once an event says that it is there"
    )

    refused = CliRunner().invoke(cli.main, ["deploy", "servers", "--there", '["mh-server-1"]'])
    assert refused.exit_code == 2 and "give JSON such as" in refused.output


def _there(conn: psycopg.Connection) -> list[str]:
    """The added servers the scheduler has, but for the ones that are gone."""
    rows = conn.execute(
        "SELECT name FROM scheduler.server WHERE removed_at IS NULL AND name <> 'control' ORDER BY name"
    ).fetchall()
    return [name for (name,) in rows]


def test_a_deploys_list_drops_no_server_that_still_answers_and_that_no_ask_removes(
    added: psycopg.Connection, told: Told
) -> None:
    """Google Cloud's list, wrongly read as empty, would start that server's runs again elsewhere for nothing."""
    one = json.dumps({"mh-server-1": {"address": "10.10.1.2", "machine_type": "e2-highmem-8"}})
    three = json.dumps({"mh-server-3": {"address": "10.10.1.4", "machine_type": "e2-highmem-8"}})
    added.execute("UPDATE scheduler.server SET answered_at = now()")
    for told, reads in (
        (one, "Google Cloud listed Server 1, but Server 2 still answers."),
        ("{}", "Google Cloud listed no server that holds only task sandboxes, but Server 1, Server 2 still answer."),
        (three, "Google Cloud listed Server 3, but Server 1, Server 2 still answer."),
    ):
        kept = CliRunner().invoke(cli.main, ["deploy", "servers", "--there", told])
        assert kept.exit_code == 1 and kept.stdout.startswith(reads) and "Run the deploy again." in kept.stdout
        assert len(kept.stdout.splitlines()) == 1, "the deploy's issue quotes it"
        assert _there(added) == ["mh-server-1", "mh-server-2"], "nothing is recorded, a new one neither"

    # One an ask removes may still answer as the deploy deletes it.
    restart.ask_servers(added, ONE, "ada", T0)
    _mh("--there", one)
    assert _there(added) == ["mh-server-1"]
    # One that has not answered for a minute is gone, whoever deleted it.
    added.execute("UPDATE scheduler.server SET answered_at = now() - interval '61 seconds'")
    _mh("--there", "{}")
    assert _there(added) == []
