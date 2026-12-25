"""What a per-run sandbox can reach on the host: its workspace, and its git directory read-only."""

import re
from pathlib import Path

import pytest

from meta_harness import environment
from meta_harness.run_service import routing, sandbox


def _args(tmp_path: Path, git_dir: Path) -> list[str]:
    return sandbox.run_args(
        name="mh-sandbox-x",
        network="mh-run-x",
        run_id="task:run-1",
        ref="task",
        workspace=tmp_path / "workspace",
        git_dir=git_dir,
        image="harness-pi:dev",
    )


def _volumes(args: list[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a == "--volume"]


def test_the_git_directory_is_mounted_read_only_at_its_own_path(tmp_path: Path):
    git_dir = tmp_path / "git"
    git_dir.mkdir()

    volumes = _volumes(_args(tmp_path, git_dir))

    assert volumes == [f"{tmp_path / 'workspace'}:/workspace", f"{git_dir}:{git_dir}:ro"]


def test_a_run_without_a_clone_mounts_only_the_workspace(tmp_path: Path):
    volumes = _volumes(_args(tmp_path, tmp_path / "git"))

    assert volumes == [f"{tmp_path / 'workspace'}:/workspace"]


def test_the_git_directory_sits_beside_the_workspace_not_inside_it():
    workspace = sandbox.workspace_for("task", "task:run-1")
    git_dir = sandbox.git_dir_for("task", "task:run-1")

    assert git_dir.parent == workspace.parent
    assert workspace not in git_dir.parents


def test_the_sandbox_runs_with_no_capabilities_and_no_new_privileges(tmp_path: Path):
    args = _args(tmp_path, tmp_path / "git")

    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert args[args.index("--security-opt") + 1] == "no-new-privileges"
    assert args[args.index("--pull") + 1] == "never"


def _env(args: list[str]) -> dict[str, str]:
    pairs = [args[i + 1] for i, a in enumerate(args) if a == "--env"]
    return dict(p.split("=", 1) for p in pairs if "=" in p)


def test_the_harness_servers_token_is_in_no_environment_and_is_kept_where_no_sandbox_mounts(tmp_path: Path):
    """A process's environment is readable by anything under its uid (/proc/1/environ), and the agent's bash
    tool runs under the harness server's: a token passed there was the agent's to read, and with it to steer,
    stop or cancel its own run. The worker hands the server its token once it is up, and keeps its own copy
    beside the workspace."""
    args = _args(tmp_path, tmp_path / "git")
    assert not [a for a in args if "HARNESS_SERVER_TOKEN" in a]

    kept = sandbox.token_path_for("task", "task:run-2")
    workspace, git_dir = sandbox.workspace_for("task", "task:run-2"), sandbox.git_dir_for("task", "task:run-2")
    assert kept.parent == workspace.parent == git_dir.parent
    assert workspace not in kept.parents and git_dir not in kept.parents, "in neither directory the sandbox mounts"


def test_a_profile_names_its_services_and_the_machine_sets_them_for_one_that_does_not(monkeypatch):
    monkeypatch.delenv("MH_SANDBOX_SERVICES", raising=False)
    assert sandbox.services_for({}) == ()
    assert sandbox.services_for({"services": ["postgres"]}) == ("postgres",)
    monkeypatch.setenv("MH_SANDBOX_SERVICES", "postgres, nonsense")
    assert sandbox.services_for({}) == ("postgres",), "the machine's default, without what is no service"
    assert sandbox.services_for({"services": []}) == (), "a profile that says none gets none"


def test_a_profiles_database_is_on_off_or_as_the_deployment(monkeypatch):
    """Database beside this profile's runs, on Harness profiles: on stores ["postgres"], off stores [], and as the
    deployment leaves `services` out, so Database beside every run on Advanced decides."""
    on, off, as_deployment = {"services": ["postgres"]}, {"services": []}, {}
    for every_run in (True, False):
        assert sandbox.services_for(on, every_run) == ("postgres",)
        assert sandbox.services_for(off, every_run) == ()
        assert sandbox.services_for(as_deployment, every_run) == (("postgres",) if every_run else ())
    for profile in (on, off, as_deployment):
        assert routing.profile_errors("lean", {"tools": ["read"], "max_turns": 1, "max_minutes": 1, **profile}) == []
    refused = routing.profile_errors("lean", {"tools": ["read"], "max_turns": 1, "max_minutes": 1, "services": "on"})
    assert refused == ["lean: services must be a list of postgres, or left out"]


def test_a_run_with_a_database_is_given_its_url_and_reaches_it_without_the_proxy(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("MH_SANDBOX_DATABASE_ENV", raising=False)
    url = sandbox.database_url("task:run-1")
    args = sandbox.run_args(
        name="mh-sandbox-x",
        network="mh-run-x",
        run_id="task:run-1",
        ref="task",
        workspace=tmp_path / "workspace",
        git_dir=tmp_path / "none",
        image="harness-pi:dev",
        database=url,
    )
    env = _env(args)
    host = sandbox.database_name("task:run-1")
    assert host != sandbox.database_name("task:run-2"), "each run has its own"
    assert url == f"postgresql://mh:mh@{host}:5432/mh"
    # The sandbox keeps its own name and host name: the database's variables are environment, nothing more.
    assert args[args.index("--name") + 1] == "mh-sandbox-x" == args[args.index("--hostname") + 1]
    assert env["DATABASE_URL"] == url and env["MH_DATABASE_URL"] == url
    assert env["NO_PROXY"] == f"localhost,127.0.0.1,{host}" == env["no_proxy"]

    monkeypatch.setenv("MH_SANDBOX_DATABASE_ENV", "PGURL")
    renamed = _env(
        sandbox.run_args(
            name="x",
            network="n",
            run_id="task:run-1",
            ref="task",
            workspace=tmp_path,
            git_dir=tmp_path / "none",
            image="i",
            database=url,
        )
    )
    assert renamed["PGURL"] == url and "DATABASE_URL" not in renamed


def test_a_run_without_a_database_gets_no_database_environment(tmp_path: Path):
    env = _env(_args(tmp_path, tmp_path / "none"))
    assert "DATABASE_URL" not in env and "MH_DATABASE_URL" not in env
    assert env["NO_PROXY"] == "localhost,127.0.0.1"


def test_a_sandbox_tells_its_test_runners_how_many_cores_it_has(tmp_path):
    """`pytest -n auto` counts the machine's cores: in a sandbox allowed 2 of 16 it started 16 workers, each
    with a database of its own, and they filled the run's database until the kernel killed it."""
    args = sandbox.run_args(
        name="mh-sandbox-x",
        network="mh-run-x",
        run_id="task:run-1",
        ref="task",
        workspace=tmp_path,
        git_dir=tmp_path / "none",
        image="harness",
        resources=sandbox.Resources(cpus=2, memory_gb=6),
        database="postgresql://mh:mh@mh-db-x:5432/mh",
    )
    env = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("meta-harness."))
    assert env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "2" and env["VITEST_MAX_THREADS"] == "2"
    assert env["VITEST_MAX_FORKS"] == "2" and env["MH_SANDBOX_CPUS"] == "2"
    # A run given a database must have it: its tests stop when it is gone (tests/conftest.py).
    assert env["MH_REQUIRE_DATABASE"] == "1"
    bare = sandbox.run_args(
        name="x", network="n", run_id="r", ref="t", workspace=tmp_path, git_dir=tmp_path / "none", image="harness"
    )
    assert not any(a.startswith("MH_REQUIRE_DATABASE") for a in bare), "a run with no database requires none"


def test_a_runs_database_is_on_its_own_network_in_memory_and_labeled_as_the_runs():
    args = sandbox.database_args(name="mh-sandbox-x-db", network="mh-run-x", run_id="task:run-1", ref="task")
    assert args[args.index("--network") + 1] == "mh-run-x"
    assert args[args.index("--tmpfs") + 1] == "/var/lib/postgresql/data"
    assert "meta-harness.run_id=task:run-1" in args and args[-1] == sandbox.DATABASE_IMAGE
    assert args[args.index("--pull") + 1] == "missing"
    assert "--publish" not in args and "-p" not in args, "no port on the host"
    # Its data is in memory: a small limit let a test suite run across cores fill it, and the kernel killed it.
    assert args[args.index("--memory") + 1] == "2g" and args[args.index("--cpus") + 1] == "2"
    assert args[args.index("--restart") + 1] == "on-failure:5", "killed all the same, it starts again"


def test_a_profiles_services_are_checked():
    from meta_harness.run_service import routing

    ok = {"tools": ["read"], "max_turns": 5, "max_minutes": 5}
    assert routing.profile_errors("p", {**ok, "services": ["postgres"]}) == []
    assert routing.profile_errors("p", {**ok, "services": ["redis"]}) == [
        "p: services must be a list of postgres, or left out"
    ]


def test_a_runs_database_has_a_host_name_short_enough_whatever_the_task_is_called():
    long_ref = "run-task-image-checks-20261110174947-with-a-very-long-name-indeed:run-12"
    name = sandbox.database_name(long_ref)
    assert len(name) <= 63 and name == sandbox.database_name(long_ref)
    assert name.replace("-", "").isalnum()


def test_the_harness_server_starts_from_a_node_it_can_run_but_not_read():
    """A process started from an unreadable binary is not dumpable, so the agent's commands, which share the
    server's uid, cannot read the run's token out of its memory. The egress check proves it in a sandbox."""
    from meta_harness.run_service import egress_check
    from meta_harness.run_service.paths import REPO_ROOT

    dockerfile = (REPO_ROOT / "images" / "harness-pi" / "Dockerfile").read_text()
    assert "chmod 0111 /usr/local/bin/node-server" in dockerfile
    assert dockerfile.rstrip().endswith('CMD ["node-server", "server/main.ts"]')
    assert dockerfile.index("chmod 0111") < dockerfile.index("USER node"), "set while the build is still root"
    assert egress_check.SERVER_PROC_ENTRIES == ("mem", "maps", "environ")


def test_the_egress_check_says_what_closes_a_port_a_sandbox_reached(monkeypatch):
    """deploy/vm/host-firewall.sh closes a run network's own address. It has no rule for an added server's private
    address, which a sandbox reaches only through a network that is not internal."""
    from meta_harness.run_service import egress_check
    from meta_harness.run_service.paths import REPO_ROOT

    monkeypatch.setenv("MH_GUARDED_PORTS", "8306,8091:8099")
    assert egress_check._remedy("172.18.0.1", "10.10.1.7") == (
        "run MH_GUARDED_PORTS=8306,8091:8099 deploy/vm/host-firewall.sh"
    )
    private = egress_check._remedy("10.10.1.7", "10.10.1.7")
    assert "host-firewall.sh" not in private and "is not an internal one" in private and "deploy again" in private
    monkeypatch.delenv("MH_GUARDED_PORTS")
    assert egress_check._remedy("172.17.0.1", "127.0.0.1") == "run deploy/vm/host-firewall.sh"
    assert "--limit-iface-in" in (REPO_ROOT / "deploy" / "vm" / "host-firewall.sh").read_text()


async def test_a_network_docker_refuses_for_a_moment_is_asked_for_again(monkeypatch, caplog):
    import pytest

    calls: list[tuple[str, ...]] = []
    refusals = iter([(1, "", ""), (1, "", "")])

    async def docker(*args: str, env=None):
        calls.append(args)
        if args[:2] == ("network", "inspect"):
            return (1, "", "no such network")
        if args[:2] == ("network", "create"):
            return next(refusals, (0, "made", ""))
        return (0, "", "")

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox.asyncio, "sleep", no_wait)

    await sandbox._ensure_network("mh-run-x", "run-x", "ref")

    assert [c[:2] for c in calls].count(("network", "create")) == 3, "two refusals, then made"
    assert sum("try" in r.message and "failed, trying again" in r.message for r in caplog.records) == 2

    # Refused every time: the run fails, saying how many times it asked and what docker said.
    async def never(*args: str, env=None):
        return (1, "", "") if args[:2] in (("network", "inspect"), ("network", "create")) else (0, "", "")

    monkeypatch.setattr(sandbox, "_docker", never)
    with pytest.raises(sandbox.SandboxError, match="failed after 4 tries: docker exited 1 and said nothing"):
        await sandbox._ensure_network("mh-run-y", "run-y", "ref")


