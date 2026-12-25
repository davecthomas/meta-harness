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
from datetime import timedelta
from pathlib import Path

import pytest

from meta_harness.costs import restart
from test_deploy import A, B, ROOT, WORKFLOWS, _change, _deploy_steps, _guard, _stack_blocks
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
HEALTH_TRIES=2 ADDRESS={ADDRESS} MAIN_ADDRESS={MAIN_ADDRESS} KEY=${{GIVEN_KEY-{KEY}}}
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


@pytest.mark.parametrize("key", ["", "ab" * 31, "AB" * 32, "ab" * 32 + ",planner:x"])
def test_a_server_with_no_sound_key_starts_nothing_and_says_what_to_do(tmp_path: Path, key: str) -> None:
    """The settings hold the key as `caller:key`, so what is no key could open the agent to another caller."""
    server = _Server(tmp_path)
    run, calls = server.boot("boot", GIVEN_KEY=key)
    assert run.returncode not in (0, 3, 4) and "holds no key of its own" in run.stdout, run.stdout + run.stderr
    assert "then run the deploy again." in run.stdout
    assert not (tmp_path / "etc" / "env").exists() and not [call for call in calls if "restart" in call]


def test_no_boot_of_a_server_reads_a_secret_manager_secret() -> None:
    """Its account may read none (the platform stack), and what it runs is written by a model."""
    code = "\n".join(line for line in BOOT_SERVER.read_text().splitlines() if not line.lstrip().startswith("#"))
    assert "gcloud" not in code and not re.search(r"\bsecret\b", code)


# --- The deploy workflow ---

# gcloud and terraform for a project with a main server and added ones. Each reads and writes the files of one folder.
# cloud.json holds the servers there are on Google Cloud, and state.json the ones Terraform's state holds, which can
# differ. says.json is what goes wrong. Every call is recorded.
CLOUD = r'''
import json, os, re, shlex, sys
from pathlib import Path

world, tool, args = Path(os.environ["WORLD"]), Path(sys.argv[0]).name, sys.argv[1:]
line = " ".join(args)
with open(world / "calls", "a") as calls:
    calls.write(f"{tool} {line}\n")
says, cloud, state = (json.loads((world / f"{name}.json").read_text()) for name in ("says", "cloud", "state"))
SERVER, VM, EDGE = "google_compute_instance.server", "google_compute_instance.vm", "google_cloud_run_v2_service.edge"


def save():
    (world / "cloud.json").write_text(json.dumps(cloud))
    (world / "state.json").write_text(json.dumps(state))


def fails(what):
    """Whether this call is one of the first says["fails"][what] calls, which fail."""
    path = world / f"count-{what}"
    count = int(path.read_text()) + 1 if path.exists() else 1
    path.write_text(str(count))
    return count <= says["fails"].get(what, 0)


def now():
    return sum(float(one) for one in (world / "clock").read_text().split())


def given(flag):
    """What a flag of gcloud's was given: --flag VALUE or --flag=VALUE."""
    return next(one.partition("=")[2] or args[at + 1] for at, one in enumerate(args) if one.split("=")[0] == flag)


def lists():
    """gcloud compute instances list, with its zone, its filter and its format as it reads them."""
    (field, sign, pattern) = re.fullmatch(r'(\w+)\s*(~|=)\s*"?([^"]*)"?', given("--filter")).groups()
    assert field == "name" and given("--project") == "p", line
    columns = re.fullmatch(r"value\((.*)\)", given("--format"))[1]
    says_of = {"name": "name", "machineType.basename()": "type", "networkInterfaces[0].networkIP": "address"}
    for name, one in cloud.items():
        if (re.search(pattern, name) if sign == "~" else name == pattern) and one["zone"] in given("--zones").split(","):
            print("\t".join({**one, "name": name}[says_of.get(column, column)] for column in columns.split(",")))


def gcloud():
    if " instances list " in line:
        if fails("list"):
            return 1
        lists()
        return 0
    name = args[3] if "get-guest-attributes" in line or "add-metadata" in line else args[2]
    report, boots = world / f"report-{name}", world / f"boots-{name}"
    if "get-guest-attributes" in line:
        starting = boots.exists() and now() < float(boots.read_text())
        print("running" if starting else report.read_text() if report.exists() else "", end="")
    elif "add-metadata" in line:
        return int(fails("metadata"))
    elif line.endswith("--command true"):
        return int(name in says["no_login"])
    elif "servers.sh --keys" in line:
        print(says["keys"])
    elif "servers.sh --there" in line:
        print(says["refuses"] or "recorded")
        return int(bool(says["refuses"]))
    elif "servers.sh --over" in line:
        return int(fails("over"))
    elif "servers.sh" in line:
        print(says["ask"])
        return says["ask_status"]
    elif "systemd-run" in line:
        mode = "rollback" if "MH_DEPLOY_MODE=rollback" in line else "update"
        report.write_text(says[mode].get(name, says[mode]["all"]))
        boots.unlink(missing_ok=True)
    return 0


def plan(targets, path):
    """Writes the plan of the resources TARGETS names, or of the whole stack, as a real plan's file holds it: with each
    variable's value, a sensitive one too. It reads each server it plans from Google Cloud."""
    files = [arg.removeprefix("-var-file=") for arg in args if arg.startswith("-var-file=")]
    variables = json.loads(Path(files[0]).read_text()) if files else {}
    (world / f"vars-{len(list(world.glob('vars-*')))}").write_text(json.dumps(variables))
    wants, commit = variables.get("servers", {}), given_var("commit")

    def planned(address):
        return not targets or address in targets or address.partition("[")[0] in targets

    if fails("plan"):
        return 1
    changes = [(one, None, ["update"]) for one in (VM, EDGE) if planned(one)]
    for name in sorted(wants.keys() | state.keys()):
        address = f'{SERVER}["{name}"]'
        if not planned(address):
            continue
        if name in says["unreadable"]:
            print(f"Error: reading {name}", file=sys.stderr)
            return 1
        held = state.get(name) if name in cloud else None
        if held is None and name not in wants:
            continue
        actions = ["create"] if held is None else ["delete"] if name not in wants else ["update"]
        if held and name in wants:
            if held.get("tainted"):
                actions = ["delete", "create"]
            elif held["commit"] == commit:
                actions = ["no-op"]
        changes.append((address, name, actions))
    changes = [{"address": a, "index": n, "type": a.split(".")[0], "change": {"actions": what}} for a, n, what in changes]
    path.write_text(json.dumps({"resource_changes": changes, "variables": variables, "commit": commit}))
    return 0


def given_var(name):
    return next(arg.partition("=")[2] for arg in args if arg.startswith(f"{name}="))


def apply(plan):
    status = 0
    for change in plan["resource_changes"]:
        name, actions = change["index"], change["change"]["actions"]
        if name is None or actions == ["no-op"]:
            continue
        if "delete" in actions:
            cloud.pop(name, None), state.pop(name, None)
        if "create" in actions:
            if name in cloud or name in says["not_made"]:
                print(f"Error: {name} already exists, or there is no room for it", file=sys.stderr)
                status = 1
                continue
            kind = plan["variables"]["servers"][name]
            address = f"10.10.1.{name.rsplit('-', 1)[1]}"
            cloud[name] = {"type": kind, "address": address, "status": "RUNNING", "zone": "z"}
            state[name] = {"commit": plan["commit"], "tainted": name in says["half_made"]}
            status = max(status, int(name in says["half_made"]))
            (world / f"report-{name}").write_text(says["update"].get(name, says["update"]["all"]))
            (world / f"boots-{name}").write_text(str(now() + says["boots"].get(name, 0)))
        elif name in state:
            state[name]["commit"] = plan["commit"]
    save()
    return status


def terraform():
    folder = Path()
    if args[0].startswith("-chdir="):
        folder = Path(args.pop(0).removeprefix("-chdir="))
    if args[0] == "plan":
        targets = [arg.removeprefix("-target=") for arg in args if arg.startswith("-target=")]
        return plan(targets, folder / next(a.removeprefix("-out=") for a in args if a.startswith("-out=")))
    if args[0] == "show":
        if fails("show"):
            return 1
        print((folder / args[-1]).read_text())
    elif args[:2] == ["state", "list"]:
        if fails("state"):
            return 1
        print("data.terraform_remote_state.platform", EDGE, *says["left_over"], VM, sep="\n")
        for name in state:
            print(f'{SERVER}["{name}"]')
    elif args[0] == "apply":
        return apply(json.loads((folder / args[-1]).read_text()))
    return 0


sys.exit(gcloud() if tool == "gcloud" else terraform())
'''
LIST, WANTED = "list the added servers", "work out which added servers there should be"
BRING, BACK = "bring the added servers to the commit", "put the added servers back with the main server"
EDGE, CHECK = "move the edge and the console to the commit", "check that every added server runs the commit"
SMOKE, ISSUE = "run a smoke task through the deployed system", "open an issue for the failed deploy"
OVER = "tell the main server that this deploy is over"
KEYS = {f"mh-server-{n}": f"{n}" * 64 for n in range(1, 5)}
TWO = {"mh-server-1": "e2-highmem-8", "mh-server-2": "e2-standard-8"}
RELEASE = ROOT / "deploy" / "terraform" / "release"
# What each step this harness does not run gives the ones after it, when it works.
GIVES = {
    "before": {"commit": A},
    "size": {"machine_type": "e2-highmem-16"},
    # The usual deploy: the main server runs on, and is updated in place.
    "release_plan": {"replaced": "false", "boots": "false"},
    "wait": {"result": f"ok {B}"},
    "smoke": {"result": "passed"},
}


