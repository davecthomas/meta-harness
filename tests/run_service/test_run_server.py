"""Where a run's sandbox is: the scheduler says which server it goes on, the Lease step writes that in the run's own row
before anything goes there, and every later step reads it (run_server.py)."""

import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest
from temporalio.exceptions import ApplicationError

from meta_harness import db, outside
from meta_harness.run_service import activities, run_server, sandbox, worker
from meta_harness.run_service.shared import HarnessRequest, base_checks_id_for

from .test_run_cost import CANDIDATE, _cleanup, _issued, _kept, _refused, gateway, store  # noqa: F401 - fixtures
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
        row = conn.execute("SELECT count(*) FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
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
    assert await run_server.of(run_id) is None, "and then to the main server"


async def test_a_deployment_with_no_other_server_reads_and_writes_nothing_for_it(monkeypatch, store_down, run_id):
    monkeypatch.delenv("MH_SERVERS_KEY")
    store_down()
    await run_server.keep(run_id, None)
    assert await run_server.of(run_id) is None


async def test_a_store_that_does_not_answer_never_makes_a_run_look_like_one_of_the_main_server(store_down, run_id):
    await run_server.keep(run_id, ONE)
    store_down()
    assert await run_server.of(run_id) == ONE, "this worker knows where it is"
    with pytest.raises(run_server.ServerUnknown, match="could not read which server run other is on"):
        await run_server.of("other")
    with pytest.raises(run_server.ServerUnknown, match=f"could not write down which server run {run_id} goes to"):
        await run_server.keep(run_id, TWO)


async def test_what_a_worker_remembers_of_its_runs_has_an_end(monkeypatch, store_down):
    monkeypatch.setattr(run_server, "_LAST_KNOWN_MAX", 1)
    await run_server.of("first")
    await run_server.of("second")
    store_down()
    assert await run_server.of("second") is None
    with pytest.raises(run_server.ServerUnknown):
        await run_server.of("first")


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
    assert await run_server.of(checks) is None and (await run_server.sandboxes(checks)).here


async def test_nothing_starts_on_a_server_that_could_not_be_written_down(stack, started, store_down, run_id):  # noqa: F811
    """A cleanup would look for it on the main server. The run is taken up again."""
    _places(stack, ONE)
    store_down()
    with pytest.raises(ApplicationError, match="could not write down which server") as failed:
        await _lease(run_id)
    assert failed.value.type == "SandboxUnavailable" and started.at == []


@pytest.mark.parametrize(
    ("server", "fails", "told"),
    [
        pytest.param(ONE, sandbox.StartFailed("docker run failed"), True, id="it did not start there"),
        pytest.param(ONE, sandbox.SandboxError("no answer"), False, id="the server did not answer, which a look finds"),
        pytest.param(None, sandbox.SandboxError("docker run failed"), False, id="it did not start on the main server"),
    ],
)
async def test_the_scheduler_hears_of_a_sandbox_that_did_not_start_on_an_added_server(
    stack,  # noqa: F811
    started,
    monkeypatch,
    run_id,
    server,
    fails,
    told,
):
    gave_up: list[str] = []
    monkeypatch.setattr(outside, "gave_up", lambda system, why: gave_up.append(system))
    _places(stack, server)
    started.fails = fails

    with pytest.raises(ApplicationError) as failed:
        await _lease(run_id)

    assert failed.value.type == "SandboxUnavailable", "the run is taken up again, as after any failed start"
    after = [(path.rpartition("/")[2], body) for path, body in stack.calls[1:]]
    assert after == ([("start-failed", {"why": "docker run failed"})] if told else [])
    assert gave_up == ([] if server else ["sandbox_host"]), "that name is the main server's"


async def test_a_scheduler_that_cannot_be_told_changes_nothing_of_a_failed_start(stack, started, caplog, run_id):  # noqa: F811
    _places(stack, ONE)
    placed, started.fails = stack.answer, sandbox.StartFailed("docker run failed")
    stack.answer = lambda request: placed(request) if request.url.path == "/v1/slots" else httpx.Response(500)
    with pytest.raises(ApplicationError, match="docker run failed"):
        await _lease(run_id)
    assert f"could not tell the scheduler that the sandbox of run {run_id} did not start" in caplog.text


# What the row says of the run's cost: only a run that asked for a grant may have spent.


async def test_a_placed_run_that_never_had_a_grant_cost_nothing(gateway, started, run_id):  # noqa: F811
    await run_server.keep(run_id, ONE)
    assert Decimal(await _cleanup(run_id) or "unknown") == 0


async def test_a_placed_run_whose_grant_was_refused_cost_nothing_and_keeps_its_server(gateway, started, run_id):  # noqa: F811
    await run_server.keep(run_id, ONE)
    assert await _refused(gateway, run_id, 422) == "0"
    assert Decimal(await _cleanup(run_id) or "unknown") == 0
    assert await run_server.of(run_id) == ONE, "its sandbox is still to be removed there"


async def test_a_placed_run_with_a_grant_is_counted_as_any_other(gateway, started, run_id):  # noqa: F811
    await run_server.keep(run_id, ONE)
    await _issued(gateway, run_id)
    gateway.spend(run_id, "1.20")
    # The gateway answers $0 for a grant revoked before, and nobody kept what it cost.
    gateway.grants.clear()
    activities._COSTS_HERE.clear()
    assert await _cleanup(run_id) is None, "nobody knows, which is never $0"

    await _issued(gateway, run_id)
    gateway.spend(run_id, "2.40")
    assert Decimal(await _cleanup(run_id) or "unknown") == _kept(run_id) == Decimal("2.40")
    assert await run_server.of(run_id) == ONE


async def test_a_placed_run_that_started_or_was_charged_had_a_grant(run_id):
    """Also when nobody could write down that its grant was asked for."""
    await run_server.keep(run_id, ONE)
    assert await activities._kept_cost("[t]", run_id) == (False, None)
    activities._write_cost(run_id, Decimal("1.20"))
    assert await activities._kept_cost("[t]", run_id) == (True, Decimal("1.20"))

    other = f"{run_id}0"
    await run_server.keep(other, ONE)
    await activities._keep_start("[t]", HarnessRequest(run_id=other, prompt="p", candidate=CANDIDATE), "ref", 10)
    assert await activities._kept_cost("[t]", other) == (True, None)


async def test_a_placed_run_that_never_started_has_no_end(run_id):
    await run_server.keep(run_id, ONE)
    await activities._keep_end("[t]", run_id)
    with db.connect(autocommit=True) as conn:
        kept = conn.execute("SELECT stopped_at FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
    assert kept == (None,)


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