# --- A run's services, watched while it runs -----------------------------------------------------------


# What docker says when the egress proxy runs.
PROXY_UP = {sandbox.EGRESS_PROXY: (0, "true\n")}


def _docker_saying(states: dict[str, tuple[int, str]]):
    """A stand-in for docker inspect: each container's exit code and output, by name."""

    async def docker(*args: str, env=None):
        code, out = states.get(args[-1], (1, ""))
        return code, out, ""

    return docker


async def test_a_run_whose_services_are_up_has_lost_none(monkeypatch):
    name = sandbox.database_name("task:run-1")
    monkeypatch.setattr(sandbox, "_docker", _docker_saying({name: (0, "true false 0\n"), **PROXY_UP}))
    assert await sandbox.lost_service("task:run-1", ("postgres",)) == ""
    # A run with no database is not asked about one.
    monkeypatch.setattr(sandbox, "_docker", _docker_saying(PROXY_UP))
    assert await sandbox.lost_service("task:run-1", ()) == ""


async def test_a_database_killed_for_memory_is_lost_even_once_it_has_started_again(monkeypatch):
    """What happened on 2026-11-29: the kernel killed the run's database, and nothing told the run."""
    name = sandbox.database_name("task:run-1")
    up = PROXY_UP
    monkeypatch.setattr(sandbox, "_docker", _docker_saying({**up, name: (0, "false true 0\n")}))
    assert "stopped for using more memory" in await sandbox.lost_service("task:run-1", ("postgres",))
    # Started again by its restart policy: it runs, and it is empty.
    monkeypatch.setattr(sandbox, "_docker", _docker_saying({**up, name: (0, "true false 1\n")}))
    said = await sandbox.lost_service("task:run-1", ("postgres",))
    assert "stopped for using more memory" in said and "is gone" in said
    monkeypatch.setattr(sandbox, "_docker", _docker_saying(up))
    assert "is gone" in await sandbox.lost_service("task:run-1", ("postgres",))