class _Deploy:
    """The deploy job's steps, run in the job's order against the stand-ins above, each when its own `if:` says so. A is
    the commit before and B the one deployed."""

    def __init__(self, tmp_path: Path, servers: dict[str, str] | None = None, **says: object) -> None:
        """servers: the added ones, which Google Cloud and Terraform's state both hold. says: what the stand-ins
        answer or fail at."""
        self.at, self.world = tmp_path, tmp_path / "world"
        bin_dir = tmp_path / "bin"
        for folder in (self.world, bin_dir, tmp_path / "temp", tmp_path / "deploy" / "terraform" / "release"):
            folder.mkdir(parents=True)
        for name in ("vm_ssh.sh", "production_needs.py", "added_servers.py"):
            shutil.copy(ROOT / "deploy" / name, tmp_path / "deploy" / name)
        for path in RELEASE.glob("*.tf"):
            shutil.copy(path, tmp_path / "deploy" / "terraform" / "release" / path.name)
        self.cloud = {name: _instance(name, kind) for name, kind in (servers or {}).items()}
        self.state: dict[str, dict] = {name: {"commit": A} for name in self.cloud}
        for name in ["mh-vm", *self.cloud]:
            (self.world / f"report-{name}").write_text(f"ok {A}")
        lists = ("no_login", "not_made", "half_made", "unreadable", "left_over")
        self.says = {
            **{"ask": "", "ask_status": 0, "keys": json.dumps(KEYS), "refuses": "", "fails": {}, "boots": {}},
            **{name: [] for name in lists},
            "update": {"all": f"ok {B}"},
            "rollback": {"all": f"failed {B}: the smoke task failed; rolled back to {A}"},
            **says,
        }
        assert self.says.keys() >= says.keys() and len(self.says) == 13, "a stand-in reads each of them"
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

    def job(self, given: str = "", **outcomes: str) -> str:
        """Runs the job, and returns what its steps printed. From the list of the added servers on, the steps that
        touch them run for real. Each other one ends as OUTCOMES says by its id, or works. given: the
        machine type the run was started with. Fills self.outcomes and self.limits, by a step's name, and
        self.failed."""
        for name in ("cloud", "state", "says"):
            (self.world / f"{name}.json").write_text(json.dumps(getattr(self, name)))
        steps, said = _deploy_steps(), ""
        self.failed, self.outcomes, self.limits = False, {}, {}
        context = {"github.sha": B, "inputs.machine_type": given, "github.token": "t"}
        for step in steps:
            name, key = step.get("name", ""), step.get("id", "")
            after_the_list = LIST in self.outcomes or name == LIST
            runs = self.when(step, context)
            if runs:
                self.limits[name or step["uses"]] = self.value(str(step.get("timeout-minutes", 0)), context)
            if not runs:
                outcome, gives = "skipped", {}
            elif after_the_list and name in (LIST, WANTED, BRING, BACK, EDGE, CHECK, OVER):
                run, gives = self.run(step, context)
                outcome = "failure" if run.returncode else "success"
                said += run.stdout + run.stderr
            else:
                outcome = outcomes.get(key, "success")
                gives = {
                    **GIVES.get(key, {}),
                    **({"result": "failed"} if (key, outcome) == ("smoke", "failure") else {}),
                }
            self.outcomes[name] = outcome
            context[f"steps.{key}.outcome"] = outcome
            context |= {f"steps.{key}.outputs.{output}": value for output, value in gives.items()}
            self.failed |= outcome == "failure" and not step.get("continue-on-error")
        for name in ("cloud", "state"):
            setattr(self, name, json.loads((self.world / f"{name}.json").read_text()))
        return said

    def when(self, step: dict, context: dict[str, str]) -> bool:
        """What the step's `if:` says, as GitHub reads it: a step with no word on failure runs only while none failed."""
        wanted = str(step.get("if", "success()"))
        if not re.search(r"\b(success|failure|cancelled|always)\(\)", wanted):
            wanted = f"success() && ({wanted})"
        return bool(self.value(wanted, context))

    def value(self, expression: str, context: dict[str, str]) -> object:
        """A GitHub expression's value. A name the job never set is empty, as it is on GitHub."""
        python = " ".join(expression.replace("${{", "").replace("}}", "").split())
        python = re.sub(r"\b(?:steps|github|inputs)\.[\w.-]+", lambda name: repr(context.get(name[0], "")), python)
        for theirs, ours in (("&&", " and "), ("||", " or ")):
            python = python.replace(theirs, ours)
        python = re.sub(r"!(?!=)", " not ", python)
        words = {
            "success": lambda: not self.failed,
            "failure": lambda: self.failed,
            "cancelled": lambda: False,
            "always": lambda: True,
            "startsWith": lambda text, start: str(text).startswith(start),
            "format": lambda text, *values: text.format(*values),
        }
        return eval(python, {"__builtins__": {}}, words)  # noqa: S307 - the workflow's own text, in a test

    def run(self, step: dict, context: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        """Runs the step as GitHub does, from the folder it names, with its own environment. Returns how it went and
        its outputs."""
        outputs = self.at / "outputs"
        outputs.write_text("")
        run_env = {
            **os.environ,
            "PATH": f"{self.at / 'bin'}:{os.environ['PATH']}",
            "WORLD": str(self.world),
            "ZONE": "z",
            "PROJECT": "p",
            "GITHUB_SHA": B,
            "GITHUB_RUN_ID": "7",
            "BEGAN": "400",
            "GITHUB_OUTPUT": str(outputs),
            "GITHUB_WORKSPACE": str(self.at),
            "RUNNER_TEMP": str(self.at / "temp"),
            "STATE_BUCKET": "s",
            "EDGE_IMAGE": "i",
            **{name: str(self.value(value, context)) for name, value in step.get("env", {}).items()},
        }
        script = re.sub(r"\$\{\{.*?\}\}", lambda one: str(self.value(one[0], context)), step["run"])
        folder = self.at / step.get("working-directory", ".")
        run = subprocess.run(["bash", "-e", "-c", script], cwd=folder, env=run_env, capture_output=True, text=True)
        return run, dict(line.split("=", 1) for line in outputs.read_text().splitlines())

    def calls(self, *parts: str) -> list[str]:
        """The calls that hold every one of PARTS, in order."""
        calls = self.world / "calls"
        found = calls.read_text().splitlines() if calls.exists() else []
        return [call for call in found if all(part in call for part in parts)]

    def updated(self, mode: str = "update") -> list[str]:
        """The servers whose startup script the deploy ran in this mode."""
        return sorted(call.split()[3] for call in self.calls("systemd-run", f"MH_DEPLOY_MODE={mode} "))

    def given(self, plan: int) -> dict:
        """The variables the plan with this number was given in a file."""
        return json.loads((self.world / f"vars-{plan}").read_text())

    def left(self) -> list[str]:
        """What servers.txt says did not work, which the issue quotes."""
        path = self.at / "servers.txt"
        return path.read_text().splitlines() if path.exists() else []

    def moved(self) -> bool:
        """Whether the edge and the console moved: the step's plan was applied."""
        return self.outcomes[EDGE] == "success" and bool(self.calls("terraform apply", "release.tfplan"))


def _instance(name: str, kind: str = "e2-highmem-8", **other: str) -> dict[str, str]:
    """A server as Google Cloud lists it."""
    return {"type": kind, "address": f"10.10.1.{name.rsplit('-', 1)[1]}", "status": "RUNNING", "zone": "z", **other}


def test_a_deploy_with_no_added_server_and_no_ask_names_none_and_changes_nothing(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path)
    said = deploy.job()
    assert "servers that hold only task sandboxes: none" in said and not deploy.failed
    assert json.loads((tmp_path / "servers.json").read_text()) == {"servers": {}, "makes": [], "removes": []}
    assert [deploy.outcomes[name] for name in (BRING, BACK, CHECK)] == ["skipped"] * 3
    (plan,) = deploy.calls("terraform plan")
    assert "servers" not in plan and "var-file" not in plan and "-target" not in plan, "the whole stack, as before"
    assert deploy.moved() and deploy.left() == []
    assert deploy.calls("servers.sh --there '{}'"), "one that was deleted by hand leaves the scheduler's list"


def test_a_main_server_that_cannot_be_reached_fails_no_deploy_with_no_added_server(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, no_login=["mh-vm"], ask_status=255)
    deploy.job()
    assert deploy.moved() and not deploy.failed and deploy.left() == []


def test_the_release_stack_given_no_servers_plans_none_and_the_edge_no_setting_for_them() -> None:
    variables = (RELEASE / "variables.tf").read_text()
    for name in ("servers", "server_keys"):
        body = re.search(rf'^variable "{name}" \{{\n(.*?)^\}}', variables, re.S | re.M)
        assert body and re.search(r"^  default\s*= \{\}$", body[1], re.M), name
        assert ("sensitive" in re.sub(r"#.*", "", body[1])) == (name == "server_keys")
    stack = (RELEASE / "main.tf").read_text()
    assert re.search(r"length\(var\.servers\) (==|>) 0", stack), "the edge's setting is there only with servers"
    server = _stack_blocks("compute_instance")["google_compute_instance.server"]
    assert re.search(r"^  for_each\s*= var\.servers$", server, re.M)


def test_an_added_server_is_made_apart_from_the_main_one_and_keeps_what_it_runs() -> None:
    """It runs code a model wrote. So its account reads nothing, no address of it is public, and its tag gets the
    firewall rules of the added servers alone."""
    blocks = _stack_blocks("compute_instance")
    server = re.sub(r"#.*", "", blocks["google_compute_instance.server"])
    assert "email  = local.platform.server_service_account" in server and "vm_service_account" not in server
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    assert re.search(r'^resource "google_service_account" "server" \{\n  account_id\s*= "mh-server-sa"', platform, re.M)
    outputs = (ROOT / "deploy" / "terraform" / "platform" / "outputs.tf").read_text()
    assert re.search(r'^output "server_service_account" \{ value = local\.server_sa \}$', outputs, re.M)
    assert re.search(r"^  server_sa\s*= google_service_account\.server\.email$", platform, re.M)
    assert re.search(r'^  tags\s*= \["mh-server"\]$', server, re.M), "never the main server's"
    assert re.search(r'^  tags\s*= \["mh-vm"\]$', blocks["google_compute_instance.vm"], re.M)
    assert "subnetwork = local.platform.server_subnet" in server and "access_config" not in server
    # Another machine type would stop the task sandboxes on it, so Terraform refuses one.
    assert "allow_stopping_for_update" not in server
    metadata = server.split("  metadata = {")[1].split("\n  }")[0]
    told = dict(re.findall(r"^    ([\w-]+)\s*= (.+)$", metadata, re.M))
    assert told == {
        "mh-ref": "var.commit",
        "mh-role": '"server"',
        "mh-server-key": 'lookup(var.server_keys, each.key, "")',
        "mh-main-address": "local.vm_ip",
        "enable-guest-attributes": '"TRUE"',
        "enable-oslogin": '"TRUE"',
        "startup-script": 'file("${path.module}/../../vm/startup.sh")',
    }
    # A deploy gives a key only to a server it makes. Without this, the next one would wipe it.
    assert re.findall(r"ignore_changes\s*= (.+)", server) == ['[metadata["mh-server-key"]]']


def test_a_merge_keeps_the_servers_google_cloud_lists_as_they_are(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO)
    deploy.job()
    assert deploy.given(0) == {"servers": TWO, "server_keys": {}}
    assert not deploy.calls("--keys"), "a server keeps the key it was made with"
    assert deploy.updated() == list(TWO) and deploy.state.keys() == TWO.keys()
    (told,) = deploy.calls("servers.sh --there")
    assert '{"mh-server-1": {"address": "10.10.1.1", "machine_type": "e2-highmem-8"}' in told
    assert deploy.given(1) == {"servers": TWO}, "the edge's plan names the same servers, and no key"
    assert deploy.moved() and not deploy.failed and deploy.left() == [] and not deploy.calls("add-metadata")


def test_the_list_is_of_the_added_servers_in_this_zone_alone(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, {"mh-server-1": "e2-highmem-8"})
    deploy.cloud |= {
        "mh-vm": _instance("mh-vm-0"),
        "mh-server-old": _instance("mh-server-5"),
        "mh-server-0": _instance("mh-server-0"),
        "not-mh-server-6": _instance("mh-server-6"),
        "mh-server-7": _instance("mh-server-7", zone="another"),
    }
    deploy.job()
    assert json.loads((tmp_path / "servers.json").read_text())["servers"] == {"mh-server-1": "e2-highmem-8"}
    assert deploy.updated() == ["mh-server-1"]


def test_a_list_that_cannot_be_read_stops_the_deploy_before_it_changes_anything(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, fails={"list": 3})
    said = deploy.job()
    assert deploy.outcomes[LIST] == "failure" and "::error::" in said and "Run the deploy again." in said
    assert len(deploy.calls("instances list")) == 3 and not deploy.calls("terraform")
    names = [step.get("name") for step in _deploy_steps()]
    assert names.index(LIST) < names.index("work out the VM's size") < names.index("move the VM to the commit")
    again = _Deploy(tmp_path / "again", TWO, fails={"list": 2})
    assert "mh-server-1 mh-server-2" in again.job()


def test_the_added_servers_change_only_once_the_main_server_runs_the_commit(tmp_path: Path) -> None:
    """A server gets tasks only on the main server's commit, and the ask is read by the commit's own code."""
    for step in ("apply", "wait"):
        deploy = _Deploy(tmp_path / step, TWO, ask="{}")
        deploy.job(**{step: "failure"})
        assert deploy.failed and deploy.outcomes[WANTED] == deploy.outcomes[BRING] == "skipped", step
        assert not deploy.calls("terraform") and deploy.cloud.keys() == TWO.keys()
        assert all("--over" in call for call in deploy.calls("servers.sh")), "it reads no ask"


def test_an_ask_makes_and_removes_servers_and_no_key_reaches_a_log_or_a_command(tmp_path: Path) -> None:
    ask = {"mh-server-2": "e2-highmem-16", "mh-server-3": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask))
    said = deploy.job()
    assert len(deploy.calls("servers.sh", "ssh mh-vm")) == 4, "the ask once, the keys, what there is, and its end"
    kept = {"mh-server-2": "e2-standard-8", "mh-server-3": "e2-highmem-8"}
    assert deploy.given(0) == {"servers": kept, "server_keys": {"mh-server-3": KEYS["mh-server-3"]}}, (
        "one that is there keeps its machine type, since another would stop its task sandboxes"
    )
    assert deploy.cloud.keys() == deploy.state.keys() == kept.keys() and not deploy.failed
    assert deploy.updated() == ["mh-server-2"], "a new one boots by itself"
    assert deploy.given(1) == {"servers": kept}
    key = KEYS["mh-server-3"]
    assert [line for line in said.splitlines() if key in line] == [f"::add-mask::{key}"]
    assert not deploy.calls(key)
    files = [path for path in tmp_path.rglob("*") if path.is_file() and path.parent != deploy.world]
    assert not [path for path in files if key.encode() in path.read_bytes()], (
        "no file of the job holds a key once it is used"
    )


