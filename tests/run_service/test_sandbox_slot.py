"""A run asks for its sandbox's slot before it starts (slot_activities.py), and its Lease step tells the scheduler as
the sandbox starts and ends (activities._lease and _release). Whatever the scheduler or a peak read does, a sandbox
that starts or ends does so."""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import clients, outside, remote, retrying
from meta_harness.config import advanced
from meta_harness.run_service import activities, sandbox, slot_activities
from meta_harness.run_service.shared import Candidate, HarnessRequest, SlotRequest
from meta_harness.scheduler.client import SchedulerClient

RUN = "t-1:run-1"
RESOURCES = sandbox.Resources(cpus=2, memory_gb=5.5)
GB = 1024**3
PEAKS = {sandbox.container_name(RUN): 3 * GB, sandbox.database_name(RUN): GB}


class Stack:
    """The scheduler, Docker and the sandbox, with each call kept in the order it was made."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda request: httpx.Response(
            200, json={"given": True, "released": True}
        )
        self.peaks: dict[str, int] = dict(PEAKS)
        self.destroy_fails = False
        self.running = False

    def scheduler(self) -> SchedulerClient:
        client = SchedulerClient(base_url="http://scheduler.test", api_key="svc")
        client.http = remote.connect_sync(
            "scheduler",
            client.base_url,
            transport=httpx.MockTransport(self._scheduler),
            policy=retrying.Policy(attempts=2, base_seconds=0.001, cap_seconds=0.001, deadline_seconds=1),
            repeat=retrying.always,
        )
        return client

    def _scheduler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.url.raw_path.decode(), json.loads(request.content)))
        return self.answer(request)

    async def docker(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        if args[0] == "inspect":
            self.calls.append(("inspect", args[-1]))
            return (0, "true\n", "") if self.running else (1, "", "No such object")
        assert args[0] == "exec" and args[-1] == "/sys/fs/cgroup/memory.peak"
        self.calls.append(("peak", args[1]))
        found = self.peaks.get(args[1])
        return (1, "", "No such container") if found is None else (0, f"{found}\n", "")

    async def ensure(self, *args: Any, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(("ensure", args[0]))
        return SimpleNamespace(url="http://box", network="n", name="b", created=True, proxy=None, services=())

    async def destroy(self, run_id: str, ref: str) -> bool:
        self.calls.append(("destroy", run_id))
        if self.destroy_fails:
            raise sandbox.SandboxError("Docker is stuck")
        return True

    def made(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def stack(monkeypatch) -> Stack:
    fake = Stack()
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    monkeypatch.setattr(clients, "scheduler", fake.scheduler)
    monkeypatch.setattr(sandbox, "_docker", fake.docker)
    monkeypatch.setattr(sandbox, "ensure", fake.ensure)
    monkeypatch.setattr(sandbox, "destroy", fake.destroy)
    return fake


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def _slow(request: httpx.Request) -> httpx.Response:
    time.sleep(0.3)
    return httpx.Response(200, json={"given": True})


# What a scheduler that keeps no record does, each by name.
NO_RECORD = {
    "unreachable": _unreachable,
    "refuses": lambda request: httpx.Response(401, json={"detail": "no such key"}),
    "has no such route": lambda request: httpx.Response(404, json={"detail": "Not Found"}),
    "fails": lambda request: httpx.Response(500, text="broken"),
    "answers something else": lambda request: httpx.Response(200, json=[]),
    "is slow": _slow,
}


def _warnings(caplog, words: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and words in r.getMessage()]


async def test_a_run_asks_for_its_slot_with_its_task_workflow_and_limit_before_its_sandbox_starts(stack):
    env = ActivityEnvironment()

    async def lease() -> Any:
        return await activities._lease("[t]", RUN, "ref", "img", RESOURCES, task_id="t-1")

    box = await env.run(lease)

    assert box.url == "http://box"
    asked = {
        "run_id": RUN,
        "task_id": "t-1",
        "workflow_id": env.info.workflow_id,
        "sandbox_limit_bytes": int(5.5 * GB),
        "may_wait": False,
    }
    assert stack.calls == [("/v1/slots", asked), ("ensure", RUN)]


async def test_a_run_asks_before_it_starts_as_one_that_may_wait_and_hears_whether_it_has_its_slot(stack):
    env = ActivityEnvironment()
    asked = {
        "run_id": RUN,
        "task_id": "t-1",
        "workflow_id": env.info.workflow_id,
        "sandbox_limit_bytes": None,
        "may_wait": True,
    }
    for given in (True, False):
        stack.answer = lambda request, given=given: httpx.Response(200, json={"given": given})
        assert await env.run(slot_activities.ask_run_slot, SlotRequest(RUN, "t-1")) is given
    assert stack.calls == [("/v1/slots", asked)] * 2

    await env.run(slot_activities.give_up_run_slot, RUN)
    assert stack.made()[-1] == "/v1/slots/t-1%3Arun-1/release"


async def test_a_call_the_scheduler_does_not_answer_fails_its_try_so_temporal_calls_again(stack):
    stack.answer = _unreachable
    with pytest.raises(remote.Unreachable):
        await ActivityEnvironment().run(slot_activities.ask_run_slot, SlotRequest(RUN, "t-1"))
    with pytest.raises(remote.Unreachable):
        await ActivityEnvironment().run(slot_activities.give_up_run_slot, RUN)


async def test_a_run_waits_for_nothing_when_there_is_no_scheduler_to_ask(stack, monkeypatch):
    monkeypatch.delenv("MH_SERVICE_KEY")
    assert await ActivityEnvironment().run(slot_activities.ask_run_slot, SlotRequest(RUN, "t-1")) is True
    await ActivityEnvironment().run(slot_activities.give_up_run_slot, RUN)
    assert stack.calls == []


async def test_a_sandbox_of_no_task_outside_an_activity_asks_with_neither(stack):
    await activities._lease("[t]", "t-1-base", "ref", "img", RESOURCES)
    asked = stack.calls[0][1]
    assert asked["task_id"] is None and asked["workflow_id"] is None


@pytest.mark.parametrize("case", NO_RECORD)
async def test_a_sandbox_starts_whatever_the_scheduler_does_and_one_warning_says_so(stack, monkeypatch, caplog, case):
    monkeypatch.setattr(activities, "SLOT_SECONDS", 0.1)
    stack.answer = NO_RECORD[case]

    box = await activities._lease("[t]", RUN, "ref", "img", RESOURCES, task_id="t-1")

    assert box.url == "http://box" and stack.made()[-1] == "ensure"
    [said] = _warnings(caplog, "could not record the sandbox slot")
    assert said.startswith(f"could not record the sandbox slot of run {RUN}: ") and not said.endswith(": ")


async def test_a_release_reads_both_peaks_removes_the_sandbox_and_then_gives_the_slot_back(stack):
    assert await activities._release("[t]", RUN, "ref") == ""

    made = stack.made()
    assert made == ["peak", "peak", "destroy", "/v1/slots/t-1%3Arun-1/release"]
    assert {name for kind, name in stack.calls if kind == "peak"} == set(PEAKS)
    assert stack.calls[-1][1] == {"sandbox_peak_bytes": 3 * GB, "database_peak_bytes": GB}


@pytest.mark.parametrize("case", NO_RECORD)
async def test_a_release_answers_the_same_whatever_the_scheduler_does(stack, monkeypatch, caplog, case):
    monkeypatch.setattr(activities, "SLOT_SECONDS", 0.1)
    # The release reads nothing in the answer, so only a call that got none, or was refused, is a failure.
    stack.answer = NO_RECORD[case]

    assert await activities._release("[t]", RUN, "ref") == ""

    said = _warnings(caplog, "gave its sandbox slot back")
    assert len(said) == (0 if case == "answers something else" else 1)


async def test_a_run_with_no_database_or_no_readable_peak_still_gives_its_slot_back(stack):
    stack.peaks = {}
    assert await activities._release("[t]", RUN, "ref") == ""
    assert stack.calls[-1][1] == {"sandbox_peak_bytes": None, "database_peak_bytes": None}


async def test_a_sandbox_left_running_keeps_its_slot(stack):
    stack.destroy_fails = True
    assert "Docker is stuck" in await activities._release("[t]", RUN, "ref")
    assert stack.made()[-1] == "destroy", "its slot is still in use, so the scheduler is told nothing"

    stack.running = True
    await ActivityEnvironment().run(slot_activities.give_up_run_slot, RUN)
    assert stack.calls[-1] == ("inspect", sandbox.container_name(RUN)), "nor by its workflow, once the run is over"


async def test_a_run_service_with_no_key_has_no_scheduler_to_tell(stack, monkeypatch, caplog):
    monkeypatch.delenv("MH_SERVICE_KEY")
    await activities._lease("[t]", RUN, "ref", "img", RESOURCES, task_id="t-1")
    assert await activities._release("[t]", RUN, "ref") == ""
    assert stack.made() == ["ensure", "destroy"] and not _warnings(caplog, "slot")


async def test_a_finished_runs_release_heartbeats_so_the_run_is_not_started_again(stack, monkeypatch):
    """The heartbeat timeout is 10 seconds, and a release that waits for Docker or the scheduler can take longer."""
    beats: list[Any] = []
    during: list[int] = []

    async def slow_release(tag: str, run_id: str, ref: str) -> str:
        before = len(beats)
        await asyncio.sleep(0.08)
        during.append(len(beats) - before)
        return ""

    async def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    async def zero(*args: Any, **kwargs: Any) -> int:
        return 0

    async def read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"failed_calls": 0, "input_tokens": 1, "output_tokens": 1, "usd": "0.01"}

    @asynccontextmanager
    async def harness(box: Any) -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(get=read)

    async def ends(client: Any, after: int) -> AsyncIterator[dict[str, Any]]:
        yield {
            "id": 1,
            "run_id": RUN,
            "type": "run_finished",
            "data": {"status": "ok", "end_reason": "done", "turns": 1},
        }

    async def granted(*args: Any, **kwargs: Any) -> str:
        return "k"

    monkeypatch.setattr(activities, "SETUP_HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(activities.run_grants, "gateway_key", lambda: "k")
    monkeypatch.setattr(activities.disk_watch, "limit_gb", lambda: 10)
    monkeypatch.setattr(activities.harness_client, "client", harness)
    monkeypatch.setattr(activities.harness_client, "events_after", ends)
    monkeypatch.setattr(activities.harness_client, "describe", lambda event: None)
    monkeypatch.setattr(activities.summaries, "fetch", nothing)
    monkeypatch.setattr(advanced, "value", lambda name: False)
    for name, fake in (
        ("_clone", nothing),
        ("_issue_grant", granted),
        ("_revoke_grant", nothing),
        ("_start_or_reattach", zero),
        ("_release", slow_release),
    ):
        monkeypatch.setattr(activities, name, fake)
    candidate = Candidate(label="x", profile_name="pi", engine="claude", model="m", profile={"image": "img"})
    env = ActivityEnvironment()
    env.on_heartbeat = lambda *details: beats.append(details)

    result = await env.run(activities.run_harness, HarnessRequest(run_id=RUN, prompt="p", candidate=candidate))

    assert result.status == "ok"
    assert len(during) == 1 and during[0] >= 3
    assert stack.calls[0][1]["task_id"] is None, "a run started with no task has a slot of no task"


@pytest.mark.parametrize(
    "answer",
    [
        (1, "", "cat: /sys/fs/cgroup/memory.peak: No such file or directory"),
        (0, "max\n", ""),
        (0, "", ""),
        # What a command inside the sandbox answers is not trusted: neither is a number of bytes the table holds.
        (0, "-5\n", ""),
        (0, f"{2**63}\n", ""),
    ],
)
async def test_a_peak_that_cannot_be_read_is_none(monkeypatch, answer):
    async def docker(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        return answer

    monkeypatch.setattr(sandbox, "_docker", docker)
    assert await sandbox.peak_memory("mh-sandbox-x") is None


async def test_a_docker_that_is_missing_or_hangs_gives_no_peak(monkeypatch):
    async def missing(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        raise sandbox.SandboxError("the docker command is not installed")

    async def hangs(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        await asyncio.sleep(60)
        return 0, "1", ""

    monkeypatch.setattr(sandbox, "PEAK_SECONDS", 0.05)
    for docker in (missing, hangs):
        monkeypatch.setattr(sandbox, "_docker", docker)
        assert await sandbox.peak_memory("mh-sandbox-x") is None


def test_the_limit_recorded_is_the_one_the_sandbox_is_started_with(tmp_path):
    args = sandbox.run_args(
        name="mh-sandbox-x",
        network="mh-run-x",
        run_id=RUN,
        ref="task",
        workspace=tmp_path / "workspace",
        git_dir=tmp_path / "git",
        image="harness-pi:dev",
        resources=RESOURCES,
    )
    assert args[args.index("--memory") + 1] == f"{RESOURCES.memory_bytes // 1024**2}m" == "5632m"


async def test_a_sandbox_that_starts_ends_an_outage_of_the_task_machine(stack, monkeypatch):
    """Each start that fails counts against the task machine, and nothing used to count for it: after an outage
    the machine stayed unsettled, and the Task Manager let one waiting task back per window (Dec 22, 2026)."""

    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise sandbox.SandboxError("the harness server did not answer")

    monkeypatch.setattr(sandbox, "ensure", fails)
    for _ in range(outside.GIVE_UPS):
        with pytest.raises(ApplicationError, match="did not answer"):
            await activities._lease("[t]", RUN, "ref", "img", RESOURCES, task_id="t-1")
    assert outside.observed().is_down("sandbox_host")
    stopped = datetime.fromtimestamp(time.time() - 1, UTC)

    monkeypatch.setattr(sandbox, "ensure", stack.ensure)
    await activities._lease("[t]", RUN, "ref", "img", RESOURCES, task_id="t-1")

    health = outside.observed()
    assert not health.is_down("sandbox_host") and not health.of("sandbox_host").unsettled
    # What the Task Manager reads for a task the outage stopped (supervisor/loop.py, _outside): it runs once more.
    assert health.recovered_after("sandbox_host", stopped) is not None
