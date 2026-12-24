"""A run's end outlives the attempt of run_harness that saw it: why Muxxy stopped it, its last event and its turns.

run_harness follows a harness server here that is in memory, through the real client, and the real watches look at
the run. Temporal gives an attempt the last heartbeat of the one before, and so do these tests.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from temporalio import activity
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import db, remote
from meta_harness.config import advanced
from meta_harness.run_service import activities, sandbox, task_activities
from meta_harness.run_service.shared import Attempt, AttemptRecord, HarnessResult, ref_for

from .test_run_cost import CANDIDATE, Gateway, _cleanup, _run_id, _started, gateway, store  # noqa: F401 - fixtures

DISK, SERVICE = "DiskLimit", "ServiceLost"
USAGE = {"failed_calls": 0, "input_tokens": 1, "output_tokens": 1, "usd": "0.01"}


class Server:
    """One harness server. It runs one agent, which finishes these turns and then goes on until it is stopped, unless
    ends says how it ends by itself. Its events are numbered from 1."""

    def __init__(self, turns: int, ends: str = "") -> None:
        self.turns, self.ends = turns, ends
        self.run_id = ""
        self.started = 0
        self.streams_after: list[int] = []
        # The stream breaks once these many turns are told. None: it does not.
        self.breaks_after: int | None = None
        # GET /usage does not answer, or answers after these seconds.
        self.mute, self.slow = False, 0.0
        # What a run that ends by itself waits for before it does. None: nothing.
        self.ends_after: asyncio.Event | None = None
        # POST /cancel is not answered, or is answered once the run's last event is told.
        self.answers_cancel = False
        self.asked = asyncio.Event()
        self.usage_asked = 0

    def _event(self, number: int, kind: str, **data: object) -> bytes:
        event = {"id": number, "run_id": self.run_id, "type": kind, "time": "2099-01-02T03:04:05Z", "data": data}
        return f"data: {json.dumps(event)}\n\n".encode()

    async def _events(self, after: int) -> AsyncIterator[bytes]:
        told = [self._event(1, "run_started")]
        told += [self._event(n + 1, "turn_finished", turn=n, text="", tool_calls=[]) for n in range(1, self.turns + 1)]
        for place, event in enumerate(told, start=1):
            if self.breaks_after is not None and place > self.breaks_after + 1:
                raise httpx.ReadError("the stream broke")
            if place > after:
                yield event
        if self.breaks_after is not None:
            raise httpx.ReadError("the stream broke")
        if not self.ends:
            await self.asked.wait()
        elif self.ends_after is not None:
            await self.ends_after.wait()
        status = "FINISHED" if self.ends else "CANCELED"
        ends = {"status": status, "end_reason": self.ends or "canceled", "turns": self.turns, "usage": USAGE}
        if after < self.turns + 2:
            yield self._event(self.turns + 2, "run_finished", **ends)
        await asyncio.Event().wait()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/run":
                known, self.run_id = bool(self.run_id), json.loads(request.content)["run_id"]
                self.started += not known
                return httpx.Response(200 if known else 202, json={"status": "RUNNING"})
            case "/events":
                self.streams_after.append(int(request.headers["Last-Event-ID"]))
                return httpx.Response(200, content=self._events(self.streams_after[-1]))
            case "/cancel":
                self.asked.set()
                if not self.answers_cancel:
                    await asyncio.Event().wait()
                return httpx.Response(200, json={"status": "CANCELED"})
            case "/usage" if self.run_id:
                self.usage_asked += 1
                await asyncio.sleep(self.slow)
                if self.mute:
                    raise httpx.ConnectError("no answer", request=request)
                return httpx.Response(200, json=USAGE)
        return httpx.Response(404, json={"error": "No run with that id."})


class Run:
    """One run, and the attempts of run_harness at it. Each goes on from the last heartbeat of the one before."""

    def __init__(self, grants: Gateway) -> None:
        self.gateway = grants
        self.run_id = _run_id()
        self.server = Server(0)
        self.boxed: Server | None = None
        self.beats: list[dict] = []
        self.env = ActivityEnvironment()
        self.env.on_heartbeat = lambda progress: self.beats.append(json.loads(json.dumps(progress)))
        # What each watch finds at every look.
        self.layer = 0
        self.lost = ""

    async def lease(self, *args: object, **fields: object) -> SimpleNamespace:
        created, self.boxed = self.boxed is not self.server, self.server
        return SimpleNamespace(created=created, url="http://box")

    async def try_(self, attempt: int = 1, *, goes_on: bool = True) -> HarnessResult:
        """One attempt of three. goes_on: from the last heartbeat; a run taken up again by the workflow has none."""
        seen = self.beats[-1:] if goes_on else []
        self.env.info = replace(
            self.env.info,
            heartbeat_details=seen,
            attempt=attempt,
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        going = self.env.run(activities.run_harness, _started(self.run_id))
        return await asyncio.wait_for(going, 20)

    async def fails(self, attempt: int = 1, *, goes_on: bool = True) -> str:
        """An attempt that fails, and the type of the error it fails with."""
        with pytest.raises((ApplicationError, remote.Unreachable)) as failed:
            await self.try_(attempt, goes_on=goes_on)
        return getattr(failed.value, "type", "") or type(failed.value).__name__

    @property
    def folder(self) -> Path:
        return sandbox.workspace_for(ref_for(self.env.info.workflow_id), self.run_id)


@pytest.fixture
def run(gateway: Gateway, store: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Run:  # noqa: F811
    run = Run(gateway)

    def client(box: object) -> remote.Remote:
        return remote.connect("harness", "http://box", transport=httpx.MockTransport(run.boxed.handle))

    async def layer(run_id: str) -> int:
        return run.layer

    async def lost(run_id: str, services: object) -> str:
        return run.lost

    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(sandbox, "SERVICE_WATCH_SECONDS", 0.01)
    monkeypatch.setattr(sandbox, "writable_layer", layer)
    monkeypatch.setattr(sandbox, "lost_service", lost)
    monkeypatch.setattr(activities.run_grants, "gateway_key", lambda: "k")
    monkeypatch.setattr(activities.disk_watch, "limit_gb", lambda: 1)
    monkeypatch.setattr(activities.harness_client, "client", client)
    monkeypatch.setattr(activities, "_lease", run.lease)
    monkeypatch.setattr(advanced, "value", lambda name: False)
    return run


def _recorded_turns(run_id: str, result: HarnessResult | None = None) -> int | None:
    """The turns in the run's record: of a run with this result, or of one its task's cancel ended."""
    ended = Attempt(1, "standard", CANDIDATE.label, run_id, "final", "", "1.00")
    task_activities._insert_run(AttemptRecord(f"t-{run_id}", ended, CANDIDATE, result))
    with db.connect() as conn:
        return conn.execute("SELECT turns FROM run_service.run WHERE id = %s", (run_id,)).fetchone()[0]


@pytest.mark.db
@pytest.mark.parametrize("cause", (DISK, SERVICE))
async def test_a_stop_whose_answer_comes_after_the_runs_last_event_keeps_its_cause(run, cause):
    """The harness server tells the run's end before it answers the request that ended it."""
    run.server = Server(2)
    run.folder.mkdir(parents=True)
    run.layer, run.lost = (2 * 1024**3, "") if cause == DISK else (0, "its database stopped")

    assert await run.fails() == cause

    assert run.beats[-1]["finished"]["data"]["end_reason"] == "canceled", "the last event was read"
    assert run.folder.exists() == (cause == SERVICE), "a full disk is freed"
    assert run.run_id not in run.gateway.grants