async def test_a_stopped_egress_proxy_is_lost(monkeypatch):
    monkeypatch.setattr(sandbox, "_docker", _docker_saying({sandbox.EGRESS_PROXY: (0, "false\n")}))
    assert "the egress proxy" in await sandbox.lost_service("task:run-1", ())


# --- An egress proxy replaced beside the old one (stack.sh start_egress) ------------------------------------


async def test_a_run_has_lost_no_proxy_while_a_new_one_takes_the_old_ones_name(monkeypatch):
    """For a moment no container has the proxy's name; the new one already serves the run's network under it."""
    answers = [(1, "", f"Error: No such container: {sandbox.EGRESS_PROXY}")] * 2 + [(0, "true\n", "")]

    async def docker(*args: str, env=None):
        return answers.pop(0)

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox, "PROXY_PAUSE_SECONDS", 0)
    assert await sandbox.lost_service("task:run-1", ()) == ""
    assert answers == []


async def test_the_proxy_is_asked_for_again_over_the_moment_of_its_rename(monkeypatch):
    answers = [(1, "", "Error: No such container: mh-egress-proxy")] * 2 + [(0, "127.0.0.1:49153\n", "")]

    async def docker(*args: str, env=None):
        return answers.pop(0)

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox, "PROXY_PAUSE_SECONDS", 0)
    assert await sandbox.control_proxy() == "http://127.0.0.1:49153"
    assert answers == []


