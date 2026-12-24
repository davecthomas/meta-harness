"""The Docker executor backend: one per-run sandbox container per run.

The technical design's per-run sandbox (section 8.1) on Docker, the executor
backend for local development (section 8.3). With no pool manager, the run
activity starts the per-run sandbox itself in its Lease step, and removes it
once the run has ended (section 6.3).

A per-run sandbox is a container of the run's harness profile image, named
after the run id. Images are built locally and never pulled, so a harness
profile naming a missing image fails at once. A retried activity finds the container its earlier attempt started and
re-attaches to the run inside it. Each container gets its own harness server
bearer token, the way a pool manager lease hands one out per lease. The token
lives only in the container's environment, so it stays out of Temporal's
workflow history and out of process listings.

pi's tools reach the host only through the run's workspace directory, mounted
at /workspace, and the clone's git directory beside it, mounted read-only at
its own path (git_dir_for). The container holds no model provider key: pi's model calls go
to the HTTP Gateway on this machine with the run's grant key.

Network: each per-run sandbox has its own internal Docker network, with no
route out and no other per-run sandbox on it. The local egress proxy
(egress-proxy/, which stack.sh starts) joins that network. The container's
only way out is the proxy's egress listener, which allows only the HTTP
Gateway, the code host and package registries. The run activity reaches the
harness server through the proxy's control listener, on 127.0.0.1 unless
EGRESS_CONTROL_PUBLISH names another address, because Docker publishes no
port from an internal network.

A run's sandbox is on one server: this one, or one that holds only task
sandboxes. `at(server)` is every sandbox on that server (`Sandboxes`): the
functions below for this one, and for another the same work asked of its
sandbox agent (remote_sandbox.py, sandbox_agent.py). Code that acts on a run's
sandbox goes through it.
"""

import asyncio
import contextlib
import logging
import random
import hashlib
import json
import os
import re
import secrets
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from meta_harness import capacity, display, fallback
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import errors
from meta_harness import environment
from meta_harness import passes

IMAGE = environment.HARNESS_IMAGE()
# The HTTP Gateway as the egress proxy reaches it. host.docker.internal is this machine.
SANDBOX_GATEWAY_URL = environment.SANDBOX_GATEWAY_URL()
RUNS_DIR = Path(environment.RUNS_DIR() or REPO_ROOT / "runs").resolve()
HEARTBEAT_SECONDS = environment.SANDBOX_HEARTBEAT_SECONDS()
READY_SECONDS = fallback.seconds("SANDBOX_READY_SECONDS", 60.0)
# Every container and network this sample starts carries this label, so `make down` can find leftovers.
SAMPLE_LABEL = "meta-harness.sample"
CONTAINER_PORT = 8090
EGRESS_PROXY = environment.EGRESS_PROXY_CONTAINER()
EGRESS_PORT = 3128
CONTROL_PORT = 8091
# Every egress proxy carries this label: the one named EGRESS_PROXY, a new one starting beside it, and one a
# replacement retired, which keeps its open connections until they end (stack.sh start_egress).
EGRESS_ROLE = "meta-harness.role=egress-proxy"
# A replacement renames the old proxy away and the new one into EGRESS_PROXY: for that moment no container has
# the name, so a docker command naming it is asked again, PROXY_TRIES times, PROXY_PAUSE_SECONDS apart.
PROXY_TRIES = 5
PROXY_PAUSE_SECONDS = 1.0


log = logging.getLogger("meta_harness.run_service")


class SandboxError(errors.OutsideError):
    """The per-run sandbox could not start, or its harness server is gone."""


class OnlyThisRun(SandboxError):
    """A run's sandbox did not start, and the cause says nothing of its server: its harness profile asks for what the
    server cannot give, its files cannot go there, or their one upload broke off. Another run may start there."""


class StartFailed(SandboxError):
    """A server that holds only task sandboxes did not start a run's sandbox, or could not be asked to. A run with no
    sandbox there yet gets a place on another server (activities._lease).

    nothing_there: the server said it holds nothing of the run. servers_fault: whether the cause is the server's own, so
    that it gets no other run for a while."""

    def __init__(self, what: str, nothing_there: bool = False, servers_fault: bool = True) -> None:
        super().__init__(what)
        self.nothing_there = nothing_there
        self.servers_fault = servers_fault


class ImageMissing(errors.SettingError):
    """The harness profile names an image this machine does not have. Images are built here and never pulled, so
    the same run cannot start until someone builds it, while another candidate's profile may name one that is here."""


@dataclass
class Sandbox:
    name: str
    # The harness server as the egress proxy's control listener reaches it.
    url: str
    token: str
    # The control listener, as the main server reaches it. Every request to url goes through it.
    proxy: str
    # False when an earlier attempt started the container and this one found it.
    created: bool


