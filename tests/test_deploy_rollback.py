"""An in-place update that leaves a service unhealthy goes back to the commit it replaced.

These run deploy/vm/services.sh in bash against two real git checkouts. systemctl, curl
and the commands that install dependencies are stand-ins: systemctl records each call, and
curl answers /health for every port except the one a test marks broken. The broken service
fails only while the new commit is checked out, as a service whose new code cannot start would.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ROOT / "deploy" / "vm" / "services.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo(path: Path, commits: int, touched: str = "") -> list[str]:
    """A repo of COMMITS commits; TOUCHED, a file path, also changes in each commit after the first."""
    path.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=path)
    shas = []
    for n in range(commits):
        (path / "app.py").write_text(f"version = {n}\n")
        if touched and n:
            (path / touched).parent.mkdir(parents=True, exist_ok=True)
            (path / touched).write_text(f"{n}\n")
        _git("add", ".", cwd=path)
        _git("commit", "--quiet", "-m", f"commit {n}", cwd=path)
        shas.append(_git("rev-parse", "HEAD", cwd=path))
    return shas


# The stand-ins. A bash function takes precedence over a command of the same name.
STUBS = r"""
log() { echo "[boot] $*"; }
sleep() { :; }
sudo() { echo "deps $(git -C "$MH" rev-parse HEAD)" >>"$CALLS"; }
install() { :; }
chown() { :; }
systemctl() {
  case "$1" in
    is-active) return 0 ;;
    restart) echo "restart $2 $(git -C "$MH" rev-parse HEAD)" >>"$CALLS" ;;
  esac
  return 0
}
# The proxy the update leaves running: its image and environment come from files a test writes.
docker() {
  case "$*" in
    *"{{.Image}}"*) cat "$RUNNING_IMAGE" ;;
    *) cat "$RUNNING_ENV" ;;
  esac
}
egress_expected() { cat "$EXPECTED"; }
curl() {
  local port=${2#http://127.0.0.1:}
  port=${port%%/*}
  [ "$port" != "$BROKEN_PORT" ] || { [ -z "$BROKEN_ALWAYS" ] && [ "$(git -C "$MH" rev-parse HEAD)" != "$NEW" ]; }
}
"""


def _update(tmp_path: Path, broken_port: str, broken_always: bool = False) -> tuple[int, list[str], str, str, str]:
    """Runs update_services for the commit after PREVIOUS, with the ERR trap boot.sh sets."""
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    previous, new = _repo(mh, 2)
    _repo(gw, 1)
    calls = tmp_path / "calls"
    calls.touch()
    (tmp_path / "expected").write_text(EXPECTED)
    (tmp_path / "image").write_text("sha256:new\n")
    (tmp_path / "env").write_text(PROXY_ENV)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={previous} NEW={new} CALLS={calls} BROKEN_PORT={broken_port} BROKEN_ALWAYS={"yes" if broken_always else ""}
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
GW_PREVIOUS=$(git -C "$GW" rev-parse HEAD)
HEALTH_TRIES=2
DRAIN=true
source {SERVICES}
{STUBS}
trap rollback ERR
update_services
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run.returncode, calls.read_text().splitlines(), _git("rev-parse", "HEAD", cwd=mh), previous, new


def test_a_healthy_update_restarts_each_service_once_on_the_new_commit(tmp_path):
    code, calls, head, _previous, new = _update(tmp_path, broken_port="none")

    assert code == 0
    assert head == new
    restarts = [c for c in calls if c.startswith("restart mh-")]
    assert restarts == [
        f"restart {u} {new}" for u in ("mh-events", "mh-tasks", "mh-planner", "mh-scheduler", "mh-worker")
    ], "and never mh-migrate: restarting it stops every service that requires it, all at once"


def test_an_update_applies_migrations_beside_the_running_services_and_a_stop_never_waits_long():
    services = SERVICES.read_text()
    update = services[services.index("update_services() {") :]
    assert "apply_migrations" in update.split("local unit")[0] and "restart mh-migrate" not in services
    for unit in ("events", "tasks", "planner", "scheduler"):
        text = (ROOT / "deploy" / "vm" / "units" / f"mh-{unit}.service").read_text()
        assert "TimeoutStopSec=15" in text, f"mh-{unit} could hold a deploy for systemd's 90 seconds"
    cli = (ROOT / "src" / "meta_harness" / "cli.py").read_text()
    assert cli.count("uvicorn.run(") == cli.count("**SERVE") == 5


def test_a_service_that_fails_its_health_check_rolls_the_update_back(tmp_path):
    code, calls, head, previous, new = _update(tmp_path, broken_port="8303")

    assert code == 3, "3 tells the startup script the previous commit is back and healthy"
    assert head == previous
    restarts = [c for c in calls if c.startswith("restart mh-") and "migrate" not in c]
    # The update stopped at the planner: the scheduler and worker never ran the new commit.
    assert restarts[:3] == [f"restart {u} {new}" for u in ("mh-events", "mh-tasks", "mh-planner")]
    # The rollback restarted those three, in order, on the previous commit, after reinstalling its dependencies.
    assert restarts[3:] == [f"restart {u} {previous}" for u in ("mh-events", "mh-tasks", "mh-planner")]
    assert f"deps {previous}" in calls
    assert not any("mh-scheduler" in c or "mh-worker" in c for c in calls)


def test_a_rollback_that_cannot_make_the_service_healthy_says_so(tmp_path):
    code, _calls, head, previous, _new = _update(tmp_path, broken_port="8303", broken_always=True)

    assert code == 4, "4 tells the startup script a service is still down"
    assert head == previous


def test_an_update_with_no_previous_commit_does_not_roll_back(tmp_path):
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    _repo(mh, 1)
    _repo(gw, 1)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS= GW_PREVIOUS=
source {SERVICES}
log() {{ echo "[boot] $*"; }}
trap rollback ERR
false
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    assert run.returncode == 4
    assert "no previous commit" in run.stdout


def test_boot_sets_the_rollback_trap_for_an_update_only():
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert "set -eEuo pipefail" in boot, "-E carries the ERR trap into functions"
    assert '[ "$MODE" = boot ] || trap rollback ERR' in boot
    assert boot.index("trap rollback ERR") < boot.index('log "code at $REF')
    assert "update_services" in boot
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    assert 'report "failed $REF: rolled back to $MH_PREVIOUS_COMMIT"' in startup


EXPECTED = "image=sha256:new\nEGRESS_ALLOW=github.com:443\nCONTROL_ALLOW=mh-sandbox-*:8090\n"
PROXY_ENV = "PATH=/bin\nEGRESS_ALLOW=github.com:443\nCONTROL_ALLOW=mh-sandbox-*:8090\n"


def _egress_update(tmp_path: Path, touched: str, image: str = "sha256:new", env: str = PROXY_ENV):
    """Runs update_services for a commit that changes TOUCHED; returns the exit code, the calls and the log."""
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    previous, new = _repo(mh, 2, touched)
    _repo(gw, 1)
    calls = tmp_path / "calls"
    calls.touch()
    (tmp_path / "expected").write_text(EXPECTED)
    (tmp_path / "image").write_text(image + "\n")
    (tmp_path / "env").write_text(env)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={previous} NEW={new} CALLS={calls} BROKEN_PORT=none BROKEN_ALWAYS=
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
GW_PREVIOUS=$(git -C "$GW" rev-parse HEAD)
HEALTH_TRIES=2
DRAIN=true
source {SERVICES}
{STUBS}
trap rollback ERR
update_services
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run.returncode, calls.read_text().splitlines(), run.stdout


@pytest.mark.parametrize(
    "touched",
    [
        "samples/temporal-run-task/Makefile",
        "samples/temporal-run-task/egress-proxy/proxy.py",
        "deploy/vm/units/mh-egress.service",
    ],
)
def test_an_update_that_changes_the_allowlist_proxy_code_or_unit_restarts_the_proxy(tmp_path, touched):
    code, calls, out = _egress_update(tmp_path, touched)

    assert code == 0, out
    assert any(c.startswith("restart mh-egress ") for c in calls)
    assert "runs the expected image and allowlists" in out


def test_an_update_that_changes_none_of_them_leaves_the_proxy_running(tmp_path):
    code, calls, out = _egress_update(tmp_path, "")

    assert code == 0, out
    assert not any("mh-egress" in c for c in calls)
    assert "runs the expected image and allowlists" in out


def test_a_proxy_running_another_allowlist_fails_the_update_and_names_it(tmp_path):
    old = PROXY_ENV.replace("github.com:443", "github.com:443,pypi.org:443")
    code, calls, out = _egress_update(tmp_path, "samples/temporal-run-task/Makefile", env=old)

    assert code == 3, "the update rolled back"
    assert (
        "egress proxy's EGRESS_ALLOW differs: expected 'github.com:443', running 'github.com:443,pypi.org:443'" in out
    )
    assert "CONTROL_ALLOW differs" not in out and "image differs" not in out
    assert not any("mh-events" in c for c in calls), "the update stopped before the control-plane services"
    assert any(c.startswith("restart mh-egress ") for c in calls)


def test_a_proxy_running_another_image_fails_the_update_and_names_it(tmp_path):
    code, _calls, out = _egress_update(tmp_path, "", image="sha256:old")

    assert code == 3
    assert "egress proxy's image differs: expected 'sha256:new', running 'sha256:old'" in out


def _drain_update(tmp_path: Path, touched: str, polls: list[str]):
    """Runs update_services with a drain.sh stand-in. POLLS are the outputs of successive `running` calls;
    the last repeats. Returns the exit code, the calls and the log."""
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    previous, new = _repo(mh, 2, touched)
    _repo(gw, 1)
    calls = tmp_path / "calls"
    calls.touch()
    for n, out in enumerate(polls):
        (tmp_path / f"poll{n}").write_text(out)
    drain = tmp_path / "drain.sh"
    drain.write_text(
        f"""#!/usr/bin/env bash
echo "drain $1" >>{calls}
if [ "$1" = running ]; then
  n=$(cat {tmp_path}/n 2>/dev/null || echo 0)
  [ -f {tmp_path}/poll$n ] || n=$(( n - 1 ))
  ! grep -q FAIL {tmp_path}/poll$n || exit 1
  cat {tmp_path}/poll$n
  echo $(( n + 1 )) >{tmp_path}/n
fi
"""
    )
    drain.chmod(0o755)
    (tmp_path / "expected").write_text(EXPECTED)
    (tmp_path / "image").write_text("sha256:new\n")
    (tmp_path / "env").write_text(PROXY_ENV)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={previous} NEW={new} CALLS={calls} BROKEN_PORT=none BROKEN_ALWAYS=
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
GW_PREVIOUS=$(git -C "$GW" rev-parse HEAD)
HEALTH_TRIES=2
DRAIN={drain} DRAIN_TRIES=4
source {SERVICES}
{STUBS}
trap rollback ERR
update_services
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run.returncode, calls.read_text().splitlines(), run.stdout


def _egress_and_drain(calls: list[str]) -> list[str]:
    return [c.split()[0] + " " + c.split()[1] for c in calls if c.startswith(("drain", "restart mh-egress"))]


def test_a_proxy_replacement_drains_waits_for_running_tasks_replaces_and_ends_the_drain(tmp_path):
    code, calls, out = _drain_update(tmp_path, "samples/temporal-run-task/Makefile", ["task-1\n", "task-1\n", ""])

    assert code == 0, out
    assert _egress_and_drain(calls) == [
        "drain on",
        "drain running",
        "drain running",
        "drain running",
        "restart mh-egress",
        "drain off",
    ]


def test_a_drain_that_times_out_names_the_running_tasks_and_replaces_the_proxy(tmp_path):
    code, calls, out = _drain_update(tmp_path, "samples/temporal-run-task/Makefile", ["task-7 running\n"])

    assert code == 0, out
    assert "task-7 running" in out
    assert _egress_and_drain(calls) == ["drain on"] + ["drain running"] * 4 + ["restart mh-egress", "drain off"]


def test_a_failed_update_ends_the_drain(tmp_path):
    code, calls, out = _drain_update(tmp_path, "samples/temporal-run-task/Makefile", ["task-1\n", "FAIL"])

    assert code == 3, out
    assert _egress_and_drain(calls) == ["drain on", "drain running", "drain running", "drain off"]


def test_an_update_that_does_not_replace_the_proxy_does_not_drain(tmp_path):
    code, calls, out = _drain_update(tmp_path, "", [""])

    assert code == 0, out
    assert not any(c.startswith("drain") for c in calls)
