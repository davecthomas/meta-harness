"""The task sandboxes on another server: the agent there, the main server's side of each call, and what neither may do.

The agent runs in this process, with a Docker and a folder of runs of its own, and the main server's side calls it
through the real client."""

import asyncio
import hashlib
import hmac
import json
import os
import time
from collections import namedtuple
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
import settling
from click.testing import CliRunner
from fastapi import FastAPI
from starlette.requests import ClientDisconnect

from meta_harness import cli, clients, code_hosts, environment, errors, remote
from meta_harness.config import kinds
from meta_harness.costs import machine
from meta_harness.run_service import disk_watch, run_files, run_folders, run_server, sandbox, sandbox_agent, worker
from meta_harness.run_service.remote_sandbox import RemoteSandboxes
from meta_harness.run_service.sandbox_agent_client import SandboxAgentClient
from meta_harness.run_service.shared import ref_for, run_id_for, workflow_id_for

# A run as production names one (tasks/store.py makes the task's id, shared.run_id_for the run's), and as the sample does.
REF, RUN = "t-0123456789ab", "t-0123456789ab:run-1"
SAMPLE = "run-task-t-1:run-1"
SECRET = "a secret of the main server's, long enough"
SERVER = sandbox.Server("mh-server-1", "10.10.1.2")
SMALL = sandbox.Resources(cpus=2, memory_gb=4)
MB = 1024 * 1024
# An image that a harness profile names, in place of Muxxy's own.
PROFILES_OWN = "profile-image:1"


class Docker:
    """One server's Docker: its containers and images, and every command it was given."""

    def __init__(self, control: str = "127.0.0.1:41234") -> None:
        self.commands: list[tuple[str, ...]] = []
        # Each container by name: whether it runs.
        self.containers: dict[str, bool] = {sandbox.EGRESS_PROXY: True}
        self.images = {sandbox.IMAGE, sandbox.DATABASE_IMAGE}
        self.control = control
        self.answers = True
        self.keeps_containers = False
        # What docker run fails with, in place of starting a container.
        self.run_fails = ""

    async def __call__(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        self.commands.append(args)
        if not self.answers:
            return 1, "", "Cannot connect to the Docker daemon"
        last = args[-1]
        match args[0]:
            case "image":
                return (0, "sha256:1", "") if last in self.images else (1, "", "No such image")
            case "ps" if "label=meta-harness.run_id" in args:
                return 0, "".join(f"{run_id}\n" for run_id in self.runs()), ""
            case "ps" if "name=^" in last:
                found = last.removeprefix("name=^").removesuffix("$") in self.containers
                return 0, "4b1d\n" if found else "", ""
            case "port":
                return 0, f"{self.control}\n", ""
            case "inspect" | "exec" | "logs" if (name := last if args[0] != "exec" else args[1]) not in self.containers:
                return 1, "", f"No such container: {name}"
            case "inspect" if len(args) == 2:
                state = {"Running": self.containers[last], "ExitCode": 137}
                labels = {"meta-harness.ref": REF}
                return 0, json.dumps([{"State": state, "Config": {"Env": [], "Labels": labels}}]), ""
            case "inspect" if "--size" in args:
                return 0, "7\n", ""
            case "inspect":
                return 0, "true false 0\n" if "OOMKilled" in args[2] else f"{self.containers[last]}\n".lower(), ""
            case "exec":
                return 0, "4096\n", ""
            case "logs":
                return 0, f"the log of {last}\n", ""
            case "run" if self.run_fails:
                return 125, "", self.run_fails
            case "run":
                if last not in self.images:
                    return 125, "", f"No such image: {last}"
                self.containers[args[args.index("--name") + 1]] = True
            case "rm" if not self.keeps_containers:
                self.containers.pop(last, None)
            case "network" if args[1] == "inspect":
                return 1, "", "No such network"
        return 0, "", ""

    def runs(self) -> list[str]:
        """The run each container is of, by the label it was started with, for those still there."""
        started = {args[args.index("--name") + 1]: args for args in self.ran("run")}
        labels = [part for name, args in started.items() if name in self.containers for part in args]
        return [part.partition("=")[2] for part in labels if part.startswith("meta-harness.run_id=")]

    def ran(self, command: str) -> list[tuple[str, ...]]:
        return [args for args in self.commands if args[0] == command]


Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


class Agent:
    """The added server: its agent, its Docker and its folder of runs, which are this process's only while it answers."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.docker = Docker(control="10.10.1.2:8091")
        self.runs = tmp_path / "other" / "runs"
        self.size: machine.Size | None = machine.Size("e2-standard-8", 7)
        self.monkeypatch = monkeypatch
        self.calls: list[str] = []
        key = hmac.new(SECRET.encode(), SERVER.name.encode(), hashlib.sha256).hexdigest()
        self.app: FastAPI = sandbox_agent.create_app({key: "control"}, size=lambda: self.size)

    async def __call__(
        self, scope: MutableMapping[str, Any], receive: Callable[[], Awaitable[Any]], send: Send
    ) -> None:
        self.calls.append(f"{scope['method']} {scope['path'].removeprefix('/v1/').replace(RUN, 'RUN')}")
        with self.monkeypatch.context() as here:
            here.setattr(sandbox, "RUNS_DIR", self.runs)
            here.setattr(sandbox, "_docker", self.docker)
            # The work behind a look ends before its answer.
            await settling.settling(self.app)(scope, receive, send)

    def folder(self, run_id: str = RUN) -> Path:
        return self.runs / run_id.removeprefix("run-task-").replace(":", "/")

    def has(self, run_id: str) -> tuple[bool, bool]:
        """Whether the run's sandbox is there, and whether its folder is."""
        return sandbox.container_name(run_id) in self.docker.containers, self.folder(run_id).is_dir()

    async def ask(self, method: str, path: str, key: str = "", **fields: Any) -> httpx.Response:
        """A request the client does not make."""
        transport = httpx.ASGITransport(app=self)
        headers = {"Authorization": f"Bearer {key or clients.server_key(SERVER.name)}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://agent", headers=headers) as http:
            return await http.request(method, path, **fields)


@pytest.fixture
def main_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Docker:
    """The main server, with a run's clone in its folder."""

    async def ready(*args: object) -> None:
        return None

    docker = Docker()
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path / "main" / "runs")
    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox, "_wait_ready", ready)
    monkeypatch.setattr(disk_watch, "limit_bytes", lambda: MB)
    monkeypatch.setenv("MH_SERVERS_KEY", SECRET)
    workspace = sandbox.workspace_for(REF, RUN)
    workspace.mkdir(parents=True)
    (workspace / "app.py").write_text("x = 1\n")
    return docker


