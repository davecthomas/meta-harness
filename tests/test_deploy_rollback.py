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


def _repo(
    path: Path, commits: int, touched: str = "", files: tuple[str, ...] | list[str] = (), dropped: str = ""
) -> list[str]:
    """A repo of COMMITS commits; TOUCHED, a file path, also changes in each commit after the first; FILES, file
    paths, are in every commit; DROPPED, a file path, is in the first alone."""
    path.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=path)
    shas = []
    for name in (*files, *([dropped] if dropped else [])):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text("unit\n")
    for n in range(commits):
        if dropped and n:
            (path / dropped).unlink(missing_ok=True)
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
    *"uv sync"*) echo "deps $(git -C "$MH" rev-parse HEAD)" >>"$CALLS"; [ -z "${UV_FAILS:-}" ] ;;
    *) echo "deps $(git -C "$MH" rev-parse HEAD)" >>"$CALLS" ;;
  esac
}
trust() { echo "trust $1" >>"$CALLS"; }
distrust() { echo "distrust $1" >>"$CALLS"; }
install() { case "$1" in -d) mkdir -p "${@: -1}" ;; *) echo "install ${@: -1}" >>"$CALLS" ;; esac; }
chown() { :; }
id() { echo 990; }
# A systemd that keeps each unit's state in a file. A unit that starts runs the commit the clone has checked out,
# as a unit that starts from the link does; a gateway slot runs what its slot's file names.
UNITS_STATE=${UNITS_STATE:-/nonexistent}
state() { cat "$UNITS_STATE/$1" 2>/dev/null || echo inactive; }
pid_of() { local sum; sum=$(printf %s "$1" | cksum); echo $(( ${sum%% *} % 90000 + 1000 )); }
runs() {
  case "$1" in
    mh-gateway@*) cat "$GATEWAY_SLOTS/gateway-${1#mh-gateway@}.env" 2>/dev/null || true ;;
    *) git -C "$MH" rev-parse HEAD 2>/dev/null || true ;;
  esac
}
systemctl() {
  local unit=${@: -1} running
  case "$1" in
    is-active) [ "$(state "$unit")" = active ] ;;
    show)
      case "$3" in
        MainPID) if [ "$(state "$unit")" = active ]; then pid_of "$unit"; else echo 0; fi ;;
        ActiveState) state "$unit" ;;
      esac ;;
    start | restart) running=$(runs "$unit")
      echo "$1 $unit${running:+ $running}" >>"$CALLS"
      echo active >"$UNITS_STATE/$unit" ;;
    stop) echo "$*" >>"$CALLS"; echo inactive >"$UNITS_STATE/$unit" ;;
    enable | disable) echo "$1 $unit" >>"$CALLS" ;;
    is-enabled) [ "$(state "$unit")" = active ] || [[ " ${ENABLED:-} " == *" $unit "* ]] ;;
    daemon-reload) echo daemon-reload >>"$CALLS" ;;
  esac
}
# Each active unit listens on its port: a gateway slot's socket is held inside its container, under a process of
# its own, 90 plus the slot, never under the unit's own process (the docker client).
ss() {
  local file unit name port pid
  for file in "$UNITS_STATE"/*; do
    [ -f "$file" ] || continue
    unit=${file##*/} name=${unit#mh-}
    [ "$(state "$unit")" = active ] && [ "$unit" != "${NEVER_LISTENS:-}" ] || continue
    port=$(shared_port "${name%@*}")
    [ -n "$port" ] && [[ "$*" == *":$port"* ]] || continue
    case "$unit" in mh-gateway@*) pid=9${unit#mh-gateway@} ;; *) pid=$(pid_of "$unit") ;; esac
    echo "LISTEN 0 2048 0.0.0.0:$port 0.0.0.0:* users:((\"python\",pid=$pid,fd=6))"
  done
}
# The gateway's images, and the proxy the update leaves running: its image and environment come from files a test
# writes.
docker() {
  case "$*" in
    "top mh-gateway-"*) [ "$(state "mh-gateway@${2#mh-gateway-}")" = active ] && printf 'PID\n9%s\n' "${2#mh-gateway-}" ;;
    "image inspect"*) [ -z "${IMAGE_GONE:-}" ] || return 1
      case "${@: -1}" in *aaaa*) echo sha256:serving ;; *bbbb*) echo sha256:replaced ;; esac ;;
    "image ls"*) printf '%s\n' "${IMAGES:-}" ;;
    "image rm"*) echo "docker image rm $3" >>"$CALLS"; [ "$3" != "${REFUSED:-}" ] ;;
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
# /health answers on every port but those of the service BROKEN names, which fails while the new commit is
# checked out, as a service whose new code cannot start would, or always with BROKEN_ALWAYS.
curl() {
  local url=${@: -1} port slot
  port=${url#http://127.0.0.1:}
  echo "health $port" >>"$CALLS"
  port=${port%%/*}
  if [ -n "${BROKEN:-}" ]; then
    for slot in 1 2; do
      if [ "$port" = "$(shared_port "$BROKEN")" ] || [ "$port" = "$(own_port "$BROKEN" "$slot")" ]; then
        [ -z "${BROKEN_ALWAYS:-}" ] && [ "$(git -C "$MH" rev-parse HEAD)" != "$NEW" ] || return 1
      fi
    done
  fi
  echo '{"status":"ok"}'
}
"""

# The services the edge calls, and the units an update finds running: their units from before slots, or slot 1 of
# each, as a commit with slot units runs them.
SERVICES_NAMES = ("events", "tasks", "planner", "scheduler")
SLOT_UNITS = [f"deploy/vm/units/mh-{name}@.service" for name in SERVICES_NAMES]
# The template of a service only the release before had.
CHATROOM_UNIT = "deploy/vm/units/mh-chatroom@.service"


def _running(units: Path, slots: bool) -> None:
    """Marks the services, the worker and the egress proxy running, the services in slot 1 when SLOTS."""
    units.mkdir(exist_ok=True)
    for name in SERVICES_NAMES:
        (units / (f"mh-{name}@1" if slots else f"mh-{name}")).write_text("active\n")
    for unit in ("mh-worker", "mh-egress"):
        (units / unit).write_text("active\n")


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
    tmp_path: Path,
    broken: str = "",
    broken_always: bool = False,
    releases: bool = False,
    extra: str = "",
    slots: bool = False,
    chatroom: bool = False,
) -> tuple[int, list[str], str, str, str]:
    """Runs update_services for the commit after PREVIOUS, with the ERR trap boot.sh sets. BROKEN: the service whose
    health check fails on the new commit. RELEASES: both commits have a release, and the link points at the previous
    one, as once the deploy has releases. SLOTS: both commits run the services in slots, and slot 1 of each runs;
    else the previous commit ran them from their units from before slots. CHATROOM: the previous commit also ran
    Chatroom, in slot 1, and its template is installed. EXTRA: more stand-ins."""
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    previous, new = _repo(mh, 2, files=SLOT_UNITS if slots else (), dropped=CHATROOM_UNIT if chatroom else "")
    _repo(gw, 1)
    if releases:
        (tmp_path / "current").symlink_to(_ready_release(tmp_path, previous))
        _ready_release(tmp_path, new)
    _running(tmp_path / "units", slots)
    if chatroom:
        (tmp_path / "units" / "mh-chatroom@1").write_text("active\n")
        (tmp_path / "chatroom.service").touch()
    calls = tmp_path / "calls"
    calls.touch()
    (tmp_path / "expected").write_text(EXPECTED)
    (tmp_path / "image").write_text("sha256:new\n")
    (tmp_path / "env").write_text(PROXY_ENV)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={previous} NEW={new} CALLS={calls} BROKEN={broken} BROKEN_ALWAYS={"yes" if broken_always else ""}
{_releases(tmp_path)} REL={tmp_path / "releases" / new} UNITS_STATE={tmp_path / "units"}
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
HEALTH_TRIES=2 CHATROOM_UNIT={tmp_path / "chatroom.service"}
source {SERVICES}
{STUBS}
{extra}
trap rollback ERR
update_services
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run.returncode, calls.read_text().splitlines(), _git("rev-parse", "HEAD", cwd=mh), previous, new


def _starts(calls: list[str]) -> list[str]:
    """The services and the worker the update or its rollback started or restarted, each with the commit it ran."""
    ours = {f"mh-{name}" for name in (*SERVICES_NAMES, "worker")}
    return [c for c in calls if c.startswith(("start ", "restart ")) and c.split()[1].split("@")[0] in ours]


@pytest.mark.parametrize("slots", [False, True])
def test_a_healthy_update_starts_each_service_beside_its_old_copy_on_the_new_commit(tmp_path, slots):
    code, calls, head, _previous, new = _update(tmp_path, slots=slots)

    assert code == 0
    assert head == new
    slot = 2 if slots else 1
    assert _starts(calls) == [f"start mh-{name}@{slot} {new}" for name in SERVICES_NAMES] + [
        f"restart mh-worker {new}"
    ], "and never mh-migrate: restarting it stops every service that requires it, all at once"
    for name in SERVICES_NAMES:
        old = f"mh-{name}@1" if slots else f"mh-{name}"
        started, stopped = calls.index(f"start mh-{name}@{slot} {new}"), calls.index(f"stop --no-block {old}")
        if slots:
            assert started < stopped, f"{name}'s new copy serves before its old one stops"
        else:
            assert stopped < started, f"{name}'s unit from before slots holds its port alone, so it stops first"
        assert f"enable mh-{name}@{slot}" in calls and f"disable mh-{name}" in calls
    assert calls[0] == "window started" and calls[-1] == "window ended updated", "System health knows the deploy"


def _back(tmp_path: Path, broken: str = "") -> tuple[int, list[str], str, str, str]:
    """Runs the update boot.sh makes when the deploy's smoke task failed (MH_DEPLOY_MODE=rollback): from the commit
    whose smoke task failed, which the services run in slot 1, back to the one before it, as an update to that
    commit, with the ERR trap boot.sh sets. Both commits have releases and run the services in slots. BROKEN: the
    service whose health check fails on the commit it goes back to."""
    mh, gw = tmp_path / "mh", tmp_path / "gw"
    good, failed = _repo(mh, 2, files=SLOT_UNITS)
    _repo(gw, 1)
    (tmp_path / "current").symlink_to(_ready_release(tmp_path, failed))
    _ready_release(tmp_path, good)
    _git("checkout", "--quiet", good, cwd=mh)
    _running(tmp_path / "units", True)
    calls = tmp_path / "calls"
    calls.touch()
    (tmp_path / "expected").write_text(EXPECTED)
    (tmp_path / "image").write_text("sha256:new\n")
    (tmp_path / "env").write_text(PROXY_ENV)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={failed} NEW={good} CALLS={calls} BROKEN={broken} BROKEN_ALWAYS=
{_releases(tmp_path)} REL={tmp_path / "releases" / good} UNITS_STATE={tmp_path / "units"}
EXPECTED={tmp_path / "expected"} RUNNING_IMAGE={tmp_path / "image"} RUNNING_ENV={tmp_path / "env"}
HEALTH_TRIES=2
source {SERVICES}
{STUBS}
apply_migrations() {{ echo migrate >>"$CALLS"; }}
trap rollback ERR
update_services rollback
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return run.returncode, calls.read_text().splitlines(), _git("rev-parse", "HEAD", cwd=mh), good, failed


def test_a_failed_smoke_task_goes_back_to_the_commit_before_as_an_update_with_no_gap(tmp_path):
    code, calls, head, good, failed = _back(tmp_path)

    assert code == 0
    assert head == good
    assert (tmp_path / "current").resolve() == (tmp_path / "releases" / good).resolve()
    assert _starts(calls) == [f"start mh-{name}@2 {good}" for name in SERVICES_NAMES] + [f"restart mh-worker {good}"]
    for name in SERVICES_NAMES:
        assert calls.index(f"start mh-{name}@2 {good}") < calls.index(f"stop --no-block mh-{name}@1"), (
            f"{name} on the commit before serves before the one that failed stops"
        )
    assert calls[0] == "window started" and calls[-1] == "window ended rolled_back"
    assert "migrate" not in calls, "the older commit's row rules and functions never replace the newer ones"
    assert sorted(p.name for p in (tmp_path / "releases").iterdir()) == sorted([good, failed])


def test_an_update_that_is_no_rollback_applies_its_migrations(tmp_path):
    code, calls, *_ = _update(tmp_path, extra='apply_migrations() { echo migrate >>"$CALLS"; }')
    assert code == 0 and calls.count("migrate") == 1


def test_going_back_that_fails_puts_the_failed_commit_back_and_says_so(tmp_path):
    code, calls, head, _good, failed = _back(tmp_path, broken="planner")

    assert code == 3, "the startup script then reports that the VM runs the commit that failed again"
    assert head == failed
    assert (tmp_path / "current").resolve() == (tmp_path / "releases" / failed).resolve()
    assert calls[-1] == "window ended rolled_back", "the trap's rollback, back on the commit that failed"


def test_an_update_applies_migrations_beside_the_running_services_and_a_stop_never_waits_long():
    services = SERVICES.read_text()
    update = services[services.index("update_services() {") :]
    assert "apply_migrations" in update.split("swap_services")[0] and "restart mh-migrate" not in services
    for name in SERVICES_NAMES:
        text = (ROOT / "deploy" / "vm" / "units" / f"mh-{name}@.service").read_text()
        assert "TimeoutStopSec=15" in text, f"mh-{name} could hold a deploy for systemd's 90 seconds"
    cli = (ROOT / "src" / "meta_harness" / "cli.py").read_text()
    assert "uvicorn.run(" not in cli, "every service is served through _run"
    assert "handover.serve(_served(app), host, port, GRACE_SECONDS, own," in cli


def test_every_return_in_the_update_says_its_status():
    """The rollback runs as the ERR trap. In bash 5, a bare return in a function it calls gives back the status from
    before the trap, so a healthy service reads as down. The bash 3.2 on a Mac does not, so its tests pass."""
    bare = [
        n
        for n, line in enumerate(SERVICES.read_text().splitlines(), 1)
        if re.search(r"(^|[;&|{ ])return\s*($|;|\})", line.split("#")[0])
    ]
    assert not bare, f"deploy/vm/services.sh lines {bare}: write return $? or return 0"


def test_a_service_that_fails_its_health_check_rolls_the_update_back_to_its_units_from_before_slots(tmp_path):
    code, calls, head, previous, new = _update(tmp_path, broken="planner")

    assert code == 3, "3 tells the startup script the previous commit is back and healthy"
    assert head == previous
    # The update stopped at the planner: the later services never ran the new commit.
    assert _starts(calls) == [f"start mh-{name}@1 {new}" for name in ("events", "tasks", "planner")] + [
        f"start mh-{name} {previous}" for name in ("events", "tasks", "planner")
    ], "the rollback put those three back, in order, on the previous commit"
    assert f"deps {previous}" in calls
    assert not any(f"mh-{name}" in call for name in ("scheduler", "worker") for call in calls)
    assert calls[0] == "window started" and calls[-1] == "window ended rolled_back"


def test_a_rollback_to_a_commit_with_slots_starts_it_beside_the_new_one_and_a_failed_swap_keeps_the_old(tmp_path):
    code, calls, head, previous, new = _update(tmp_path, broken="planner", slots=True)

    assert code == 3, calls
    assert head == previous
    assert _starts(calls) == [f"start mh-{name}@2 {new}" for name in ("events", "tasks", "planner")] + [
        f"start mh-{name}@1 {previous}" for name in ("events", "tasks")
    ], "the planner's old copy never stopped, so it serves on, and nothing restarts it"
    assert calls.index(f"start mh-events@1 {previous}") < calls.index("stop --no-block mh-events@2")
    assert "stop --no-block mh-planner@1" not in calls and "stop --no-block mh-planner@2" in calls
    assert calls[-1] == "window ended rolled_back"


def test_a_rollback_to_a_kept_release_moves_the_link_back_and_installs_nothing(tmp_path):
    code, calls, head, previous, _new = _update(tmp_path, broken="planner", releases=True)

    assert code == 3
    assert head == previous, "the clone matches what runs"
    assert (tmp_path / "current").resolve() == (tmp_path / "releases" / previous).resolve()
    assert f"deps {previous}" not in calls, "the kept release has its environment"
    assert _starts(calls)[3:] == [f"start mh-{name} {previous}" for name in ("events", "tasks", "planner")]


def test_an_update_moves_the_link_to_its_release_after_the_migrations(tmp_path):
    code, calls, _head, _previous, new = _update(tmp_path, releases=True)

    assert code == 0
    assert (tmp_path / "current").resolve() == (tmp_path / "releases" / new).resolve()
    services = SERVICES.read_text()
    update = services[services.index("update_services() {") :]
    assert update.index("apply_migrations") < update.index('use_release "$REL"') < update.index("restart mh-images")


def test_a_rollback_whose_release_cannot_be_made_stops_and_marks_nothing_ready(tmp_path):
    """Its release is gone and its environment fails to install: a rollback runs without errexit, and once
    marked a half-made release ready, which every later deploy to that commit reused."""
    code, _calls, _head, previous, _new = _update(
        tmp_path, broken="planner", extra="runs_from_releases() { return 0; }\nUV_FAILS=1"
    )

    assert code == 4, "a service may be down: the startup script hears so"
    assert not (tmp_path / "releases" / previous / ".mh-release-ready").exists()


def test_a_rollback_to_a_commit_from_before_releases_runs_it_from_the_clone(tmp_path):
    code, calls, _head, previous, _new = _update(tmp_path, broken="planner")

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
    code, _calls, head, previous, _new = _update(tmp_path, broken="planner", broken_always=True)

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
    assert '3) echo "failed $REF: rolled back to $MH_PREVIOUS_COMMIT" ;;' in startup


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
    _running(tmp_path / "units", slots=False)
    script = f"""
set -eEuo pipefail
MH={mh} GW={gw} PREVIOUS={previous} NEW={new} CALLS={calls} BROKEN= BROKEN_ALWAYS=
{_releases(tmp_path)} REL={tmp_path / "releases" / new} UNITS_STATE={tmp_path / "units"}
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


def _slots(tmp_path: Path, body: str, active: dict[str, str] | None = None, slots: dict[int, str] | None = None):
    """Runs BODY with services.sh, the stand-ins and a systemd where ACTIVE units run, and each gateway slot's file
    names the release SLOTS gives it. Returns the run, its calls and each
    unit's state after it."""
    units = tmp_path / "units"
    units.mkdir()
    for unit, state in (active or {}).items():
        (units / unit).write_text(f"{state}\n")
    slot_dir = tmp_path / "slots"
    slot_dir.mkdir()
    for slot, release in (slots or {}).items():
        (slot_dir / f"gateway-{slot}.env").write_text(f"GATEWAY_RELEASE={release}\n")
    # The clone, with the commit's slot units: a rollback swaps back into slots when the release it goes back to
    # has them.
    for name in [*SLOT_UNITS, "deploy/vm/units/mh-gateway@.service"]:
        (tmp_path / "mh" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "mh" / name).touch()
    calls = tmp_path / "calls"
    calls.touch()
    script = f"""
set -eEuo pipefail
MH={tmp_path / "mh"} GW={tmp_path} CALLS={calls} NEW=
UNITS_STATE={units} GATEWAY_SLOTS={slot_dir} GATEWAY_RELEASES={tmp_path / "gw-releases"} HEALTH_TRIES=2
CHATROOM_UNIT={tmp_path / "chatroom.service"}
REL={tmp_path / "rel"}
source {SERVICES}
{STUBS}
# The real one, in place of the stand-in the other tests use.
eval "$(sed -n '/^gateway_changed() {{/,/^}}/p' {SERVICES})"
{body}
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    states = {unit.name: unit.read_text().strip() for unit in units.iterdir()}
    return run, calls.read_text().splitlines(), states


GATEWAY_REPO = "ghcr.io/davecthomas/ai-api-unified-http"
IMAGE = f"{GATEWAY_REPO}:2.3.0@sha256:{'a' * 64}"
OLD_IMAGE = f"{GATEWAY_REPO}:2.2.0@sha256:{'b' * 64}"


def test_a_service_swap_starts_the_idle_slot_beside_the_serving_one_and_stops_that_one_without_waiting(tmp_path):
    run, calls, states = _slots(tmp_path, "swap_slot planner", {"mh-planner@1": "active"})

    assert run.returncode == 0, run.stdout + run.stderr
    assert calls.index("start mh-planner@2") < calls.index("stop --no-block mh-planner@1")
    assert "enable mh-planner@2" in calls and "disable mh-planner@1" in calls
    assert states == {"mh-planner@1": "inactive", "mh-planner@2": "active"}
    assert "health 8323/health" in calls, "the health check reads the new slot on its own port"


@pytest.mark.parametrize("name", SERVICES_NAMES)
def test_each_service_slot_shares_its_port_and_listens_on_the_own_port_the_update_reads(tmp_path, name):
    """The unit's ports and services.sh's are written twice: a slot whose own port the update does not read never
    reads as healthy, and the update rolls back."""
    unit = (ROOT / "deploy" / "vm" / "units" / f"mh-{name}@.service").read_text()
    run, _calls, _states = _slots(tmp_path, f"shared_port {name}; own_port {name} 1; own_port {name} 2")
    shared, one, two = run.stdout.split()

    start = re.search(r"^ExecStart=(.*)$", unit, re.M).group(1)
    assert start.startswith(f"/opt/meta-harness-current/.venv/bin/mh {name} serve --host 0.0.0.0 --port {shared} ")
    own = re.search(r"--own (\S+)$", start).group(1)
    assert (own.replace("%i", "1"), own.replace("%i", "2")) == (one, two)
    assert len({shared, one, two}) == 3
    local = (ROOT / "scripts/services.sh").read_text()
    assert f'"{name} {shared} uv run mh {name} serve --port {shared}"' in local
    sample = (ROOT / "samples/temporal-run-task/stack.sh").read_text()
    assert f"{name}) port={shared} ;;" in sample
    assert shared in sample.split("for port in ")[1].split(";")[0].split()


def test_the_sample_restarts_the_same_services_in_deploy_order() -> None:
    sample = (ROOT / "samples/temporal-run-task/stack.sh").read_text()
    assert f"for service in {' '.join(SERVICES_NAMES)}; do" in sample


def test_an_update_stops_chatroom_before_any_service_changes_and_removes_its_template(tmp_path: Path) -> None:
    """The release before ran Chatroom, which calls planner routes this release has not. Its slot leaves the boot
    first: a template that goes while a slot is enabled leaves a link systemd cannot disable."""
    code, calls, _head, _previous, new = _update(tmp_path, slots=True, chatroom=True)

    assert code == 0, calls
    gone = [calls.index(c) for c in ("disable mh-chatroom@1", "stop --no-block mh-chatroom@1", "daemon-reload")]
    assert gone == sorted(gone) and gone[-1] < calls.index(f"start mh-events@2 {new}")
    assert "disable mh-chatroom@2" in calls and not any(c.startswith("start mh-chatroom") for c in calls)
    assert (tmp_path / "units" / "mh-chatroom@1").read_text().strip() == "inactive"
    assert not (tmp_path / "chatroom.service").exists()
    # A slot that crashed after the link moved would start this release, which has no such command.
    services = SERVICES.read_text()
    update = services[services.index("update_services() {") :]
    assert update.index("retire_chatroom") < update.index('use_release "$REL"')


def test_an_update_that_fails_starts_chatroom_again_from_the_release_before(tmp_path: Path) -> None:
    # The units of the commit the clone is on, as install_units copies them.
    installs = f"""
install_units() {{
  echo "install units $(git -C "$MH" rev-parse HEAD)" >>"$CALLS"
  [ ! -f "$1/{CHATROOM_UNIT}" ] || touch "$CHATROOM_UNIT"
}}
"""
    code, calls, _head, previous, _new = _update(tmp_path, "planner", slots=True, chatroom=True, extra=installs)

    assert code == 3, calls
    started = calls.index(f"start mh-chatroom@1 {previous}")
    assert calls.index("stop --no-block mh-chatroom@1") < calls.index(f"install units {previous}") < started
    assert "health 8315/health" in calls[started:] and "enable mh-chatroom@1" in calls[started:]
    assert (tmp_path / "chatroom.service").exists(), "the next update takes it away again"
    assert calls[-1] == "window ended rolled_back"


def test_an_update_that_fails_before_it_stops_chatroom_leaves_it_running(tmp_path: Path) -> None:
    code, calls, *_ = _update(tmp_path, slots=True, chatroom=True, extra="apply_migrations() { return 1; }")

    assert code == 3 and not any("chatroom" in call for call in calls), calls
    assert (tmp_path / "units" / "mh-chatroom@1").read_text().strip() == "active"


@pytest.mark.parametrize(
    ("installed", "active", "enabled", "ran"),
    [
        (False, {}, "", ""),
        (True, {"mh-chatroom@2": "active"}, "", "yes"),
        # A slot between its crashes, or one a boot has not started yet.
        (True, {}, "mh-chatroom@1", "yes"),
        # An added server gets every template and runs no service.
        (True, {}, "", ""),
    ],
)
def test_stopping_chatroom_does_nothing_where_it_never_was_and_nothing_the_second_time(
    tmp_path: Path, installed: bool, active: dict[str, str], enabled: str, ran: str
) -> None:
    template = tmp_path / "chatroom.service"
    if installed:
        template.touch()
    body = 'retire_chatroom; echo "ran=$CHATROOM_RETIRED"; echo again >>"$CALLS"; retire_chatroom'
    run, calls, states = _slots(tmp_path, f'ENABLED="{enabled}"\n{body}', active)

    assert run.returncode == 0, run.stdout + run.stderr
    assert f"ran={ran}\n" in run.stdout, "a rollback starts it again only where it ran"
    assert calls[-1] == "again", "the second time finds no template"
    assert (len(calls) > 1) is installed and not template.exists()
    assert set(states.values()) <= {"inactive"}


def test_every_boot_and_every_added_server_stops_chatroom_too() -> None:
    boot = (ROOT / "deploy/vm/boot.sh").read_text().split('if [ "$MODE" = boot ]; then')[1]
    assert boot.index("retire_chatroom ||") < boot.index("systemctl restart mh-postgres")
    server = (ROOT / "deploy/vm/boot-server.sh").read_text()
    assert "retire_chatroom" in server.split("start_server() {")[1].split("\n}\n")[0]


def test_a_swap_stops_a_slot_that_was_restarting_so_only_the_new_one_stays_enabled(tmp_path):
    """A slot between its crashes is not serving: the next update would wait on it and fail."""
    run, calls, states = _slots(tmp_path, f"swap_gateway {IMAGE}", {"mh-gateway@2": "activating"}, {2: OLD_IMAGE})

    assert run.returncode == 0, run.stdout + run.stderr
    assert "disable mh-gateway@2" in calls and "stop --no-block mh-gateway@2" in calls
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


@pytest.mark.parametrize(("name", "body"), [("planner", "swap_slot planner"), ("gateway", f"swap_gateway {IMAGE}")])
def test_the_first_swap_stops_the_unit_from_before_slots_and_starts_once_the_port_is_free(tmp_path, name, body):
    """The old unit's socket has no SO_REUSEPORT, so a slot cannot listen beside it."""
    run, calls, states = _slots(tmp_path, body, {f"mh-{name}": "active"})

    assert run.returncode == 0, run.stdout + run.stderr
    assert calls.index(f"disable mh-{name}") < calls.index(f"stop --no-block mh-{name}")
    started = next(n for n, c in enumerate(calls) if c.startswith(f"start mh-{name}@1"))
    assert calls.index(f"stop --no-block mh-{name}") < started
    assert states[f"mh-{name}@1"] == "active" and states[f"mh-{name}"] == "inactive"


def test_a_rollback_to_a_commit_from_before_slots_starts_its_unit_once_the_slots_stop(tmp_path):
    run, calls, states = _slots(
        tmp_path, f"swap_slot planner\nrollback_slot planner {tmp_path} && echo back", {"mh-planner": "active"}
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert calls.index("stop --no-block mh-planner@1") < calls.index("start mh-planner")
    assert "enable mh-planner" in calls and "health 8303/health" in calls
    assert states["mh-planner"] == "active" and states["mh-planner@1"] == "inactive"


def test_a_swap_waits_for_a_service_that_bids_to_take_its_lead_once_the_old_copy_stops(tmp_path):
    """The planner's and the scheduler's /health say whether the copy leads (passes.lead)."""
    body = """
# Runs in a subshell, $(...): it counts its asks in the calls file.
curl() {
  local url=${@: -1}
  echo "health ${url#http://127.0.0.1:}" >>"$CALLS"
  if [ "$(grep -c '^health ' "$CALLS")" -lt 3 ]; then echo '{"status":"ok","leads":false}'
  else echo '{"status":"ok","leads":true}'; fi
}
swap_slot planner && echo swapped
"""
    run, calls, states = _slots(tmp_path, body, {"mh-planner@1": "active"})

    assert "swapped" in run.stdout, run.stdout + run.stderr
    stopped = calls.index("stop --no-block mh-planner@1")
    assert calls[stopped:].count("health 8323/health") == 2, "it asks until the new copy leads, once the old one stops"
    assert states == {"mh-planner@1": "inactive", "mh-planner@2": "active"}


def test_a_new_copy_that_never_leads_fails_the_swap(tmp_path):
    body = """
curl() { local url=${@: -1}; echo "health ${url#http://127.0.0.1:}" >>"$CALLS"; echo '{"status":"ok","leads":false}'; }
LEAD_TRIES=2
swap_slot planner || echo failed
"""
    run, _calls, _states = _slots(tmp_path, body, {"mh-planner@1": "active"})

    assert "failed" in run.stdout and "mh-planner@2 did not take its service's lead" in run.stdout, run.stdout


def test_a_first_swap_that_cannot_free_the_port_is_put_back_by_the_rollback(tmp_path):
    """The unit from before slots was stopped and disabled before the swap recorded anything, so a rollback that
    said all was well left that service down."""
    body = f"""
frees=0
port_free() {{ frees=$((frees + 1)); [ "$frees" -gt 1 ]; }}
swap_slot planner || echo failed
echo "restarted=${{RESTARTED[*]}}"
rollback_slot planner {tmp_path} && echo back
"""
    run, calls, states = _slots(tmp_path, body, {"mh-planner": "active"})

    assert "failed" in run.stdout and "restarted=mh-planner@1" in run.stdout, run.stdout + run.stderr
    assert "back" in run.stdout and states["mh-planner"] == "active"
    assert calls.index("disable mh-planner") < calls.index("enable mh-planner"), "it starts at boot again"


def test_a_boot_swaps_every_service_even_when_one_fails_and_says_which(tmp_path):
    """A boot has nothing to roll back to: one service that does not start left the rest, the worker and the end of
    the drain undone."""
    body = """
swap_slot() { echo "swap $1" >>"$CALLS"; [ "$1" != tasks ]; }
swap_services keep-going || echo "failed=$?"
"""
    run, calls, _states = _slots(tmp_path, body)

    assert [c for c in calls if c.startswith("swap ")] == [f"swap {name}" for name in SERVICES_NAMES]
    assert "failed=1" in run.stdout and "tasks did not start in a slot" in run.stdout, run.stdout + run.stderr
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert "swap_services keep-going || started=1" in boot
    assert boot.index("swap_services keep-going") < boot.index('bash "$MH/deploy/vm/drain.sh" off')
    assert boot.rstrip().endswith("exit 1; }"), "the boot fails last, once everything that could start has"


def test_a_swap_to_an_image_runs_it_as_mh_svc_with_the_slots_own_launcher(tmp_path):
    run, calls, states = _slots(
        tmp_path, f'swap_gateway {IMAGE}; echo "replaced=$GATEWAY_REPLACED"', {"mh-gateway@1": "active"}, {1: OLD_IMAGE}
    )

    assert run.returncode == 0, run.stdout + run.stderr
    started = calls.index(f"start mh-gateway@2 GATEWAY_RELEASE={IMAGE}")
    assert calls[started + 1] == "GATEWAY_USER=990:990", "the container runs as mh-svc, by number"
    assert started < calls.index("stop --no-block mh-gateway@1")
    assert f"install {tmp_path / 'slots' / 'gateway-2-serve.py'}" in calls, "the launcher is the slot's own copy"
    assert "health 8082/health" in calls, "the health check reads the new slot on its own port"
    assert states == {"mh-gateway@1": "inactive", "mh-gateway@2": "active"}
    assert f"replaced={OLD_IMAGE}" in run.stdout


def test_a_gateway_slot_copies_the_launcher_of_the_release_that_runs_the_swap(tmp_path):
    """A rollback to a release from before the launcher moved into the package copies the one that release has."""
    new, old = tmp_path / "new", tmp_path / "old"
    (new / "src" / "meta_harness").mkdir(parents=True)
    (new / "src" / "meta_harness" / "handover.py").touch()
    run, _calls, _states = _slots(tmp_path, f"handover_of {new}; handover_of {old}")

    assert run.stdout.split() == [f"{new}/src/meta_harness/handover.py", f"{old}/deploy/vm/gateway_serve.py"]


def test_a_slot_that_runs_an_image_listens_from_its_container_or_the_swap_fails_and_the_old_serves_on(tmp_path):
    """The unit's own process is the docker client: the socket is held inside the container."""
    run, calls, states = _slots(
        tmp_path,
        f"NEVER_LISTENS=mh-gateway@2\nswap_gateway {IMAGE} || echo failed\nrollback_gateway {tmp_path / 'mh'} && echo back",
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert "failed" in run.stdout and "back" in run.stdout, run.stdout + run.stderr
    assert "mh-gateway@2 did not listen on port 8080" in run.stdout
    assert not any(c.startswith("stop --no-block mh-gateway@1") for c in calls)
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_a_rollback_after_a_swap_puts_the_replaced_image_back_beside_the_new_one(tmp_path):
    run, calls, states = _slots(
        tmp_path,
        f"swap_gateway {IMAGE}\nrollback_gateway {tmp_path / 'mh'} && echo back",
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert "back" in run.stdout, run.stdout + run.stderr
    assert calls.index(f"start mh-gateway@1 GATEWAY_RELEASE={OLD_IMAGE}") < calls.index("stop --no-block mh-gateway@2")
    assert states == {"mh-gateway@1": "active", "mh-gateway@2": "inactive"}


def test_a_rollback_whose_image_is_gone_leaves_the_new_one_serving(tmp_path):
    run, _calls, states = _slots(
        tmp_path,
        f"swap_gateway {IMAGE}\nIMAGE_GONE=yes\nrollback_gateway {tmp_path / 'mh'} || echo stays",
        {"mh-gateway@1": "active"},
        {1: OLD_IMAGE},
    )

    assert "stays" in run.stdout and "is gone" in run.stdout, run.stdout + run.stderr
    assert states == {"mh-gateway@1": "inactive", "mh-gateway@2": "active"}


def test_a_rollback_puts_the_gateway_back_after_the_other_services():
    """Putting it back can wait minutes for its running calls, and the other services need none of it."""
    body = SERVICES.read_text().split("\nrollback() {", 1)[1].split("\n}\n", 1)[0]

    assert body.index('rollback_slot "${unit%@*}" "$back"') < body.index('rollback_gateway "$back"')


@pytest.mark.parametrize(
    ("serving", "changed", "swaps"), [(IMAGE, "", False), (OLD_IMAGE, "", True), (IMAGE, "yes", True)]
)
def test_the_gateway_is_swapped_when_its_release_its_unit_or_its_launcher_changed(tmp_path, serving, changed, swaps):
    run, _calls, _states = _slots(
        tmp_path,
        f"GW_REL={IMAGE}\nchanged() {{ [ -n '{changed}' ]; }}\nif gateway_changed; then echo swap; else echo keep; fi",
        {"mh-gateway@1": "active"},
        {1: serving},
    )

    assert run.stdout.strip().endswith("swap" if swaps else "keep"), run.stdout + run.stderr
    assert "src/meta_harness/handover.py" in SERVICES.read_text().split("gateway_changed() {")[1].split("\n}")[0]


def test_pruning_removes_every_gateway_release_built_before_images_that_no_slot_names(tmp_path):
    releases = tmp_path / "gw-releases"
    for name in ("a", "b", "c"):
        (releases / name).mkdir(parents=True)
    run, _calls, _states = _slots(tmp_path, "prune_gateway_releases", {}, {1: str(releases / "a"), 2: IMAGE})

    assert run.returncode == 0, run.stdout + run.stderr
    assert sorted(path.name for path in releases.iterdir()) == ["a"]


def test_pruning_removes_only_the_gateway_images_neither_slot_names(tmp_path):
    """By image ID: a slot names the release's index digest, and Docker may list the image by its platform digest."""
    images = "\n".join(["sha256:serving", "sha256:replaced", "sha256:old", "sha256:older"])
    run, calls, _states = _slots(
        tmp_path, f"IMAGES='{images}' REFUSED=sha256:old\nprune_gateway_releases", {}, {1: IMAGE, 2: OLD_IMAGE}
    )

    assert run.returncode == 0, run.stdout + run.stderr
    removed = [c for c in calls if c.startswith("docker image rm")]
    assert removed == ["docker image rm sha256:old", "docker image rm sha256:older"], "a refusal stops nothing"
    assert "could not remove the gateway image sha256:old" in run.stdout


def test_pruning_removes_no_image_when_one_a_slot_names_cannot_be_read(tmp_path):
    run, calls, _states = _slots(
        tmp_path, "IMAGES='sha256:serving' IMAGE_GONE=yes\nprune_gateway_releases", {}, {1: IMAGE}
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert not [c for c in calls if c.startswith("docker image rm")]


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
    assert boot.index("swap_services") < started < boot.index("deploy_window ended booted")
