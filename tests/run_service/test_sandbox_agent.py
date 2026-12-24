"""The task sandboxes on another server: the agent there, the main server's side of each call, and what neither may do.

The agent runs in this process, with a Docker and a folder of runs of its own, and the main server's side calls it
through the real client."""

import asyncio
import hashlib
import json
import os
import time
from collections import namedtuple
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import settling
from click.testing import CliRunner
from fastapi import FastAPI

from meta_harness import cli, clients, code_hosts, environment, errors
from meta_harness.config import kinds
from meta_harness.costs import machine
from meta_harness.run_service import disk_watch, run_files, run_server, sandbox, sandbox_agent, worker
from meta_harness.run_service.remote_sandbox import RemoteSandboxes
from meta_harness.run_service.sandbox_agent_client import SandboxAgentClient

REF, RUN = "t-1", "run-task-t-1:run-1"
SECRET = "a secret of the main server's, long enough"
SERVER = sandbox.Server("mh-server-1", "10.10.1.2")
SMALL = sandbox.Resources(cpus=2, memory_gb=4)
MB = 1024 * 1024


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

    async def __call__(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        self.commands.append(args)
        if not self.answers:
            return 1, "", "Cannot connect to the Docker daemon"
        last = args[-1]
        match args[0]:
            case "image":
                return (0, "sha256:1", "") if last in self.images else (1, "", "No such image")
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
            case "run":
                if last not in self.images:
                    return 125, "", f"No such image: {last}"
                self.containers[args[args.index("--name") + 1]] = True
            case "rm" if not self.keeps_containers:
                self.containers.pop(last, None)
            case "network" if args[1] == "inspect":
                return 1, "", "No such network"
        return 0, "", ""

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
        key = hashlib.sha256(f"{SECRET}:{SERVER.name}".encode()).hexdigest()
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

    def client(server: sandbox.Server) -> SandboxAgentClient:
        assert server == SERVER
        return SandboxAgentClient(server.address, clients.server_key(server.name), httpx.ASGITransport(app=agent))

    monkeypatch.setattr(clients, "sandbox_agent", client)
    return agent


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

    # The agent holds the same rule itself, also for a sandbox that stopped.
    for runs in (True, False):
        agent.docker.containers[box.name] = runs
        async with clients.sandbox_agent(SERVER) as asked, run_files.spool(REF, RUN) as tar:
            run_files.pack_out(tar, REF, RUN, MB)
            await asked.send_files(RUN, run_files.pieces(tar), MB)
        assert work.read_text() == "x = 2\n"
    with pytest.raises(sandbox.SandboxError, match="mh-server-1: the harness server in .* exited with code 137"):
        await there.find(RUN)
    with pytest.raises(sandbox.SandboxError, match="exited with code 137"):
        await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())


async def test_files_are_not_written_when_docker_cannot_say_whether_the_sandbox_is_there(agent: Agent):
    await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    (agent.folder() / "workspace/app.py").write_text("x = 2\n")
    agent.docker.answers = False

    with pytest.raises(sandbox.SandboxError, match="mh-server-1: docker could not list the containers"):
        await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())

    assert (agent.folder() / "workspace/app.py").read_text() == "x = 2\n"


async def test_a_removal_sent_again_answers_the_same_until_the_next_look(agent: Agent):
    await sandbox.at(SERVER).ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    async with clients.sandbox_agent(SERVER) as asked:
        first = await asked.remove(RUN)
        assert first["existed"] and first["log"] and first["sandbox_peak_bytes"] == 4096
        assert await asked.remove(RUN) == first
        await asked.look([RUN])
        assert (await asked.remove(RUN))["existed"] is False


