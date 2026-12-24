"""Servers that hold only task sandboxes, in a deploy: how one boots, and how a deploy makes, updates and removes them.

These run the real scripts and workflow steps in bash. Google Cloud, SSH, Terraform and systemd are stand-ins, which
record each call.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_deploy import A, B, ROOT, _change, _deploy_steps, _guard, _stack_blocks, _step_run
from test_deploy_rollback import PROXY_ENV, STUBS, _git, _ready_release, _repo

BOOT_SERVER = ROOT / "deploy" / "vm" / "boot-server.sh"
STARTUP = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
MAIN_ADDRESS, ADDRESS = "10.10.0.2", "10.10.1.7"
KEY = "ab" * 32

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


# --- What the startup script runs ---


def _started(tmp_path: Path, answers: str, disk: bool) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Runs the startup script from where it reads the role to where the data disk is mounted. ANSWERS: what a stand-in
    curl does for the role. DISK: whether a data disk is attached."""
    begin = STARTUP.index("DEV=/dev/disk/by-id/google-data")
    end = STARTUP.index("command -v git >/dev/null ||")
    calls, device = tmp_path / "calls", tmp_path / "disk"
    if disk:
        device.touch()
    part = STARTUP[begin:end]
    for path, stand_in in (
        ("/dev/disk/by-id/google-data", device),
        ("/run/mh-role", tmp_path / "role"),
        ("/var/lib/meta-harness", tmp_path / "state"),
        ("/etc/fstab", tmp_path / "fstab"),
    ):
        part = part.replace(path, str(stand_in))
    script = f"""
H=header MD=http://metadata
curl() {{ {answers}; }}
report() {{ echo "report $1" >>{calls}; }}
result() {{ echo "failed {B}"; }}
sleep() {{ echo "sleep $1" >>{calls}; }}
for name in blkid mkfs.ext4 mount; do eval "$name() {{ echo $name >>{calls}; }}"; done
{part}echo "runs $BOOT"
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run, calls.read_text().splitlines() if calls.exists() else []


def _role(role: str) -> str:
    """A curl that writes ROLE to the file after -o, and answers 200."""
    return f'while [ "$1" != -o ]; do shift; done; echo {role} >"$2"; echo 200'


def test_the_main_server_starts_as_it_always_has(tmp_path: Path) -> None:
    """Its metadata names no role, which answers 404."""
    run, calls = _started(tmp_path, "echo 404", disk=True)
    assert run.stdout.strip() == "runs boot.sh" and run.returncode == 0, run.stderr
    assert "mount" in calls and not [call for call in calls if call.startswith(("sleep", "report"))]


def test_a_server_for_task_sandboxes_has_no_data_disk_and_a_boot_of_its_own(tmp_path: Path) -> None:
    run, calls = _started(tmp_path, _role("server"), disk=False)
    assert run.stdout.strip() == "runs boot-server.sh" and calls == [], run.stderr


def test_a_role_that_cannot_be_read_never_makes_a_main_server_of_another(tmp_path: Path) -> None:
    """The main server has its data disk, so an outage of the metadata server changes nothing there. Any other server
    says it failed, with no disk made or mounted."""
    main, _calls = _started(tmp_path, "echo 000; return 7", disk=True)
    assert main.stdout.strip() == "runs boot.sh"
    (tmp_path / "disk").unlink()
    (tmp_path / "calls").unlink()
    for answers in ("echo 000; return 7", _role("else")):
        run, calls = _started(tmp_path, answers, disk=False)
        assert run.returncode == 1 and "Run the deploy again." in run.stdout
        assert f"report failed {B}" in calls and not {"mount", "mkfs.ext4", "blkid"} & set(calls)


# --- The boot of a server that holds only task sandboxes ---

# Beyond the rollback tests' stand-ins: this server's metadata, its own health check, the commands mh runs, and what
# the machine is given once.
SERVER_STUBS = r"""
eval "$(declare -f sudo | sed '1s/sudo/base_sudo/')"
sudo() {
  case "$*" in
    *capacity.py\ server*) echo "${ROOM:-7}" ;;
    *DATABASE_IMAGE*) echo postgres:17 ;;
    *egress_check*) echo "egress check" >>"$CALLS"; [ -z "${CHECK_FAILS:-}" ] ;;
    *) base_sudo "$@" ;;
  esac
}
curl() {
  case "${@: -1}" in
    *network-interfaces/0/ip) echo "$ADDRESS" ;;
    *attributes/mh-main-address) echo "$MAIN_ADDRESS" ;;
    *attributes/mh-server-key) echo "$KEY" ;;
    "http://$MAIN_ADDRESS:8080/healthz") [ -z "${MAIN_DOWN:-}" ] ;;
    "http://$ADDRESS:8306/health")
      echo "health agent" >>"$CALLS"
      [ -z "${BROKEN:-}" ] || [ "$(git -C "$MH" rev-parse HEAD)" != "$NEW" ] ;;
    *) echo "unexpected ${@: -1}" >>"$CALLS"; return 1 ;;
  esac
}
apt-get() { echo "apt-get $*" >>"$CALLS"; }
make() { :; }
useradd() { :; }
usermod() { echo "usermod $*" >>"$CALLS"; }
install_uv() { :; }
ops_agent() { :; }
seq() { command seq 1 2; }
"""


class _Server:
    """A server's disk: a clone with two commits, a release of each, and its units' states."""

    def __init__(self, tmp_path: Path, touched: str = "") -> None:
        self.at = tmp_path
        self.mh = tmp_path / "mh"
        self.previous, self.new = _repo(self.mh, 2, touched)
        _git("remote", "add", "origin", str(self.mh), cwd=self.mh)
        for commit in (self.previous, self.new):
            _ready_release(tmp_path, commit)
        # What the scripts read of the checkout and the test's commits do not hold.
        makefile = self.mh / "samples" / "temporal-run-task" / "Makefile"
        makefile.parent.mkdir(parents=True, exist_ok=True)
        makefile.write_text((ROOT / "samples" / "temporal-run-task" / "Makefile").read_text())
        firewall = self.mh / "deploy" / "vm" / "host-firewall.sh"
        firewall.parent.mkdir(parents=True, exist_ok=True)
        firewall.write_text(f'#!/bin/bash\necho "firewall $MH_GUARDED_PORTS" >>{tmp_path / "calls"}\n')
        firewall.chmod(0o755)
        (tmp_path / "units").mkdir()
        (tmp_path / "image").write_text("sha256:new\n")
        (tmp_path / "proxy-env").write_text(PROXY_ENV)
        (tmp_path / "expected").write_text(
            "image=sha256:new\nEGRESS_ALLOW=github.com:443\nCONTROL_ALLOW=mh-sandbox-*:8090\n"
        )

    def runs(self, commit: str) -> None:
        """The server runs COMMIT: its link names it, and its agent is up."""
        (self.at / "current").symlink_to(self.at / "releases" / commit)
        (self.at / "units" / "mh-sandbox-agent").write_text("active\n")

    def boot(self, mode: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Runs boot-server.sh for the second commit with MODE, and returns what it called."""
        calls = self.at / "calls"
        calls.write_text("")
        script = f"""
RELEASES={self.at / "releases"} CURRENT={self.at / "current"} UNITS_STATE={self.at / "units"} CALLS={calls}
EXPECTED={self.at / "expected"} RUNNING_IMAGE={self.at / "image"} RUNNING_ENV={self.at / "proxy-env"} NEW={self.new}
HEALTH_TRIES=2 ADDRESS={ADDRESS} MAIN_ADDRESS={MAIN_ADDRESS} KEY={KEY}
set -- {self.new}
source {BOOT_SERVER} {self.new}
MH={self.mh} STATE={self.at / "state"} ETC={self.at / "etc"}
{STUBS}
{SERVER_STUBS}
main
"""
        run = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env={**os.environ, "MH_DEPLOY_MODE": mode, **env},
        )
        assert "unexpected" not in calls.read_text(), calls.read_text()
        return run, calls.read_text().splitlines()

    def settings(self) -> dict[str, str]:
        """What the server's settings file holds."""
        lines = (self.at / "etc" / "env").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines)

    def commit(self) -> str:
        """The commit whose release its units start from."""
        return (self.at / "current").resolve().name