def test_an_ask_that_leaves_no_server_removes_them_all(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, ask="{}")
    deploy.job()
    assert deploy.outcomes[BRING] == "success" and deploy.cloud == deploy.state == {}
    assert deploy.calls("servers.sh --there '{}'") and deploy.moved() and not deploy.failed


@pytest.mark.parametrize(
    ("says", "given"),
    [
        ({"ask": "", "ask_status": 1}, ""),
        ({"ask": "command not found", "ask_status": 0}, ""),
        ({"ask": '{"mh-vm": "e2-highmem-8"}'}, ""),
        ({"ask": '{"mh-server-3": "e2-highmem-8", "x": 1}'}, ""),
        ({"ask": '["mh-server-3"]'}, ""),
        ({"ask": "{}", "no_login": ["mh-vm"]}, ""),
        ({"ask": "{}"}, "e2-highmem-16"),
    ],
    ids=["failed", "words", "main server", "no machine type", "a list", "no login", "a size given by hand"],
)
def test_the_servers_stay_when_the_main_server_names_none_it_can_read(tmp_path: Path, says: dict, given: str) -> None:
    deploy = _Deploy(tmp_path, TWO, **says)
    deploy.job(given=given)
    assert json.loads((tmp_path / "servers.json").read_text()) == {"servers": TWO, "makes": [], "removes": []}
    assert deploy.cloud.keys() == TWO.keys()
    if given:
        read = [call for call in deploy.calls("servers.sh") if not re.search("--(there|over) ", call)]
        assert read == [], "so the ask keeps its tries"