async def test_a_proxy_that_stays_gone_is_reported_after_its_tries(monkeypatch):
    tries = []

    async def docker(*args: str, env=None):
        tries.append(args)
        return 1, "", "Error: No such container: mh-egress-proxy"

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox, "PROXY_PAUSE_SECONDS", 0)
    with pytest.raises(sandbox.SandboxError, match="is not running"):
        await sandbox.control_proxy()
    assert len(tries) == sandbox.PROXY_TRIES


async def test_a_network_the_proxy_has_joined_already_is_not_asked_again(monkeypatch):
    tries = []

    async def docker(*args: str, env=None):
        tries.append(args)
        if args[:2] == ("network", "inspect"):
            return 0, "[]", ""
        return 1, "", "endpoint with name mh-egress-proxy already exists in network mh-run-x"

    monkeypatch.setattr(sandbox, "_docker", docker)
    await sandbox._ensure_network("mh-run-x", "run-x", "ref")
    assert [t[:2] for t in tries] == [("network", "inspect"), ("network", "connect")]


async def test_a_finished_runs_network_is_left_by_every_proxy_the_retired_one_too(monkeypatch):
    calls = []

    async def docker(*args: str, env=None):
        calls.append(args)
        if args[0] == "ps":
            return 0, "abc123\ndef456\n", ""
        return 0, "", ""

    monkeypatch.setattr(sandbox, "_docker", docker)
    await sandbox._remove_network("mh-run-x")
    assert calls[1:] == [
        ("network", "disconnect", "--force", "mh-run-x", "abc123"),
        ("network", "disconnect", "--force", "mh-run-x", "def456"),
        ("network", "rm", "mh-run-x"),
    ]