def test_a_new_server_gets_its_settings_and_starts_its_agent_last(tmp_path: Path) -> None:
    server = _Server(tmp_path)
    run, calls = server.boot("boot")
    assert run.returncode == 0, run.stdout + run.stderr
    assert server.settings() == {
        "MH_SERVICE_KEYS": f"control:{KEY}",
        "MH_SERVER_ADDRESS": ADDRESS,
        "MH_MAX_SANDBOXES": "7",
        "SANDBOX_GATEWAY_URL": f"http://{MAIN_ADDRESS}:8080",
        "EGRESS_ALLOW": f"{MAIN_ADDRESS}:8080,github.com:443,codeload.github.com:443,*.githubusercontent.com:443,"
        "registry.npmjs.org:443,pypi.org:443,files.pythonhosted.org:443,temporal.download:443",
        "EGRESS_CONTROL_PUBLISH": f"{ADDRESS}:8091-8099",
        "MH_GUARDED_PORTS": "8306,8091:8099",
        "RUNS_DIR": str(tmp_path / "state" / "runs"),
        "MH_IMAGE_PROGRAMS_DIR": str(tmp_path / "state" / "programs"),
    }
    assert (tmp_path / "etc" / "env").stat().st_mode & 0o777 == 0o640
    order = [call.removesuffix(f" {server.new}") for call in calls]
    steps = ["firewall 8306,8091:8099", "restart mh-images", "restart mh-egress", "egress check"]
    steps += ["restart mh-sandbox-agent", "health agent"]
    assert [call for call in order if call in steps] == steps
    assert server.commit() == server.new
    # A server that starts again starts nothing before this script does.
    assert not [call for call in calls if call.startswith("enable") and not call.endswith(" docker")]
    assert KEY not in run.stdout + run.stderr, "the log never holds the key"