def test_a_new_server_whose_key_is_not_known_is_not_made_and_the_rest_go_on(tmp_path: Path) -> None:
    ask = {**TWO, "mh-server-3": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask), keys="Traceback")
    deploy.job()
    assert deploy.given(0) == {"servers": TWO, "server_keys": {}} and deploy.updated() == list(TWO)
    assert deploy.left() == ["Server 3 was not made: the main server did not give its key. Run the deploy again."]
    assert deploy.moved() and deploy.outcomes[CHECK] == "failure"


@pytest.mark.parametrize(
    "trouble",
    [{"update": {"all": f"ok {B}", "mh-server-1": f"failed {B}: rolled back to {A}"}}, {"no_login": ["mh-server-1"]}],
)
def test_a_server_whose_update_fails_is_named_and_leaves_the_rest_of_the_deploy_going(
    tmp_path: Path, trouble: dict
) -> None:
    deploy = _Deploy(tmp_path, TWO, **trouble)
    said = deploy.job()
    (left,) = deploy.left()
    assert left.startswith(f"Server 1 does not run {B[:7]}, so it gets no new tasks.") and "deploy again." in left
    assert (deploy.world / "report-mh-server-2").read_text() == f"ok {B}"
    # The deploy fails only at its end, and a reboot of that server boots the commit it runs.
    assert deploy.moved() and deploy.outcomes[CHECK] == "failure" and f"::error::{left}" in said
    (kept,) = deploy.calls("add-metadata")
    assert " mh-server-1 " in kept and f"mh-ref={A}" in kept
    names = [step.get("name") for step in _deploy_steps()]
    assert names.index(BRING) < names.index(SMOKE) < names.index(EDGE)
    assert names.index("publish the deployed version as a release") < names.index(CHECK)
    issue = next(step for step in _deploy_steps() if step.get("name") == ISSUE)
    assert "[ -s servers.txt ]" in issue["run"] and "servers.txt; echo; }" in issue["run"]