@pytest.fixture
def agent(main_docker: Docker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Agent:
    agent = Agent(tmp_path, monkeypatch)

    def client(server: sandbox.Server, policy: object = None) -> SandboxAgentClient:
        assert server == SERVER
        return SandboxAgentClient(server.address, clients.server_key(server.name), httpx.ASGITransport(app=agent))

    monkeypatch.setattr(clients, "sandbox_agent", client)
    return agent


@pytest.fixture
def at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """No pause between two tries of a call."""

    async def no_pause(seconds: float) -> None:
        return None

    monkeypatch.setattr("meta_harness.retrying.asyncio.sleep", no_pause)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Set once a call has to wait for a lock that another holds."""
    waits = asyncio.Event()

    class Lock(asyncio.Lock):
        async def acquire(self) -> Literal[True]:
            if self.locked():
                waits.set()
            return await super().acquire()

    monkeypatch.setattr(sandbox_agent.asyncio, "Lock", Lock)
    return waits


async def _is_kept_waiting(call: asyncio.Task[Any], waits: asyncio.Event) -> bool:
    """Whether the call has to wait for a lock. False when it ended without."""
    waiting = asyncio.create_task(waits.wait())
    await asyncio.wait({call, waiting}, return_when=asyncio.FIRST_COMPLETED)
    waiting.cancel()
    return not call.done()


async def test_a_run_goes_its_whole_course_on_another_server(agent: Agent, main_docker: Docker):
    there = sandbox.at(SERVER)
    assert isinstance(there, RemoteSandboxes) and not there.here

    box = await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())

    assert box.created and box.name == sandbox.container_name(RUN)
    assert box.proxy == "http://10.10.1.2:8091", "the address its control listener is published on"
    assert (agent.folder() / "harness-server.token").read_text() == box.token
    assert (agent.folder() / "workspace/app.py").read_text() == "x = 1\n"
    started = agent.docker.ran("run")[0]
    assert f"{agent.folder() / 'workspace'}:/workspace" in started and started[started.index("--cpus") + 1] == "2"

    again = await there.find(RUN)
    assert again is not None and (again.name, again.token, again.created) == (box.name, box.token, False)
    assert await there.is_running(RUN)
    assert await there.lost_service(RUN, ()) == ""
    assert await there.used(REF, RUN) == (6, 7)
    agent.docker.containers[sandbox.EGRESS_PROXY] = False
    assert "egress proxy" in await there.lost_service(RUN, ())

    (agent.folder() / "workspace/app.py").write_text("x = 2\n")
    assert await there.bring_back(RUN, REF, MB)
    assert (sandbox.workspace_for(REF, RUN) / "app.py").read_text() == "x = 2\n"

    gone = await there.remove(RUN, REF, peaks=True)

    assert (gone.existed, gone.sandbox_peak, gone.database_peak) == (True, 4096, None)
    assert sandbox.log_path_for(REF, RUN).read_text() == f"the log of {box.name}\n", "kept on the main server"
    assert box.name not in agent.docker.containers and not agent.folder().parent.exists()
    assert await there.find(RUN) is None and not await there.is_running(RUN)
    assert await there.bring_back(RUN, REF, MB) is False, "it holds none of the run's files now"
    assert (sandbox.workspace_for(REF, RUN) / "app.py").read_text() == "x = 2\n"
    assert main_docker.commands == [], "nothing of it was done here"


async def test_a_run_that_is_taken_up_again_never_has_its_work_written_over(agent: Agent):
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    work = agent.folder() / "workspace/app.py"
    work.write_text("x = 2\n")
    agent.calls.clear()

    box = await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())

    assert not box.created and work.read_text() == "x = 2\n"
    assert agent.calls == ["GET runs/RUN", "POST runs/RUN/start"], "no file is sent"

    # The agent holds the same rule itself, also for a sandbox that stopped, and for one that is gone.
    for state in (True, False, None):
        agent.docker.containers[box.name] = bool(state)
        if state is None:
            del agent.docker.containers[box.name]
        async with clients.sandbox_agent(SERVER) as asked, run_files.spool(REF, RUN) as tar:
            run_files.pack_out(tar, REF, RUN, MB)
            await asked.send_files(RUN, run_files.pieces(tar), MB)
        assert work.read_text() == "x = 2\n"
        if state is False:
            with pytest.raises(sandbox.SandboxError, match="mh-server-1: the harness server in .* exited with code 13"):
                await there.find(RUN)
            with pytest.raises(sandbox.SandboxError, match="exited with code 137") as stopped:
                await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
            assert isinstance(stopped.value, sandbox.StartFailed) and not stopped.value.nothing_there, "its work is"

    # As on the main server, a sandbox that is gone is started again on the workspace the first one left.
    agent.calls.clear()
    assert (await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())).created
    assert work.read_text() == "x = 2\n" and agent.calls == ["GET runs/RUN", "POST runs/RUN/start"]


async def test_no_sandbox_starts_without_the_runs_files(agent: Agent):
    """It would work in an empty folder, and that would come back as all of the repo deleted."""
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    async with clients.sandbox_agent(SERVER) as asked:
        # A look may remove a left-over run between the two calls that start it again.
        assert (await asked.run(RUN))["files"]
        await asked.remove(RUN)
        with pytest.raises(remote.Refused, match="no such run"):
            await asked.start(RUN, sandbox.IMAGE, 2, 4, ())
    assert agent.has(RUN) == (False, False)
    assert (await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())).created, "the next try sends them again"


async def test_a_run_with_no_repo_starts_in_an_empty_workspace(agent: Agent):
    run_id = f"{REF}:run-2"
    assert (await sandbox.at(SERVER).ensure(run_id, REF, sandbox.IMAGE, SMALL, ())).created
    assert list((agent.folder(run_id) / "workspace").iterdir()) == []


async def test_files_that_did_not_all_arrive_are_sent_again(agent: Agent):
    there = sandbox.at(SERVER)
    async with clients.sandbox_agent(SERVER) as asked:

        async def half() -> AsyncIterator[bytes]:
            yield bytes(512)

        with pytest.raises(remote.Refused, match="were cut short on their way"):
            await asked.send_files(RUN, half(), MB)
        assert not (await asked.run(RUN))["files"]

    assert (await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())).created
    assert (agent.folder() / "workspace/app.py").read_text() == "x = 1\n"


async def test_files_are_not_written_when_docker_cannot_say_whether_the_sandbox_is_there(agent: Agent, at_once: None):
    await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    (agent.folder() / "workspace/app.py").write_text("x = 2\n")
    agent.docker.answers = False

    with pytest.raises(sandbox.StartFailed, match="mh-server-1: .*Cannot connect to the Docker daemon"):
        await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())

    assert (agent.folder() / "workspace/app.py").read_text() == "x = 2\n"


async def test_a_removal_sent_again_answers_the_same_until_the_runs_files_come_again(agent: Agent):
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    async with clients.sandbox_agent(SERVER) as asked:
        first = await asked.remove(RUN)
        assert first["existed"] and first["log"] and first["sandbox_peak_bytes"] == 4096
        assert await asked.remove(RUN) == first
        await asked.look([])
        assert await asked.remove(RUN) == first, (
            "a look comes each 15 seconds, and a call is sent again later than that"
        )

        assert (await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())).created
        assert agent.has(RUN) == (True, True)
        assert (await asked.remove(RUN))["existed"]
        assert agent.has(RUN) == (False, False), "the answer kept from before stood in for no removal"


async def test_a_deletion_that_was_cut_off_leaves_nothing_that_counts_as_the_runs_files(
    agent: Agent, monkeypatch: pytest.MonkeyPatch
):
    """Its sandbox would start in what was left of the workspace, and the rest would come back as deleted."""
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())

    def cut_off(folder: Path) -> None:
        (folder / "workspace/app.py").unlink()
        raise OSError("the server stopped")

    with monkeypatch.context() as stopping:
        stopping.setattr(run_files, "delete", cut_off)
        refused = await agent.ask("DELETE", f"/v1/runs/{RUN}")
        assert refused.status_code >= 500 and "could not be deleted" in refused.text
    async with clients.sandbox_agent(SERVER) as asked:
        assert not (await asked.run(RUN))["files"]
    assert (await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())).created, "so the files are sent again"
    assert (agent.folder() / "workspace/app.py").read_text() == "x = 1\n"

    [left] = agent.folder().parent.glob(f"{sandbox_agent.GONE}*")
    await _look(RUN)
    assert left.exists(), "a deletion that began just now may still be at work on it"
    long_ago = time.time() - sandbox_agent.LEFT_OVER_SECONDS - 1
    os.utime(left, (long_ago, long_ago))
    await _look(RUN)
    assert not left.exists() and agent.has(RUN) == (True, True)


async def test_the_agent_keeps_the_answers_of_the_last_removals_only(agent: Agent, monkeypatch: pytest.MonkeyPatch):
    """Each holds a whole log, and no look may come for a long time."""
    monkeypatch.setattr(sandbox_agent, "REMOVALS_KEPT", 2)
    runs = [f"{REF}:run-{number}" for number in (1, 2, 3)]
    async with clients.sandbox_agent(SERVER) as asked:
        for run_id in runs:
            sandbox.workspace_for(REF, run_id).mkdir(parents=True, exist_ok=True)
            await sandbox.at(SERVER).ensure(run_id, REF, sandbox.IMAGE, SMALL, ())
            assert (await asked.remove(run_id))["existed"]
        assert [(await asked.remove(run_id))["existed"] for run_id in reversed(runs)] == [True, True, False]


async def test_a_sandbox_docker_did_not_remove_keeps_its_folder(agent: Agent):
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    agent.docker.keeps_containers = True

    with pytest.raises(sandbox.SandboxError, match="mh-server-1: docker did not remove mh-sandbox-"):
        await there.remove(RUN, REF, peaks=True)
    assert (agent.folder() / "workspace/app.py").is_file()

    agent.docker.keeps_containers = False
    assert (await there.remove(RUN, REF, peaks=True)).existed and not agent.folder().exists()


async def test_a_removal_that_hangs_there_is_given_up_on_in_time(agent: Agent, monkeypatch: pytest.MonkeyPatch):
    async def hangs(run_id: str, ref: str) -> bool:
        await asyncio.sleep(60)
        return True

    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    monkeypatch.setattr(sandbox, "destroy", hangs)
    removing = asyncio.create_task(there.remove(RUN, REF, peaks=True, within=0.05))
    ended, _ = await asyncio.wait({removing}, timeout=10)
    assert ended
    with pytest.raises(TimeoutError):
        await removing
    assert agent.docker.ran("rm") == []


async def test_the_agent_pulls_no_image_and_names_the_one_that_is_missing(agent: Agent):
    there = sandbox.at(SERVER)
    agent.docker.images = {sandbox.IMAGE}
    with pytest.raises(sandbox.StartFailed, match=f"mh-server-1: the image {sandbox.DATABASE_IMAGE} is not") as failed:
        await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ("postgres",))
    assert failed.value.servers_fault, "it is every run's image, so no other model would start there"
    assert agent.docker.ran("run") == [], "docker would have pulled the database's"

    agent.docker.images = {sandbox.DATABASE_IMAGE}
    for image in (sandbox.IMAGE, PROFILES_OWN):
        with pytest.raises(sandbox.StartFailed, match=f"mh-server-1: the image {image} is not") as failed:
            await there.ensure(RUN, REF, image, SMALL, ())
        assert failed.value.servers_fault is (image == sandbox.IMAGE), "a harness profile's own may be elsewhere"
    assert [args[args.index("--pull") + 1] for args in agent.docker.ran("run")] == ["never", "never"]
    assert agent.docker.ran("pull") == []


# A start that fails: whose cause it is, and whether anything of the run is there.


def _patch(name: str, value: Any, on: Any = sandbox) -> Callable[[Agent, pytest.MonkeyPatch], None]:
    return lambda agent, monkeypatch: monkeypatch.setattr(on, name, value)


def _docker_run_fails(why: str) -> Callable[[Agent, pytest.MonkeyPatch], None]:
    return lambda agent, monkeypatch: setattr(agent.docker, "run_fails", why)


def _raises(err: Exception) -> Callable[..., Any]:
    def fails(*args: object, **kwargs: object) -> None:
        raise err

    return fails


async def _never_ready(*args: object) -> None:
    raise sandbox.SandboxError("the harness server did not answer in 60 seconds")


async def _sends_nothing(*args: object) -> None:
    return None


def _no_answer_to(method: str, ending: str) -> Callable[[Agent, pytest.MonkeyPatch], None]:
    """The server stops answering this call of the run, and every later one."""

    def stop(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> None:
        answers = Agent.__call__

        async def gone(self: Agent, scope: MutableMapping[str, Any], receive: Any, send: Send) -> None:
            if scope["method"] == method and scope["path"].endswith(ending):
                raise httpx.ConnectError("no route to host")
            await answers(self, scope, receive, send)

        monkeypatch.setattr(Agent, "__call__", gone)

    return stop


NO_ROOM = run_files.FilesError("The run's files could not be unpacked: No space left on device.", "Free some disk.")


@pytest.mark.parametrize(
    ("breaks", "image", "cpus", "why", "nothing_there"),
    [
        pytest.param(_patch("server_key", lambda name: "wrong", clients), None, 2, "401", False, id="its key"),
        pytest.param(_no_answer_to("GET", "run-1"), None, 2, "did not answer", False, id="no answer at all"),
        pytest.param(_no_answer_to("POST", "/start"), None, 2, "did not answer", True, id="no answer to the start"),
        pytest.param(_patch("unpack_out", _raises(NO_ROOM), run_files), None, 2, "No space left", True, id="its disk"),
        pytest.param(_docker_run_fails("no such runtime"), None, 2, "no such runtime", True, id="its Docker"),
        pytest.param(_patch("_wait_ready", _never_ready), None, 2, "did not answer in 60", True, id="never ready"),
        pytest.param(
            lambda agent, monkeypatch: setattr(agent.docker, "control", "10.10.9.9:8091"),
            None,
            2,
            "not at the server's own address",
            True,
            id="its proxy",
        ),
    ],
)
async def test_a_start_that_fails_for_a_cause_of_the_servers_says_so(
    agent: Agent, at_once: None, monkeypatch, breaks, image, cpus, why, nothing_there
):
    breaks(agent, monkeypatch)
    failed = await _fails_to_start(image, cpus)
    assert why in str(failed) and str(failed).startswith("mh-server-1: ")
    assert (failed.servers_fault, failed.nothing_there) == (True, nothing_there)


@pytest.mark.parametrize(
    ("breaks", "image", "cpus", "why"),
    [
        pytest.param(_docker_run_fails("exec: no sh"), PROFILES_OWN, 2, "exec: no sh", id="its profile's image"),
        pytest.param(_patch("_wait_ready", _never_ready), PROFILES_OWN, 2, "in 60 seconds", id="which is never ready"),
        pytest.param(
            _docker_run_fails("Range of CPUs is from 0.01 to 8.00, as there are only 8 CPUs available"),
            None,
            16,
            "Range of CPUs",
            id="more processors than the server has",
        ),
        pytest.param(lambda *_: None, None, 2000, "422", id="a limit the agent takes from nobody"),
        pytest.param(
            _patch("unpack_out", _raises(run_files.NotTaken("It holds a device.", "Remove it.")), run_files),
            None,
            2,
            "It holds a device",
            id="files no run may have",
        ),
        pytest.param(
            _patch("pack_out", _raises(run_files.FilesError("They could not be read.", "Try again.")), run_files),
            None,
            2,
            "They could not be read",
            id="files the main server could not pack",
        ),
        pytest.param(_no_answer_to("PUT", "/files"), None, 2, "did not take the run's files", id="its one upload"),
        pytest.param(_patch("_send_files", _sends_nothing, RemoteSandboxes), None, 2, "no such run", id="files gone"),
    ],
)
async def test_a_start_that_fails_for_a_cause_of_the_runs_keeps_no_other_run_away(
    agent: Agent, at_once: None, monkeypatch, breaks, image, cpus, why
):
    agent.docker.images.add(PROFILES_OWN)
    breaks(agent, monkeypatch)
    failed = await _fails_to_start(image, cpus)
    assert why in str(failed)
    assert (failed.servers_fault, failed.nothing_there) == (False, True)


@pytest.mark.parametrize(("image", "raised"), [(sandbox.IMAGE, "SandboxError"), (PROFILES_OWN, "OnlyThisRun")])
async def test_a_first_try_that_is_never_ready_says_whether_its_image_may_be_why(
    main_docker: Docker, monkeypatch, image, raised
):
    """It may take longer than the client goes on trying, so no second try finds the sandbox and says it."""
    main_docker.images.add(PROFILES_OWN)
    monkeypatch.setattr(sandbox, "_wait_ready", _never_ready)
    with pytest.raises(sandbox.SandboxError) as failed:
        await sandbox.ensure(RUN, REF, image, SMALL)
    assert type(failed.value).__name__ == raised


async def _fails_to_start(image: str | None, cpus: float) -> sandbox.StartFailed:
    resources = sandbox.Resources(cpus=cpus, memory_gb=4)
    with pytest.raises(sandbox.StartFailed) as failed:
        await sandbox.at(SERVER).ensure(RUN, REF, image or sandbox.IMAGE, resources, ())
    return failed.value


async def test_an_upload_is_sent_once(agent: Agent, at_once: None, monkeypatch: pytest.MonkeyPatch):
    """It fails the start, and the run gets a place on another server."""
    _no_answer_to("PUT", "/files")(agent, monkeypatch)
    sent = []
    send = SandboxAgentClient.send_files

    async def counted(self: SandboxAgentClient, *args: Any) -> Any:
        sent.append(args[0])
        return await send(self, *args)

    monkeypatch.setattr(SandboxAgentClient, "send_files", counted)
    await _fails_to_start(None, 2)
    assert sent == [RUN] and agent.calls == ["GET runs/RUN"], "nor is a start asked for without them"


async def test_an_error_there_is_the_one_the_same_call_raises_here(agent: Agent):
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    big = agent.folder() / "workspace/big"
    big.write_bytes(b"x" * 2 * MB)
    with pytest.raises(run_files.OverLimit, match="^its files and the repos it reads hold"):
        await there.bring_back(RUN, REF, MB)
    big.unlink()

    git_dir = agent.folder() / "git"
    git_dir.mkdir()
    (agent.folder() / "workspace/vendor/.git").mkdir(parents=True)
    with pytest.raises(code_hosts.CodeHostError, match="^the run left a git repository") as nested:
        await there.bring_back(RUN, REF, MB)
    assert not nested.value.retryable
    assert (sandbox.workspace_for(REF, RUN) / "app.py").read_text() == "x = 1\n"


async def test_files_that_change_on_their_way_back_are_not_taken_and_the_run_can_go(agent: Agent, monkeypatch, caplog):
    """The agent has answered by then, so all it can do is stop. A tar that ended well would delete the rest here."""
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    for name in "abc":
        (agent.folder() / "workspace" / name).write_bytes(b"x" * 2 * run_files.PIECE_BYTES)
    pack_back = run_files.pack_back

    async def changes(*args: Any) -> AsyncIterator[bytes]:
        async for piece in pack_back(*args):
            yield piece
            for name in "abc":
                (agent.folder() / "workspace" / name).write_bytes(b"x")

    with monkeypatch.context() as changing:
        changing.setattr(run_files, "pack_back", changes)
        with pytest.raises(sandbox.SandboxError, match="^The run's files were cut short on their way."):
            await there.bring_back(RUN, REF, 10 * MB)
    assert f"the files of run {RUN} stopped on their way: The run's files could not be packed" in caplog.text
    assert [path.name for path in sandbox.workspace_for(REF, RUN).iterdir()] == ["app.py"]

    assert await there.bring_back(RUN, REF, 10 * MB), "the next try takes them as they are now"
    assert (await there.remove(RUN, REF, peaks=True)).existed


async def _files_sent_to(agent: Agent, send: Send) -> None:
    """The run's files asked of the agent by a caller that takes each part of the answer with `send`. This whole process
    is the other server from now on, since another call comes while this one goes on."""

    async def asks() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    agent.monkeypatch.setattr(sandbox, "RUNS_DIR", agent.runs)
    agent.monkeypatch.setattr(sandbox, "_docker", agent.docker)
    path = f"/v1/runs/{RUN}/files"
    headers = [(b"authorization", f"Bearer {clients.server_key(SERVER.name)}".encode())]
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1", "method": "GET"}
    scope |= {"path": path, "raw_path": path.encode(), "query_string": b"limit_bytes=99999999", "headers": headers}
    await agent.app(scope, asks, send)


def _asked(agent: Agent) -> SandboxAgentClient:
    """The agent's client, for a call that comes while another goes on."""
    return SandboxAgentClient(SERVER.address, clients.server_key(SERVER.name), httpx.ASGITransport(app=agent.app))


async def test_a_caller_that_stops_reading_the_files_leaves_the_run_free_for_the_next_call(agent: Agent):
    await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    (agent.folder() / "workspace/big").write_bytes(b"x" * 8 * run_files.PIECE_BYTES)

    async def hangs_up(message: Any) -> None:
        if message.get("body"):
            raise OSError("the caller has gone")

    # What it raised is kept, and with it all that was open then: nothing here is closed by being forgotten.
    with pytest.raises(ClientDisconnect) as gone:
        await _files_sent_to(agent, hangs_up)
    async with _asked(agent) as asked:
        assert (await asyncio.wait_for(asked.remove(RUN), 10))["existed"], "it waits for no lock"
    assert gone.value


async def test_a_run_is_not_removed_while_its_files_are_sent(agent: Agent, waits: asyncio.Event):
    """Files that are gone are left out of the tar, so it would end well and delete them on the main server."""
    await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    (agent.folder() / "workspace/big").write_bytes(b"x" * 8 * run_files.PIECE_BYTES)
    first, go, sent = asyncio.Event(), asyncio.Event(), bytearray()

    async def slowly(message: Any) -> None:
        sent.extend(message.get("body", b""))
        if sent:
            first.set()
            await go.wait()

    sending = asyncio.create_task(_files_sent_to(agent, slowly))
    await first.wait()
    async with _asked(agent) as asked:
        remove = asyncio.create_task(asked.remove(RUN))
        assert await _is_kept_waiting(remove, waits)
        go.set()
        await sending
        assert len(sent) > 8 * run_files.PIECE_BYTES and (await remove)["existed"]


@pytest.mark.usefixtures("main_docker", "at_once")
async def test_a_server_that_does_not_answer_is_named(monkeypatch: pytest.MonkeyPatch):
    def refuses(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def client(server: sandbox.Server) -> SandboxAgentClient:
        made = SandboxAgentClient(server.address, "k", httpx.MockTransport(refuses))
        return made

    monkeypatch.setattr(clients, "sandbox_agent", client)
    with pytest.raises(
        sandbox.SandboxError, match="mh-server-1: the server that holds the task sandbox did not answer"
    ):
        await sandbox.at(SERVER).find(RUN)


async def test_a_grant_key_goes_through_no_proxy_but_the_servers_own(agent: Agent):
    """The harness client sends the run's grant key through the proxy the agent names."""
    agent.docker.control = "10.10.0.9:5432"
    with pytest.raises(sandbox.SandboxError, match="mh-server-1: its egress proxy answers at http://10.10.0.9:5432"):
        await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())


# Sign-in, and what the agent may be told and may hold.


def test_each_server_has_a_key_of_its_own(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MH_SERVERS_KEY", SECRET)
    key = clients.server_key("mh-server-1")
    assert key == hmac.new(SECRET.encode(), b"mh-server-1", hashlib.sha256).hexdigest()
    assert key != clients.server_key("mh-server-2")
    asked = clients.sandbox_agent(SERVER)
    assert asked.http.http.headers["Authorization"] == f"Bearer {key}"
    assert asked.base_url == "http://10.10.1.2:8306"
    assert clients.sandbox_agent(sandbox.Server("mh-server-1", "127.0.0.1:9")).base_url == "http://127.0.0.1:9"


@pytest.mark.parametrize("secret", ("", "too short"))
def test_a_server_can_be_called_only_with_a_secret_no_one_can_guess(monkeypatch: pytest.MonkeyPatch, secret: str):
    monkeypatch.setenv("MH_SERVERS_KEY", secret)
    with pytest.raises(errors.SettingError, match="MH_SERVERS_KEY .* 32 characters or more, then restart Muxxy"):
        clients.sandbox_agent(SERVER)
    if secret:
        with pytest.raises(clients.ServersKeyError):
            clients.check_servers_key()
    else:
        clients.check_servers_key()  # a deployment of one server


async def test_the_worker_does_not_start_with_a_secret_someone_could_guess(monkeypatch: pytest.MonkeyPatch, capsys):
    class Reached(Exception):
        """The start got past the secret's check."""

    def past() -> None:
        raise Reached

    monkeypatch.setattr(worker, "_configure_logging", lambda: None)
    monkeypatch.setattr(worker.routing, "validate", lambda: [])
    # What the worker checks next.
    monkeypatch.setattr(worker.local_repos, "check_settings", past)
    monkeypatch.setenv("MH_SERVERS_KEY", "too short")
    with pytest.raises(SystemExit) as stopped:
        await worker.main()
    assert stopped.value.code == 1
    assert "the key for added servers is not usable: MH_SERVERS_KEY has fewer than 32" in capsys.readouterr().out

    monkeypatch.setenv("MH_SERVERS_KEY", SECRET)
    with pytest.raises(Reached):
        await worker.main()


async def test_the_agent_opens_to_its_own_key_and_to_no_other(agent: Agent):
    for key in (clients.server_key("mh-server-2"), SECRET, "svc"):
        assert (await agent.ask("GET", f"/v1/runs/{RUN}", key=key)).status_code == 401
    calls = [
        (method, path)
        for path, methods in agent.app.openapi()["paths"].items()
        for method in methods
        if path != "/health"
    ]
    assert len(calls) == 7
    for method, path in calls:
        answer = await agent.ask(method, path.replace("{run_id}", RUN), key="wrong")
        assert answer.status_code == 401, f"{method} {path}"
    assert agent.docker.commands == []
    assert (await agent.ask("GET", f"/v1/runs/{RUN}")).status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/runs/..:run-1", None),
        ("GET", "/v1/runs/run-task-..:run-1", None),
        ("GET", "/v1/runs/run-task-:run-1", None),
        ("GET", "/v1/runs/.t-1:run-1", None),
        ("GET", "/v1/runs/-t-1:run-1", None),
        ("GET", "/v1/runs/t-1%2F..%2Ft-2:run-1", None),
        ("GET", "/v1/runs/t-1:run-1:run-2", None),
        ("GET", "/v1/runs/t-1", None),
        ("GET", "/v1/runs/t-1:run-", None),
        ("DELETE", "/v1/runs/t-1:..", None),
        ("DELETE", "/v1/runs/t-1:.new-x", None),
        ("DELETE", "/v1/runs/t-1:run-1%2F..%2F..", None),
        ("GET", "/v1/runs/t%201:run-1", None),
        ("POST", "/v1/look", {"runs": ["../t-1:run-1"]}),
        ("POST", "/v1/look", {}),
        ("POST", "/start", {"image": "--privileged"}),
        ("POST", "/start", {"image": "harness-pi:dev --volume /:/host"}),
        ("POST", "/start", {"cpus": 0}),
        ("POST", "/start", {"memory_gb": -1}),
        ("POST", "/start", {"services": ["redis"]}),
        ("PUT", "/files?limit_bytes=0", None),
        ("GET", "/files", None),
        ("GET", "/watch?services=redis", None),
    ],
)
async def test_the_agent_takes_nothing_that_names_a_path_or_an_argument_of_dockers(
    agent: Agent, method: str, path: str, body: dict | None
):
    given = {"image": sandbox.IMAGE, "cpus": 2, "memory_gb": 4, **body} if path == "/start" and body else body
    answer = await agent.ask(method, path if path.startswith("/v1") else f"/v1/runs/{RUN}{path}", json=given)
    assert answer.status_code in (404, 422) if "%2F" in path else answer.status_code == 422, answer.text
    assert agent.docker.commands == [] and not agent.runs.exists()


