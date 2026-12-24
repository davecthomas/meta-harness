"""The Scale and cost page's Restart button: an ask for a machine type, which each deploy applies and counts."""

import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from click.testing import CliRunner
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth, cli, clients, code_hosts, db, errors, migrations, said
from meta_harness.costs import added as limits
from meta_harness.costs import machine, restart
from meta_harness.scheduler import servers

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


class Events:
    def emit(self, *args, **kwargs):
        return "1"


def test_each_deploy_applies_the_open_ask_and_the_last_try_fails_it(conn):
    restart.ask(conn, "e2-highmem-8", "ada", T0)
    assert [restart.for_deploy(conn, T0) for _ in range(restart.MAX_TRIES)] == ["e2-highmem-8"] * 3
    # The next deploy finds every try spent: it keeps the size the VM runs, and the ask has failed.
    assert restart.for_deploy(conn, T0 + timedelta(hours=1)) == ""
    failed = restart.latest(conn, T0)
    assert (failed.outcome, failed.tries) == ("failed", 3)
    assert restart.for_deploy(conn, T0) == ""


def test_a_new_ask_replaces_the_open_one(conn):
    restart.ask(conn, "e2-highmem-8", "ada", T0)
    restart.ask(conn, "n2-highmem-32", "ada", T0 + timedelta(minutes=1))
    assert restart.for_deploy(conn, T0) == "n2-highmem-32"
    outcomes = conn.execute("SELECT machine_type, outcome FROM costs.size_ask ORDER BY asked_at").fetchall()
    assert outcomes == [("e2-highmem-8", "replaced"), ("n2-highmem-32", None)]


def test_the_planner_settles_the_ask_by_the_size_it_starts_on(conn):
    restart.ask(conn, "e2-highmem-8", "ada", T0)
    restart.settle(conn, "e2-highmem-16", T0)
    assert restart.open_ask(conn) is not None, "a deploy that has not tried it yet leaves it open"
    restart.settle(conn, "e2-highmem-8", T0 + timedelta(minutes=9))
    assert restart.latest(conn, T0).outcome == "done"

    # A planner that starts on another size after the last try fails it; one that starts on the asked size after
    # that, since a deploy that read the ask went on to apply it, makes it done.
    restart.ask(conn, "n2-highmem-32", "ada", T0 + timedelta(hours=1))
    for _ in range(restart.MAX_TRIES):
        restart.for_deploy(conn, T0)
    restart.settle(conn, "e2-highmem-8", T0 + timedelta(hours=2))
    assert restart.latest(conn, T0).outcome == "failed"
    restart.settle(conn, "n2-highmem-32", T0 + timedelta(hours=3))
    assert restart.latest(conn, T0).outcome == "done"


def test_the_ask_that_brought_the_vm_to_its_size_is_the_newest_for_it_that_a_deploy_took_lately(conn):
    soon = T0 + timedelta(minutes=20)
    assert restart.brought(conn, "e2-highmem-8", soon) is None, "nobody asked"
    asked = restart.ask(conn, "e2-highmem-8", "ada", T0)
    assert restart.brought(conn, "e2-highmem-8", soon) is None, (
        "no deploy took it: a size given by hand is nobody's ask"
    )
    restart.mark_started(conn, asked, T0)
    assert restart.brought(conn, "e2-highmem-8", soon).asked_by == "ada"
    assert restart.brought(conn, "e2-highmem-16", soon) is None, (
        "the VM runs another machine type than the one asked for"
    )
    assert restart.brought(conn, "e2-highmem-8", T0 + restart.DEPLOY_MOST) is None, "that deploy ended long before"

    # One that failed counts: a deploy that took it may still move the VM.
    for _ in range(restart.MAX_TRIES + 1):
        restart.for_deploy(conn, T0)
    assert restart.brought(conn, "e2-highmem-8", soon).outcome == "failed"
    restart.settle(conn, "e2-highmem-8", soon)
    assert restart.latest(conn, T0).outcome == "done"
    assert restart.brought(conn, "e2-highmem-8", soon) is None, "a done ask brought an earlier change"