def test_the_agent_starts_with_the_settings_a_boot_writes_and_no_secret(tmp_path: Path, monkeypatch) -> None:
    from meta_harness import environment
    from meta_harness.run_service import sandbox_agent
    from meta_harness.run_service.egress_check import guarded_ports

    server = _Server(tmp_path)
    server.boot("boot")
    settings = server.settings()
    secrets = {setting.name for setting in environment.secrets()}
    assert "MH_SERVICE_KEY" in secrets and "MH_SERVERS_KEY" in secrets
    assert not secrets & settings.keys()
    for name in secrets:
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    assert list(sandbox_agent.check_settings()) and settings["MH_MAX_SANDBOXES"] == "7"
    assert guarded_ports() == [8306, *range(8091, 8100)]


def test_a_server_whose_network_check_fails_starts_no_agent_and_so_takes_no_run(tmp_path: Path) -> None:
    server = _Server(tmp_path)
    run, calls = server.boot("boot", CHECK_FAILS="1")
    assert run.returncode not in (0, 3, 4)
    assert "egress check" in calls and not [call for call in calls if "mh-sandbox-agent" in call]
    down, _calls = server.boot("boot", MAIN_DOWN="1")
    assert down.returncode not in (0, 3, 4) and "Start the main server, then deploy again." in down.stdout


@pytest.mark.parametrize("room", ["0", "", "7; reboot"])
def test_a_server_too_small_for_a_run_says_so_and_gets_no_settings(tmp_path: Path, room: str) -> None:
    server = _Server(tmp_path)
    run, _calls = server.boot("boot", ROOM=room or " ")
    assert run.returncode != 0 and "Give it a machine type with more memory" in run.stderr
    assert not (tmp_path / "etc" / "env").exists()


def test_an_update_that_changes_no_image_restarts_the_agent_alone(tmp_path: Path) -> None:
    server = _Server(tmp_path)
    server.runs(server.previous)
    (tmp_path / "units" / "mh-images").write_text("active\n")
    run, calls = server.boot("update")
    assert run.returncode == 0, run.stdout + run.stderr
    assert [call for call in calls if call.startswith("restart")] == [f"restart mh-sandbox-agent {server.new}"]
    assert calls.index("egress check") < calls.index(f"restart mh-sandbox-agent {server.new}")
    # A proxy this update replaced may still serve the main server's worker, so only older ones go.
    assert "retire egress" in calls and "retire without the worker's start" not in calls


def test_an_update_that_changes_the_images_builds_them_and_replaces_the_proxy(tmp_path: Path) -> None:
    server = _Server(tmp_path, touched="samples/temporal-run-task/egress-proxy/proxy.py")
    server.runs(server.previous)
    run, calls = server.boot("update")
    assert run.returncode == 0, run.stdout + run.stderr
    restarted = [call.split()[1] for call in calls if call.startswith("restart")]
    assert restarted == ["mh-images", "mh-egress", "mh-sandbox-agent"]


def test_an_update_whose_agent_does_not_answer_goes_back_to_the_servers_own_commit(tmp_path: Path) -> None:
    server = _Server(tmp_path)
    server.runs(server.previous)
    run, calls = server.boot("update", BROKEN="1")
    assert run.returncode == 3, run.stdout + run.stderr
    agents = [call for call in calls if call.startswith("restart mh-sandbox-agent")]
    assert agents == [f"restart mh-sandbox-agent {server.new}", f"restart mh-sandbox-agent {server.previous}"]
    assert server.commit() == server.previous


def test_an_update_whose_network_check_fails_leaves_the_agent_as_it_was(tmp_path: Path) -> None:
    server = _Server(tmp_path)
    server.runs(server.previous)
    run, calls = server.boot("update", CHECK_FAILS="1")
    assert run.returncode == 3, run.stdout + run.stderr
    assert not [call for call in calls if "mh-sandbox-agent" in call] and server.commit() == server.previous


def test_a_server_whose_agent_does_not_run_boots_in_place_of_an_update(tmp_path: Path) -> None:
    """After a boot that failed, the commit before never worked here, so going back to it would report a server that
    runs when none does."""
    server = _Server(tmp_path)
    server.runs(server.previous)
    (tmp_path / "units" / "mh-sandbox-agent").write_text("failed\n")
    run, calls = server.boot("update")
    assert run.returncode == 0 and f"code at {server.new} (boot)" in run.stdout, run.stdout + run.stderr
    assert "restart mh-images" in " ".join(calls)
    (tmp_path / "units" / "mh-sandbox-agent").write_text("failed\n")
    run, _calls = server.boot("update", CHECK_FAILS="1")
    assert run.returncode not in (0, 3, 4)


def test_the_allowlist_is_the_makefiles_and_a_changed_form_of_it_stops_the_boot(tmp_path: Path) -> None:
    server = _Server(tmp_path)
    makefile = server.mh / "samples" / "temporal-run-task" / "Makefile"
    for line in ("EGRESS_ALLOW ?= $(shell hostname):443", "EGRESS_ALLOW ?= github.com:443", ""):
        makefile.write_text(line + "\n")
        run, _calls = server.boot("boot")
        assert run.returncode != 0 and "Write it that way and deploy again." in run.stderr, line


def test_no_boot_of_a_server_reads_a_secret_manager_secret() -> None:
    """Its account may read none (the platform stack), and what it runs is written by a model."""
    code = "\n".join(line for line in BOOT_SERVER.read_text().splitlines() if not line.lstrip().startswith("#"))
    assert "gcloud" not in code and not re.search(r"\bsecret\b", code)