@pytest.mark.parametrize(
    "run_id", (RUN, SAMPLE, run_id_for("t-0123456789ab", 12), run_id_for(workflow_id_for("e2e-1"), 3))
)
async def test_the_agent_takes_every_run_id_muxxy_makes(agent: Agent, run_id: str):
    ref = ref_for(run_id.rsplit(":", 1)[0])
    (sandbox.workspace_for(ref, run_id)).mkdir(parents=True, exist_ok=True)
    there = sandbox.at(SERVER)
    await there.ensure(run_id, ref, sandbox.IMAGE, SMALL, ())
    assert agent.has(run_id) == (True, True)
    assert (await there.remove(run_id, ref, peaks=False)).existed and agent.has(run_id) == (False, False)


@pytest.fixture
def no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    for setting in environment.secrets():
        monkeypatch.delenv(setting.name, raising=False)


@pytest.mark.parametrize("name", [setting.name for setting in environment.secrets()])
@pytest.mark.usefixtures("no_secret")
def test_the_agent_does_not_start_with_a_secret_of_the_main_servers(monkeypatch: pytest.MonkeyPatch, name: str):
    monkeypatch.setenv("MH_SERVICE_KEYS", "control:its-own")
    sandbox_agent.create_app()

    monkeypatch.setenv(name, "x")
    with pytest.raises(sandbox_agent.AgentSettings, match=f"while {name} is set: only the main server may hold it"):
        sandbox_agent.create_app()