def test_an_ask_canceled_or_replaced_after_a_deploy_took_it_still_brought_the_vm_to_its_size(conn):
    """Auto-scaling cancels its ask when its pick changes or it is turned off, and a person's ask replaces it. The
    deploy that took the ask moves the VM all the same."""
    soon = T0 + timedelta(minutes=20)
    restart.ask(conn, "e2-highmem-8", restart.AUTO, T0)
    assert restart.for_deploy(conn, T0) == "e2-highmem-8"
    assert restart.cancel(conn, T0 + timedelta(minutes=5)).outcome is None
    assert restart.latest(conn, T0).outcome == "canceled"
    assert restart.brought(conn, "e2-highmem-8", soon).muxxys

    # Auto-scaling asks for the size again, and no deploy has taken that ask: the first one's deploy moved the VM.
    again = restart.ask(conn, "e2-highmem-8", restart.AUTO, T0 + timedelta(minutes=6), when_quiet=True)
    assert restart.brought(conn, "e2-highmem-8", soon).asked_at == T0
    assert restart.for_deploy(conn, T0 + timedelta(minutes=7), lambda: True) == "e2-highmem-8"
    assert restart.brought(conn, "e2-highmem-8", soon).asked_at == again.asked_at, "the newest one a deploy took"

    # A person's ask for another size replaces it. Each size was brought by its own ask's deploy.
    theirs = restart.ask(conn, "n2-highmem-32", "ada", T0 + timedelta(minutes=8))
    assert restart.brought(conn, "n2-highmem-32", soon) is None, "its deploy has not started"
    restart.mark_started(conn, theirs, T0 + timedelta(minutes=8))
    assert restart.brought(conn, "e2-highmem-8", soon).muxxys
    assert restart.brought(conn, "n2-highmem-32", soon).asked_by == "ada"


# A regular user, as the edge names one: the access table refuses them every area of these routes.
USER = {"X-MH-Role": "user", "X-MH-Actor": "pat@example.com"}


def _app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    restart.register(app, lambda: "ada", Events())
    return app


def test_the_button_records_the_ask_and_starts_a_deploy_given_its_size(conn, monkeypatch):
    machine.add(conn, Events(), machine.Size("e2-highmem-16", 12), T0, None, "x")
    monkeypatch.setattr(restart, "own_repo", lambda: ("octo/muxxy", ""))
    started = []

    async def start_workflow(self, repo, workflow, branch, inputs):
        started.append((repo, workflow, branch, inputs))

    monkeypatch.setattr(code_hosts.GitHub, "start_workflow", start_workflow)
    with TestClient(_app(), raise_server_exceptions=False) as client:
        answer = client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-8"})
        assert answer.status_code == 200 and answer.json()["started"] is True
        assert answer.json()["ask"]["machine_type"] == "e2-highmem-8" and answer.json()["ask"]["asked_by"] == "ada"
        assert started == [("octo/muxxy", "deploy.yml", "main", {"machine_type": "e2-highmem-8"})]

        # The size the VM runs cancels the open ask, and starts nothing.
        stay = client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-16"})
        assert stay.json()["canceled"]["machine_type"] == "e2-highmem-8" and len(started) == 1
        assert restart.open_ask(conn) is None

        refused = client.post("/v1/costs/scale/restart", json={"machine_type": "z9-huge-1"})
        assert refused.status_code == 422 and "not in the machine price list" in refused.text
        assert (
            client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-8"}, headers=USER).status_code
            == 403
        )


async def test_a_deploy_started_with_no_size_leaves_it_to_the_open_ask(monkeypatch):
    started = []

    async def start_workflow(self, repo, workflow, branch, inputs):
        started.append((repo, workflow, branch, inputs))

    monkeypatch.setattr(code_hosts.GitHub, "start_workflow", start_workflow)
    await restart.start_deploy("octo/muxxy")
    assert started == [("octo/muxxy", "deploy.yml", "main", {})]