def _suffix(run_id: str) -> str:
    """A DNS-safe name part for the run: readable, at most 52 characters, unique by a short hash."""
    slug = re.sub(r"[^a-z0-9-]+", "-", run_id.lower()).strip("-")[:43].rstrip("-")
    return f"{slug}-{hashlib.sha256(run_id.encode()).hexdigest()[:8]}"


def container_name(run_id: str) -> str:
    return f"mh-sandbox-{_suffix(run_id)}"


def network_name(run_id: str) -> str:
    return f"mh-run-{_suffix(run_id)}"


def task_dir_for(ref: str) -> Path:
    """runs/<ref>: everything a task leaves behind."""
    return RUNS_DIR / ref


def workspace_for(ref: str, run_id: str) -> Path:
    """Each run gets its own workspace, so a candidate never starts from another candidate's edits."""
    return RUNS_DIR / ref / run_id.rsplit(":", 1)[-1] / "workspace"


def token_path_for(ref: str, run_id: str) -> Path:
    """Where the worker keeps the run's harness server token: beside the workspace, in a directory no sandbox
    mounts, so a worker that restarts finds it again and nothing the agent runs can read it."""
    return RUNS_DIR / ref / run_id.rsplit(":", 1)[-1] / "harness-server.token"


def log_path_for(ref: str, run_id: str) -> Path:
    """One harness server log per run, beside its workspace: runs/<ref>/run-1/harness-server.log."""
    return RUNS_DIR / ref / run_id.rsplit(":", 1)[-1] / "harness-server.log"


def git_dir_for(ref: str, run_id: str) -> Path:
    """The clone's git directory, beside the workspace and outside it: runs/<ref>/run-1/git.

    The per-run sandbox mounts it read-only at this same path, so pi's git
    commands in /workspace find it through the workspace's `.git` file, and
    nothing pi does can change a hook or a setting the host's git would run.
    """
    return RUNS_DIR / ref / run_id.rsplit(":", 1)[-1] / "git"


def reads_dir_for(ref: str, run_id: str) -> Path:
    """Where the repos a run reads besides its own are checked out: runs/<ref>/run-1/repos, which the per-run
    sandbox mounts read-only at /repos."""
    return RUNS_DIR / ref / run_id.rsplit(":", 1)[-1] / "repos"


def reads_git_dir_for(ref: str, run_id: str) -> Path:
    """The git directories of the repos a run reads, outside the checkouts: runs/<ref>/run-1/repos-git, mounted
    read-only at this same path, as the run's own clone's is."""
    return RUNS_DIR / ref / run_id.rsplit(":", 1)[-1] / "repos-git"


@dataclass(frozen=True)
class Resources:
    """What one per-run sandbox may use, from its harness profile's `resources`."""

    cpus: float = 2
    memory_gb: float = capacity.SANDBOX_GB

    @property
    def memory_mb(self) -> int:
        """The memory limit as Docker is given it, in whole megabytes."""
        return int(self.memory_gb * 1024)

    @property
    def memory_bytes(self) -> int:
        """The memory limit in bytes, as the container's cgroup holds it."""
        return self.memory_mb * 1024 * 1024

    @classmethod
    def from_profile(cls, profile: dict) -> "Resources":
        given = profile.get("resources") or {}
        return cls(cpus=float(given.get("cpu", cls.cpus)), memory_gb=float(given.get("memory_gb", cls.memory_gb)))


# Installing and testing a Python repo starts many processes; 512 stopped a pytest run with xdist.
PIDS_LIMIT = 4096

# A run's database: a Postgres container beside its sandbox, on the run's own network, for the task's tests.
# Its data is in memory and goes with the run. The image is pulled when the machine does not have it.
DATABASE_IMAGE = environment.MH_SANDBOX_POSTGRES_IMAGE()
DATABASE_USER = "mh"
# What a run's database may use. Its data is in memory, so this is its disk too. Its memory is part of the rule
# that works out how many runs the machine holds (capacity.py).
DATABASE_CPUS, DATABASE_MEMORY = "2", f"{capacity.DATABASE_GB}g"
DATABASE_READY_SECONDS = fallback.seconds("SANDBOX_DATABASE_READY_SECONDS", 60.0)
SERVICES = ("postgres",)


def services_for(profile: dict, every_run: bool | None = None) -> tuple[str, ...]:
    """The services a run on this harness profile gets beside its sandbox.

    The profile's `services` when it names them (an empty list: none). Otherwise Database beside every run, on the
    Advanced settings, so a deployment turns the database on for every profile that does not say, without rewriting
    the profiles an operator keeps. Its default is the machine's MH_SANDBOX_SERVICES (config/advanced.py). every_run:
    that setting as the run read it at its lease; read now when left out.
    """
    named = profile.get("services")
    if named is None:
        if every_run is None:
            from meta_harness.config import advanced

            every_run = bool(advanced.value("sandbox_services"))
        named = list(SERVICES) if every_run else []
    return tuple(s for s in named if s in SERVICES)