# --- The deploy workflow ---

# gcloud and terraform for a project with a main server and added ones. Each reads and writes the files of one folder:
# there.json, the servers with their machine type, address and status, which both tools share. Every call is recorded.
CLOUD = r'''
import json, os, re, sys
from pathlib import Path

world, tool, line = Path(os.environ["WORLD"]), Path(sys.argv[0]).name, " ".join(sys.argv[1:])
with open(world / "calls", "a") as calls:
    calls.write(f"{tool} {line}\n")
says = json.loads((world / "says.json").read_text())
there = json.loads((world / "there.json").read_text())


def fails(what):
    """Whether this call is one of the first says["fails"][what] calls, which fail."""
    path = world / f"count-{what}"
    count = int(path.read_text()) + 1 if path.exists() else 1
    path.write_text(str(count))
    return count <= says["fails"].get(what, 0)


def gcloud():
    if " instances list " in line:
        if fails("list"):
            return 1
        for name, one in there.items():
            print("\t".join((name, one["type"], one["address"], one["status"])))
        return 0
    name = sys.argv[4] if "get-guest-attributes" in line or "add-metadata" in line else sys.argv[3]
    report = world / f"report-{name}"
    if "get-guest-attributes" in line:
        print(report.read_text() if report.exists() else "", end="")
    elif "add-metadata" in line:
        return int(fails("metadata"))
    elif line.endswith("--command true"):
        return int(name in says["no_login"])
    elif "servers.sh --keys" in line:
        print(says["keys"])
    elif "servers.sh --there" in line:
        return int(fails("there"))
    elif "servers.sh" in line:
        print(says["ask"])
        return says["ask_status"]
    elif "systemd-run" in line:
        mode = "rollback" if "MH_DEPLOY_MODE=rollback" in line else "update"
        report.write_text(says[mode].get(name, says[mode]["all"]))
    return 0


def terraform():
    args = [arg for arg in sys.argv[1:] if not arg.startswith("-chdir")]
    if args[0] == "plan":
        files = [arg.removeprefix("-var-file=") for arg in args if arg.startswith("-var-file=")]
        given = json.loads(Path(files[0]).read_text()) if files else {}
        (world / f"vars-{len(list(world.glob('vars-*')))}").write_text(json.dumps(given))
        if fails("plan"):
            return 1
        (world / "planned.json").write_text(json.dumps(given.get("servers", {})))
    elif args[0] == "show":
        planned = json.loads((world / "planned.json").read_text()) if args[-1].endswith("tfplan") else None
        if planned is None:
            values = {n: {"machine_type": o["type"], "network_interface": [{"network_ip": o["address"]}]} for n, o in there.items()}
            found = [{"address": f'google_compute_instance.server["{n}"]', "index": n, "values": v} for n, v in values.items()]
            print(json.dumps({"values": {"root_module": {"resources": found}}}))
            return 0
        changes = []
        for n in sorted(planned.keys() | there.keys()):
            actions = ["create"] if n not in there else ["update"] if n in planned else ["delete"]
            if n in planned and n in there and planned[n] != there[n]["type"]:
                actions = ["delete", "create"]
            actions = says["actions"].get(n, actions)
            changes.append({"address": f'google_compute_instance.server["{n}"]', "index": n,
                            "type": "google_compute_instance", "change": {"actions": actions}})
        print(json.dumps({"resource_changes": changes}))
    elif args[0] == "apply":
        planned, status = json.loads((world / "planned.json").read_text()), 0
        for n in list(there):
            if n not in planned:
                del there[n]
        for n, kind in planned.items():
            if n in there:
                continue
            if n in says["not_made"]:
                status = 1
                continue
            there[n] = {"type": kind, "address": f"10.10.1.{n.rsplit('-', 1)[1]}", "status": "RUNNING"}
            (world / f"report-{n}").write_text(says["update"].get(n, says["update"]["all"]))
        (world / "there.json").write_text(json.dumps(there))
        return status
    return 0


sys.exit(gcloud() if tool == "gcloud" else terraform())
'''
LIST, WANTED = "list the added servers", "work out which added servers there should be"
BRING, BACK = "bring the added servers to the commit", "put the added servers back with the main server"
EDGE, CHECK = "move the edge and the console to the commit", "check that every added server runs the commit"
KEYS = {f"mh-server-{n}": f"{n}" * 64 for n in range(1, 5)}