@pytest.mark.parametrize("keys", ("", "control:one,planner:two"))
@pytest.mark.usefixtures("no_secret")
def test_the_agent_takes_exactly_one_key(monkeypatch: pytest.MonkeyPatch, keys: str):
    monkeypatch.setenv("MH_SERVICE_KEYS", keys)
    with pytest.raises(sandbox_agent.AgentSettings, match="and the task sandbox agent takes one"):
        sandbox_agent.create_app()


@pytest.mark.usefixtures("no_secret")
def test_the_command_that_starts_the_agent_says_why_it_will_not(monkeypatch: pytest.MonkeyPatch):
    served = []
    monkeypatch.setattr(cli, "_run", lambda app, *where: served.append(where))
    monkeypatch.setattr(cli, "_journal_logs", lambda tag: None)
    monkeypatch.setenv("MH_SERVICE_KEYS", "control:its-own")
    started = CliRunner().invoke(cli.main, ["sandbox-agent", "serve", "--host", "10.10.1.2"])
    assert started.exit_code == 0 and served == [("10.10.1.2", 8306, None)], started.output

    monkeypatch.setenv("MH_DATABASE_URL", "postgresql://main")
    stopped = CliRunner().invoke(cli.main, ["sandbox-agent", "serve"])
    assert stopped.exit_code == 1 and stopped.output.startswith("Error: ") and "MH_DATABASE_URL" in stopped.output
    assert "postgresql://main" not in stopped.output and len(served) == 1


