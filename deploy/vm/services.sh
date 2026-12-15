# Functions boot.sh uses to install the checked-out code and restart its services, and to roll an
# in-place update back to the commit it replaced. boot.sh sources this file; so does
# tests/test_deploy_rollback.py, with stand-ins for systemctl and curl.
#
# The caller sets MH and GW (the two clones), REL (the release of the commit MH has checked out), GW_REL (the
# gateway release of the commit GW has checked out), PREVIOUS (the commit an update replaces), GW_BEFORE (the
# commit the gateway's clone held before the update) and defines log.

# Each commit the VM runs has a release of its own: a worktree of the clone at MH, with its own virtual
# environment. The units run from CURRENT, a link to the running release. A process keeps the tree it started
# from until it restarts, so old code never reads a new commit's files. The VM keeps the running release and
# the one it replaced, which a rollback goes back to.
RELEASES=${RELEASES:-/opt/meta-harness-releases}
CURRENT=${CURRENT:-/opt/meta-harness-current}
# The file a release gets once its environment is installed in full.
READY=.mh-release-ready

# The units an update restarted, in order, so a rollback restarts the same ones.
RESTARTED=()
HEALTH_TRIES=${HEALTH_TRIES:-60}
# How long an update waits for a replaced egress proxy's sandbox connections to end (stack.sh egress-retire).
RETIRE_WAIT=${RETIRE_WAIT:-60}

# The HTTP Gateway runs from a release of its own too, in one of two slots (deploy/vm/units/mh-gateway@.service).
# An update starts the slot that is not serving, on the same port, then stops the other, which finishes its
# calls (deploy/vm/gateway_serve.py). Each slot's file names the release it runs: the gateway's image, by version
# and digest (deploy/vm/gateway.ref). A release from before images is a directory the VM built from a clone; a
# rollback may still start one.
GATEWAY_RELEASES=${GATEWAY_RELEASES:-/opt/ai-api-unified-http-releases}
GATEWAY_IMAGE_REPO=ghcr.io/davecthomas/ai-api-unified-http
GATEWAY_SLOTS=${GATEWAY_SLOTS:-/etc/meta-harness}
GATEWAY_PORT=8080
# The launcher's name in a gateway release from before images (deploy/vm/gateway_serve.py, copied there by
# swap_gateway). A slot that runs an image reads it from gateway-<slot>-serve.py beside the slot's file.
LAUNCHER=.mh-gateway-serve.py
# How long a swap waits for a slot to finish the calls of an earlier swap: its unit's TimeoutStopSec.
GATEWAY_STOP_WAIT=${GATEWAY_STOP_WAIT:-660}
# The release the serving gateway ran before this update swapped it, for a rollback: legacy when it was the
# unit from before slots, which ran from the clone.
GATEWAY_REPLACED=
# The slots of the last swap: the one that served before it, and the one it started.
GATEWAY_OLD_SLOT=
GATEWAY_NEW_SLOT=

# The port whose /health a unit answers, or nothing for a unit with no HTTP server.
port_of() {
  case "$1" in
    mh-gateway) echo 8080 ;;
    # A slot's own port, on loopback: the shared one may answer from the other slot.
    mh-gateway@*) echo "808${1#mh-gateway@}" ;;
    mh-events) echo 8301 ;;
    mh-tasks) echo 8302 ;;
    mh-planner) echo 8303 ;;
    mh-scheduler) echo 8304 ;;
    *) echo "" ;;
  esac
}

# changed PATH...: true when the meta-harness changed under PATH since the commit being replaced, or that
# commit is unknown.
changed() {
  [ -n "$PREVIOUS" ] || return 0
  ! git -C "$MH" diff --quiet "$PREVIOUS" HEAD -- "$@"
}

# healthy UNIT PORT: waits up to HEALTH_TRIES seconds for the unit to be active and, with a port, to
# answer /health. The worker has no port: it is healthy once it polls (worker_polls).
healthy() {
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    if systemctl is-active -q "$1" && { [ -z "${2:-}" ] || curl -fs "http://127.0.0.1:$2/health" >/dev/null; }; then
      [ "$1" != mh-worker ] || worker_polls
      return $?
    fi
    sleep 1
  done
  log "$1 did not come back"
  return 1
}