def database_env() -> tuple[str, ...]:
    """The environment variables that name the run's database inside its sandbox: MH_SANDBOX_DATABASE_ENV, or
    DATABASE_URL and MH_DATABASE_URL, which this repo's own tests read."""
    names = environment.MH_SANDBOX_DATABASE_ENV()
    return tuple(n.strip() for n in names.split(",") if n.strip())


def database_name(run_id: str) -> str:
    """The run's database container, and the host name its sandbox reaches it by. Short and of a fixed length:
    a host name may be 63 characters at most, and the sandbox's own name with a suffix passed that for a long
    task ref, so the database, and with it the sandbox, would not start."""
    return f"mh-db-{hashlib.sha256(run_id.encode()).hexdigest()[:24]}"


def database_url(run_id: str) -> str:
    """The run's database as its sandbox reaches it: by the database container's name, on the run's network."""
    return f"postgresql://{DATABASE_USER}:{DATABASE_USER}@{database_name(run_id)}:5432/{DATABASE_USER}"


def database_args(*, name: str, network: str, run_id: str, ref: str) -> list[str]:
    """The `docker run` arguments for a run's database container."""
    return [
        "run", "--detach", "--pull", "missing", "--name", name, "--hostname", name,
        "--network", network,
        "--label", f"{SAMPLE_LABEL}=1",
        "--label", f"meta-harness.run_id={run_id}",
        "--label", f"meta-harness.ref={ref}",
        "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "SETUID", "--cap-add", "SETGID",
        "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER",
        "--security-opt", "no-new-privileges",
        "--cpus", DATABASE_CPUS, "--memory", DATABASE_MEMORY,
        # In memory: nothing of a run's database outlives it, and the tests are quicker. Its data counts
        # against the container's memory, which is why the limit is not small: at 512m a test suite run
        # across cores filled it, the kernel killed the database, and every test after that waited on a
        # dead one (2026-11-29).
        "--tmpfs", "/var/lib/postgresql/data",
        # Killed all the same, it starts again empty, and the tests make their databases again.
        "--restart", "on-failure:5",
        "--env", f"POSTGRES_USER={DATABASE_USER}",
        "--env", f"POSTGRES_PASSWORD={DATABASE_USER}",
        "--env", f"POSTGRES_DB={DATABASE_USER}",
        DATABASE_IMAGE,
    ]  # fmt: skip


def run_args(
    *,
    name: str,
    network: str,
    run_id: str,
    ref: str,
    workspace: Path,
    git_dir: Path,
    image: str,
    resources: Resources = Resources(),
    database: str = "",
) -> list[str]:
    """The `docker run` arguments for a run's per-run sandbox. database: the run's database URL, when it has
    one, given to the sandbox under each name database_env lists."""
    egress = f"http://{EGRESS_PROXY}:{EGRESS_PORT}"
    direct = "localhost,127.0.0.1"
    databases: list[str] = []
    # A tool that counts cores sees the machine's, not the container's share of them: `pytest -n auto` started
    # 16 workers in a sandbox allowed 2. These tell the test runners how many the run may use.
    workers = str(max(1, int(resources.cpus)))
    cores = ["--env", f"PYTEST_XDIST_AUTO_NUM_WORKERS={workers}", "--env", f"VITEST_MAX_THREADS={workers}",
             "--env", f"VITEST_MAX_FORKS={workers}", "--env", f"MH_SANDBOX_CPUS={workers}"]  # fmt: skip
    if database:
        # A run given a database has one: its tests stop at once when it cannot be reached (tests/conftest.py),
        # where they used to skip one by one, each after a connection timeout.
        databases += ["--env", "MH_REQUIRE_DATABASE=1"]
        # The database is on the run's own network: reached by name, never through the egress proxy.
        direct += f",{database.rsplit('@', 1)[1].split(':', 1)[0]}"
        # Not `name`: that is the container's, used below.
        for variable in database_env():
            databases += ["--env", f"{variable}={database}"]
    volumes = ["--volume", f"{workspace}:/workspace"]
    if git_dir.is_dir():
        volumes += ["--volume", f"{git_dir}:{git_dir}:ro"]
    # The repos the run reads besides its own: read-only, checkouts and git directories alike.
    reads, reads_git = reads_dir_for(ref, run_id), reads_git_dir_for(ref, run_id)
    if reads.is_dir():
        volumes += ["--volume", f"{reads}:/repos:ro"]
    if reads_git.is_dir():
        volumes += ["--volume", f"{reads_git}:{reads_git}:ro"]
    return [
        "run", "--detach", "--pull", "never", "--name", name, "--hostname", name,
        "--network", network,
        "--label", f"{SAMPLE_LABEL}=1",
        "--label", f"meta-harness.run_id={run_id}",
        "--label", f"meta-harness.ref={ref}",
        *volumes,
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--cpus", f"{resources.cpus:g}", "--memory", f"{resources.memory_mb}m",
        "--pids-limit", str(PIDS_LIMIT),
        # No token here: a process's environment is readable by anything running under its uid, and pi's bash
        # tool runs under the harness server's. The worker hands the server its token once it is up (_claim).
        "--env", f"GATEWAY_URL={SANDBOX_GATEWAY_URL}",
        "--env", f"HEARTBEAT_SECONDS={HEARTBEAT_SECONDS}",
        # Everything leaves through the egress proxy. Node's fetch uses these only with NODE_USE_ENV_PROXY.
        "--env", f"HTTP_PROXY={egress}", "--env", f"HTTPS_PROXY={egress}",
        "--env", f"http_proxy={egress}", "--env", f"https_proxy={egress}",
        "--env", f"NO_PROXY={direct}", "--env", f"no_proxy={direct}",
        "--env", "NODE_USE_ENV_PROXY=1",
        "--env", "NODE_OPTIONS=--disable-warning=UNDICI-EHPA",
        *cores,
        *databases,
        image,
    ]  # fmt: skip


