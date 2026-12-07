# Functions boot.sh uses to install the checked-out code and restart its services, and to roll an
# in-place update back to the commit it replaced. boot.sh sources this file; so does
# tests/test_deploy_rollback.py, with stand-ins for systemctl and curl.
#
# The caller sets MH and GW (the two checkouts), REL (the release of the commit MH has checked out),
# PREVIOUS and GW_PREVIOUS (the commits an update replaces) and defines log.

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

# The port whose /health a unit answers, or nothing for a unit with no HTTP server.
port_of() {
  case "$1" in
    mh-gateway) echo 8080 ;;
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
# answer /health.
healthy() {
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    if systemctl is-active -q "$1" && { [ -z "${2:-}" ] || curl -fs "http://127.0.0.1:$2/health" >/dev/null; }; then
      return 0
    fi
    sleep 1
  done
  log "$1 did not come back"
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

# The Python dependencies: this commit's release, and the HTTP Gateway's checkout.
install_dependencies() {
  prepare_release
  install_gateway_dependencies
}

install_gateway_dependencies() {
  sudo -u mh -H bash -c "cd $GW && /usr/local/bin/poetry config virtualenvs.in-project true && /usr/local/bin/poetry install --only main -q"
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
# rebuilt only when their sources changed, and the HTTP Gateway restarts only when it changed (a restart waits
# up to 600 seconds for running model calls, then refuses them; the harness retries a refused call). The
# control-plane services restart one at a time, each healthy before the next, so at most one is down at once.
# Then a new egress proxy starts beside the old one, which keeps its open connections until they end. The update
# fails, and rolls back, when the proxy then runs another image or allowlist than expected.
update_services() {
  systemctl start mh-postgres mh-temporal
  apply_migrations
  # Units start from this commit's release from here on. Not before the migrations: a unit that crashed and
  # restarted then would run code a rollback does not restart.
  use_release "$REL"
  if changed images samples/temporal-run-task/Makefile samples/temporal-run-task/egress-proxy deploy/vm/units/mh-images.service; then
    log "the sandbox images changed: rebuilding (running sandboxes keep their images)"
    restart mh-images
  fi
  if [ "$(git -C "$GW" rev-parse HEAD)" != "$GW_PREVIOUS" ] || changed deploy/vm/units/mh-gateway.service; then
    restart mh-gateway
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
}

# The ERR trap of an in-place update: puts both checkouts back at the commits the update replaced,
# reinstalls their dependencies and units, and restarts every unit the update restarted, one at a time.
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
  if [ -n "$GW_PREVIOUS" ] && [ "$(git -C "$GW" rev-parse HEAD)" != "$GW_PREVIOUS" ]; then
    git -C "$GW" checkout -q -f "$GW_PREVIOUS"
  fi
  chown -R mh:mh "$MH" "$GW"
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
  install_gateway_dependencies
  install_units "$back"
  local unit healthy_all=true
  for unit in ${RESTARTED[@]+"${RESTARTED[@]}"}; do
    # A running proxy stays as the update left it: an older start_egress removes a proxy that differs, under
    # every running sandbox. The next update puts the expected one beside it. With none running, it starts one.
    if [ "$unit" = mh-egress ] && egress_runs; then
      log "the egress proxy stays as the update left it; the next update replaces it"
      continue
    fi
    systemctl restart "$unit"
    healthy "$unit" "$(port_of "$unit")" || healthy_all=false
  done
  if [ "$healthy_all" = true ]; then
    log "rolled back to $PREVIOUS"
    exit 3
  fi
  log "the rollback to $PREVIOUS left a service down"
  exit 4
}