# A server Google Cloud did not make whole, one whose making was cut off, and one the list left out by mistake.
TROUBLE = {
    "half made": "since the deploy could update it only by making it again. Press Remove beside it on Scale and cost.",
    "not in the state": "Google Cloud has it, and Terraform's state does not. Delete mh-server-1 in Google Cloud, then",
    "not in the list": "Google Cloud's list left it out, and Terraform still found it. Run",
}


@pytest.mark.parametrize("trouble", TROUBLE)
def test_a_server_the_deploy_may_not_change_is_left_as_it_was_and_named_and_the_rest_go_on(
    tmp_path: Path, trouble: str
) -> None:
    """Its replacement once stopped the edge too, on this deploy and every later one."""
    ask = {"mh-server-2": "e2-standard-8", "mh-server-3": "e2-highmem-8"}
    ask |= {} if trouble == "not in the list" else {"mh-server-1": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask))
    if trouble == "half made":
        deploy.state["mh-server-1"]["tainted"] = True
    elif trouble == "not in the state":
        del deploy.state["mh-server-1"]
    else:
        deploy.cloud["mh-server-1"]["zone"] = "another"
    held = json.dumps(deploy.state.get("mh-server-1"))
    said = deploy.job()
    (left,) = deploy.left()
    assert left.startswith("Server 1 was left as it was") and TROUBLE[trouble] in left
    assert "the deploy again." in left or trouble == "half made"
    assert "google_" not in left
    assert json.dumps(deploy.state.get("mh-server-1")) == held and "mh-server-1" in deploy.cloud
    assert deploy.updated() == ["mh-server-2"] and "mh-server-3" in deploy.cloud, "the others are updated and made"
    assert deploy.moved() and deploy.outcomes[CHECK] == "failure" and f"::error::{left}" in said
    # The edge's plan reads and changes no server, and names every other resource of the stack.
    edge = deploy.calls("terraform plan", "release.tfplan")[-1]
    assert "-target=google_cloud_run_v2_service.edge" in edge and "google_compute_instance.server" not in edge