async def control_proxy() -> str:
    """The egress proxy's control listener at the address and port Docker published it on: this machine's 127.0.0.1,
    or the one EGRESS_CONTROL_PUBLISH names (samples/temporal-run-task/stack.sh)."""
    code, out, _ = await _at_proxy("port", EGRESS_PROXY, f"{CONTROL_PORT}/tcp")
    if code != 0 or not out.strip():
        raise SandboxError(
            f"the egress proxy container {EGRESS_PROXY} is not running. `make run` and `make up` start it."
        )
    return f"http://{out.strip().splitlines()[0]}"


async def find(run_id: str) -> Sandbox | None:
    """The run's per-run sandbox when its container is running, else None.

    Raises SandboxError when the container exists but its harness server has exited.
    """
    name = container_name(run_id)
    code, out, _ = await _docker("inspect", name)
    if code != 0:
        return None
    info = json.loads(out)[0]
    if not info["State"]["Running"]:
        raise SandboxError(f"the harness server in {name} exited with code {info['State']['ExitCode']}")
    env = dict(item.split("=", 1) for item in info["Config"]["Env"] if "=" in item)
    # The token the worker kept for this run. A sandbox a worker from before that started has it in its
    # environment.
    ref = (info["Config"].get("Labels") or {}).get("meta-harness.ref", "")
    kept = token_path_for(ref, run_id) if ref else None
    token = kept.read_text(encoding="utf-8").strip() if kept and kept.is_file() else ""
    return Sandbox(
        name=name,
        url=f"http://{name}:{CONTAINER_PORT}",
        token=env.get("HARNESS_SERVER_TOKEN") or token,
        proxy=await control_proxy(),
        created=False,
    )


async def ensure(
    run_id: str,
    ref: str,
    image: str = IMAGE,
    resources: Resources = Resources(),
    services: tuple[str, ...] = (),
) -> Sandbox:
    """Returns the run's running per-run sandbox, starting one when there is none.

    Waits until the harness server's /health is green, which includes reaching
    the HTTP Gateway through the egress proxy. With the postgres service, the run's database starts
    first, and the sandbox is given its URL.

    Raises:
        ImageMissing: This machine does not have the image.
        OnlyThisRun: It did not start, as its harness profile's own image or processors may be why.
        SandboxError: It did not start, or its harness server exited.
    """
    with _maybe_its_image(image):
        existing = await find(run_id)
        if existing:
            # A worker that restarted between starting the sandbox and handing its server the token does that now.
            await _wait_ready(existing, run_id, ref)
            return existing
    name = container_name(run_id)
    network = network_name(run_id)
    await _ensure_network(network, run_id, ref)
    # After the network has its proxy: during a replacement the name can move between the two.
    proxy = await control_proxy()
    workspace = workspace_for(ref, run_id)
    workspace.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    kept = token_path_for(ref, run_id)
    kept.touch(mode=0o600, exist_ok=True)
    kept.write_text(token, encoding="utf-8")
    database = ""
    if "postgres" in services:
        await _ensure_database(run_id, ref, network)
        database = database_url(run_id)
    args = run_args(
        name=name,
        network=network,
        run_id=run_id,
        ref=ref,
        workspace=workspace,
        git_dir=git_dir_for(ref, run_id),
        image=image,
        resources=resources,
        database=database,
    )
    code, _, err = await _docker(*args)
    if code != 0:
        # Another attempt may have started it a moment ago.
        existing = await find(run_id)
        if existing:
            return existing
        await _docker("rm", "--force", database_name(run_id))
        await _remove_network(network)
        if "No such image" in err:
            raise ImageMissing(
                f"the image {image} is not on this machine. Build it, or name an image it has in the harness profile"
            )
        why = f"docker run {name} failed: {err.strip()}"
        # Docker's words for more processors than the machine has.
        if "range of cpus is" in err.lower():
            raise OnlyThisRun(why)
        with _maybe_its_image(image):
            raise SandboxError(why)
    sandbox = Sandbox(name=name, url=f"http://{name}:{CONTAINER_PORT}", token=token, proxy=proxy, created=True)
    with _maybe_its_image(image):
        await _wait_ready(sandbox, run_id, ref)
    return sandbox