@pytest.mark.db
@pytest.mark.parametrize("cause", (DISK, SERVICE))
async def test_a_run_that_finished_before_its_stop_reached_it_keeps_its_work(run, cause):
    """The watch saw its failure while the run's own last event was on its way, so there was nothing left to stop."""
    run.server = Server(2, ends="completed")
    run.server.ends_after = run.server.asked
    run.folder.mkdir(parents=True)
    run.layer, run.lost = (2 * 1024**3, "") if cause == DISK else (0, "its database stopped")

    result = await run.try_()

    assert run.beats[-1]["stopped_for"]["cause"] == cause, "the watch saw it"
    assert (result.status, result.end_reason, result.turns) == ("FINISHED", "completed", 2)
    assert run.folder.exists(), "its work is still there to publish"


@pytest.mark.parametrize("order", ((SERVICE, DISK), (DISK, SERVICE)))
def test_a_full_disk_counts_over_a_lost_service(monkeypatch, order):
    """Only a full disk frees the run's folders and starts no other model."""
    monkeypatch.setattr(activity, "heartbeat", lambda progress: None)
    progress: dict = {}

    for cause in order:
        activities._keep_cause(progress, cause, f"saw {cause}")

    assert progress["stopped_for"] == {"cause": DISK, "why": f"saw {DISK}"}