@pytest.mark.parametrize("trouble", ["half made", "not in the state"])
def test_deleting_the_server_a_deploy_left_mends_the_next_deploy(tmp_path: Path, trouble: str) -> None:
    deploy = _Deploy(tmp_path, TWO)
    if trouble == "half made":
        deploy.state["mh-server-1"]["tainted"] = True
    else:
        del deploy.state["mh-server-1"]
    del deploy.cloud["mh-server-1"]
    deploy.job()
    assert not deploy.failed and deploy.left() == [] and deploy.updated() == ["mh-server-2"] and deploy.moved()


def test_a_server_that_cannot_be_read_leaves_the_others_and_the_edge_to_move(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, unreadable=["mh-server-1"])
    deploy.job()
    (left,) = deploy.left()
    assert left.startswith("Server 1 was left as it was, since the deploy could not plan its move")
    assert "deploy again." in left and deploy.updated() == ["mh-server-2"] and deploy.moved()


def test_a_plan_of_the_servers_that_fails_for_a_moment_is_tried_again(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, fails={"plan": 2, "state": 2})
    deploy.job()
    assert not deploy.failed and deploy.left() == [] and deploy.updated() == list(TWO)


def test_the_edges_plan_names_each_resource_of_the_stack_but_the_servers(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO, left_over=['google_firebase_hosting_version.gone["a"]'])
    deploy.job()
    edge = deploy.calls("terraform plan", "release.tfplan")[-1]
    stack = {f"{kind}.{name}" for kind, name in re.findall(r'^resource "(\S+)" "(\S+)"', _stack(), re.M)}
    assert len(stack) > 10 and "google_compute_instance.server" in stack
    named = set(re.findall(r"-target=(\S+)", edge))
    assert named == stack - {"google_compute_instance.server"} | {"google_firebase_hosting_version.gone"}, (
        "one the stack no longer holds is still removed"
    )


def _stack() -> str:
    """The release stack's files."""
    return "\n".join(path.read_text() for path in sorted(RELEASE.glob("*.tf")))


def test_a_list_wrongly_read_as_empty_changes_no_server_and_fails_the_deploy_at_its_end(tmp_path: Path) -> None:
    why = "Google Cloud listed no server that holds only task sandboxes, but Server 1 still answers. Run it again."
    deploy = _Deploy(tmp_path, TWO, refuses=why)
    for one in deploy.cloud.values():
        one["zone"] = "another"
    said = deploy.job()
    assert deploy.left() == [why] and f"::error::{why}" in said and deploy.outcomes[CHECK] == "failure"
    assert deploy.moved() and deploy.state.keys() == TWO.keys() and deploy.outcomes[BRING] == "skipped"


@pytest.mark.parametrize(
    ("says", "reads"),
    [
        ({"fails": {"plan": 5}}, "Server 1 was left as it was, since the deploy could not plan its move"),
        ({"fails": {"show": 3}}, "Server 1 was left as it was, since the deploy could not plan its move"),
        ({"fails": {"list": 0}, "refuses": "Server 9 still answers."}, "Server 9 still answers."),
        ({"keys": "", "ask": '{"mh-server-3": "e2-highmem-8"}'}, "Server 3 was not made"),
    ],
    ids=["no plan", "a plan that cannot be read", "the main server refuses the list", "no key"],
)
def test_nothing_in_the_servers_steps_stops_the_deploy_part_way(tmp_path: Path, says: dict, reads: str) -> None:
    """The main server is on the commit by then. Stopping would leave the edge and the console on the one before."""
    deploy = _Deploy(tmp_path, TWO, **says)
    deploy.job()
    assert reads in " ".join(deploy.left()) and deploy.moved() and deploy.outcomes[CHECK] == "failure"