@contextlib.contextmanager
def _maybe_its_image(image: str) -> Iterator[None]:
    """Raises a sandbox's failure to start as OnlyThisRun when its harness profile brings an image of its own, which can
    itself be why. Muxxy's own image starts wherever the machine is sound."""
    try:
        yield
    except SandboxError as err:
        if image == IMAGE:
            raise
        raise OnlyThisRun(str(err)) from err


async def run_in(run_id: str, command: str, seconds: float) -> tuple[int, str]:
    """Runs one shell command in the run's sandbox, at /workspace, as the harness's own bash tool would: the
    same user, environment and network. Returns its exit code and its output, standard error with it. One
    that outlasts `seconds` is stopped and counts as failed (124), saying so."""
    try:
        process = await asyncio.create_subprocess_exec(
            "docker", "exec", "--workdir", "/workspace", container_name(run_id), "bash", "-c", command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )  # fmt: skip
    except FileNotFoundError as err:
        raise SandboxError("the docker command is not installed") from err
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        return 124, f"the check did not end within {int(seconds)} seconds, so it was stopped"
    return process.returncode or 0, out.decode(errors="replace")


async def destroy(run_id: str, ref: str) -> bool:
    """Saves the harness server's log to runs/<ref>/, removes the container, and removes its network.

    Returns False when there was no container to remove.
    """
    name = container_name(run_id)
    existed = await save_log(name, ref, run_id)
    await _docker("rm", "--force", name)
    # Its database, when it had one: gone with the run.
    await _docker("rm", "--force", database_name(run_id))
    await _remove_network(network_name(run_id))
    return existed


async def is_running(run_id: str) -> bool:
    """Whether the run's container is running, as one that could not be removed is. False when there is none."""
    code, out, _ = await _docker("inspect", "--format", "{{.State.Running}}", container_name(run_id))
    return code == 0 and out.strip() == "true"


async def exists(run_id: str) -> bool:
    """Whether the run has a container, running or not. Where a wrong "no" would lose a run's work, this is asked:
    `find` and `is_running` answer "none" too when Docker does not answer.

    Raises:
        SandboxError: Docker did not say.
    """
    code, out, err = await _docker("ps", "--all", "--quiet", "--filter", f"name=^{container_name(run_id)}$")
    if code != 0:
        raise SandboxError(f"docker could not list the containers of {run_id}: {err.strip() or out.strip()}")
    return bool(out.strip())


async def runs_with_containers() -> set[str]:
    """The id of each run that has a container on this machine, as its containers carry it.

    Raises:
        SandboxError: Docker did not say.
    """
    label = "meta-harness.run_id"
    asked = ("ps", "--all", "--filter", f"label={label}", "--format", f'{{{{.Label "{label}"}}}}')
    code, out, err = await _docker(*asked)
    if code != 0:
        raise SandboxError(f"docker could not list the containers of any run: {err.strip() or out.strip()}")
    return set(out.split())


async def writable_layer(run_id: str) -> int:
    """The bytes the run's container has written outside its mounts (Docker's SizeRw).

    Raises:
        SandboxError: Docker did not answer, or answered with no size.
    """
    name = container_name(run_id)
    code, out, err = await _docker("inspect", "--size", "--format", "{{.SizeRw}}", name)
    if code != 0:
        raise SandboxError(f"docker could not measure {name}: {err.strip() or out.strip()}")
    try:
        return int(out.strip() or 0)
    except ValueError as bad:
        raise SandboxError(f"docker gave no size for {name}: {out.strip()!r}") from bad


# How long reading a container's peak memory may take: it is read as a run ends, before its sandbox is removed.
PEAK_SECONDS = 3.0
# The most bytes the slot table's column holds. A larger answer is no peak.
PEAK_MOST_BYTES = 2**63 - 1


