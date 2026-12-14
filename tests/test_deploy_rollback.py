"""An in-place update that leaves a service unhealthy goes back to the commit it replaced.

These run deploy/vm/services.sh in bash against two real git checkouts. systemctl, curl
and the commands that install dependencies are stand-ins: systemctl records each call, and
curl answers /health for every port except the one a test marks broken. The broken service
fails only while the new commit is checked out, as a service whose new code cannot start would.
"""

import os
import re
import shutil
import subprocess
import time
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
sudo() {
  case "$*" in
    *egress-retire*)
      # The update passes when the worker started, so a proxy retired after it stays.
      [ "${8:-0}" -gt 1000000000 ] || echo "retire without the worker's start" >>"$CALLS"
      echo "retire egress" >>"$CALLS"; [ -z "${RETIRE_FAILS:-}" ] ;;
    # A release is a real worktree of the test's clone.
    *" git "* | *" touch "*) shift 3; "$@" ;;
    *poetry*) echo "gateway deps $(git -C "$GW" rev-parse HEAD)" >>"$CALLS" ;;
    *"uv sync"*) echo "deps $(git -C "$MH" rev-parse HEAD)" >>"$CALLS"; [ -z "${UV_FAILS:-}" ] ;;
    *) echo "deps $(git -C "$MH" rev-parse HEAD)" >>"$CALLS" ;;
  esac
}
trust() { echo "trust $1" >>"$CALLS"; }
distrust() { echo "distrust $1" >>"$CALLS"; }
install() { if [ "$1" = -d ]; then mkdir -p "${@: -1}"; fi; }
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
    *"{{.State.Running}}"*) echo "${PROXY_RUNNING:-true}" ;;
    *"{{.Image}}"*) cat "$RUNNING_IMAGE" ;;
    *) cat "$RUNNING_ENV" ;;
  esac
}
egress_expected() { cat "$EXPECTED"; }
# The gateway keeps its release unless a test says it changed: the swap has tests of its own, below.
gateway_changed() { [ -n "${GATEWAY_CHANGES:-}" ]; }
# What the update tells System health: the real one has a test of its own, below.
deploy_window() { echo "window $*" >>"$CALLS"; }
# The worker polls at once: worker_polls has tests of its own, below.
worker_polls() { :; }
curl() {
  local port=${2#http://127.0.0.1:}
  port=${port%%/*}
  [ "$port" != "$BROKEN_PORT" ] || { [ -z "$BROKEN_ALWAYS" ] && [ "$(git -C "$MH" rev-parse HEAD)" != "$NEW" ]; }
}
"""


def _releases(tmp_path: Path) -> str:
    """Where a test's releases and the link to the running one go."""
    return f"RELEASES={tmp_path / 'releases'} CURRENT={tmp_path / 'current'}"


def _ready_release(tmp_path: Path, commit: str) -> Path:
    """A release of COMMIT whose environment is installed."""
    release = tmp_path / "releases" / commit
    release.mkdir(parents=True)
    (release / ".mh-release-ready").touch()
    return release


def _update(
    tmp_path: Path, broken_port: str, broken_always: bool = False, releases: bool = False, extra: str = ""
) -> tuple[int, list[str], str, str, str]:
    """Runs update_services for the commit after PREVIOUS, with the ERR trap boot.sh sets. RELEASES: both commits
    have a release, and the link points at the previous one, as once the deploy has releases. EXTRA: more
    stand-ins."""
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    previous, new = _repo(mh, 2)
    _repo(gw, 1)
    if releases:
        (tmp_path / "current").symlink_to(_ready_release(tmp_path, previous))
        _ready_release(tmp_path, new)
    calls = tmp_path / "calls"
    calls.touch()
    (tmp_path / "expected").write_text(EXPECTED)
    (tmp_path / "image").write_text("sha256:new\n")
    (tmp_path / "env").write_text(PROXY_ENV)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={previous} NEW={new} CALLS={calls} BROKEN_PORT={broken_port} BROKEN_ALWAYS={"yes" if broken_always else ""}
{_releases(tmp_path)} REL={tmp_path / "releases" / new}
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
HEALTH_TRIES=2
source {SERVICES}
{STUBS}
{extra}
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
    assert calls[0] == "window started" and calls[-1] == "window ended updated", "System health knows the deploy"


def test_an_update_applies_migrations_beside_the_running_services_and_a_stop_never_waits_long():
    services = SERVICES.read_text()
    update = services[services.index("update_services() {") :]
    assert "apply_migrations" in update.split("local unit")[0] and "restart mh-migrate" not in services
    for unit in ("events", "tasks", "planner", "scheduler"):
        text = (ROOT / "deploy" / "vm" / "units" / f"mh-{unit}.service").read_text()
        assert "TimeoutStopSec=15" in text, f"mh-{unit} could hold a deploy for systemd's 90 seconds"
    cli = (ROOT / "src" / "meta_harness" / "cli.py").read_text()
    assert cli.count("uvicorn.run(") == cli.count("**SERVE") == 5


def test_every_return_in_the_update_says_its_status():
    """The rollback runs as the ERR trap. In bash 5, a bare return in a function it calls gives back the status from
    before the trap, so a healthy service reads as down. The bash 3.2 on a Mac does not, so its tests pass."""
    bare = [
        n
        for n, line in enumerate(SERVICES.read_text().splitlines(), 1)
        if re.search(r"(^|[;&|{ ])return\s*($|;|\})", line.split("#")[0])
    ]
    assert not bare, f"deploy/vm/services.sh lines {bare}: write return $? or return 0"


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
    assert calls[0] == "window started" and calls[-1] == "window ended rolled_back"


def test_a_rollback_to_a_kept_release_moves_the_link_back_and_installs_nothing(tmp_path):
    code, calls, head, previous, _new = _update(tmp_path, broken_port="8303", releases=True)

    assert code == 3
    assert head == previous, "the clone matches what runs"
    assert (tmp_path / "current").resolve() == (tmp_path / "releases" / previous).resolve()
    assert f"deps {previous}" not in calls, "the kept release has its environment"
    restarts = [c for c in calls if c.startswith("restart mh-")]
    assert restarts[3:] == [f"restart {u} {previous}" for u in ("mh-events", "mh-tasks", "mh-planner")]


def test_an_update_moves_the_link_to_its_release_after_the_migrations(tmp_path):
    code, calls, _head, _previous, new = _update(tmp_path, broken_port="none", releases=True)

    assert code == 0
    assert (tmp_path / "current").resolve() == (tmp_path / "releases" / new).resolve()
    services = SERVICES.read_text()
    update = services[services.index("update_services() {") :]
    assert update.index("apply_migrations") < update.index('use_release "$REL"') < update.index("restart mh-images")


def test_a_rollback_whose_release_cannot_be_made_stops_and_marks_nothing_ready(tmp_path):
    """Its release is gone and its environment fails to install: a rollback runs without errexit, and once
    marked a half-made release ready, which every later deploy to that commit reused."""
    code, _calls, _head, previous, _new = _update(
        tmp_path, broken_port="8303", extra="runs_from_releases() { return 0; }\nUV_FAILS=1"
    )

    assert code == 4, "a service may be down: the startup script hears so"
    assert not (tmp_path / "releases" / previous / ".mh-release-ready").exists()


def test_a_rollback_to_a_commit_from_before_releases_runs_it_from_the_clone(tmp_path):
    code, calls, _head, previous, _new = _update(tmp_path, broken_port="8303")

    assert code == 3
    assert f"deps {previous}" in calls, "the clone's environment is installed for the commit it goes back to"
    assert not os.path.lexists(tmp_path / "current"), "no link names the failed release"


def _bash(tmp_path: Path, mh: Path, body: str, previous: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
    """Runs BODY with services.sh, its stand-ins and the test's releases."""
    calls = tmp_path / "calls"
    calls.touch()
    script = f"""
set -eEuo pipefail
MH={mh} GW={mh} PREVIOUS={previous} CALLS={calls} {_releases(tmp_path)}
source {SERVICES}
{STUBS}
{body}
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run, calls.read_text().splitlines()


def test_a_release_is_a_worktree_of_the_clone_made_once_per_commit(tmp_path):
    mh = tmp_path / "mh"
    _previous, new = _repo(mh, 2)
    release = tmp_path / "releases" / new

    run, calls = _bash(tmp_path, mh, f"REL={release}; prepare_release; prepare_release")

    assert run.returncode == 0, run.stderr
    assert (release / ".git").is_file(), "a worktree, so git in it reads the clone's remote"
    assert (release / "app.py").read_text() == "version = 1\n"
    assert (release / ".mh-release-ready").is_file()
    assert calls.count(f"deps {new}") == 1, "its environment is installed once"
    assert f"trust {release}" in calls
    assert f"the release {release} is ready" in run.stdout


def test_a_release_a_failed_try_left_half_made_is_made_again(tmp_path):
    mh = tmp_path / "mh"
    _previous, new = _repo(mh, 2)
    release = tmp_path / "releases" / new
    release.mkdir(parents=True)
    (release / "left-over").write_text("x")

    run, _calls = _bash(tmp_path, mh, f"REL={release}; prepare_release")

    assert run.returncode == 0, run.stderr
    assert not (release / "left-over").exists()
    assert (release / ".mh-release-ready").is_file()


def test_a_release_whose_environment_fails_is_never_marked_ready_even_without_errexit(tmp_path):
    mh = tmp_path / "mh"
    _previous, new = _repo(mh, 2)
    release = tmp_path / "releases" / new

    run, _calls = _bash(tmp_path, mh, f"REL={release}; UV_FAILS=1; set +e; prepare_release; echo made=$?")

    assert "made=1" in run.stdout, run.stderr
    assert not (release / ".mh-release-ready").exists()


def test_the_running_commit_is_the_one_the_link_names(tmp_path):
    mh = tmp_path / "mh"
    previous, _new = _repo(mh, 2)

    before, _ = _bash(tmp_path, mh, "running_commit || echo none")
    (tmp_path / "current").symlink_to(_ready_release(tmp_path, previous))
    after, _ = _bash(tmp_path, mh, "running_commit")

    assert before.stdout.strip() == "none", "before releases, boot.sh keeps the commit the startup script names"
    assert after.stdout.strip() == previous
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert "PREVIOUS=$(running_commit) || PREVIOUS=${MH_PREVIOUS_COMMIT:-}" in boot


def test_use_release_points_the_link_at_it_and_moves_it_later(tmp_path):
    mh = tmp_path / "mh"
    previous, new = _repo(mh, 2)
    first, second = _ready_release(tmp_path, previous), _ready_release(tmp_path, new)

    run, _calls = _bash(tmp_path, mh, f"use_release {first}; use_release {second}")

    assert run.returncode == 0, run.stderr
    assert (tmp_path / "current").resolve() == second.resolve()
    assert not (tmp_path / "current.new").exists()


def test_pruning_keeps_the_running_release_and_the_one_it_replaced(tmp_path):
    mh = tmp_path / "mh"
    oldest, previous, new = _repo(mh, 3)
    for commit in (oldest, previous, new):
        _ready_release(tmp_path, commit)
    (tmp_path / "current").symlink_to(tmp_path / "releases" / new)

    run, calls = _bash(tmp_path, mh, "prune_releases", previous=previous)

    assert run.returncode == 0, run.stderr
    assert sorted(p.name for p in (tmp_path / "releases").iterdir()) == sorted([previous, new])
    assert f"distrust {tmp_path / 'releases' / oldest}" in calls


def test_pruning_with_no_previous_commit_keeps_the_newest_other_release(tmp_path):
    mh = tmp_path / "mh"
    oldest, previous, new = _repo(mh, 3)
    for age, commit in ((300, oldest), (200, previous), (100, new)):
        release = _ready_release(tmp_path, commit)
        os.utime(release, (time.time() - age, time.time() - age))
    (tmp_path / "current").symlink_to(tmp_path / "releases" / new)

    run, _calls = _bash(tmp_path, mh, "prune_releases")

    assert run.returncode == 0, run.stderr
    assert sorted(p.name for p in (tmp_path / "releases").iterdir()) == sorted([previous, new])


def test_a_rollback_that_cannot_make_the_service_healthy_says_so(tmp_path):
    code, _calls, head, previous, _new = _update(tmp_path, broken_port="8303", broken_always=True)

    assert code == 4, "4 tells the startup script a service is still down"
    assert head == previous
    assert _calls[-1] == "window ended failed"


def test_an_update_with_no_previous_commit_does_not_roll_back(tmp_path):
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    _repo(mh, 1)
    _repo(gw, 1)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS=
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


def test_one_update_runs_at_a_time_and_it_replaces_the_commit_the_link_names():
    """A deploy whose SSH timed out left its update running, and a second update removed the first one's releases.
    An update that failed before its rollback was set left the clone on a commit that never ran."""
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    assert startup.index("flock 9") < startup.index("fetch -q origin")
    assert startup.index("readlink -f /opt/meta-harness-current") < startup.index("checkout -q -f FETCH_HEAD")


EXPECTED = "image=sha256:new\nEGRESS_ALLOW=github.com:443\nCONTROL_ALLOW=mh-sandbox-*:8090\n"
PROXY_ENV = "PATH=/bin\nEGRESS_ALLOW=github.com:443\nCONTROL_ALLOW=mh-sandbox-*:8090\n"


def _egress_update(
    tmp_path: Path, touched: str, image: str = "sha256:new", env: str = PROXY_ENV, proxy_running: str = "true"
):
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
{_releases(tmp_path)} REL={tmp_path / "releases" / new}
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
PROXY_RUNNING={proxy_running}
HEALTH_TRIES=2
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
    assert any(c.startswith("restart mh-egress ") for c in calls)
    assert "retire egress" not in calls, "the update stopped at the proxy"


def test_a_rollback_leaves_a_running_proxy_as_the_update_left_it(tmp_path):
    """The previous commit's start_egress would remove a proxy that differs, under every running sandbox."""
    old = PROXY_ENV.replace("github.com:443", "github.com:443,pypi.org:443")
    code, calls, out = _egress_update(tmp_path, "samples/temporal-run-task/Makefile", env=old)

    assert code == 3
    assert len([c for c in calls if c.startswith("restart mh-egress ")]) == 1, "only the update restarted it"
    assert "the egress proxy stays as the update left it" in out


def test_a_rollback_starts_the_proxy_when_none_runs(tmp_path):
    old = PROXY_ENV.replace("github.com:443", "github.com:443,pypi.org:443")
    code, calls, out = _egress_update(tmp_path, "samples/temporal-run-task/Makefile", env=old, proxy_running="false")

    assert code == 3, out
    assert len([c for c in calls if c.startswith("restart mh-egress ")]) == 2
    assert "stays as the update left it" not in out


def test_a_proxy_running_another_image_fails_the_update_and_names_it(tmp_path):
    code, _calls, out = _egress_update(tmp_path, "", image="sha256:old")

    assert code == 3
    assert "egress proxy's image differs: expected 'sha256:new', running 'sha256:old'" in out


def test_a_proxy_replacement_waits_for_no_task_and_retires_the_old_proxy_after_the_worker(tmp_path):
    """The new proxy starts beside the old one, so the update holds back no task. It starts after the worker,
    so the worker that sees it knows how to (sandbox.py), and the retired one is removed once its connections
    end (stack.sh egress-retire)."""
    code, calls, out = _egress_update(tmp_path, "samples/temporal-run-task/Makefile")

    assert code == 0, out
    steps = [
        c.rsplit(" ", 1)[0] if c.startswith("restart") else c for c in calls if not c.startswith(("deps", "window"))
    ]
    assert steps[-3:] == ["restart mh-worker", "restart mh-egress", "retire egress"]
    assert "drain" not in (ROOT / "deploy" / "vm" / "services.sh").read_text()


def test_an_update_that_replaces_no_proxy_still_retires_one_an_earlier_update_left(tmp_path):
    code, calls, out = _egress_update(tmp_path, "")

    assert code == 0, out
    assert calls[-2:] == ["retire egress", "window ended updated"]


def test_a_retire_that_fails_leaves_the_update_healthy(tmp_path):
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    _repo(mh, 1)
    calls = tmp_path / "calls"
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} CALLS={calls} RETIRE_FAILS=yes REL={mh}
source {SERVICES}
{STUBS}
trap 'echo trapped; exit 9' ERR
retire_egress 1800000000
echo done
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    assert run.returncode == 0 and "done" in run.stdout, run.stdout + run.stderr
    assert "the next update tries again" in run.stdout


# A systemd that keeps each unit's state in a file, and an ss that lists the active gateways' listeners.
GATEWAY_STUBS = r"""
pid_of() { case "$1" in mh-gateway) echo 100 ;; mh-gateway@1) echo 101 ;; mh-gateway@2) echo 102 ;; *) echo 0 ;; esac; }
state() { cat "$UNITS_STATE/$1" 2>/dev/null || echo inactive; }
systemctl() {
  local unit=${@: -1}
  case "$1" in
    is-active) [ "$(state "$unit")" = active ] ;;
    show)
      case "$3" in
        MainPID) if [ "$(state "$unit")" = active ]; then pid_of "$unit"; else echo 0; fi ;;
        ActiveState) state "$unit" ;;
      esac ;;
    start) local env; env=$(cat "$GATEWAY_SLOTS/gateway-${unit#mh-gateway@}.env" 2>/dev/null || true)
      echo "start $unit${env:+ $env}" >>"$CALLS"
      echo active >"$UNITS_STATE/$unit" ;;
    stop) echo "$*" >>"$CALLS"; echo inactive >"$UNITS_STATE/$unit" ;;
    enable | disable) echo "$1 $unit" >>"$CALLS" ;;
  esac
}
install() { case "$1" in -d) mkdir -p "${@: -1}" ;; *) echo "install ${@: -1}" >>"$CALLS" ;; esac; }
curl() { echo "health ${2#http://127.0.0.1:}" >>"$CALLS"; }
ss() {
  local unit
  for unit in mh-gateway mh-gateway@1 mh-gateway@2; do
    if [ "$(state "$unit")" = active ] && [ "$unit" != "${NEVER_LISTENS:-}" ]; then
      echo "LISTEN 0 2048 0.0.0.0:8080 0.0.0.0:* users:((\"python\",pid=$(pid_of "$unit"),fd=6))"
    fi
  done
}
"""


def _gateway(tmp_path: Path, body: str, active: dict[str, str] | None = None, slots: dict[int, str] | None = None):
    """Runs BODY with services.sh, the stand-ins and a systemd where ACTIVE units run, and each slot's file names
    the release SLOTS gives it. Returns the run, its calls and each unit's state after it."""
    units = tmp_path / "units"
    units.mkdir()
    for unit, state in (active or {}).items():
        (units / unit).write_text(f"{state}\n")
    slot_dir = tmp_path / "slots"
    slot_dir.mkdir()
    for slot, release in (slots or {}).items():
        (slot_dir / f"gateway-{slot}.env").write_text(f"GATEWAY_RELEASE={release}\n")
    calls = tmp_path / "calls"
    calls.touch()
    script = f"""
set -eEuo pipefail
MH={tmp_path} GW={tmp_path} CALLS={calls} BROKEN_PORT=none BROKEN_ALWAYS= NEW=
UNITS_STATE={units} GATEWAY_SLOTS={slot_dir} GATEWAY_RELEASES={tmp_path / "gw-releases"} HEALTH_TRIES=2
REL={tmp_path / "rel"}
source {SERVICES}
{STUBS}
{GATEWAY_STUBS}
# The real one, in place of the stand-in the other tests use.
eval "$(sed -n '/^gateway_changed() {{/,/^}}/p' {SERVICES})"
{body}
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    states = {unit.name: unit.read_text().strip() for unit in units.iterdir()}
    return run, calls.read_text().splitlines(), states


def test_a_gateway_swap_starts_the_idle_slot_and_stops_the_serving_one_without_waiting(tmp_path):
    run, calls, states = _gateway(
        tmp_path, 'swap_gateway /r/new; echo "replaced=$GATEWAY_REPLACED"', {"mh-gateway@1": "active"}, {1: "/r/old"}
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert calls.index("start mh-gateway@2 GATEWAY_RELEASE=/r/new") < calls.index("stop --no-block mh-gateway@1")
    assert "enable mh-gateway@2" in calls and "disable mh-gateway@1" in calls
    assert states == {"mh-gateway@1": "inactive", "mh-gateway@2": "active"}
    assert "replaced=/r/old" in run.stdout
    assert "install /r/new/.mh-gateway-serve.py" in calls, "the slot runs the launcher in its own release"
    assert "health 8082/health" in calls, "the health check reads the new slot on its own port"


def test_a_swap_stops_a_slot_that_was_restarting_so_only_the_new_one_stays_enabled(tmp_path):
    """A slot between its crashes is not serving: the next update would wait on it and fail."""
    run, calls, states = _gateway(tmp_path, "swap_gateway /r/new", {"mh-gateway@2": "activating"}, {2: "/r/old"})

    assert run.returncode == 0, run.stdout + run.stderr
    assert "disable mh-gateway@2" in calls and "stop --no-block mh-gateway@2" in calls
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_the_first_swap_stops_the_gateway_from_before_slots_and_starts_once_the_port_is_free(tmp_path):
    """The old unit's socket has no SO_REUSEPORT, so a slot cannot listen beside it."""
    run, calls, states = _gateway(
        tmp_path, 'swap_gateway /r/new; echo "replaced=$GATEWAY_REPLACED"', {"mh-gateway": "active"}
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert calls.index("disable mh-gateway") < calls.index("stop --no-block mh-gateway")
    assert calls.index("stop --no-block mh-gateway") < calls.index("start mh-gateway@1 GATEWAY_RELEASE=/r/new")
    assert states["mh-gateway@1"] == "active" and "replaced=legacy" in run.stdout


def test_a_new_gateway_that_never_listens_fails_the_swap_and_the_serving_one_serves_on(tmp_path):
    run, calls, states = _gateway(
        tmp_path,
        "NEVER_LISTENS=mh-gateway@2\nswap_gateway /r/new || echo failed\nrollback_gateway && echo back",
        {"mh-gateway@1": "active"},
        {1: "/r/old"},
    )

    assert "failed" in run.stdout and "back" in run.stdout, run.stdout + run.stderr
    assert "did not listen on port 8080" in run.stdout
    assert not any(c.startswith("stop --no-block mh-gateway@1") for c in calls)
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_a_rollback_after_a_swap_puts_the_replaced_release_back_beside_the_new_one(tmp_path):
    old = tmp_path / "gw-releases" / "old"
    old.mkdir(parents=True)
    (old / ".mh-release-ready").touch()
    run, calls, states = _gateway(
        tmp_path, "swap_gateway /r/new\nrollback_gateway && echo back", {"mh-gateway@1": "active"}, {1: str(old)}
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert "stop --no-block mh-gateway@2" in calls
    assert f"start mh-gateway@1 GATEWAY_RELEASE={old}" in calls
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_a_rollback_of_the_first_swap_starts_the_gateway_from_before_slots_again(tmp_path):
    run, calls, states = _gateway(
        tmp_path, "swap_gateway /r/new\nrollback_gateway && echo back", {"mh-gateway": "active"}
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert calls.index("stop --no-block mh-gateway@1") < calls.index("start mh-gateway")
    assert states["mh-gateway"] == "active" and states["mh-gateway@1"] == "inactive"


def test_a_rollback_of_the_first_swap_runs_the_old_gateway_at_the_commit_it_ran(tmp_path):
    """The clone moved to the new gateway commit for the release; the old unit runs from the clone."""
    gw = tmp_path / "gw"
    gw.mkdir()
    git = ["git", "-C", str(gw), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    for message in ("before", "after"):
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], check=True)
    before = subprocess.run([*git[:3], "rev-parse", "HEAD~1"], capture_output=True, text=True).stdout.strip()

    run, calls, _states = _gateway(
        tmp_path,
        f"GW={gw} GW_BEFORE={before}\nswap_gateway /r/new\nrollback_gateway && echo back",
        {"mh-gateway": "active"},
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert calls.index(f"gateway deps {before}") < calls.index("start mh-gateway")


def test_a_rollback_puts_the_gateway_back_after_the_other_services():
    """Putting it back can wait minutes for its running calls, and the other services need none of it."""
    body = SERVICES.read_text().split("\nrollback() {", 1)[1].split("\n}\n", 1)[0]

    assert body.index('for unit in ${RESTARTED[@]+"${RESTARTED[@]}"}') < body.index("rollback_gateway")


@pytest.mark.parametrize(
    ("serving", "changed", "swaps"), [("/r/a", "", False), ("/r/b", "", True), ("/r/a", "yes", True)]
)
def test_the_gateway_is_swapped_when_its_release_its_unit_or_its_launcher_changed(tmp_path, serving, changed, swaps):
    run, _calls, _states = _gateway(
        tmp_path,
        f"GW_REL=/r/a\nchanged() {{ [ -n '{changed}' ]; }}\nif gateway_changed; then echo swap; else echo keep; fi",
        {"mh-gateway@1": "active"},
        {1: serving},
    )

    assert run.stdout.strip().endswith("swap" if swaps else "keep"), run.stdout + run.stderr


def test_pruning_keeps_the_release_of_each_slot(tmp_path):
    releases = tmp_path / "gw-releases"
    for name in ("a", "b", "c"):
        (releases / name).mkdir(parents=True)
    run, _calls, _states = _gateway(
        tmp_path, "prune_gateway_releases", {}, {1: str(releases / "a"), 2: str(releases / "b")}
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert sorted(path.name for path in releases.iterdir()) == ["a", "b"]


def _polls(tmp_path: Path, pollers: str) -> subprocess.CompletedProcess:
    """Runs worker_polls with a worker whose MainPID is 4242 and a Temporal that lists POLLERS."""
    script = f"""
set -eEuo pipefail
HEALTH_TRIES=2
source {SERVICES}
log() {{ echo "[boot] $*"; }}
sleep() {{ :; }}
systemctl() {{ echo 4242; }}
temporal() {{ echo '{pollers}'; }}
worker_polls && echo polls
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


def test_the_worker_is_healthy_once_temporal_lists_its_process_among_the_pollers(tmp_path):
    run = _polls(tmp_path, '{"pollers": [{"identity": "4242@mh-vm", "taskQueueType": "workflow"}]}')

    assert "polls" in run.stdout, run.stdout + run.stderr


def test_a_worker_that_never_polls_fails_its_health_check(tmp_path):
    """One that crash-loops is active between its crashes; the old worker's identity is still listed a while."""
    run = _polls(tmp_path, '{"pollers": [{"identity": "1717@mh-vm"}]}')

    assert run.returncode != 0 and "did not poll its task queue run-task" in run.stdout


def test_the_worker_check_names_the_queue_the_worker_polls():
    from meta_harness.run_service.shared import TASK_QUEUE

    assert f"WORKER_QUEUE={TASK_QUEUE}\n" in SERVICES.read_text()


def _window(tmp_path: Path, body: str, fails: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
    """Runs BODY with the real deploy_window and an mh that refuses the states FAILS names. Returns the run and
    each command it gave mh."""
    script = f"""
set -eEuo pipefail
trap 'echo trapped' ERR
MH={ROOT} REL={tmp_path}
source {SERVICES}
log() {{ echo "[boot] $*"; }}
sudo() {{ echo "$*" >>{tmp_path / "said"}; case "$*" in *"window {fails or "none"} "*) return 1 ;; esac; }}
eval "$(sed -n '/^DEPLOY_ID=$/p; /^deploy_window() {{/,/^}}/p' {SERVICES})"
{body}
echo "went on"
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    said = tmp_path / "said"
    return run, said.read_text().splitlines() if said.exists() else []


def _id(line: str) -> str:
    return line.split(" --id ")[1].split()[0]


def test_an_updates_start_and_end_carry_one_id(tmp_path):
    run, said = _window(tmp_path, "deploy_window started\ndeploy_window ended rolled_back")

    assert "went on" in run.stdout and "trapped" not in run.stdout, run.stdout + run.stderr
    assert len(said) == 2 and _id(said[0]) == _id(said[1])
    assert f"cd {tmp_path} && .venv/bin/mh deploy window started --id " in said[0]
    assert "--outcome 'rolled_back'" in said[1]


def test_telling_system_health_of_the_update_never_fails_it(tmp_path):
    """The event service may be down, or the release from before this one has no `mh deploy window`. An end whose
    start was never sent is not sent: it would close nothing."""
    run, said = _window(tmp_path, "deploy_window started\ndeploy_window ended rolled_back", fails="started")

    assert "went on" in run.stdout and "trapped" not in run.stdout, run.stdout + run.stderr
    assert "System health was not told the update started" in run.stdout
    assert len(said) == 1


def test_an_end_with_no_start_sends_nothing(tmp_path):
    """A rollback from before its update started, or after its end, closes no window."""
    run, said = _window(tmp_path, "deploy_window ended rolled_back\ndeploy_window started\ndeploy_window ended updated\n"
                        "deploy_window ended failed")  # fmt: skip

    assert "went on" in run.stdout, run.stdout + run.stderr
    assert [line.split(" --id ")[0].rsplit(" ", 1)[-1] for line in said] == ["started", "ended"]


def test_a_boot_tells_system_health_its_window(tmp_path):
    """Every service starts at once at a boot, so its window starts when the boot began."""
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()

    started = boot.index('deploy_window started "" "$STARTED_AT"')
    assert boot.index("STARTED_AT=$(date") < boot.index("MODE=${MH_DEPLOY_MODE:-boot}")
    assert boot.index("systemctl restart mh-events mh-tasks") < started < boot.index("deploy_window ended booted")


GATEWAY_REPO = "ghcr.io/davecthomas/ai-api-unified-http"
IMAGE = f"{GATEWAY_REPO}:2.3.0@sha256:{'a' * 64}"
OLD_IMAGE = f"{GATEWAY_REPO}:2.2.0@sha256:{'b' * 64}"

# A docker whose slot containers hold the gateway's socket under a process of their own, 90 plus the slot, never
# under the unit's own process (the docker client); a slot on a directory release listens under its unit's process.
# mh-svc's uid and gid are 990.
IMAGE_STUBS = r"""
id() { echo 990; }
docker() {
  case "$1 $2" in
    "top mh-gateway-"*) [ "$(state "mh-gateway@${2#mh-gateway-}")" = active ] && printf 'PID\n9%s\n' "${2#mh-gateway-}" ;;
    "image inspect") [ -z "${IMAGE_GONE:-}" ] || return 1
      case "${@: -1}" in *aaaa*) echo sha256:serving ;; *bbbb*) echo sha256:replaced ;; esac ;;
    "image ls") printf '%s\n' "${IMAGES:-}" ;;
    "image rm") echo "docker image rm $3" >>"$CALLS"; [ "$3" != "${REFUSED:-}" ] ;;
    *) return 0 ;;
  esac
}
ss() {
  local slot pid
  for slot in 1 2; do
    if [ "$(state "mh-gateway@$slot")" = active ] && [ "mh-gateway@$slot" != "${NEVER_LISTENS:-}" ]; then
      if gateway_image "$(gateway_slot_release "$slot")"; then pid=9$slot; else pid=$(pid_of "mh-gateway@$slot"); fi
      echo "LISTEN 0 2048 0.0.0.0:8080 0.0.0.0:* users:((\"python\",pid=$pid,fd=6))"
    fi
  done
}
"""


def test_a_swap_to_an_image_runs_it_as_mh_svc_with_the_slots_own_launcher(tmp_path):
    run, calls, states = _gateway(
        tmp_path,
        f'{IMAGE_STUBS}\nswap_gateway {IMAGE}; echo "replaced=$GATEWAY_REPLACED"',
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert run.returncode == 0, run.stdout + run.stderr
    started = calls.index(f"start mh-gateway@2 GATEWAY_RELEASE={IMAGE}")
    assert calls[started + 1] == "GATEWAY_USER=990:990", "the container runs as mh-svc, by number"
    assert started < calls.index("stop --no-block mh-gateway@1")
    assert f"install {tmp_path / 'slots' / 'gateway-2-serve.py'}" in calls, "the launcher is the slot's own copy"
    assert states == {"mh-gateway@1": "inactive", "mh-gateway@2": "active"}
    assert f"replaced={OLD_IMAGE}" in run.stdout


def test_a_slot_that_runs_an_image_listens_from_its_container_or_the_swap_fails(tmp_path):
    """The unit's own process is the docker client: the socket is held inside the container."""
    run, calls, states = _gateway(
        tmp_path,
        f"{IMAGE_STUBS}\nNEVER_LISTENS=mh-gateway@2\nswap_gateway {IMAGE} || echo failed",
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert "failed" in run.stdout and "did not listen on port 8080" in run.stdout, run.stdout + run.stderr
    assert not any(c.startswith("stop --no-block mh-gateway@1") for c in calls)
    assert states["mh-gateway@1"] == "active"


def test_a_rollback_after_a_swap_puts_the_replaced_image_back(tmp_path):
    run, calls, states = _gateway(
        tmp_path,
        f"{IMAGE_STUBS}\nswap_gateway {IMAGE}\nrollback_gateway && echo back",
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert f"start mh-gateway@1 GATEWAY_RELEASE={OLD_IMAGE}" in calls
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_a_rollback_whose_image_is_gone_leaves_the_new_one_serving(tmp_path):
    run, _calls, states = _gateway(
        tmp_path,
        f"{IMAGE_STUBS}\nswap_gateway {IMAGE}\nIMAGE_GONE=yes\nrollback_gateway || echo stays",
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert "stays" in run.stdout and "is gone" in run.stdout, run.stdout + run.stderr
    assert states == {"mh-gateway@1": "inactive", "mh-gateway@2": "active"}


def test_the_first_swap_to_an_image_can_roll_back_to_the_release_built_from_a_clone(tmp_path):
    """The update that moves to images replaces a directory release, which its rollback starts again."""
    old = tmp_path / "gw-releases" / "old"
    old.mkdir(parents=True)
    (old / ".mh-release-ready").touch()
    run, calls, states = _gateway(
        tmp_path,
        f"{IMAGE_STUBS}\nswap_gateway {IMAGE}\nrollback_gateway && echo back",
        {"mh-gateway@1": "active"},
        {1: str(old)},
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert f"start mh-gateway@1 GATEWAY_RELEASE={old}" in calls
    assert f"install {old}/.mh-gateway-serve.py" in calls
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_pruning_removes_only_the_gateway_images_neither_slot_names(tmp_path):
    """By image ID: a slot names the release's index digest, and Docker may list the image by its platform digest."""
    images = "\n".join(["sha256:serving", "sha256:replaced", "sha256:old", "sha256:older"])
    run, calls, _states = _gateway(
        tmp_path,
        f"{IMAGE_STUBS}\nIMAGES='{images}' REFUSED=sha256:old\nprune_gateway_releases",
        {},
        {1: IMAGE, 2: OLD_IMAGE},
    )

    assert run.returncode == 0, run.stdout + run.stderr
    removed = [c for c in calls if c.startswith("docker image rm")]
    assert removed == ["docker image rm sha256:old", "docker image rm sha256:older"], "a refusal stops nothing"
    assert "could not remove the gateway image sha256:old" in run.stdout


def test_pruning_removes_no_image_when_one_a_slot_names_cannot_be_read(tmp_path):
    run, calls, _states = _gateway(
        tmp_path,
        f"{IMAGE_STUBS}\nIMAGES='sha256:serving' IMAGE_GONE=yes\nprune_gateway_releases",
        {},
        {1: IMAGE},
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert not [c for c in calls if c.startswith("docker image rm")]