# The look.

Disk = namedtuple("Disk", "total used free")


async def _look(*runs: str) -> dict[str, Any]:
    async with clients.sandbox_agent(SERVER) as asked:
        return await asked.look(runs)


async def test_a_look_says_what_the_server_is_and_whether_it_can_take_a_run(agent: Agent, monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "7")
    monkeypatch.setenv("MH_COMMIT", "abc123")
    disk = Disk(100, 85, 15)
    monkeypatch.setattr(run_folders.shutil, "disk_usage", lambda folder: disk)

    assert await _look() == {
        "ready": True,
        "why": "",
        "room": 7,
        "machine_type": "e2-standard-8",
        "commit": "abc123",
        "disk_free_bytes": 15,
        "disk_bytes": 100,
        "holds": [],
    }

    disk = Disk(100, 86, 14)
    found = await _look()
    assert (found["ready"], found["why"]) == (False, "its disk is almost full")

    for ends, why in (
        (lambda: agent.docker.containers.update({sandbox.EGRESS_PROXY: False}), "the egress proxy"),
        (lambda: agent.docker.images.discard(sandbox.DATABASE_IMAGE), f"the image {sandbox.DATABASE_IMAGE} is not on"),
        (lambda: agent.docker.images.discard(sandbox.IMAGE), f"the image {sandbox.IMAGE} is not on it"),
        (lambda: setattr(agent.docker, "answers", False), "Docker does not answer"),
    ):
        ends()
        found = await _look()
        assert not found["ready"] and found["why"].startswith(why)