async def peak_memory(container: str) -> int | None:
    """The most memory a container has used at once, in bytes, as its cgroup keeps it (memory.peak, cgroup v2 on a
    kernel from 5.19). None when it cannot be read: the container is gone, the kernel keeps no such file, or Docker
    did not answer in PEAK_SECONDS. A command inside the container reads it, so an answer that is no number of bytes
    the slot table holds is None too. It never raises."""
    try:
        code, out, _ = await asyncio.wait_for(
            _docker("exec", container, "/bin/cat", "/sys/fs/cgroup/memory.peak"), timeout=PEAK_SECONDS
        )
        if code != 0:
            return None
        peak = int(out)
        return peak if 0 <= peak <= PEAK_MOST_BYTES else None
    except Exception as err:  # noqa: BLE001 - a record only: the run ends the same without it
        log.info("the peak memory of %s could not be read: %r", container, err)
        return None


# How often a run's services are looked at while it runs (lost_service).
SERVICE_WATCH_SECONDS = fallback.seconds("SERVICE_WATCH_SECONDS", 15.0)


async def lost_service(run_id: str, services: tuple[str, ...] | list[str]) -> str:
    """Why a run cannot go on, when a service it was given has stopped; "" while all are up.

    A run was promised its database and a way out through the egress proxy. When either is gone the run's
    agent is not told: its tests skip and its installs fail, one slow timeout at a time, and it goes on paying
    for model turns. This says so, so the run can be ended at once."""
    if "postgres" in services:
        name = database_name(run_id)
        code, out, _ = await _docker(
            "inspect", "--format", "{{.State.Running}} {{.State.OOMKilled}} {{.RestartCount}}", name
        )
        if code != 0:
            return f"its database ({name}) is gone"
        running, killed, restarts = (out.split() + ["", "", "0"])[:3]
        if killed == "true" or (restarts.isdigit() and int(restarts) > 0):
            return (
                f"its database ({name}) was stopped for using more memory than it is allowed ({DATABASE_MEMORY}), "
                "and what the run had stored in it is gone"
            )
        if running != "true":
            return f"its database ({name}) stopped"
    code, out, _ = await _at_proxy("inspect", "--format", "{{.State.Running}}", EGRESS_PROXY)
    if code != 0 or out.strip() != "true":
        return (
            f"the egress proxy ({EGRESS_PROXY}) is not running, so the run can reach neither the model nor a "
            "package registry"
        )
    return ""


async def _ensure_database(run_id: str, ref: str, network: str) -> None:
    """Starts the run's database container, unless an earlier attempt did, and waits until it takes connections.

    Raises:
        SandboxError: The container did not start, or was not ready in DATABASE_READY_SECONDS.
    """
    name = database_name(run_id)
    code, out, _ = await _docker("inspect", "--format", "{{.State.Running}}", name)
    if code != 0 or out.strip() != "true":
        await _docker("rm", "--force", name)
        code, _, err = await _docker(*database_args(name=name, network=network, run_id=run_id, ref=ref))
        if code != 0:
            raise SandboxError(f"docker run {name} failed: {err.strip()}")
    deadline = asyncio.get_running_loop().time() + DATABASE_READY_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        # Twice in a row: the image starts Postgres once to set it up, stops it, then starts it for good.
        ready, _, _ = await _docker("exec", name, "pg_isready", "--username", DATABASE_USER, "--host", "127.0.0.1")
        if ready == 0:
            await asyncio.sleep(1)
            again, _, _ = await _docker("exec", name, "pg_isready", "--username", DATABASE_USER, "--host", "127.0.0.1")
            if again == 0:
                return
        await asyncio.sleep(1)
    raise SandboxError(f"the run's database {name} was not ready in {display.number(DATABASE_READY_SECONDS)} seconds")


async def save_log(name: str, ref: str, run_id: str) -> bool:
    code, out, err = await _docker("logs", name)
    if code == 0:
        path = log_path_for(ref, run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out + err, encoding="utf-8")
    return code == 0


# How many times a docker network is asked for before the run fails, and the first wait between: docker can
# refuse one for a moment (a plan review failed on "docker network create ... failed" with nothing more, and a run
# 22 seconds later got its network). Asking again is harmless: the network is looked for first.
NETWORK_TRIES = 4
NETWORK_FIRST_WAIT = 1.0