class _Deploy:
    """The deploy job's steps, run in turn as the job runs them, against the stand-ins above. A is the commit before
    and B the one deployed."""

    def __init__(self, tmp_path: Path, servers: dict[str, str] | None = None, **says: object) -> None:
        self.at, self.world = tmp_path, tmp_path / "world"
        bin_dir = tmp_path / "bin"
        for folder in (self.world, bin_dir, tmp_path / "temp", tmp_path / "deploy" / "terraform" / "release"):
            folder.mkdir(parents=True)
        for name in ("vm_ssh.sh", "production_needs.py", "added_servers.py", "platform_guard.py"):
            shutil.copy(ROOT / "deploy" / name, tmp_path / "deploy" / name)
        there = {
            name: {"type": kind, "address": f"10.10.1.{name.rsplit('-', 1)[1]}", "status": "RUNNING"}
            for name, kind in (servers or {}).items()
        }
        for name in ["mh-vm", *there]:
            (self.world / f"report-{name}").write_text(f"ok {A}")
        self.says(there=there)
        says = {"keys": json.dumps(KEYS), "update": {"all": f"ok {B}"}, **says}
        empty = {"ask": "", "ask_status": 0, "no_login": [], "fails": {}, "actions": {}, "not_made": []}
        back = {"rollback": {"all": f"failed {B}: the smoke task failed; rolled back to {A}"}}
        self.says(says={**empty, **back, **says})
        for tool in ("gcloud", "terraform"):
            (bin_dir / tool).write_text(f"#!{sys.executable}\n{CLOUD}")
        clock = self.world / "clock"
        clock.write_text("1000\n")
        # A clock that only sleep moves, and that servers updated at once can all move.
        (bin_dir / "sleep").write_text(f"#!/bin/sh\necho $1 >>{clock}\n")
        (bin_dir / "date").write_text(f"#!/bin/sh\nexec awk '{{ all += $1 }} END {{ print all }}' {clock}\n")
        (bin_dir / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
        (bin_dir / "git").write_text('#!/bin/sh\n[ "$1" = show ] && echo "the script of $2"\nexit 0\n')
        for stub in bin_dir.iterdir():
            stub.chmod(0o755)

    def says(self, **files: object) -> None:
        for name, value in files.items():
            (self.world / f"{name}.json").write_text(json.dumps(value))

    def run(self, step: str, **env: str) -> subprocess.CompletedProcess[str]:
        """Runs the step as GitHub does, from the folder it names."""
        found = next(one for one in _deploy_steps() if one.get("name") == step)
        run_env = {
            **os.environ,
            "PATH": f"{self.at / 'bin'}:{os.environ['PATH']}",
            "WORLD": str(self.world),
            "ZONE": "z",
            "PROJECT": "p",
            "GITHUB_SHA": B,
            "GITHUB_RUN_ID": "7",
            "GITHUB_OUTPUT": str(self.at / "outputs"),
            "GITHUB_WORKSPACE": str(self.at),
            "RUNNER_TEMP": str(self.at / "temp"),
            "STATE_BUCKET": "s",
            "EDGE_IMAGE": "i",
            "GIVEN": "",
            "BACK": A,
            "MACHINE_TYPE": "e2-highmem-16",
            **env,
        }
        return subprocess.run(
            ["bash", "-e", "-c", _step_run(step)],
            cwd=self.at / found.get("working-directory", "."),
            env=run_env,
            capture_output=True,
            text=True,
        )

    def passes(self, *steps: str) -> str:
        """Runs each step, which must pass, and returns all they printed."""
        said = ""
        for step in steps:
            run = self.run(step)
            assert run.returncode == 0, f"{step}: {run.stdout}{run.stderr}"
            said += run.stdout + run.stderr
        return said

    def calls(self, *parts: str) -> list[str]:
        """The calls that hold every one of PARTS, in order."""
        calls = self.world / "calls"
        found = calls.read_text().splitlines() if calls.exists() else []
        return [call for call in found if all(part in call for part in parts)]

    def given(self, plan: int) -> dict:
        """The variables the plan with this number was given in a file."""
        return json.loads((self.world / f"vars-{plan}").read_text())

    def left(self) -> list[str]:
        """What servers.txt says did not work."""
        path = self.at / "servers.txt"
        return path.read_text().splitlines() if path.exists() else []

    def output(self) -> str:
        """The last answer to whether there are any added servers."""
        return (self.at / "outputs").read_text().splitlines()[-1]


TWO = {"mh-server-1": "e2-highmem-8", "mh-server-2": "e2-standard-8"}


def test_a_deploy_with_no_added_server_and_no_ask_names_none_and_changes_nothing(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path)
    said = deploy.passes(LIST, WANTED)
    assert "servers that hold only task sandboxes: none" in said
    assert json.loads((tmp_path / "servers.json").read_text()) == {"servers": {}, "makes": [], "removes": []}
    assert deploy.output() == "any=false" and not deploy.calls("terraform")
    # What the steps after it wait on, so none of them runs.
    steps = {step["name"]: str(step.get("if")) for step in _deploy_steps() if "name" in step}
    for name in (BRING, BACK, CHECK):
        assert "steps.servers.outputs.any == 'true'" in steps[name], name
    deploy.passes(EDGE)
    (plan,) = deploy.calls("terraform plan")
    assert "servers" not in plan and "var-file" not in plan
    assert deploy.calls("servers.sh --there '{}'"), "one that was deleted by hand leaves the scheduler's list"


def test_the_release_stack_given_no_servers_plans_none_and_the_edge_no_setting_for_them() -> None:
    variables = (ROOT / "deploy" / "terraform" / "release" / "variables.tf").read_text()
    for name in ("servers", "server_keys"):
        body = re.search(rf'^variable "{name}" \{{\n(.*?)^\}}', variables, re.S | re.M)
        assert body and re.search(r"^  default\s*= \{\}$", body[1], re.M), name
        assert ("sensitive" in re.sub(r"#.*", "", body[1])) == (name == "server_keys")
    stack = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    assert re.search(r"length\(var\.servers\) (==|>) 0", stack), "the edge's setting is there only with servers"
    server = _stack_blocks("compute_instance")["google_compute_instance.server"]
    assert re.search(r"^  for_each\s*= var\.servers$", server, re.M)


def test_a_merge_keeps_the_servers_google_cloud_lists_as_they_are(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO)
    deploy.passes(LIST, WANTED, BRING)
    assert deploy.output() == "any=true" and deploy.given(0) == {"servers": TWO, "server_keys": {}}
    assert not deploy.calls("--keys"), "a server keeps the key it was made with"
    updates = deploy.calls("systemd-run", "MH_DEPLOY_MODE=update")
    assert sorted(call.split()[3] for call in updates) == list(TWO)
    (told,) = deploy.calls("servers.sh --there")
    assert '{"mh-server-1":{"address":"10.10.1.1","machine_type":"e2-highmem-8"}' in told
    deploy.passes(EDGE, CHECK)
    assert deploy.given(1) == {"servers": TWO}, "the edge's plan gets the same servers, and no key"
    assert deploy.left() == [] and not deploy.calls("add-metadata")
    assert json.loads((deploy.world / "there.json").read_text()).keys() == TWO.keys()


def test_a_list_that_cannot_be_read_stops_the_deploy_before_it_changes_anything(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, fails={"list": 3})
    run = deploy.run(LIST)
    assert run.returncode == 1 and "::error::" in run.stdout and "Run the deploy again." in run.stdout
    assert len(deploy.calls("instances list")) == 3
    names = [step.get("name") for step in _deploy_steps()]
    assert names.index(LIST) < names.index("work out the VM's size") < names.index("move the VM to the commit")
    again = _Deploy(tmp_path / "again", TWO, fails={"list": 2})
    assert "mh-server-1 mh-server-2" in again.passes(LIST)


def test_an_ask_makes_and_removes_servers_and_no_key_reaches_a_log_or_a_command(tmp_path: Path) -> None:
    ask = {"mh-server-2": "e2-highmem-16", "mh-server-3": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask))
    said = deploy.passes(LIST, WANTED, BRING)
    assert len(deploy.calls("servers.sh", "ssh mh-vm")) == 3, "the ask once, the keys once, and what there is"
    assert deploy.given(0) == {
        "servers": {"mh-server-2": "e2-standard-8", "mh-server-3": "e2-highmem-8"},
        "server_keys": {"mh-server-3": KEYS["mh-server-3"]},
    }, "one that is there keeps its machine type, since another would stop its task sandboxes"
    assert json.loads((deploy.world / "there.json").read_text()).keys() == {"mh-server-2", "mh-server-3"}
    assert [call.split()[3] for call in deploy.calls("systemd-run")] == ["mh-server-2"], "a new one boots by itself"
    said += deploy.passes(EDGE, CHECK)
    assert deploy.given(1) == {"servers": {"mh-server-2": "e2-standard-8", "mh-server-3": "e2-highmem-8"}}
    key = KEYS["mh-server-3"]
    assert [line for line in said.splitlines() if key in line] == [f"::add-mask::{key}"]
    assert not deploy.calls(key) and key not in (tmp_path / "outputs").read_text()
    kept = [path for path in tmp_path.rglob("*") if path.is_file() and path.parent != deploy.world]
    assert not [path for path in kept if key.encode() in path.read_bytes()], (
        "no file of the job holds a key once it is used"
    )