def test_a_deploy_github_would_not_start_leaves_the_ask_for_the_next_one(conn, monkeypatch):
    monkeypatch.setattr(restart, "own_repo", lambda: ("octo/muxxy", ""))

    async def start_workflow(self, repo, workflow, branch, inputs):
        raise code_hosts.CodeHostError("GitHub POST answered 403: Resource not accessible by integration", False)

    monkeypatch.setattr(code_hosts.GitHub, "start_workflow", start_workflow)
    with TestClient(_app(), raise_server_exceptions=False) as client:
        answer = client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-8"}).json()
    assert answer["started"] is False and "403" in answer["why"]
    assert restart.open_ask(conn).machine_type == "e2-highmem-8"


def test_without_its_own_repo_muxxy_cannot_start_a_deploy(conn, monkeypatch):
    monkeypatch.setattr(restart, "own_repo", lambda: ("", "Muxxy's own repo is not known. Run Muxxy from a clone"))
    with TestClient(_app(), raise_server_exceptions=False) as client:
        answer = client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-8"})
    assert answer.status_code == 409 and "own repo is not known" in answer.text
    assert restart.open_ask(conn) is None


ONE, TWO = {"mh-server-1": "e2-highmem-8"}, {"mh-server-1": "e2-highmem-8", "mh-server-2": "n2-highmem-8"}


@pytest.fixture
def added(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> psycopg.Connection:
    """Two added servers, both there, beside the main one, which holds task sandboxes too. The limit on their cost holds
    five of either type (tests/costs/test_added.py has the limit's own tests)."""
    kinds = {name: limits.Kind(name, 7, Decimal(300)) for name in ("e2-highmem-8", "n2-highmem-8")}
    monkeypatch.setattr(limits, "budget", lambda: limits.Budget(Decimal(1500), kinds["e2-highmem-8"], kinds))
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
    restart.ask(added, "e2-highmem-8", "ada", T0)
    assert restart.servers_for_deploy(added, T0) is None, "an ask for the size of the VM says nothing of them"
    ask = restart.open_ask(added)
    assert ask and ask.tries == 0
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


def test_an_ask_for_servers_leaves_the_size_of_the_vm_and_its_ask_alone(added: psycopg.Connection) -> None:
    """One of each kind may be open, and neither is ever taken for the other."""
    machine.add(added, Events(), machine.Size("e2-highmem-16", 12), T0, None, "x")
    restart.ask(added, "n2-highmem-32", "ada", T0)
    made = restart.ask_servers(added, ONE, "ada", T0 + timedelta(minutes=1))
    assert made.machine_type == "e2-highmem-16", "code from before servers keeps the VM at the size it runs"

    for ask in (restart.open_ask(added), restart.latest(added, T0)):
        assert ask and ask.machine_type == "n2-highmem-32"
    assert restart.newest_for(added, "e2-highmem-16") is None
    assert restart.for_deploy(added, T0) == "n2-highmem-32"
    restart.servers_for_deploy(added, T0)
    assert restart.brought(added, "e2-highmem-16", T0 + timedelta(minutes=5)) is None

    restart.cancel(added, T0 + timedelta(minutes=6))
    assert restart.for_deploy(added, T0) == ""
    restart.settle(added, "e2-highmem-16", T0 + timedelta(minutes=7))
    assert restart.servers_for_deploy(added, T0) == ONE, "no start of the planner settles it"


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


def test_the_deploys_command_records_which_servers_there_are(added: psycopg.Connection) -> None:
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

    refused = CliRunner().invoke(cli.main, ["deploy", "servers", "--there", '["mh-server-1"]'])
    assert refused.exit_code == 2 and "give JSON such as" in refused.output


def _there(conn: psycopg.Connection) -> list[str]:
    """The added servers the scheduler has, but for the ones that are gone."""
    rows = conn.execute(
        "SELECT name FROM scheduler.server WHERE removed_at IS NULL AND name <> 'control' ORDER BY name"
    ).fetchall()
    return [name for (name,) in rows]


def test_a_deploys_list_drops_no_server_that_still_answers_and_that_no_ask_removes(added: psycopg.Connection) -> None:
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