async def _ensure_network(network: str, run_id: str, ref: str) -> None:
    """The run's own internal network, with the egress proxy attached. A refusal is asked again a few times,
    with growing waits, before the run fails (AGENTS.md: a transient failure is retried before it is reported).

    Raises:
        SandboxError: Docker still would not make the network.
    """
    wait = NETWORK_FIRST_WAIT
    for attempt in range(1, NETWORK_TRIES + 1):
        code, _, _ = await _docker("network", "inspect", network)
        if code == 0:
            break
        code, _, err = await _docker(
            "network", "create", "--internal",
            "--label", f"{SAMPLE_LABEL}=1",
            "--label", f"meta-harness.run_id={run_id}",
            "--label", f"meta-harness.ref={ref}",
            network,
        )  # fmt: skip
        if code == 0 or "already exists" in err:
            break
        said = err.strip() or f"docker exited {code} and said nothing"
        if attempt == NETWORK_TRIES:
            log.error(
                "docker network create %s failed after %d tries: %s",
                network,
                attempt,
                said,
                extra={"problem": "outside"},
            )
            raise SandboxError(f"docker network create {network} failed after {attempt} tries: {said}")
        pause = wait + random.uniform(0, wait / 2)
        log.warning(
            "docker network create %s: %s; try %d of %d failed, trying again in %.1fs",
            network,
            said,
            attempt,
            NETWORK_TRIES,
            pause,
            extra={"problem": "outside"},
        )
        await asyncio.sleep(pause)
        wait *= 2
    code, _, err = await _at_proxy("network", "connect", network, EGRESS_PROXY, done="already exists")
    if code != 0 and "already exists" not in err:
        raise SandboxError(f"could not attach the egress proxy to {network}: {err.strip()}")


async def _remove_network(network: str) -> None:
    """Removes the run's network, after taking every egress proxy off it: one a replacement retired may still
    be on it, and a new one may join it meanwhile, so a refusal is asked again."""
    err = ""
    for attempt in range(1, PROXY_TRIES + 1):
        code, out, _ = await _docker("ps", "--all", "--quiet", "--filter", f"label={EGRESS_ROLE}")
        for proxy in out.split() if code == 0 and out.strip() else [EGRESS_PROXY]:
            await _docker("network", "disconnect", "--force", network, proxy)
        code, _, err = await _docker("network", "rm", network)
        if code == 0 or "not found" in err.lower() or "no such network" in err.lower():
            return
        if attempt < PROXY_TRIES:
            log.warning(
                "docker network rm %s: %s; try %d of %d failed, trying again",
                network,
                err.strip(),
                attempt,
                PROXY_TRIES,
                extra={"problem": "outside"},
            )
            await asyncio.sleep(PROXY_PAUSE_SECONDS + random.uniform(0, PROXY_PAUSE_SECONDS / 2))
    log.error(
        "could not remove the network %s after %d tries: %s", network, PROXY_TRIES, err.strip(),
        extra={"problem": "outside"},
    )  # fmt: skip


async def _at_proxy(*args: str, done: str = "") -> tuple[int, str, str]:
    """docker ARGS, which name the egress proxy, asked again while they fail: a replacement leaves no container
    with the proxy's name for a moment. An error that says DONE ends the asking."""
    for attempt in range(1, PROXY_TRIES + 1):
        code, out, err = await _docker(*args)
        if code == 0 or (done and done in err):
            return code, out, err
        if attempt == PROXY_TRIES:
            log.error(
                "docker %s failed after %d tries: %s", args[0], PROXY_TRIES, err.strip(), extra={"problem": "outside"}
            )
            return code, out, err
        log.warning(
            "docker %s %s: %s; try %d of %d failed, trying again",
            args[0],
            EGRESS_PROXY,
            err.strip(),
            attempt,
            PROXY_TRIES,
            extra={"problem": "outside"},
        )
        await asyncio.sleep(PROXY_PAUSE_SECONDS + random.uniform(0, PROXY_PAUSE_SECONDS / 2))
    raise AssertionError("unreachable")


async def _wait_ready(sandbox: Sandbox, run_id: str, ref: str) -> None:
    deadline = asyncio.get_running_loop().time() + READY_SECONDS
    last = "no answer"
    claimed = False
    async with httpx.AsyncClient(
        base_url=sandbox.url, headers={"authorization": f"Bearer {sandbox.token}"}, proxy=sandbox.proxy
    ) as http:
        while asyncio.get_running_loop().time() < deadline:
            try:
                if not claimed:
                    # The server takes its token from the first to send one, and no run exists yet whose agent
                    # could. 409: it has one, from this worker before a restart. 401: a server from before
                    # this, which had its token in its environment.
                    answer = await http.post("/token", json={"token": sandbox.token}, timeout=5.0)
                    claimed = answer.status_code in (200, 409, 401)
                    if not claimed:
                        last = f"POST /token answered {answer.status_code}: {answer.text}"
                        await asyncio.sleep(0.5)
                        continue
                response = await http.get("/health", timeout=5.0)
                if response.status_code == 200:
                    return
                last = response.text
            except httpx.HTTPError as err:
                log.info("%s: the harness server did not answer: %r", sandbox.name, err)
                last = str(err) or "no detail"
            await asyncio.sleep(0.5)
    await destroy(run_id, ref)
    raise SandboxError(
        f"the harness server in {sandbox.name} was not ready within {display.duration(READY_SECONDS)}: {last}"
    )


