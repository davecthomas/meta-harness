"""Where a run's sandbox is: the scheduler says which server it goes on, the Lease step writes that in the run's own row
before anything goes there, and every later step reads it (run_server.py)."""

import logging
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import db, outside
from meta_harness.run_service import activities, run_server, sandbox, slot_activities, worker
from meta_harness.run_service.shared import DeliverRequest, OperatorMessage, base_checks_id_for

from .test_run_cost import _cleanup, _refused, gateway, store  # noqa: F401 - fixtures
from .test_sandbox_slot import NO_RECORD, RESOURCES, Stack, stack  # noqa: F401 - a fixture

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("store")]

ONE, TWO = sandbox.Server("mh-server-1", "10.10.1.2"), sandbox.Server("mh-server-2", "10.10.1.3")
CONTROL = sandbox.Server(sandbox.CONTROL)


@pytest.fixture(autouse=True)
def servers_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployment that can have added servers, in a worker that has read of no run yet."""
    monkeypatch.setenv("MH_SERVERS_KEY", "a secret of the main server's, long enough")
    monkeypatch.setattr(run_server, "_LAST_KNOWN", {})


@pytest.fixture
def run_id() -> str:
    return f"run-task-{uuid.uuid4().hex[:8]}:run-1"


@pytest.fixture
def store_down(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Stops the run service's store from answering, from when it is called."""

    def refused(*args: object, **kwargs: object) -> None:
        raise OSError("connection refused")

    return lambda: monkeypatch.setattr(db, "session", refused)