async def test_a_look_says_which_runs_have_a_container_here_placed_or_not(agent: Agent):
    await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    assert (await _look(RUN))["holds"] == (await _look())["holds"] == [RUN]
    agent.docker.answers = False
    found = await _look()
    assert found["holds"] is None and not found["ready"], "a Docker that does not answer does not say"


async def test_a_look_goes_on_without_a_machine_type_and_asks_for_it_again(agent: Agent):
    agent.size = None
    assert (await _look())["machine_type"] == ""
    agent.size = machine.Size("e2-standard-8", 7)
    assert (await _look())["machine_type"] == "e2-standard-8"
    assert (await _look())["room"] == kinds.sandbox_ceiling()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The agent's clock, in seconds, as its one item."""
    now = [1000.0]
    monkeypatch.setattr(sandbox_agent.time, "monotonic", lambda: now[0])
    return now


async def _started(*runs: str) -> None:
    for run_id in runs:
        ref = ref_for(run_id.rsplit(":", 1)[0])
        sandbox.workspace_for(ref, run_id).mkdir(parents=True, exist_ok=True)
        await sandbox.at(SERVER).ensure(run_id, ref, sandbox.IMAGE, SMALL, ())


async def test_a_look_removes_a_run_that_every_look_left_out_for_five_minutes(agent: Agent, clock: list[float]):
    other = "t-ba9876543210:run-3"
    await _started(RUN, other, SAMPLE)

    await _look(RUN)
    clock[0] += sandbox_agent.LEFT_OVER_SECONDS - 1
    await _look(RUN)
    assert [agent.has(run_id) for run_id in (RUN, other, SAMPLE)] == [(True, True)] * 3, "not for long enough"

    clock[0] += 1
    await _look(RUN)
    assert agent.has(RUN) == (True, True)
    assert agent.has(other) == agent.has(SAMPLE) == (False, False), "each by the id its container carries"
    assert not agent.folder(other).parent.exists()