async def not_ready() -> str:
    """Why this machine can start no sandbox now, or "" when it can: Docker answers, both images are here and the
    egress proxy runs."""
    code, _, _ = await _docker("version", "--format", "{{.Server.Version}}")
    if code != 0:
        return "Docker does not answer"
    for image in (IMAGE, DATABASE_IMAGE):
        if not await has_image(image):
            return f"the image {image} is not on it"
    code, out, _ = await _docker("inspect", "--format", "{{.State.Running}}", EGRESS_PROXY)
    if code != 0 or out.strip() != "true":
        return f"the egress proxy ({EGRESS_PROXY}) is not running"
    return ""


async def has_image(image: str) -> bool:
    """Whether this machine has the image."""
    code, _, _ = await _docker("image", "inspect", "--format", "{{.Id}}", image)
    return code == 0


async def _docker(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment.for_child(env) if env else None,
        )
    except FileNotFoundError as err:
        raise SandboxError("the docker command is not installed") from err
    out, err = await process.communicate()
    return process.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


# The main server, by its name among the servers. It holds task sandboxes too, on its own Docker.
CONTROL = "control"


@dataclass(frozen=True)
class Server:
    """A server that runs task sandboxes. address: where its sandbox agent answers, a host, with a port when it is not
    the agent's own (sandbox_agent_client.PORT). The main server needs none."""

    name: str
    address: str = ""


@dataclass(frozen=True)
class Removed:
    """What removing a run's sandbox came to. existed: whether there was one. The peaks are the most memory it and its
    database used at once, None when not known."""

    existed: bool
    sandbox_peak: int | None = None
    database_peak: int | None = None


class Sandboxes(Protocol):
    """The task sandboxes on one server, and what a run needs done to its own. A call raises SandboxError when its
    server did not do it."""

    # Whether that server is this one, whose folders are the ones a run's files are read and pushed from.
    here: bool

    async def ensure(
        self, run_id: str, ref: str, image: str, resources: Resources, services: tuple[str, ...]
    ) -> Sandbox:
        """`ensure`, with the run's files on that server first."""
        ...

    async def find(self, run_id: str) -> Sandbox | None:
        """`find`."""
        ...

    async def is_running(self, run_id: str) -> bool:
        """`is_running`."""
        ...

    async def lost_service(self, run_id: str, services: Sequence[str]) -> str:
        """`lost_service`."""
        ...

    async def used(self, ref: str, run_id: str) -> tuple[int, int]:
        """The bytes the run's files hold, and those its container wrote elsewhere (disk_watch.used)."""
        ...

    async def bring_back(self, run_id: str, ref: str, limit: int) -> bool:
        """Puts what the run changed into its workspace here, when it ran on another server. False when that server
        holds no files of the run. limit: the most bytes they may hold."""
        ...

    async def remove(self, run_id: str, ref: str, peaks: bool, within: float | None = None) -> Removed:
        """`destroy`, with the harness server's log kept here. peaks: read both peaks first. within: how many seconds the
        removal may take, not counting the peaks where they are read apart from it. Past them it raises TimeoutError."""
        ...


class Local:
    """The sandboxes on this machine: this module's own functions, each looked up as it is called."""

    here = True

    async def ensure(
        self, run_id: str, ref: str, image: str, resources: Resources, services: tuple[str, ...]
    ) -> Sandbox:
        return await ensure(run_id, ref, image, resources, services)

    async def find(self, run_id: str) -> Sandbox | None:
        return await find(run_id)

    async def is_running(self, run_id: str) -> bool:
        return await is_running(run_id)

    async def lost_service(self, run_id: str, services: Sequence[str]) -> str:
        return await lost_service(run_id, tuple(services))

    async def used(self, ref: str, run_id: str) -> tuple[int, int]:
        from meta_harness.run_service import disk_watch

        return await disk_watch.used(ref, run_id)

    async def bring_back(self, run_id: str, ref: str, limit: int) -> bool:
        """The files never left, so there is nothing to do."""
        return True

    async def remove(self, run_id: str, ref: str, peaks: bool, within: float | None = None) -> Removed:
        of_sandbox = of_database = None
        if peaks:
            of_sandbox, of_database = await passes.together(
                peak_memory(container_name(run_id)), peak_memory(database_name(run_id))
            )
        return Removed(await asyncio.wait_for(destroy(run_id, ref), timeout=within), of_sandbox, of_database)


def at(server: Server | None = None) -> Sandboxes:
    """The sandboxes on a server: this machine's own for the main server and for no server, as on a laptop, else those
    its sandbox agent answers for."""
    if server is None or server.name == CONTROL:
        return Local()
    from meta_harness.run_service.remote_sandbox import RemoteSandboxes

    return RemoteSandboxes(server)