async def test_a_sandbox_docker_did_not_remove_keeps_its_folder(agent: Agent):
    there = sandbox.at(SERVER)
    await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    agent.docker.keeps_containers = True

    with pytest.raises(sandbox.SandboxError, match="mh-server-1: docker did not remove mh-sandbox-"):
        await there.remove(RUN, REF, peaks=True)
    assert (agent.folder() / "workspace/app.py").is_file()

    agent.docker.keeps_containers = False
    assert (await there.remove(RUN, REF, peaks=True)).existed and not agent.folder().exists()


async def test_the_agent_pulls_no_image_and_names_the_one_that_is_missing(agent: Agent):
    there = sandbox.at(SERVER)
    agent.docker.images = {sandbox.IMAGE}
    with pytest.raises(sandbox.ImageMissing, match=f"mh-server-1: the image {sandbox.DATABASE_IMAGE} is not"):
        await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ("postgres",))
    assert agent.docker.ran("run") == [], "docker would have pulled the database's"

    agent.docker.images = {sandbox.DATABASE_IMAGE}
    with pytest.raises(sandbox.ImageMissing, match=f"mh-server-1: the image {sandbox.IMAGE} is not"):
        await there.ensure(RUN, REF, sandbox.IMAGE, SMALL, ())
    assert [args[args.index("--pull") + 1] for args in agent.docker.ran("run")] == ["never"]
    assert agent.docker.ran("pull") == []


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


