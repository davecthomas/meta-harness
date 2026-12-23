"""The Scale and cost page's Restart button: an ask for a machine type, which each deploy applies and counts."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth, code_hosts, db, migrations, said
from meta_harness.costs import machine, restart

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