def test_an_ask_that_leaves_no_server_removes_them_all(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, ask="{}")
    deploy.passes(LIST, WANTED, BRING, EDGE, CHECK)
    assert json.loads((deploy.world / "there.json").read_text()) == {} and deploy.given(1) == {"servers": {}}
    assert deploy.calls("servers.sh --there '{}'")


@pytest.mark.parametrize(
    ("says", "env"),
    [
        ({"ask": "", "ask_status": 1}, {}),
        ({"ask": "command not found", "ask_status": 0}, {}),
        ({"ask": '{"mh-vm": "e2-highmem-8"}'}, {}),
        ({"ask": '{"mh-server-3": "e2-highmem-8", "x": 1}'}, {}),
        ({"ask": '["mh-server-3"]'}, {}),
        ({"ask": "{}", "no_login": ["mh-vm"]}, {}),
        ({"ask": "{}"}, {"GIVEN": "e2-highmem-16"}),
    ],
    ids=["failed", "words", "main server", "no machine type", "a list", "no login", "a size given by hand"],
)
def test_the_servers_stay_when_the_main_server_names_none_it_can_read(
    tmp_path: Path, says: dict, env: dict[str, str]
) -> None:
    deploy = _Deploy(tmp_path, TWO, **says)
    deploy.passes(LIST)
    run = deploy.run(WANTED, **env)
    assert run.returncode == 0, run.stderr
    assert json.loads((tmp_path / "servers.json").read_text()) == {"servers": TWO, "makes": [], "removes": []}
    if env:
        assert not deploy.calls("servers.sh"), "so the ask keeps its tries"


def test_a_new_server_whose_key_is_not_known_is_not_made_and_the_rest_go_on(tmp_path: Path) -> None:
    ask = {**TWO, "mh-server-3": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask), keys="Traceback")
    deploy.passes(LIST, WANTED, BRING)
    assert deploy.given(0) == {"servers": TWO, "server_keys": {}} and len(deploy.calls("systemd-run")) == 2
    assert deploy.left() == ["mh-server-3 was not made: the main server did not give its key. Run the deploy again."]
    assert deploy.run(CHECK).returncode == 1