async def test_a_server_that_does_not_answer_is_named(main_docker: Docker, monkeypatch: pytest.MonkeyPatch):
    def refuses(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def client(server: sandbox.Server) -> SandboxAgentClient:
        made = SandboxAgentClient(server.address, "k", httpx.MockTransport(refuses))
        return made

    async def at_once(seconds: float) -> None:
        return None

    monkeypatch.setattr(clients, "sandbox_agent", client)
    monkeypatch.setattr("meta_harness.retrying.asyncio.sleep", at_once)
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
    assert key == hashlib.sha256(f"{SECRET}:mh-server-1".encode()).hexdigest() != clients.server_key("mh-server-2")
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
        ("GET", "/v1/runs/t-1:run-1", None),
        ("GET", "/v1/runs/run-task-..:run-1", None),
        ("DELETE", "/v1/runs/run-task-t-1:..", None),
        ("DELETE", "/v1/runs/run-task-t-1:.new-x", None),
        ("GET", "/v1/runs/run-task-t%201:run-1", None),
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
    given = {"image": sandbox.IMAGE, "cpus": 2, "memory_gb": 4, **body} if body else None
    answer = await agent.ask(method, path if path.startswith("/v1") else f"/v1/runs/{RUN}{path}", json=given)
    assert answer.status_code == 422, answer.text
    assert agent.docker.commands == [] and not agent.runs.exists()


@pytest.mark.parametrize("name", [setting.name for setting in sandbox_agent.MUST_NOT_HOLD])
def test_the_agent_does_not_start_with_a_secret_of_the_main_servers(monkeypatch: pytest.MonkeyPatch, name: str):
    for setting in sandbox_agent.MUST_NOT_HOLD:
        monkeypatch.delenv(setting.name, raising=False)
    monkeypatch.setenv("MH_SERVICE_KEYS", "control:its-own")
    sandbox_agent.create_app()

    monkeypatch.setenv(name, "x")
    with pytest.raises(sandbox_agent.AgentSettings, match=f"while {name} is set: only the main server may hold it"):
        sandbox_agent.create_app()


def test_the_secrets_the_agent_may_not_hold():
    assert {setting.name for setting in sandbox_agent.MUST_NOT_HOLD} == {
        "MH_DATABASE_URL",
        "GATEWAY_API_KEY",
        "MH_SERVICE_KEY",
        "MH_SERVERS_KEY",
    }
    assert environment.MH_SERVERS_KEY.name == "MH_SERVERS_KEY"


@pytest.mark.parametrize("keys", ("", "control:one,planner:two"))
def test_the_agent_takes_exactly_one_key(monkeypatch: pytest.MonkeyPatch, keys: str):
    for setting in sandbox_agent.MUST_NOT_HOLD:
        monkeypatch.delenv(setting.name, raising=False)
    monkeypatch.setenv("MH_SERVICE_KEYS", keys)
    with pytest.raises(sandbox_agent.AgentSettings, match="and the task sandbox agent takes one"):
        sandbox_agent.create_app()


def test_the_command_that_starts_the_agent_says_why_it_will_not(monkeypatch: pytest.MonkeyPatch):
    served = []
    monkeypatch.setattr(cli, "_run", lambda app, *where: served.append(where))
    monkeypatch.setattr(cli, "_journal_logs", lambda tag: None)
    for setting in sandbox_agent.MUST_NOT_HOLD:
        monkeypatch.delenv(setting.name, raising=False)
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
    monkeypatch.setattr(sandbox_agent.shutil, "disk_usage", lambda folder: disk)

    assert await _look() == {
        "ready": True,
        "why": "",
        "room": 7,
        "machine_type": "e2-standard-8",
        "commit": "abc123",
        "disk_free_bytes": 15,
        "disk_bytes": 100,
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


async def test_a_look_goes_on_without_a_machine_type_and_asks_for_it_again(agent: Agent):
    agent.size = None
    assert (await _look())["machine_type"] == ""
    agent.size = machine.Size("e2-standard-8", 7)
    assert (await _look())["machine_type"] == "e2-standard-8"
    assert (await _look())["room"] == kinds.sandbox_ceiling()


def _aged(folder: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(folder, (then, then))


async def test_a_look_removes_what_is_left_of_a_run_that_is_not_placed_there(agent: Agent):
    other, young = "run-task-t-2:run-3", "run-task-t-3:run-1"
    for run_id in (RUN, other, young):
        sandbox.workspace_for(run_id.removeprefix("run-task-").split(":")[0], run_id).mkdir(parents=True, exist_ok=True)
        await sandbox.at(SERVER).ensure(run_id, run_id[9:12], sandbox.IMAGE, SMALL, ())
    for run_id in (RUN, other):
        _aged(agent.folder(run_id), sandbox_agent.LEFT_OVER_SECONDS + 60)

    await _look(RUN)

    left = {run_id for run_id in (RUN, other, young) if sandbox.container_name(run_id) in agent.docker.containers}
    assert left == {RUN, young}, "one is placed there, and the other may only just have been"
    assert agent.folder(RUN).is_dir() and agent.folder(young).is_dir() and not agent.folder(other).parent.exists()


async def test_a_left_over_run_that_cannot_be_removed_leaves_the_others_to_go(agent: Agent, monkeypatch):
    for name in ("t-1/run-1", "t-2/run-1"):
        (agent.runs / name).mkdir(parents=True)
        _aged(agent.runs / name, sandbox_agent.LEFT_OVER_SECONDS + 60)
    delete = run_files.delete

    def fails(folder: Path) -> None:
        if folder.parent.name == "t-1":
            raise PermissionError("no")
        delete(folder)

    monkeypatch.setattr(run_files, "delete", fails)
    assert (await _look())["ready"]
    assert (agent.runs / "t-1/run-1").is_dir() and not (agent.runs / "t-2").exists()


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


async def test_two_calls_about_one_run_do_not_meet(agent: Agent, monkeypatch: pytest.MonkeyPatch):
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
    transport = httpx.ASGITransport(app=agent.app)
    async with SandboxAgentClient(SERVER.address, clients.server_key(SERVER.name), transport) as asked:
        start = asyncio.create_task(asked.start(RUN, sandbox.IMAGE, 2, 4, ()))
        await going.wait()
        remove = asyncio.create_task(asked.remove(RUN))
        await asyncio.sleep(0)
        go.set()
        await start
        assert (await remove)["existed"], "it waited for the sandbox to be there, and then removed it"
    assert sandbox.container_name(RUN) not in agent.docker.containers