@pytest.mark.parametrize("step", [WANTED, BRING])
def test_a_servers_step_that_dies_or_runs_out_of_time_is_named_at_the_end(
    tmp_path: Path, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _Deploy.run

    def run(self: _Deploy, one: dict, context: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], dict]:
        return real(self, {**one, "run": "exit 1"} if one["name"] == step else one, context)

    monkeypatch.setattr(_Deploy, "run", run)
    deploy = _Deploy(tmp_path, TWO)
    deploy.job()
    (left,) = deploy.left()
    assert left.endswith(f'Read the log of the step "{step}", and deploy again.')
    assert deploy.moved() and deploy.outcomes[CHECK] == "failure"
    by_name = {one.get("name"): one for one in _deploy_steps()}
    assert by_name[step]["timeout-minutes"] and by_name[step]["continue-on-error"] is True


def test_a_server_google_cloud_did_not_make_is_named_and_the_edge_does_not_name_it(tmp_path: Path) -> None:
    ask = {**TWO, "mh-server-3": "e2-highmem-8"}
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps(ask), not_made=["mh-server-3"])
    deploy.job()
    assert deploy.given(1) == {"servers": TWO} and "did not make every change" in deploy.left()[0]
    assert deploy.updated() == list(TWO) and deploy.moved() and deploy.outcomes[CHECK] == "failure"


def test_a_new_servers_first_boot_holds_up_neither_the_smoke_task_nor_the_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = json.dumps({**TWO, "mh-server-3": "e2-highmem-8"})
    waits: dict[str, float] = {}
    real = _Deploy.run

    def run(self: _Deploy, one: dict, context: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], dict]:
        clock = self.world / "clock"
        before = sum(map(float, clock.read_text().split()))
        done = real(self, one, context)
        waits[one["name"]] = sum(map(float, clock.read_text().split())) - before
        return done

    monkeypatch.setattr(_Deploy, "run", run)
    deploy = _Deploy(tmp_path / "slow", TWO, ask=ask, boots={"mh-server-3": 1500})
    deploy.job()
    assert waits[BRING] == waits[EDGE] == 0 and 1500 <= waits[CHECK] < 1800
    assert not deploy.failed and deploy.left() == []
    deploy = _Deploy(tmp_path / "never", TWO, ask=ask, boots={"mh-server-3": 9999})
    deploy.job()
    (left,) = deploy.left()
    assert left.startswith("Server 3 is new and did not start, so it gets no tasks. It reported: running.")
    assert waits[BRING] == waits[EDGE] == 0 and deploy.moved() and deploy.outcomes[CHECK] == "failure"
    # A deploy that has failed by then has its own reason, and waits for none.
    deploy = _Deploy(tmp_path / "failed", TWO, ask=ask, boots={"mh-server-3": 9999})
    deploy.job(smoke="failure", rollback="failure")
    assert waits[CHECK] == 0


def test_a_server_that_is_stopped_is_not_updated_and_fails_no_deploy(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, TWO)
    deploy.cloud["mh-server-1"]["status"] = "TERMINATED"
    said = deploy.job()
    assert "mh-server-1 is stopped, so it is not updated" in said and not deploy.failed
    assert deploy.updated() == ["mh-server-2"]


def test_each_server_goes_back_with_the_main_server_after_a_failed_smoke_task(tmp_path: Path) -> None:
    stuck = f"failed {B}: the smoke task failed, and going back to {A} failed"
    ask = {**TWO, "mh-server-3": "e2-highmem-8", "mh-server-4": "e2-highmem-8"}
    deploy = _Deploy(
        tmp_path,
        TWO,
        ask=json.dumps(ask),
        update={"all": f"ok {B}", "mh-server-2": f"failed {B}: rolled back to {A}"},
        rollback={"all": f"failed {B}: the smoke task failed; rolled back to {A}", "mh-server-4": stuck},
        boots={"mh-server-3": 600},
    )
    deploy.job(smoke="failure")
    back = deploy.calls("systemd-run", "MH_DEPLOY_MODE=rollback", f"MH_ROLLBACK_TO={A}", "MH_ROLLBACK_FOR=smoke")
    assert sorted(call.split()[3] for call in back) == ["mh-server-1", "mh-server-3", "mh-server-4"], (
        "all but the one whose own update already went back"
    )
    assert deploy.left()[-1].startswith(f"Server 4 did not go back to {A[:7]}") and len(deploy.left()) == 2
    # Each boots the commit it runs, and not the one that failed.
    assert deploy.outcomes[CHECK] == "failure" and deploy.outcomes[EDGE] == "skipped"
    named = [call.split()[4] for call in deploy.calls("add-metadata", f"mh-ref={A}")]
    assert named == ["mh-server-1", "mh-server-2", "mh-server-3"]


def test_the_servers_stay_on_the_commit_while_the_main_server_does(tmp_path: Path) -> None:
    """A server gets tasks only on the main server's commit. So none goes back when the main server could not, or when
    the deploy failed for another reason and the main server stayed."""
    deploy = _Deploy(tmp_path / "not-back", TWO)
    deploy.job(smoke="failure", rollback="failure")
    assert deploy.outcomes[BACK] == "skipped" and not deploy.updated("rollback")
    deploy = _Deploy(tmp_path / "edge", TWO, fails={"state": 3})
    deploy.job()
    assert deploy.outcomes[EDGE] == "failure" and deploy.outcomes[BACK] == "skipped"
    assert deploy.failed and not deploy.updated("rollback")