@pytest.mark.parametrize(
    "trouble",
    [{"update": {"all": f"ok {B}", "mh-server-1": f"failed {B}: rolled back to {A}"}}, {"no_login": ["mh-server-1"]}],
)
def test_a_server_whose_update_fails_is_named_and_leaves_the_rest_of_the_deploy_going(
    tmp_path: Path, trouble: dict
) -> None:
    deploy = _Deploy(tmp_path, TWO, **trouble)
    deploy.passes(LIST, WANTED, BRING, EDGE)
    (left,) = deploy.left()
    assert left.startswith(f"mh-server-1 does not run {B[:7]}, so it gets no new tasks.") and "deploy again." in left
    assert (deploy.world / "report-mh-server-2").read_text() == f"ok {B}"
    # The deploy fails only at its end, and a reboot of that server boots the commit it runs.
    run = deploy.run(CHECK)
    assert run.returncode == 1 and f"::error::{left}" in run.stdout
    (kept,) = deploy.calls("add-metadata")
    assert " mh-server-1 " in kept and f"mh-ref={A}" in kept
    names = [step.get("name") for step in _deploy_steps()]
    assert names.index(BRING) < names.index("run a smoke task through the deployed system") < names.index(EDGE)
    assert names.index("publish the deployed version as a release") < names.index(CHECK)
    issue = next(step for step in _deploy_steps() if step.get("name") == "open an issue for the failed deploy")
    assert "[ -s servers.txt ]" in issue["run"] and "servers.txt; echo; }" in issue["run"]


@pytest.mark.parametrize(
    ("says", "reads"),
    [
        ({"actions": {"mh-server-1": ["delete", "create"]}}, 'the plan replaces google_compute_instance.server["mh-'),
        ({"actions": {"mh-server-1": ["delete"]}}, 'the plan deletes google_compute_instance.server["mh-server-1"]'),
        ({"actions": {"mh-server-1": ["create"]}}, "Delete mh-server-1 in Google Cloud"),
        ({"fails": {"plan": 3}}, "could not plan their move"),
    ],
    ids=["replaced", "removed", "made twice", "no plan"],
)
def test_a_plan_that_does_more_than_the_ask_is_never_applied(tmp_path: Path, says: dict, reads: str) -> None:
    deploy = _Deploy(tmp_path, TWO, **says)
    deploy.passes(LIST, WANTED, BRING)
    (left,) = deploy.left()
    assert left.startswith("The deploy changed no added server") and reads in left and "deploy again." in left
    assert not deploy.calls("terraform", "apply") and not deploy.calls("systemd-run")


def test_a_server_google_cloud_did_not_make_is_named_and_left_out_of_the_edges_plan(tmp_path: Path) -> None:
    ask = {**TWO, "mh-server-3": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask), not_made=["mh-server-3"])
    deploy.passes(LIST, WANTED, BRING, EDGE)
    assert deploy.given(1) == {"servers": TWO} and "did not make every change" in deploy.left()[0]
    assert len(deploy.calls("systemd-run")) == 2 and deploy.run(CHECK).returncode == 1


def test_the_edges_plan_is_not_applied_when_it_would_remove_a_server(tmp_path: Path) -> None:
    """Such as one the list at the start of the deploy did not hold."""
    deploy = _Deploy(tmp_path, TWO)
    run = deploy.run(EDGE)
    assert run.returncode == 1 and "refused: the plan deletes" in run.stdout and "Run the deploy again." in run.stdout
    assert not deploy.calls("terraform", "apply")


def test_a_server_that_is_stopped_is_not_updated_and_fails_no_deploy(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO)
    there = json.loads((deploy.world / "there.json").read_text())
    there["mh-server-1"]["status"] = "TERMINATED"
    deploy.says(there=there)
    said = deploy.passes(LIST, WANTED, BRING, EDGE, CHECK)
    assert "mh-server-1 is stopped, so it is not updated" in said
    assert [call.split()[3] for call in deploy.calls("systemd-run")] == ["mh-server-2"]


def test_each_server_goes_back_with_the_main_server_after_a_failed_smoke_task(tmp_path: Path) -> None:
    stuck = f"failed {B}: the smoke task failed, and going back to {A} failed"
    ask = {**TWO, "mh-server-3": "e2-highmem-8", "mh-server-4": "e2-highmem-8"}
    deploy = _Deploy(
        tmp_path,
        TWO,
        ask=json.dumps(ask),
        update={"all": f"ok {B}", "mh-server-2": f"failed {B}: rolled back to {A}"},
        rollback={"all": f"failed {B}: the smoke task failed; rolled back to {A}", "mh-server-4": stuck},
    )
    deploy.passes(LIST, WANTED, BRING, BACK)
    back = deploy.calls("systemd-run", "MH_DEPLOY_MODE=rollback", f"MH_ROLLBACK_TO={A}", "MH_ROLLBACK_FOR=smoke")
    assert sorted(call.split()[3] for call in back) == ["mh-server-1", "mh-server-3", "mh-server-4"], (
        "all but the one whose own update already went back"
    )
    assert deploy.left()[-1].startswith(f"mh-server-4 did not go back to {A[:7]}") and len(deploy.left()) == 2
    # Each boots the commit it runs, and not the one that failed.
    assert deploy.run(CHECK).returncode == 1
    named = [call.split()[4] for call in deploy.calls("add-metadata", f"mh-ref={A}")]
    assert named == ["mh-server-1", "mh-server-2", "mh-server-3"]
    names = [step.get("name") for step in _deploy_steps()]
    assert names.index("put the VM back on the commit before") < names.index(BACK)