def _rows(run_id: str) -> int:
    with db.connect(autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM run_service.run_server WHERE run_id = %s", (run_id,)).fetchone()
    return row[0] if row else 0


# The run's own row.


async def test_a_run_is_on_the_server_last_written_down_for_it(run_id):
    assert await run_server.of(run_id) is None and (await run_server.sandboxes(run_id)).here
    await run_server.keep(run_id, None)
    assert _rows(run_id) == 0, "a run on the main server has no row for it"

    await run_server.keep(run_id, ONE)
    assert await run_server.of(run_id) == ONE and not (await run_server.sandboxes(run_id)).here
    await run_server.keep(run_id, TWO)
    assert await run_server.of(run_id) == TWO, "it was moved"
    await run_server.keep(run_id, None)
    assert await run_server.of(run_id) is None and _rows(run_id) == 0, "and then to the main server"


async def test_a_run_has_started_on_the_server_its_sandbox_answered_on_and_on_no_other(run_id):
    await run_server.keep(run_id, ONE)
    assert not await run_server.started(run_id)
    await run_server.mark_started(run_id)
    await run_server.keep(run_id, ONE)
    assert await run_server.started(run_id), "it is tried again there, and its work may be there"
    await run_server.keep(run_id, TWO)
    assert not await run_server.started(run_id)


async def test_a_deployment_with_no_other_server_reads_and_writes_nothing_for_it(monkeypatch, store_down, run_id):
    monkeypatch.delenv("MH_SERVERS_KEY")
    store_down()
    await run_server.keep(run_id, None)
    assert await run_server.of(run_id) is None


async def test_with_no_store_a_run_is_where_this_worker_last_knew_it_else_on_the_main_server(
    store_down, caplog, run_id
):
    await run_server.keep(run_id, ONE)
    store_down()
    await run_server.mark_started(run_id)
    assert await run_server.of(run_id) == ONE and await run_server.started(run_id)
    caplog.clear()
    assert await run_server.of("other") is None
    [said] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert said.levelno == logging.WARNING and vars(said)["problem"] == "outside"
    assert said.getMessage().startswith(
        "could not read which server run other is on, so Muxxy takes it to be on the main"
    )


async def test_with_no_store_a_step_that_must_know_a_runs_server_takes_only_what_this_worker_knows(store_down, run_id):
    """The steps that bring a run's files back. One that took a run on another server to be here would leave its work."""
    await run_server.keep(run_id, ONE)
    await run_server.keep("was-there", ONE)
    await run_server.keep("was-there", None)
    store_down()

    assert await run_server.of(run_id, must_know=True) == ONE
    assert not (await run_server.sandboxes(run_id, must_know=True)).here
    assert await run_server.of("was-there", must_know=True) is None, "known to be on the main server"
    with pytest.raises(run_server.ServerUnknown, match="could not read which server run other is on"):
        await run_server.of("other", must_know=True)
    with pytest.raises(run_server.ServerUnknown):
        await run_server.sandboxes("other", must_know=True)
    assert await run_server.of("other") is None, "every other step goes on"


async def test_with_no_store_only_a_run_that_is_or_was_on_an_added_server_cannot_be_placed(store_down, caplog, run_id):
    await run_server.keep(run_id, ONE)
    store_down()
    for server in (TWO, None):
        with pytest.raises(run_server.ServerUnknown, match=f"could not write down which server run {run_id} goes to"):
            await run_server.keep(run_id, server)
    with pytest.raises(run_server.ServerUnknown):
        await run_server.keep("other", ONE)
    await run_server.keep("other", None)
    assert "could not write down that run other goes to the main server" in caplog.text


async def test_what_a_worker_remembers_of_its_runs_has_an_end(monkeypatch, store_down):
    monkeypatch.setattr(run_server, "_LAST_KNOWN_MAX", 1)
    await run_server.keep("first", ONE)
    await run_server.keep("second", ONE)
    store_down()
    assert await run_server.of("second") == ONE and await run_server.of("first") is None


async def test_the_steps_that_read_no_store_before_still_end_when_it_does_not_answer(
    stack,  # noqa: F811
    store_down,
    caplog,
    run_id,
):
    """A worker that started anew under a run of the main server knows nothing of it."""
    store_down()

    assert await activities._release("[t]", run_id, "ref") == ""
    assert stack.made() == ["peak", "peak", "destroy", f"/v1/slots/{quote(run_id)}/release"], "removed as ever"
    assert caplog.text.count("could not read which server run") == 1

    await ActivityEnvironment().run(slot_activities.give_up_run_slot, run_id)
    assert stack.made()[-2:] == ["inspect", f"/v1/slots/{quote(run_id)}/release"]

    asked = DeliverRequest(run_id=run_id, message=OperatorMessage(message_id=1, text="go on", when="next_turn"))
    told = await ActivityEnvironment().run(activities.deliver_message, asked)
    assert told == f"{activities.NOT_TAKEN}: no task sandbox for {run_id} is running"


# The Lease step.


class Started:
    """The sandboxes of each server: which one each start went to, and what the run's row said by then."""

    def __init__(self, stack: Stack) -> None:  # noqa: F811
        self.stack = stack
        self.at: list[tuple[str, sandbox.Server | None]] = []
        self.fails: Exception | None = None

    def __call__(self, server: sandbox.Server | None = None) -> "_On":
        return _On(self, server or CONTROL)


class _On:
    def __init__(self, started: Started, server: sandbox.Server) -> None:
        self.started, self.server, self.here = started, server, server == CONTROL

    async def ensure(self, run_id: str, *args: Any) -> Any:
        self.started.at.append((self.server.name, await run_server.of(run_id)))
        if self.started.fails:
            raise self.started.fails
        return await self.started.stack.ensure(run_id)

    async def bring_back(self, run_id: str, ref: str, limit: int) -> bool:
        return False


@pytest.fixture
def started(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> Started:  # noqa: F811
    made = Started(stack)
    monkeypatch.setattr(sandbox, "at", made)
    return made


def _places(stack: Stack, server: sandbox.Server | None) -> None:  # noqa: F811
    """The scheduler places the run on this server from now on."""
    on = {"name": server.name, "address": server.address} if server else None
    stack.answer = lambda request: httpx.Response(200, json={"given": True, "server": on, "given_up": True})


def _lease(run_id: str) -> Awaitable[Any]:
    return activities._lease("[t]", run_id, "ref", "img", RESOURCES, task_id="t-1")


async def test_a_sandbox_starts_where_the_scheduler_says_once_that_is_written_down(stack, started, run_id):  # noqa: F811
    _places(stack, ONE)
    await _lease(run_id)
    _places(stack, TWO)
    await _lease(run_id)
    _places(stack, None)
    await _lease(run_id)
    assert started.at == [(ONE.name, ONE), (TWO.name, TWO), (sandbox.CONTROL, None)]


@pytest.mark.parametrize("was_on", (ONE, None), ids=("placed before", "never placed"))
@pytest.mark.parametrize("case", [*NO_RECORD, "is from before other servers"])
async def test_a_scheduler_that_says_no_server_leaves_a_run_where_it_was(
    stack,  # noqa: F811
    started,
    monkeypatch,
    run_id,
    case,
    was_on,
):
    monkeypatch.setattr(activities, "SLOT_SECONDS", 0.1)
    await run_server.keep(run_id, was_on)
    stack.answer = NO_RECORD.get(case) or (lambda request: httpx.Response(200, json={"given": True}))

    await _lease(run_id)

    assert started.at == [((was_on or CONTROL).name, was_on)]


async def test_base_checks_are_on_the_main_server_whatever_the_scheduler_says(stack, started, run_id):  # noqa: F811
    """Their commands run in a sandbox through this server's Docker alone (sandbox.run_in)."""
    checks = base_checks_id_for(run_id.partition(":")[0])
    _places(stack, ONE)
    await _lease(checks)
    assert started.at == [(sandbox.CONTROL, None)] and _rows(checks) == 0

    # Nor whatever a row says, which none of this code writes.
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO run_service.run_server (run_id, server, server_address) VALUES (%s, %s, %s)",
            (checks, ONE.name, ONE.address),
        )
    assert await run_server.of(checks) is None and (await run_server.sandboxes(checks)).here


async def test_nothing_starts_on_a_server_that_could_not_be_written_down(stack, started, store_down, run_id):  # noqa: F811
    """A cleanup would look for it on the main server. The run is taken up again."""
    _places(stack, ONE)
    store_down()
    with pytest.raises(ApplicationError, match="could not write down which server") as failed:
        await _lease(run_id)
    assert failed.value.type == "SandboxUnavailable" and started.at == []


async def test_a_run_whose_sandbox_answered_on_an_added_server_has_started_there(stack, started, run_id):  # noqa: F811
    _places(stack, ONE)
    await _lease(run_id)
    assert await run_server.started(run_id)


HERE, THERE = sandbox.SandboxError("docker run failed"), sandbox.StartFailed("docker run failed")
NOTHING_THERE = sandbox.StartFailed("docker run failed", nothing_there=True)
THE_RUNS_FAULT = sandbox.StartFailed("docker run failed", servers_fault=False)


@pytest.mark.parametrize(
    ("server", "had_started", "fails", "told"),
    [
        pytest.param(ONE, False, THERE, [True], id="it never started there"),
        pytest.param(ONE, False, THE_RUNS_FAULT, [False], id="nor for a cause of the server's"),
        pytest.param(ONE, True, THERE, [], id="it started there before, so its work may be there"),
        pytest.param(ONE, True, NOTHING_THERE, [True], id="and the server holds nothing of it now"),
        pytest.param(None, False, HERE, [], id="it did not start on the main server"),
    ],
)
async def test_a_run_with_no_sandbox_on_its_server_yet_gives_its_place_there_up(
    stack,  # noqa: F811
    started,
    monkeypatch,
    run_id,
    server,
    had_started,
    fails,
    told,
):
    gave_up: list[str] = []
    monkeypatch.setattr(outside, "gave_up", lambda system, why: gave_up.append(system))
    _places(stack, server)
    if had_started:
        await _lease(run_id)
    started.fails = fails
    stack.calls.clear()

    with pytest.raises(ApplicationError) as failed:
        await _lease(run_id)

    assert failed.value.type == "SandboxUnavailable", "which is taken up again"
    after = [(path.rpartition("/")[2], body) for path, body in stack.calls[1:]]
    assert after == [("start-failed", {"why": "docker run failed", "servers_fault": fault}) for fault in told]
    assert gave_up == ([] if server else ["sandbox_host"]), "that name is the main server's"


async def test_a_scheduler_that_cannot_be_told_changes_nothing_of_a_failed_start(stack, started, caplog, run_id):  # noqa: F811
    _places(stack, ONE)
    placed, started.fails = stack.answer, sandbox.StartFailed("docker run failed")
    stack.answer = lambda request: placed(request) if request.url.path == "/v1/slots" else httpx.Response(500)
    with pytest.raises(ApplicationError, match="docker run failed"):
        await _lease(run_id)
    assert f"could not tell the scheduler that the sandbox of run {run_id} did not start" in caplog.text


async def test_a_placed_run_whose_grant_was_refused_cost_nothing_and_keeps_its_server(gateway, started, run_id):  # noqa: F811
    await run_server.keep(run_id, ONE)
    assert await _refused(gateway, run_id, 422) == "0"
    assert Decimal(await _cleanup(run_id) or "unknown") == 0
    assert await run_server.of(run_id) == ONE, "its sandbox is still to be removed there"


# One worker follows every run, on every server.


async def test_the_worker_runs_more_activities_at_once_than_temporal_would_by_itself(monkeypatch):
    class Built(Exception):
        """The worker's settings, before it connects to anything."""

    def build(client: None, **settings: Any) -> None:
        raise Built(settings["max_concurrent_activities"])

    async def connect(*args: object, **fields: object) -> None:
        return None

    monkeypatch.setattr(worker, "_configure_logging", lambda: None)
    monkeypatch.setattr(worker.routing, "validate", lambda: [])
    monkeypatch.setattr(worker.events, "emit", lambda *args: None)
    monkeypatch.setattr(worker.fallback, "install_resend", lambda send: None)
    monkeypatch.setattr(worker.Client, "connect", connect)
    monkeypatch.setattr(worker, "Worker", build)
    with pytest.raises(Built, match="^500$"):
        await worker.main()