async def test_one_wrong_list_removes_no_sandbox(agent: Agent, clock: list[float]):
    """However old the run is, and however long ago the list was wrong."""
    await _started(RUN)
    for wrong in range(3):
        clock[0] += 2 * sandbox_agent.LEFT_OVER_SECONDS
        await _look()
        assert agent.has(RUN) == (True, True), wrong
        clock[0] += 15
        await _look(RUN)
    clock[0] += 15
    await _look()
    assert agent.has(RUN) == (True, True), "it counts from the first look that left it out again"


async def test_a_look_that_cannot_ask_docker_whose_the_containers_are_removes_nothing(agent: Agent, clock: list[float]):
    await _started(SAMPLE)
    await _look()
    clock[0] += sandbox_agent.LEFT_OVER_SECONDS
    agent.docker.answers = False
    await _look()
    assert agent.folder(SAMPLE).is_dir()
    agent.docker.answers = True
    await _look()
    assert agent.has(SAMPLE) == (False, False)


async def test_a_left_over_run_that_cannot_be_removed_leaves_the_others_to_go(agent: Agent, clock, monkeypatch):
    for name in ("t-1/run-1", "t-2/run-1"):
        (agent.runs / name).mkdir(parents=True)
    delete = run_files.delete

    def fails(folder: Path) -> None:
        if folder.parent.name == "t-1":
            raise PermissionError("no")
        delete(folder)

    monkeypatch.setattr(run_files, "delete", fails)
    await _look()
    clock[0] += sandbox_agent.LEFT_OVER_SECONDS
    assert (await _look())["ready"]
    # What could not be deleted has a name that is no run's by then, so it never counts as a run's files.
    assert list((agent.runs / "t-1").glob(f"{sandbox_agent.GONE}run-1-*")) and not (agent.runs / "t-2").exists()