async def test_a_new_sandbox_reads_the_proxy_once_its_network_has_it(monkeypatch):
    """During a replacement the name moves between proxies: the one read after the network has its proxy is the
    one on the run's network."""
    order = []

    async def ensure_network(*args, **kwargs):
        order.append("network")

    async def control_proxy():
        order.append("proxy")
        raise sandbox.SandboxError("stop here")

    async def no_sandbox(run_id):
        return None

    monkeypatch.setattr(sandbox, "find", no_sandbox)
    monkeypatch.setattr(sandbox, "_ensure_network", ensure_network)
    monkeypatch.setattr(sandbox, "control_proxy", control_proxy)
    with pytest.raises(sandbox.SandboxError):
        await sandbox.ensure("run-1", "ref")
    assert order == ["network", "proxy"]


@pytest.mark.parametrize(
    ("said", "raised"),
    [
        ("docker: Error response from daemon: No such image: harness-pi:gone", sandbox.ImageMissing),
        ("docker: Cannot connect to the Docker daemon", sandbox.SandboxError),
    ],
)
async def test_a_missing_image_is_a_setting_and_any_other_failed_start_is_the_host(monkeypatch, tmp_path, said, raised):
    """Images are built on the machine and never pulled, so Docker's "No such image" is the harness profile's
    setting: the same run cannot start until someone builds it."""

    async def docker(*args: str, env=None):
        return (125, "", said) if args[0] == "run" else (0, "", "")

    async def nothing(*args, **kwargs):
        return None

    async def proxy():
        return "http://127.0.0.1:1"

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox, "find", nothing)
    monkeypatch.setattr(sandbox, "_ensure_network", nothing)
    monkeypatch.setattr(sandbox, "_remove_network", nothing)
    monkeypatch.setattr(sandbox, "control_proxy", proxy)
    monkeypatch.setattr(sandbox, "workspace_for", lambda ref, run_id: tmp_path / "workspace")
    monkeypatch.setattr(sandbox, "token_path_for", lambda ref, run_id: tmp_path / "token")
    with pytest.raises(raised) as failed:
        await sandbox.ensure("run-1", "ref", image="harness-pi:gone")
    if raised is sandbox.ImageMissing:
        assert "harness-pi:gone" in str(failed.value)


async def test_a_proxy_that_joins_a_finished_runs_network_meanwhile_is_taken_off_it_too(monkeypatch):
    """A replacement can attach the new proxy between the worker's disconnect and its rm: the network would stay."""
    removals = [(1, "", "error while removing network: network mh-run-x has active endpoints"), (0, "", "")]
    calls = []

    async def docker(*args: str, env=None):
        calls.append(args)
        if args[0] == "ps":
            return 0, f"proxy{len(calls)}\n", ""
        if args[:2] == ("network", "rm"):
            return removals.pop(0)
        return 0, "", ""

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(sandbox, "PROXY_PAUSE_SECONDS", 0)
    await sandbox._remove_network("mh-run-x")
    assert removals == []
    assert [c for c in calls if c[1:2] == ("disconnect",)] == [
        ("network", "disconnect", "--force", "mh-run-x", "proxy1"),
        ("network", "disconnect", "--force", "mh-run-x", "proxy4"),
    ]


def test_a_failed_sandbox_call_gives_a_reason_with_no_exception_class_name(monkeypatch):
    import asyncio

    import httpx
    import pytest

    class Down:
        name = "mh-sandbox-x"
        url = "http://sandbox.invalid"
        token = "t"
        proxy = None

    async def no_destroy(run_id, ref):
        return None

    async def no_sleep(seconds):
        return None

    class Boom(httpx.HTTPError):
        pass

    async def refuse(self, *args, **kwargs):
        raise Boom("")

    monkeypatch.setattr(sandbox, "READY_SECONDS", 0.2)
    monkeypatch.setattr(sandbox, "destroy", no_destroy)
    monkeypatch.setattr(httpx.AsyncClient, "post", refuse)
    monkeypatch.setattr(httpx.AsyncClient, "get", refuse)

    with pytest.raises(sandbox.SandboxError) as caught:
        asyncio.run(sandbox._wait_ready(Down(), "task:run-1", "task"))

    assert "Boom" not in str(caught.value)
    assert "HTTPError" not in str(caught.value)


def test_the_default_postgres_image_is_pinned_to_a_digest(monkeypatch):
    monkeypatch.delenv("MH_SANDBOX_POSTGRES_IMAGE", raising=False)

    assert re.fullmatch(r"postgres:16-alpine@sha256:[0-9a-f]{64}", environment.MH_SANDBOX_POSTGRES_IMAGE())