# The task queue the worker polls (run_service/shared.py), and the Temporal namespace it polls in.
WORKER_QUEUE=run-task
TEMPORAL_NAMESPACE=${TEMPORAL_NAMESPACE:-default}

# worker_polls: waits up to HEALTH_TRIES seconds for Temporal to list the worker's process among its task queue's
# pollers. A worker that crash-loops is active between its crashes, and never polls.
worker_polls() {
  local pid pollers
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    pid=$(systemctl show -p MainPID --value mh-worker)
    if [ "${pid:-0}" != 0 ]; then
      pollers=$(temporal task-queue describe --task-queue "$WORKER_QUEUE" --namespace "$TEMPORAL_NAMESPACE" \
        --address 127.0.0.1:7233 --output json 2>/dev/null || true)
      # The SDK's poller identity is PID@host.
      [[ "$pollers" == *"\"$pid@"* ]] && return 0
    fi
    sleep 1
  done
  log "mh-worker did not poll its task queue $WORKER_QUEUE: read journalctl -u mh-worker for why"
  return 1
}

# restart UNIT: restarts the unit and waits for it to be healthy. The unit is recorded first, so a rollback
# also restarts the one that failed.
restart() {
  RESTARTED+=("$1")
  systemctl restart "$1"
  healthy "$1" "$(port_of "$1")"
}

# release_dir COMMIT: where COMMIT's release is.
release_dir() { echo "$RELEASES/$1"; }

# ready DIR: true when DIR is a release whose environment was installed in full.
ready() { [ -f "$1/$READY" ]; }

# trust DIR: lets the services' users run git in DIR, which belongs to mh: System health reads the origin remote
# of the tree it runs from (health/settings.py). distrust DIR takes that back.
trust() {
  git config --system --get-all safe.directory 2>/dev/null | grep -qxF "$1" || git config --system --add safe.directory "$1"
}
distrust() {
  git config --system --unset-all safe.directory "^$1\$" 2>/dev/null || true
}

# prepare_release: makes REL, the release of the commit MH has checked out, once. A release a failed try left
# half made is made again; a ready one is used as it is. It fails at its first step that fails, with or without
# errexit (a rollback runs with none), and marks the release ready last. In a subshell of its own, so its files
# are readable by the services whatever umask its caller has (the secrets' 077).
prepare_release() (
  umask 022
  if ready "$REL"; then
    log "the release $REL is ready"
    exit 0
  fi
  remove_release "$REL" || exit 1
  install -d -o mh -g mh "$RELEASES" || exit 1
  sudo -u mh -H git -C "$MH" worktree add -q --detach --force "$REL" "$(git -C "$MH" rev-parse HEAD)" || exit 1
  trust "$REL" || exit 1
  # Compiled here: the services cannot write bytecode into a tree mh owns, and would compile at every start.
  sudo -u mh -H bash -c "cd $REL && /usr/local/bin/uv sync --frozen --no-dev --compile-bytecode -q" || exit 1
  sudo -u mh -H touch "$REL/$READY"
)

# running_commit: the commit whose release the units run, read from the link. Fails before releases. The clone can
# name a commit that never ran: an update that failed before its rollback was set left it checked out.
running_commit() {
  [ -L "$CURRENT" ] || return 1
  basename "$(readlink -f "$CURRENT")"
}

# remove_release DIR: takes DIR out of the clone's worktrees and off the disk.
remove_release() {
  [ -e "$1" ] || return 0
  sudo -u mh -H git -C "$MH" worktree remove --force "$1" 2>/dev/null || rm -rf "$1"
  sudo -u mh -H git -C "$MH" worktree prune 2>/dev/null || true
  distrust "$1"
}

# use_release DIR: points CURRENT at DIR in one rename, so a unit that starts from now on runs DIR's code and
# one already running keeps its own.
use_release() {
  ln -sfn "$1" "$CURRENT.new"
  python3 -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$CURRENT.new" "$CURRENT"
  log "units now start from $1"
}

