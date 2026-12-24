"""Servers that hold only task sandboxes, in a deploy: how one boots, and how a deploy makes, updates and removes them.

These run the real scripts and workflow steps in bash. Google Cloud, SSH, Terraform and systemd are stand-ins, which
record each call.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_deploy import B, ROOT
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