def test_a_deploy_may_not_remove_a_server_through_the_platform_stack() -> None:
    changes = [
        _change('google_compute_instance.server["mh-server-1"]', actions)
        for actions in (["delete"], ["delete", "create"])
    ]
    for change in changes:
        assert _guard().refusals({"resource_changes": [change]})


# --- Pausing the deployment (deploy/shutdown.sh) ---


def _shutdown(
    tmp_path: Path, command: str, *args: str, listed: str = "", main: str = "RUNNING", fails: str = "nothing"
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Runs deploy/shutdown.sh with stand-ins, and returns the calls that change something. LISTED: the added servers,
    as Google Cloud lists them. MAIN: the main server's status. FAILS: a pattern of the gcloud calls that fail."""
    bin_dir, calls = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir(exist_ok=True)
    calls.write_text("")
    (bin_dir / "gcloud").write_text(
        f"""#!/bin/bash
case "$*" in *"instances start"* | *"instances stop"*) echo "$*" >>{calls} ;; esac
[[ "$*" =~ {fails} ]] && exit 1
case "$*" in
  *"instances list"*) printf %b '{listed}' ;;
  *"instances describe"*) echo {main} ;;
esac
exit 0
"""
    )
    (bin_dir / "gh").write_text(f'#!/bin/bash\n[ "$1" = workflow ] && echo "$*" >>{calls}\necho active\n')
    (bin_dir / "sleep").write_text("#!/bin/sh\n")
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "MH_PROJECT": "p", "MH_ZONE": "z"}
    script = ["bash", str(ROOT / "deploy" / "shutdown.sh"), command, *args]
    run = subprocess.run(script, env=env, capture_output=True, text=True)
    return run, [
        re.sub(r"compute instances | --(project|zone|repo) \S+", "", call) for call in calls.read_text().splitlines()
    ]


LISTED = r"mh-server-1\te2-highmem-8\t10.10.1.2\tRUNNING\nmh-server-2\te2-highmem-8\t10.10.1.3\tTERMINATED\n"


def test_a_pause_stops_every_server_and_a_resume_starts_them(tmp_path: Path) -> None:
    run, calls = _shutdown(tmp_path, "pause", listed=LISTED)
    assert run.returncode == 0, run.stderr
    assert calls == ["workflow disable deploy.yml", "stop mh-vm", "stop mh-server-1 mh-server-2"]
    run, calls = _shutdown(tmp_path, "resume", listed=LISTED)
    assert run.returncode == 0, run.stderr
    assert calls == ["start mh-vm", "start mh-server-1 mh-server-2", "workflow enable deploy.yml"]
    run, _calls = _shutdown(tmp_path, "status", listed=LISTED)
    assert "server mh-server-1, for task sandboxes only: RUNNING" in run.stdout
    assert "server mh-server-2, for task sandboxes only: TERMINATED" in run.stdout


def test_a_pause_and_a_resume_with_no_added_server_act_on_the_main_one_alone(tmp_path: Path) -> None:
    run, calls = _shutdown(tmp_path, "pause")
    assert run.returncode == 0 and calls == ["workflow disable deploy.yml", "stop mh-vm"], run.stderr
    run, calls = _shutdown(tmp_path, "resume")
    assert run.returncode == 0 and calls == ["start mh-vm", "workflow enable deploy.yml"], run.stderr
    run, _calls = _shutdown(tmp_path, "status")
    assert run.returncode == 0 and "task sandboxes only" not in run.stdout


def test_a_pause_run_again_still_stops_the_servers_and_says_so_when_it_cannot_list_them(tmp_path: Path) -> None:
    run, calls = _shutdown(tmp_path, "pause", listed=LISTED, main="TERMINATED")
    assert run.returncode == 0 and calls[-1] == "stop mh-server-1 mh-server-2", run.stderr
    run, calls = _shutdown(tmp_path, "pause", listed=LISTED, fails='"instances list"')
    assert run.returncode == 1 and "stop mh-vm" in calls and "pause again." in run.stderr
    run, _calls = _shutdown(tmp_path, "status", listed=LISTED, fails='"instances list"')
    assert run.returncode == 0 and "task sandboxes only: unknown" in run.stdout


def test_a_resume_goes_on_without_a_server_that_does_not_start(tmp_path: Path) -> None:
    for fails in ('"start mh-server"', '"instances list"'):
        run, calls = _shutdown(tmp_path, "resume", listed=LISTED, fails=fails)
        assert run.returncode == 1 and "Tasks run on the main server." in run.stderr and "resume again" in run.stderr
        assert calls[-1] == "workflow enable deploy.yml"