@pytest.mark.db
async def test_a_full_disk_seen_while_a_stopped_run_is_closed_is_freed(run, monkeypatch):
    progress = {"last_event_id": 3, "turns": 2, "stopped_for": {"cause": SERVICE, "why": "its database stopped"}}
    run.folder.mkdir(parents=True)

    async def revoke(tag: str, run_id: str) -> None:
        activities._keep_cause(progress, DISK, "it is full")

    monkeypatch.setattr(activities, "_revoke_grant", revoke)
    ref = ref_for(run.env.info.workflow_id)
    with pytest.raises(ApplicationError) as ended:
        await run.env.run(activities._end_stopped, "[test]", _started(run.run_id), ref, progress)

    assert ended.value.type == DISK
    assert not run.folder.exists()


@pytest.mark.db
async def test_a_stop_whose_last_event_is_never_read_keeps_its_cause(run):
    run.server = Server(2)
    run.lost = "its database stopped"
    broken = asyncio.Event()

    async def events(after: int) -> AsyncIterator[bytes]:
        yield run.server._event(1, "run_started")
        await run.server.asked.wait()
        broken.set()
        raise httpx.ReadError("the stream broke")

    run.server._events = events

    assert await run.fails() == SERVICE
    assert broken.is_set()


@pytest.mark.db
async def test_an_attempt_after_a_stop_ends_the_run_for_its_cause_and_starts_no_agent(run):
    """The worker stopped between the watch's look and the run's last event, and the sandbox went meanwhile."""
    run.server = Server(2)
    run.beats = [{"started": True, "last_event_id": 3, "turns": 2, "stopped_for": {"cause": DISK, "why": "it is full"}}]
    await activities._issue_grant("[test]", _started(run.run_id), "run-task-test")
    run.folder.mkdir(parents=True)

    assert await run.fails(2) == DISK

    assert run.server.started == 0 and not run.folder.exists()
    assert _recorded_turns(run.run_id) == 2


@pytest.mark.db
async def test_a_cancel_after_a_watch_saw_the_run_must_stop_keeps_its_cause(run, monkeypatch):
    """The task is canceled while the harness server stops the run for its full disk."""
    run.server = Server(2)
    run.layer = 2 * 1024**3
    run.folder.mkdir(parents=True)

    async def events(after: int) -> AsyncIterator[bytes]:
        yield run.server._event(1, "run_started")
        await asyncio.Event().wait()

    run.server._events = events
    monkeypatch.setattr(activity, "cancellation_details", lambda: SimpleNamespace(cancel_requested=True))
    going = asyncio.create_task(run.fails())
    await asyncio.wait_for(run.server.asked.wait(), 10)
    run.server.answers_cancel = True
    run.env.cancel()

    assert await going == DISK
    assert not run.folder.exists()


@pytest.mark.db
@pytest.mark.parametrize("told", (0, 2))
async def test_a_run_taken_up_again_counts_the_turns_of_every_go(run, told: int):
    """Its first go failed after seven turns, and its task was canceled in the second go, on a new harness server."""
    run.server = Server(7, ends="harness_error")
    first = await run.try_()
    assert (first.end_reason, first.turns) == ("harness_error", 7)

    run.server = Server(told)
    run.server.breaks_after = told
    assert await run.fails(3, goes_on=False) == "HarnessUnavailable"
    await _cleanup(run.run_id)

    assert _recorded_turns(run.run_id) == 7 + told


@pytest.mark.db
async def test_a_run_taken_up_again_that_finishes_counts_the_turns_of_every_go(run):
    """The result of its last go says only the turns of that one."""
    run.server = Server(7, ends="harness_error")
    await run.try_()
    run.server = Server(3, ends="completed")

    result = await run.try_(goes_on=False)

    assert result.turns == 3
    assert _recorded_turns(run.run_id, result) == 10


@pytest.mark.db
@pytest.mark.parametrize("goes_on", (True, False), ids=("the next attempt", "taken up again by the workflow"))
async def test_an_attempt_on_the_same_server_counts_no_turn_twice(run, goes_on: bool):
    """The server tells an attempt with no heartbeat every turn again."""
    run.server = Server(5, ends="completed")
    run.server.breaks_after = 4
    await run.fails(3)

    run.server.breaks_after = 5
    await run.fails(3, goes_on=goes_on)
    await _cleanup(run.run_id)

    assert run.server.started == 1
    assert _recorded_turns(run.run_id) == 5


@pytest.mark.db
async def test_an_attempt_that_finds_a_new_server_adds_its_turns_and_reads_it_from_the_first_event(run):
    run.server = Server(4)
    run.server.breaks_after = 4
    await run.fails()
    run.server = Server(3, ends="completed")

    result = await run.try_(2)

    assert run.server.streams_after == [0]
    assert result.turns == 3
    assert _recorded_turns(run.run_id, result) == 7