# prune_releases: removes every release but the running one and the one before it: the release of PREVIOUS
# when there is one, else the newest other.
prune_releases() {
  local running previous dir
  running=$(readlink -f "$CURRENT" 2>/dev/null || true)
  previous=
  if [ -n "$PREVIOUS" ] && ready "$(release_dir "$PREVIOUS")"; then
    previous=$(readlink -f "$(release_dir "$PREVIOUS")")
  else
    for dir in $(ls -1dt "$RELEASES"/*/ 2>/dev/null || true); do
      dir=$(readlink -f "$dir")
      if [ "$dir" != "$running" ]; then
        previous=$dir
        break
      fi
    done
  fi
  for dir in "$RELEASES"/*; do
    [ -d "$dir" ] || continue
    case "$(readlink -f "$dir")" in
      "$running" | "$previous") continue ;;
    esac
    log "removing the release $dir"
    remove_release "$dir"
  done
}

# runs_from_releases: true when the commit MH has checked out runs its units from CURRENT.
runs_from_releases() {
  grep -qs "/opt/meta-harness-current" "$MH/deploy/vm/units/mh-worker.service"
}

# The Python dependencies: this commit's release, and the HTTP Gateway's release.
install_dependencies() {
  prepare_release
  prepare_gateway_release
}

# gateway_image RELEASE: true when RELEASE is the gateway's image; a release from before images is a directory.
gateway_image() { [[ "$1" == "$GATEWAY_IMAGE_REPO":* ]]; }

# gateway_ready RELEASE: true when RELEASE can start now: its image is on this machine, or its directory is ready.
gateway_ready() {
  if gateway_image "$1"; then
    docker image inspect "$1" >/dev/null 2>&1
  else
    ready "$1"
  fi
}

# prepare_gateway_release: pulls GW_REL, the gateway's image, once. It is pulled by its digest, so the VM runs the
# image the gateway's CI built and nothing is built here. A pull that fails is tried again, three times in all:
# the registry has brief outages.
prepare_gateway_release() {
  local try
  gateway_ready "$GW_REL" && return 0
  for try in 1 2 3; do
    docker pull -q "$GW_REL" >/dev/null && return 0
    log "pulling the gateway image $GW_REL failed (try $try of 3)"
    [ "$try" -lt 3 ] && sleep $((try * 10))
  done
  return 1
}

# remove_gateway_release DIR: takes DIR out of the gateway clone's worktrees and off the disk.
remove_gateway_release() {
  [ -e "$1" ] || return 0
  sudo -u mh -H git -C "$GW" worktree remove --force "$1" 2>/dev/null || rm -rf "$1"
  sudo -u mh -H git -C "$GW" worktree prune 2>/dev/null || true
}

# gateway_slot_release SLOT: the release the slot's file names, or nothing.
gateway_slot_release() {
  sed -n 's/^GATEWAY_RELEASE=//p' "$GATEWAY_SLOTS/gateway-$1.env" 2>/dev/null || true
}

# serving_gateway: the slot that serves now, or nothing.
serving_gateway() {
  local slot
  for slot in 1 2; do
    systemctl is-active -q "mh-gateway@$slot" && { echo "$slot"; return 0; }
  done
  return 0
}

# serving_gateway_release: the release the serving slot runs; legacy for the unit from before slots; or nothing.
serving_gateway_release() {
  local slot
  slot=$(serving_gateway)
  if [ -n "$slot" ]; then
    gateway_slot_release "$slot"
  elif systemctl is-active -q mh-gateway; then
    echo legacy
  fi
}

# gateway_pids UNIT: the processes that may hold the gateway's socket: every process in the slot's container when
# the slot runs an image, else the unit's own process.
gateway_pids() {
  local slot=${1#mh-gateway@}
  if [ "$1" != mh-gateway ] && gateway_image "$(gateway_slot_release "$slot")"; then
    docker top "mh-gateway-$slot" -eo pid 2>/dev/null | tail -n +2 || true
  else
    systemctl show -p MainPID --value "$1"
  fi
}

# gateway_listens UNIT: waits up to HEALTH_TRIES seconds for the unit's process to listen on the gateway's port.
gateway_listens() {
  local pid listening
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    # Read whole, not piped to grep -q: under pipefail, a grep that stops at its match fails the pipe.
    listening=$(ss -Hltnp "sport = :$GATEWAY_PORT")
    for pid in $(gateway_pids "$1"); do
      if [ "$pid" != 0 ] && [[ "$listening" == *"pid=$pid,"* ]]; then
        return 0
      fi
    done
    sleep 1
  done
  log "$1 did not listen on port $GATEWAY_PORT"
  return 1
}

# port_free: waits up to HEALTH_TRIES seconds for nothing to listen on the gateway's port.
port_free() {
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    [ -z "$(ss -Hltn "sport = :$GATEWAY_PORT")" ] && return 0
    sleep 1
  done
  log "port $GATEWAY_PORT is still held"
  return 1
}

# stopped UNIT: waits up to GATEWAY_STOP_WAIT seconds for the unit to finish stopping.
stopped() {
  local state
  for _ in $(seq 1 "$GATEWAY_STOP_WAIT"); do
    state=$(systemctl show -p ActiveState --value "$1")
    case "$state" in inactive | failed | "") return 0 ;; esac
    sleep 1
  done
  log "$1 is still $state"
  return 1
}

# swap_gateway RELEASE: starts RELEASE in the slot that is not serving, beside the serving one, then stops the
# serving one without waiting: it closes its socket at once and finishes its running calls. The new slot is healthy
# once it listens on the shared port and answers /health on its own. The unit from before
# slots holds the port alone, so it stops first, and the new slot starts once the port is free. Records what
# it replaced in GATEWAY_REPLACED, for a rollback. Fails, with or without errexit, when the new slot does not
# serve, and the serving one then keeps serving.
swap_gateway() {
  local release=$1 old new
  GATEWAY_REPLACED=$(serving_gateway_release)
  old=$(serving_gateway)
  new=$([ "$old" = 1 ] && echo 2 || echo 1)
  GATEWAY_OLD_SLOT=$old GATEWAY_NEW_SLOT=$new
  # The idle slot may be restarting after a crash: it stops. One still finishing the calls of an earlier swap
  # starts again once they end.
  case "$(systemctl show -p ActiveState --value "mh-gateway@$new")" in
    active | activating | reloading) systemctl stop --no-block "mh-gateway@$new" ;;
  esac
  stopped "mh-gateway@$new" || return 1
  # The launcher is the slot's own copy, so the slot never reads the meta-harness release it started beside, which
  # a rollback can move.
  if gateway_image "$release"; then
    # An image's files are its own: the launcher goes beside the slot's file. The container runs as mh-svc, by
    # number, since the image has no such user.
    printf 'GATEWAY_RELEASE=%s\nGATEWAY_USER=%s:%s\n' "$release" "$(id -u mh-svc)" "$(id -g mh-svc)" \
      >"$GATEWAY_SLOTS/gateway-$new.env" || return 1
    install -m 644 "$REL/deploy/vm/gateway_serve.py" "$GATEWAY_SLOTS/gateway-$new-serve.py" || return 1
  else
    echo "GATEWAY_RELEASE=$release" >"$GATEWAY_SLOTS/gateway-$new.env" || return 1
    install -o mh -g mh -m 644 "$REL/deploy/vm/gateway_serve.py" "$release/$LAUNCHER" || return 1
  fi
  if systemctl is-active -q mh-gateway; then
    log "the gateway moves to slots: the old one stops first"
    systemctl disable -q mh-gateway || true
    systemctl stop --no-block mh-gateway
    port_free || return 1
  fi
  RESTARTED+=("mh-gateway@$new")
  systemctl start "mh-gateway@$new" || return 1
  gateway_listens "mh-gateway@$new" || return 1
  healthy "mh-gateway@$new" "$(port_of "mh-gateway@$new")" || return 1
  systemctl enable -q "mh-gateway@$new"
  # The other slot stops, whether it served or was restarting after a crash, and starts at no boot.
  local other
  other=$([ "$new" = 1 ] && echo 2 || echo 1)
  systemctl disable -q "mh-gateway@$other" || true
  case "$(systemctl show -p ActiveState --value "mh-gateway@$other")" in
    active | activating | reloading) systemctl stop --no-block "mh-gateway@$other" ;;
  esac
  log "the gateway serves $release from slot $new"
}

# gateway_changed: true when the serving gateway runs another release than GW_REL, or its unit or launcher changed.
gateway_changed() {
  [ "$(serving_gateway_release)" != "$GW_REL" ] || changed deploy/vm/units/mh-gateway@.service deploy/vm/gateway_serve.py
}

# prune_gateway_releases: removes every gateway release neither slot names: directories from before images, and
# images.
prune_gateway_releases() {
  local keep dir ref id kept=" "
  keep=" $(gateway_slot_release 1) $(gateway_slot_release 2) "
  for dir in "$GATEWAY_RELEASES"/*; do
    [ -d "$dir" ] || continue
    case "$keep" in *" $dir "*) continue ;; esac
    log "removing the gateway release $dir"
    remove_gateway_release "$dir"
  done
  # Images by ID: a slot names its image by the release's index digest, and Docker may list the image by its
  # platform digest, a different hash. An image a slot names that cannot be read leaves every image in place.
  for ref in $keep; do
    gateway_image "$ref" || continue
    id=$(docker image inspect --format '{{.Id}}' "$ref" 2>/dev/null) || {
      log "could not read the gateway image $ref, so no gateway image is removed: the next update tries again"
      return 0
    }
    kept+="$id "
  done
  while read -r id; do
    [ -n "$id" ] || continue
    case "$kept" in *" $id "*) continue ;; esac
    log "removing the gateway image $id"
    # A refusal, such as for an image a container still runs, leaves it for the next update and removes the rest.
    docker image rm "$id" >/dev/null || log "could not remove the gateway image $id: the next update tries again"
  done < <(docker image ls --no-trunc --format '{{.ID}}' "$GATEWAY_IMAGE_REPO" | sort -u)
}

# install_units [DIR]: the systemd units of the release at DIR (default REL).
install_units() {
  install -m 644 "${1:-$REL}"/deploy/vm/units/*.service /etc/systemd/system/
  systemctl daemon-reload
}

# Applies this commit's schema migrations, as the mh-migrate unit does at boot, without touching the unit.
# Restarting mh-migrate would stop every service that Requires it (events, tasks, planner, scheduler) until
# it finished, all at once: the console answered nothing for as long as the slowest of them took to stop.
apply_migrations() {
  sudo -u mh -H bash -c "set -a; . /etc/meta-harness/env; set +a; cd $REL && .venv/bin/mh migrate"
}

# egress_expected: the settings the egress proxy should run with now, as stack.sh egress-settings prints them,
# with the environment and the Makefile the mh-egress unit uses.
egress_expected() {
  sudo -u mh -H bash -c "set -a; . /etc/meta-harness/env; set +a; cd $REL/samples/temporal-run-task && make -s --eval='egress-settings: ; @./stack.sh egress-settings' egress-settings UV=/usr/local/bin/uv"
}

# egress_running: the same lines for the running proxy: the ID of its image and its allowlists.
egress_running() {
  echo "image=$(docker inspect --format '{{.Image}}' mh-egress-proxy)"
  docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' mh-egress-proxy | grep -E '^(EGRESS_ALLOW|CONTROL_ALLOW)='
}

# verify_egress: fails when the running egress proxy does not run the expected image and allowlists, and logs
# each setting that differs.
verify_egress() {
  local expected running line name ok=true
  expected=$(egress_expected) || { log "could not work out the expected egress proxy settings"; return 1; }
  running=$(egress_running) || { log "the egress proxy is not running"; return 1; }
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    name=${line%%=*}
    if ! grep -qxF -- "$line" <<<"$running"; then
      log "the egress proxy's $name differs: expected '${line#*=}', running '$(grep -- "^$name=" <<<"$running" | head -n 1 | cut -d= -f2-)'"
      ok=false
    fi
  done <<<"$expected"
  [ "$ok" = true ] || return 1
  log "the egress proxy runs the expected image and allowlists"
}

# egress_runs: true when a container runs under the egress proxy's name.
egress_runs() {
  [ "$(docker inspect --format '{{.State.Running}}' mh-egress-proxy 2>/dev/null)" = true ]
}

# retire_egress WORKER_STARTED: removes the egress proxies retired before the worker last started, once their
# open connections end, waiting up to RETIRE_WAIT seconds. The worker reads the proxy's control address when it
# takes a run back, so one retired after it started may still serve that worker: a later update removes it. A
# failure leaves them for a later update and does not fail this one.
retire_egress() {
  sudo -u mh -H bash "$REL/samples/temporal-run-task/stack.sh" egress-retire "$RETIRE_WAIT" "$1" \
    || log "could not remove the replaced egress proxies: the next update tries again"
}

# An in-place update. Postgres and Temporal keep running, the migrations are applied beside the running
# services (a migration only adds, so the old code runs against the new schema), the sandbox images are
# rebuilt only when their sources changed, and a new HTTP Gateway starts beside the old one only when it changed
# (swap_gateway). The control-plane services restart one at a time, each healthy before the next, so at most one
# is down at once.
# Then a new egress proxy starts beside the old one, which keeps its open connections until they end. The update
# fails, and rolls back, when the proxy then runs another image or allowlist than expected.
update_services() {
  deploy_window started
  systemctl start mh-postgres mh-temporal
  apply_migrations
  # Units start from this commit's release from here on. Not before the migrations: a unit that crashed and
  # restarted then would run code a rollback does not restart.
  use_release "$REL"
  if changed images samples/temporal-run-task/Makefile samples/temporal-run-task/egress-proxy deploy/vm/units/mh-images.service; then
    log "the sandbox images changed: rebuilding (running sandboxes keep their images)"
    restart mh-images
  fi
  if gateway_changed; then
    swap_gateway "$GW_REL"
  fi
  local unit worker_started
  for unit in mh-events mh-tasks mh-planner mh-scheduler mh-worker; do
    restart "$unit"
  done
  worker_started=$(date +%s)
  # After the worker, so the worker that sees the replacement knows to ask again over its moment and to take
  # every proxy off a finished run's network. start_egress starts a new proxy beside one whose image or allowlist
  # differs. A proxy that differs with no change to its sources (an image rebuilt from a cleaned cache) is
  # replaced too: nothing else restarts it now that its unit only wants the images.
  if changed samples/temporal-run-task/egress-proxy samples/temporal-run-task/Makefile deploy/vm/units/mh-egress.service \
    || ! verify_egress; then
    restart mh-egress
  fi
  verify_egress
  retire_egress "$worker_started"
  prune_releases || log "could not remove the old releases: the next update tries again"
  prune_gateway_releases || log "could not remove the old gateway releases: the next update tries again"
  deploy_window ended updated
}

# The id an update's start and its end share (health/deploys.py), once its start was sent. An end goes only with it.
DEPLOY_ID=
# deploy_window STATE [OUTCOME] [SINCE]: tells System health the update started or ended (health/deploys.py), so a
# problem its restarts cause is the deploy's and never a defect. SINCE: when a start began, if before now (a boot).
# Runs the mh of the release REL names. Telling it never fails the update: a window with no end counts for the
# longest an update runs.
deploy_window() {
  local commit id
  commit=$(git -C "$MH" rev-parse HEAD)
  if [ "$1" = started ]; then
    id="$(date -u +%Y%m%dT%H%M%SZ)-${commit:0:12}"
  elif [ -n "$DEPLOY_ID" ]; then
    id=$DEPLOY_ID
    DEPLOY_ID=
  else
    return 0
  fi
  if sudo -u mh -H bash -c "set -a; . /etc/meta-harness/env; set +a; cd $REL && .venv/bin/mh deploy window $1 --id $id --commit $commit --outcome '${2:-}' --since '${3:-}'"; then
    if [ "$1" = started ]; then DEPLOY_ID=$id; fi
  else
    log "System health was not told the update $1: a problem it caused may show as a defect, which a sysadmin may dismiss"
  fi
}

# The ERR trap of an in-place update: puts the meta-harness back at the commit the update replaced, reinstalls
# its dependencies and units, and restarts every unit the update restarted, one at a time. A gateway the update
# swapped is swapped back, beside the new one, as an update swaps it.
# Migrations only add (AGENTS.md), so the previous code runs against the new schema. Exits 3 when the
# previous commit is back and healthy, 4 when the rollback could not make it healthy.
rollback() {
  # A failure inside $(...) also fires the trap there. Only the main shell rolls back: the subshell
  # exits, and its failure fires the trap again in the main shell.
  [ "$BASH_SUBSHELL" -eq 0 ] || exit 1
  trap - ERR
  set +e
  # The update may have failed while the secrets' 077 held: what the rollback writes, the services read.
  umask 022
  if [ -z "$PREVIOUS" ]; then
    log "the update failed, and there is no previous commit to roll back to"
    exit 4
  fi
  log "the update failed: rolling back to $PREVIOUS"
  git -C "$MH" checkout -q -f "$PREVIOUS"
  chown -R mh:mh "$MH"
  local back
  back=$(release_dir "$PREVIOUS")
  if ready "$back" || runs_from_releases; then
    # Its release is kept, so this only moves the link; one that is gone is made again.
    REL=$back
    if ! prepare_release; then
      log "the release of $PREVIOUS could not be made, so the units stay on $(readlink -f "$CURRENT"): deploy again to replace it"
      exit 4
    fi
    use_release "$back"
  else
    # A commit from before releases ran its units from the clone. The link names the failed release, which the
    # next update would take for the running one.
    back=$MH
    rm -f "$CURRENT"
    sudo -u mh -H bash -c "cd $MH && /usr/local/bin/uv sync --frozen --no-dev -q"
  fi
  install_units "$back"
  local unit healthy_all=true
  for unit in ${RESTARTED[@]+"${RESTARTED[@]}"}; do
    # The gateway goes back after the others (rollback_gateway): it can wait minutes for running calls, and the
    # others need none of it.
    case "$unit" in mh-gateway@*) continue ;; esac
    # A running proxy stays as the update left it: an older start_egress removes a proxy that differs, under
    # every running sandbox. The next update puts the expected one beside it. With none running, it starts one.
    if [ "$unit" = mh-egress ] && egress_runs; then
      log "the egress proxy stays as the update left it; the next update replaces it"
      continue
    fi
    systemctl restart "$unit"
    healthy "$unit" "$(port_of "$unit")" || healthy_all=false
  done
  rollback_gateway || healthy_all=false
  if [ "$healthy_all" = true ]; then
    log "rolled back to $PREVIOUS"
    deploy_window ended rolled_back
    exit 3
  fi
  log "the rollback to $PREVIOUS left a service down"
  deploy_window ended failed
  exit 4
}

# rollback_gateway: puts back the gateway an update swapped, when it swapped one. A release goes back beside the new
# one, as an update swaps it. The unit from before slots ran from the clone at GW_BEFORE, with its environment. It
# holds the port alone, and systemd starts it again only once it has finished its calls: the slot serves until then,
# then stops, and the old unit starts once the port is free.
rollback_gateway() {
  [ -n "$GATEWAY_REPLACED" ] || return 0
  if [ "$GATEWAY_REPLACED" = legacy ]; then
    log "the gateway goes back to the unit from before slots"
    stopped mh-gateway || return 1
    if [ -n "${GW_BEFORE:-}" ] && [ "$(git -C "$GW" rev-parse HEAD)" != "$GW_BEFORE" ]; then
      git -C "$GW" checkout -q -f "$GW_BEFORE" || return 1
      chown -R mh:mh "$GW"
      sudo -u mh -H bash -c "cd $GW && /usr/local/bin/poetry config virtualenvs.in-project true && /usr/local/bin/poetry install --only main -q" || return 1
    fi
    local slot
    for slot in 1 2; do
      systemctl disable -q "mh-gateway@$slot" || true
      systemctl stop --no-block "mh-gateway@$slot"
    done
    port_free || return 1
    systemctl enable -q mh-gateway || true
    systemctl start mh-gateway
    healthy mh-gateway "$GATEWAY_PORT"
    return $?
  fi
  if [ -n "$GATEWAY_OLD_SLOT" ] && systemctl is-active -q "mh-gateway@$GATEWAY_OLD_SLOT"; then
    # The swap failed before it stopped the serving slot, which serves on.
    systemctl disable -q "mh-gateway@$GATEWAY_NEW_SLOT" || true
    systemctl stop --no-block "mh-gateway@$GATEWAY_NEW_SLOT"
    systemctl enable -q "mh-gateway@$GATEWAY_OLD_SLOT" || true
    return 0
  fi
  if ! gateway_ready "$GATEWAY_REPLACED"; then
    log "the gateway release $GATEWAY_REPLACED is gone, so the gateway stays on the new one"
    return 1
  fi
  swap_gateway "$GATEWAY_REPLACED"
}