def test_a_server_is_named_for_people_as_every_page_names_it() -> None:
    """The deploy job runs nothing from src/, so its script has a copy of the rule."""
    from meta_harness.run_service.shared import CONTROL, server_said

    for google_clouds, ours in (("mh-server-12", "mh-server-12"), ("mh-vm", CONTROL)):
        script = [sys.executable, str(ROOT / "deploy" / "added_servers.py"), "said", google_clouds]
        run = subprocess.run(script, capture_output=True, text=True, check=True)
        assert run.stdout == f"{server_said(ours)}\n"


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


def test_a_press_of_remove_mends_a_server_that_could_only_be_made_again(tmp_path: Path) -> None:
    """The message names Remove, so the ask it makes must have the deploy remove that server."""
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps({"mh-server-2": "e2-standard-8"}))
    deploy.state["mh-server-1"]["tainted"] = True
    deploy.job()
    assert not deploy.failed and deploy.left() == [] and deploy.cloud.keys() == {"mh-server-2"}


def test_a_server_no_deploy_can_remove_is_named_with_what_to_do(tmp_path: Path) -> None:
    """Terraform's state does not hold it, so a press of Remove changes nothing in Google Cloud."""
    deploy = _Deploy(tmp_path, TWO, ask=json.dumps({"mh-server-2": "e2-standard-8"}))
    del deploy.state["mh-server-1"]
    deploy.job()
    (left,) = deploy.left()
    assert left.startswith(
        "Server 1 was to be removed, and Google Cloud still has it. Run the deploy again. If it stays, delete"
    )
    assert "mh-server-1" in deploy.cloud and deploy.updated() == ["mh-server-2"]
    assert deploy.moved() and deploy.outcomes[CHECK] == "failure"


@pytest.mark.parametrize(
    "fails", [{}, {"smoke": "failure"}, {"wait": "failure"}, {"apply": "failure"}, {"platform": "failure"}]
)
def test_every_deploy_says_when_it_is_over_whatever_came_of_it(tmp_path: Path, fails: dict[str, str]) -> None:
    """Scale and cost said a deploy was adding a server for hours after that deploy had failed."""
    deploy = _Deploy(tmp_path, TWO)
    deploy.job(**fails)
    (told,) = deploy.calls("servers.sh --over")
    assert "ssh mh-vm" in told and "--over 600 " in f"{told} ".replace("'", " "), "it began 600 seconds ago"
    assert deploy.calls("servers.sh")[-1] == told and deploy.outcomes[OVER] == "success"


@pytest.mark.parametrize("fails", ["checks", "signed_in"])
def test_a_deploy_that_never_signed_in_has_no_way_to_say_it_is_over(tmp_path: Path, fails: str) -> None:
    deploy = _Deploy(tmp_path, TWO)
    deploy.job(**{fails: "failure"})
    assert deploy.failed and deploy.outcomes[OVER] == "skipped" and not deploy.calls("servers.sh")
    steps = _deploy_steps()
    began = next(n for n, step in enumerate(steps) if "BEGAN=" in step.get("run", ""))
    assert began < next(n for n, step in enumerate(steps) if step.get("id") == "signed_in")


def test_a_deploy_that_cannot_say_it_is_over_tries_three_times_and_fails_for_nothing(tmp_path: Path) -> None:
    deploy = _Deploy(tmp_path, fails={"over": 3})
    said = deploy.job()
    assert len(deploy.calls("servers.sh --over")) == 3 and "::warning::Could not tell the main server" in said
    assert not deploy.failed and deploy.moved()


# The steps with no limit of their own: the checkout, the version's check, the settings, the sign-in and its tools, and
# how long a drain may last. Together they take a minute or two.
QUICK = 6
# Each way a deploy that updates the main server in place may go, by the steps that fail.
WAYS = {
    "it works": {},
    "a new server never boots": {},
    "the smoke task fails": {"smoke": "failure"},
    "the update fails": {"wait": "failure"},
    "the edge fails": {},
}


@pytest.mark.parametrize("way", WAYS)
def test_every_step_of_a_deploy_that_adds_a_server_fits_in_the_jobs_time(tmp_path: Path, way: str) -> None:
    """The limits of the steps once added up to more than the job's, so a deploy that added a server and ran long could
    be canceled before it opened its issue."""
    import yaml

    ask = json.dumps({**TWO, "mh-server-3": "e2-highmem-8"})
    never = {"mh-server-3": 9999} if way == "a new server never boots" else {}
    deploy = _Deploy(tmp_path, TWO, ask=ask, boots=never, fails={"state": 3} if way == "the edge fails" else {})
    deploy.job(**WAYS[way])
    assert deploy.failed == (way != "it works") and deploy.failed == (ISSUE in deploy.limits)
    assert "update the running VM in place" in deploy.limits and (BRING in deploy.limits) == (way != "the update fails")
    assert (BACK in deploy.limits) == (way == "the smoke task fails"), "each added server goes back too"
    job = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())["jobs"]["deploy"]["timeout-minutes"]
    assert job == 360 and restart.DEPLOY_MOST == timedelta(minutes=job), "the planner counts with the same"
    unlimited = [name for name, limit in deploy.limits.items() if not limit]
    assert len(unlimited) == 7, "a step that can run long has a limit of its own"
    assert sum(deploy.limits.values()) + QUICK <= job, deploy.limits