@pytest.mark.db
async def test_a_sandbox_that_is_kept_with_a_server_that_forgot_the_run_adds_its_turns(run):
    """The container restarted: its lease finds it, and its server starts the run anew."""
    run.server = Server(4)
    run.server.breaks_after = 4
    await run.fails(3)
    run.boxed = run.server = Server(2, ends="completed")

    result = await run.try_(goes_on=False)

    assert _recorded_turns(run.run_id, result) == 6


@pytest.mark.db
async def test_a_run_whose_usage_could_not_be_read_goes_on_from_its_last_event(run):
    run.server = Server(2, ends="completed")
    run.server.mute = True
    assert await run.fails() == "Unreachable"
    run.server.mute = False

    result = await run.try_(2)

    assert (result.status, result.end_reason, result.turns) == ("FINISHED", "completed", 2)
    assert Decimal(result.usd) == Decimal("0.01")
    assert (run.server.started, run.server.streams_after) == (1, [0]), "nothing is started or waited for again"


def _slowed(run: Run, monkeypatch: pytest.MonkeyPatch, owner: object, name: str, until: int) -> list[int]:
    """Makes a wait of run_harness take until this many more heartbeats have come, or 10 seconds, and returns how many
    there were as it began and as it ended."""
    real, beats = getattr(owner, name), []

    async def slowly(*args: object, **fields: object) -> object:
        beats.append(len(run.beats))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(10):
                while len(run.beats) < beats[0] + until:
                    await asyncio.sleep(0.005)
        beats.append(len(run.beats))
        return await real(*args, **fields)

    monkeypatch.setattr(owner, name, slowly)
    return beats


# What run_harness waits for once a run has ended, before its result is Temporal's.
WAITS_AFTER_THE_END = ((activities, "_usage"), (activities.summaries, "fetch"), (activities, "_revoke_grant"))


@pytest.mark.db
@pytest.mark.parametrize(("owner", "name"), WAITS_AFTER_THE_END, ids=("usage", "record", "revoke"))
async def test_a_run_that_ended_heartbeats_while_the_rest_is_awaited(run, monkeypatch, owner, name):
    """Without one, Temporal times the attempt out after ten seconds, and the last try never gets to its fallback."""
    run.server = Server(2, ends="completed")
    monkeypatch.setattr(activities, "SETUP_HEARTBEAT_SECONDS", 0.01)
    beats = _slowed(run, monkeypatch, owner, name, 3)

    await run.try_()

    assert beats[1] - beats[0] >= 3


@pytest.mark.db
async def test_waits_that_are_each_shorter_than_a_heartbeat_still_heartbeat(run, monkeypatch):
    """Several of them in a row can take longer than Temporal waits for one."""
    run.server = Server(2, ends="completed")
    monkeypatch.setattr(activities, "SETUP_HEARTBEAT_SECONDS", 60)
    began = [_slowed(run, monkeypatch, owner, name, 0) for owner, name in WAITS_AFTER_THE_END]

    await run.try_()

    usage, record, revoked = (beats[0] for beats in began)
    assert usage < record < revoked


@pytest.mark.db
async def test_an_attempt_that_goes_on_from_the_last_event_heartbeats_while_the_usage_is_awaited(run, monkeypatch):
    run.server = Server(2, ends="completed")
    run.server.mute = True
    await run.fails()
    run.server.mute, run.server.slow = False, 0.2
    monkeypatch.setattr(activities, "SETUP_HEARTBEAT_SECONDS", 0.01)
    counts: list[int] = []

    async def fetch(client: remote.Remote, run_id: str) -> None:
        counts.append(len(run.beats))

    monkeypatch.setattr(activities.summaries, "fetch", fetch)
    before = len(run.beats)
    await run.try_(2)

    assert counts[0] - before > 10


@pytest.mark.db
async def test_a_run_whose_server_is_gone_after_its_last_event_ends_with_what_that_said(run):
    run.server = Server(2, ends="completed")
    run.server.mute = True
    await run.fails()
    run.server = Server(9)

    result = await run.try_(2)

    assert (result.end_reason, result.turns, result.usd, run.server.started) == ("completed", 2, "0.01", 0)


@pytest.mark.db
async def test_a_run_whose_usage_is_never_read_ends_on_the_last_try_with_what_its_last_event_said(run):
    run.server = Server(2, ends="completed")
    run.server.mute = True
    await run.fails()

    result = await run.try_(3)

    assert (result.end_reason, result.usd) == ("completed", "0.01")