# This server's own sandboxes.


async def _course(on: sandbox.Sandboxes) -> None:
    """All a run asks of its sandbox, in its order."""
    await on.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    await on.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    assert await on.find(RUN) is not None
    assert await on.lost_service(RUN, ()) == ""
    assert await on.used(REF, RUN) == (6, 7)
    assert await on.bring_back(RUN, REF, 1)
    assert (await on.remove(RUN, REF, peaks=True)).existed
    assert not await on.is_running(RUN)


@pytest.mark.parametrize("server", (None, sandbox.Server("control"), sandbox.Server("control", "10.10.0.2")))
async def test_a_run_on_the_main_server_gives_docker_the_commands_it_always_did(main_docker: Docker, server):
    """Written out here as they were before a sandbox could be on another server."""
    on = sandbox.at(server)
    assert on.here

    await _course(on)

    name, network, database = sandbox.container_name(RUN), sandbox.network_name(RUN), sandbox.database_name(RUN)
    proxy, port = sandbox.EGRESS_PROXY, ("port", sandbox.EGRESS_PROXY, f"{sandbox.CONTROL_PORT}/tcp")
    running = ("inspect", "--format", "{{.State.Running}}")
    workspace = sandbox.workspace_for(REF, RUN)
    started = sandbox.run_args(
        name=name,
        network=network,
        run_id=RUN,
        ref=REF,
        workspace=workspace,
        git_dir=sandbox.git_dir_for(REF, RUN),
        image=sandbox.IMAGE,
        resources=SMALL,
        database="",
    )
    labels = (f"{sandbox.SAMPLE_LABEL}=1", f"meta-harness.run_id={RUN}", f"meta-harness.ref={REF}")
    assert main_docker.commands == [
        ("inspect", name),
        ("network", "inspect", network),
        ("network", "create", "--internal", *(part for label in labels for part in ("--label", label)), network),
        ("network", "connect", network, proxy),
        port,
        tuple(started),
        ("inspect", name),
        port,
        ("inspect", name),
        port,
        (*running, proxy),
        ("inspect", "--size", "--format", "{{.SizeRw}}", name),
        ("exec", name, "/bin/cat", "/sys/fs/cgroup/memory.peak"),
        ("exec", database, "/bin/cat", "/sys/fs/cgroup/memory.peak"),
        ("logs", name),
        ("rm", "--force", name),
        ("rm", "--force", database),
        ("ps", "--all", "--quiet", "--filter", f"label={sandbox.EGRESS_ROLE}"),
        ("network", "disconnect", "--force", network, proxy),
        ("network", "rm", network),
        (*running, name),
    ]


async def test_every_run_is_on_the_main_server_until_one_is_placed_elsewhere():
    assert await run_server.of(RUN) is None
    assert (await run_server.sandboxes(RUN)).here


async def test_the_control_listener_is_reached_where_docker_says_it_is(monkeypatch: pytest.MonkeyPatch):
    for said, address in (("127.0.0.1:41234", "http://127.0.0.1:41234"), ("10.10.1.2:8093", "http://10.10.1.2:8093")):
        monkeypatch.setattr(sandbox, "_docker", Docker(control=said))
        assert await sandbox.control_proxy() == address


async def test_two_calls_about_one_run_do_not_meet(agent: Agent, waits: asyncio.Event, monkeypatch: pytest.MonkeyPatch):
    """The main server gave up on a start and asked for the removal, and the start is still going."""
    going, go = asyncio.Event(), asyncio.Event()
    ensure = sandbox.ensure

    async def slow(*args: Any, **fields: Any) -> sandbox.Sandbox:
        going.set()
        await go.wait()
        return await ensure(*args, **fields)

    # Both are answered at once, so this whole process is the other server.
    monkeypatch.setattr(sandbox, "RUNS_DIR", agent.runs)
    monkeypatch.setattr(sandbox, "_docker", agent.docker)
    monkeypatch.setattr(sandbox, "ensure", slow)
    sandbox.workspace_for(REF, RUN).mkdir(parents=True)
    async with _asked(agent) as asked:
        start = asyncio.create_task(asked.start(RUN, sandbox.IMAGE, 2, 4, ()))
        await going.wait()
        remove = asyncio.create_task(asked.remove(RUN))
        assert await _is_kept_waiting(remove, waits) and agent.docker.commands == [], "it does nothing meanwhile"
        go.set()
        await start
        assert (await remove)["existed"], "it waited for the sandbox to be there, and then removed it"
    assert sandbox.container_name(RUN) not in agent.docker.containers
