# Functions boot.sh uses to install the checked-out code and restart its services, and to roll an
# in-place update back to the commit it replaced. boot.sh sources this file, and so does boot-server.sh, for a server
# that holds only task sandboxes; so does tests/test_deploy_rollback.py, with stand-ins for systemctl and curl.
#
# The caller sets MH and GW (the two clones), REL (the release of the commit MH has checked out), GW_REL (the
# gateway's release: the image deploy/vm/gateway.ref names), PREVIOUS (the commit an update replaces) and defines log.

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

# Slots. The HTTP Gateway and the services the edge calls each run in one of two slots, mh-<name>@1 and
# mh-<name>@2 (deploy/vm/units). An update starts the slot that is not serving beside the serving one, on the same
# port, then stops the other, which closes its socket at once and finishes its calls (src/meta_harness/handover.py):
# no call waits on a restart. A service's slot runs the release CURRENT names when it starts. A gateway slot runs
# the release its slot's file names: the gateway's image, by version and digest (deploy/vm/gateway.ref).
SLOTTED="events tasks planner scheduler"
# How long a swap waits for the new copy of a service that bids for its lead to lead: the old copy lets it go once
# its work has ended, within its unit's fifteen-second stop, and the new one takes over what it left.
LEAD_TRIES=${LEAD_TRIES:-90}
# How long a swap waits for a slot to finish the calls of an earlier swap: the longest TimeoutStopSec of a slot's
# unit, the gateway's.
STOP_WAIT=${STOP_WAIT:-660}
GATEWAY_RELEASES=${GATEWAY_RELEASES:-/opt/ai-api-unified-http-releases}
GATEWAY_IMAGE_REPO=ghcr.io/davecthomas/ai-api-unified-http
GATEWAY_SLOTS=${GATEWAY_SLOTS:-/etc/meta-harness}
# The release the serving gateway ran before this update swapped it, for a rollback.
GATEWAY_REPLACED=
# The template of Chatroom's two slots, which the release before installed. This release has no Chatroom
# (retire_chatroom).
CHATROOM_UNIT=${CHATROOM_UNIT:-/etc/systemd/system/mh-chatroom@.service}
# Set once this update stopped a Chatroom that ran, for a rollback.
CHATROOM_RETIRED=

# shared_port NAME: the port NAME serves on, which its two slots share; nothing for a unit with no HTTP server.
shared_port() {
  case "$1" in
    gateway) echo 8080 ;;
    events) echo 8301 ;;
    tasks) echo 8302 ;;
    planner) echo 8303 ;;
    scheduler) echo 8304 ;;
    # Only a rollback to the release before starts it (rollback).
    chatroom) echo 8305 ;;
    sandbox-agent) echo 8306 ;;
  esac
  return 0
}

# Where a unit's /health answers. The one unit of an added server that has a port, its sandbox agent, listens on that
# server's private address alone, which boot-server.sh gives here.
HEALTH_ADDRESS=${HEALTH_ADDRESS:-127.0.0.1}

# own_port NAME SLOT: the slot's own port, on loopback, where an update reads its /health: the shared one may
# answer from the other slot. The gateway's are 8081 and 8082. A service's put the slot after its port's first two
# digits: the planner's 8303 gives 8313 and 8323 (deploy/vm/units).
own_port() {
  local port
  port=$(shared_port "$1")
  if [ "$1" = gateway ]; then echo "808$2"; else echo "${port:0:2}$2${port:3}"; fi
}

# port_of UNIT: the port whose /health the unit answers: a slot's own port, or the port of a unit from before
# slots; nothing for a unit with no HTTP server.
port_of() {
  local name=${1#mh-}
  case "$name" in
    *@*) own_port "${name%@*}" "${name#*@}" ;;
    *) shared_port "$name" ;;
  esac
}

# --- What every server does first ---

# fetch_archive URL SHA256 FILE: downloads a release archive to FILE and checks its SHA-256 against the hash
# written in this repo. A wrong hash stops the boot, and the log names the file that failed. The archive is
# unpacked by the caller, never run.
fetch_archive() {
  local url=$1 sha=$2 file=$3
  curl -sSfL --retry 3 -o "$file" "$url"
  if ! echo "$sha  $file" | sha256sum --check --status; then
    log "the SHA-256 of $file does not match the hash in deploy/vm (downloaded from $url). Nothing was installed."
    return 1
  fi
}

UV_VERSION=0.12.5
UV_SHA256=68a509da24b06b4223a1c0175fb5eb5bc79342b76cbeff0cfe51ac3f5b17b6b2
# install_uv: uv, once. The caller made the folder TOOLS_TMP.
install_uv() {
  [ ! -x /usr/local/bin/uv ] || return 0
  fetch_archive "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" \
    "$UV_SHA256" "$TOOLS_TMP/uv.tar.gz"
  tar -xzf "$TOOLS_TMP/uv.tar.gz" -C /usr/local/bin --strip-components=1 \
    uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx
}

# mh_user: the user that owns the code and the runs' files, and may use Docker.
mh_user() {
  id mh >/dev/null 2>&1 || useradd --create-home --shell /bin/bash mh
  usermod -aG docker mh
}

# checkout DIR URL REF: the repo at that ref, cloned first when it is not there.
checkout() {
  local dir=$1 url=$2 ref=$3
  [ -d "$dir/.git" ] || git clone -q "$url" "$dir"
  git -C "$dir" fetch -q origin "$ref"
  git -C "$dir" checkout -q -f FETCH_HEAD
  chown -R mh:mh "$dir"
}

# The Ops Agent ships the journal, every mh-* unit's output, to Cloud Logging for the console's Logs page.
# Installed from Google's signed apt repository, pinned to major version 2. Logs are a convenience: a failure here is logged and never stops a boot or
# an update. It runs near the end, once this commit is checked out.
ops_agent() {
  if ! systemctl list-unit-files google-cloud-ops-agent.service >/dev/null 2>&1; then
    local key=/usr/share/keyrings/google-cloud-ops-agent.gpg codename
    # Google's signing key, in a keyring file that only this repository's entry trusts (signed-by=).
    curl -fsSL --retry 3 -o "$TOOLS_TMP/ops-agent-key" https://packages.cloud.google.com/apt/doc/apt-key.gpg || return 1
    if grep -q "BEGIN PGP" "$TOOLS_TMP/ops-agent-key"; then
      gpg --dearmor -o "$key" <"$TOOLS_TMP/ops-agent-key" || return 1
    else
      install -m 0644 "$TOOLS_TMP/ops-agent-key" "$key" || return 1
    fi
    codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
    echo "deb [signed-by=$key] https://packages.cloud.google.com/apt google-cloud-ops-agent-$codename-all main" \
      >/etc/apt/sources.list.d/google-cloud-ops-agent.list || return 1
    apt-get update -q || return 1
    apt-get install -y -q 'google-cloud-ops-agent=2.*' || return 1
  fi
  if ! cmp -s "$MH/deploy/vm/ops-agent.yaml" /etc/google-cloud-ops-agent/config.yaml; then
    install -m 0644 "$MH/deploy/vm/ops-agent.yaml" /etc/google-cloud-ops-agent/config.yaml
    systemctl restart google-cloud-ops-agent
  fi
}

# --- What an update and its rollback use ---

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
    if systemctl is-active -q "$1" && { [ -z "${2:-}" ] || curl -fs "http://$HEALTH_ADDRESS:$2/health" >/dev/null; }; then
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

# gateway_image RELEASE: true when RELEASE is the gateway's image.
gateway_image() { [[ "$1" == "$GATEWAY_IMAGE_REPO":* ]]; }

# gateway_ready RELEASE: true when RELEASE, the gateway's image, is on this machine.
gateway_ready() { docker image inspect "$1" >/dev/null 2>&1; }

# prepare_gateway_release: pulls GW_REL, the gateway's image, once. It is pulled by its digest, so the VM runs the
# image the gateway's CI built and nothing is built here.
prepare_gateway_release() {
  gateway_ready "$GW_REL" && return 0
  pull_image "the gateway image" "$GW_REL"
}

# pull_image WHAT IMAGE: pulls IMAGE. A pull that fails is tried again, three times in all: the registry has brief
# outages.
pull_image() {
  local try
  for try in 1 2 3; do
    docker pull -q "$2" >/dev/null && return 0
    log "pulling $1 $2 failed (try $try of 3)"
    [ "$try" -lt 3 ] && sleep $((try * 10))
  done
  return 1
}

# remove_gateway_release DIR: takes DIR, a gateway release the VM built from a clone before images, out of the
# gateway clone's worktrees and off the disk.
remove_gateway_release() {
  [ -e "$1" ] || return 0
  sudo -u mh -H git -C "$GW" worktree remove --force "$1" 2>/dev/null || rm -rf "$1"
  sudo -u mh -H git -C "$GW" worktree prune 2>/dev/null || true
}

# gateway_slot_release SLOT: the release the slot's file names, or nothing.
gateway_slot_release() {
  sed -n 's/^GATEWAY_RELEASE=//p' "$GATEWAY_SLOTS/gateway-$1.env" 2>/dev/null || true
}

# serving_slot NAME: the slot of NAME that serves now, or nothing.
serving_slot() {
  local slot
  for slot in 1 2; do
    systemctl is-active -q "mh-$1@$slot" && { echo "$slot"; return 0; }
  done
  return 0
}

# serving_gateway_release: the release the serving gateway slot runs, or nothing.
serving_gateway_release() {
  local slot
  slot=$(serving_slot gateway)
  [ -z "$slot" ] || gateway_slot_release "$slot"
}

# slot_pids UNIT: the processes that may hold the slot's socket: every process in a gateway slot's container, else
# the unit's own process.
slot_pids() {
  case "$1" in
    mh-gateway@*) docker top "mh-gateway-${1#mh-gateway@}" -eo pid 2>/dev/null | tail -n +2 || true ;;
    *) systemctl show -p MainPID --value "$1" ;;
  esac
}

# listens UNIT PORT: waits up to HEALTH_TRIES seconds for the unit's process to listen on PORT.
listens() {
  local pid listening
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    # Read whole, not piped to grep -q: under pipefail, a grep that stops at its match fails the pipe.
    listening=$(ss -Hltnp "sport = :$2")
    for pid in $(slot_pids "$1"); do
      if [ "$pid" != 0 ] && [[ "$listening" == *"pid=$pid,"* ]]; then
        return 0
      fi
    done
    sleep 1
  done
  log "$1 did not listen on port $2"
  return 1
}

# port_free PORT: waits up to HEALTH_TRIES seconds for nothing to listen on PORT.
port_free() {
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    [ -z "$(ss -Hltn "sport = :$1")" ] && return 0
    sleep 1
  done
  log "port $1 is still held"
  return 1
}

# stopped UNIT: waits up to STOP_WAIT seconds for the unit to finish stopping.
stopped() {
  local state
  for _ in $(seq 1 "$STOP_WAIT"); do
    state=$(systemctl show -p ActiveState --value "$1")
    case "$state" in inactive | failed | "") return 0 ;; esac
    sleep 1
  done
  log "$1 is still $state"
  return 1
}

# stop_slot UNIT: stops the slot without waiting, whether it serves or is restarting after a crash, so it starts at
# no boot and the next update never waits on it.
stop_slot() {
  systemctl disable -q "$1" || true
  case "$(systemctl show -p ActiveState --value "$1")" in
    active | activating | reloading) systemctl stop --no-block "$1" ;;
  esac
  return 0
}

# swap_slot NAME [PREPARE...]: starts NAME in the slot that is not serving, beside the serving one, then stops the
# serving one without waiting: it closes its socket at once and finishes its running calls. The new slot is
# healthy once it listens on the shared port and answers /health on its own. PREPARE, a command, runs with the new
# slot's number once that slot has stopped and before it starts: the gateway writes the slot's file there
# (gateway_slot). The unit from before slots holds the port alone, so it stops first, and the new slot starts once
# the port is free. Records the slots it swapped, for a rollback (unswap). Fails, with or without errexit, when the
# new slot does not serve, and the serving one then keeps serving.
swap_slot() {
  local name=$1 old new port
  shift
  port=$(shared_port "$name")
  old=$(serving_slot "$name")
  new=$([ "$old" = 1 ] && echo 2 || echo 1)
  printf -v "SWAPPED_FROM_$name" %s "$old"
  printf -v "SWAPPED_TO_$name" %s "$new"
  # The idle slot may be restarting after a crash: it stops. One still finishing the calls of an earlier swap
  # starts again once they end.
  case "$(systemctl show -p ActiveState --value "mh-$name@$new")" in
    active | activating | reloading) systemctl stop --no-block "mh-$name@$new" ;;
  esac
  stopped "mh-$name@$new" || return 1
  if [ $# -gt 0 ]; then
    "$@" "$new" || return 1
  fi
  # Recorded before the unit from before slots stops, so a rollback puts that unit back if the slot never serves.
  RESTARTED+=("mh-$name@$new")
  # The unit from before slots starts at no boot.
  systemctl disable -q "mh-$name" 2>/dev/null || true
  if systemctl is-active -q "mh-$name"; then
    log "$name moves to slots: its unit from before them stops first"
    systemctl stop --no-block "mh-$name"
    # It closes its socket first and runs its work a few seconds more. It never bid to lead, so the slot would lead
    # beside it: the slot starts once it has stopped.
    stopped "mh-$name" || return 1
    port_free "$port" || return 1
  fi
  systemctl start "mh-$name@$new" || return 1
  listens "mh-$name@$new" "$port" || return 1
  healthy "mh-$name@$new" "$(own_port "$name" "$new")" || return 1
  systemctl enable -q "mh-$name@$new"
  stop_slot "mh-$name@$([ "$new" = 1 ] && echo 2 || echo 1)"
  takes_lead "mh-$name@$new" "$(own_port "$name" "$new")" || return 1
  log "$name serves from slot $new"
}

# takes_lead UNIT PORT: waits up to LEAD_TRIES seconds for a copy that bids to lead its service, as the planner and
# scheduler do (src/meta_harness/passes.py), to lead once the copy it replaced has stopped. Its /health says
# whether it leads. A copy whose /health says nothing of a lead passes once it answers; one that stops answering,
# as after a crash, never passes.
takes_lead() {
  local body
  for _ in $(seq 1 "$LEAD_TRIES"); do
    body=$(curl -fs --max-time 5 "http://127.0.0.1:$2/health" || true)
    if [ -n "$body" ] && [[ "$body" != *'"leads":false'* ]]; then
      return 0
    fi
    sleep 1
  done
  log "$1 did not take its service's lead: read journalctl -u $1 for why"
  return 1
}

# swap_services [keep-going]: swaps each service the edge calls onto the release CURRENT names, one at a time, each
# serving before the next. An update stops at the first that fails, and rolls back. A boot, with nothing to roll
# back to, goes on to the next with keep-going, and fails once all have had their turn.
swap_services() {
  local name failed=0
  for name in $SLOTTED; do
    if [ "${1:-}" = keep-going ]; then
      swap_slot "$name" || {
        log "$name did not start in a slot: read journalctl -u mh-$name@1 and mh-$name@2 for why"
        failed=1
      }
    else
      swap_slot "$name"
    fi
  done
  return "$failed"
}

# unswap NAME: true when the unit that served NAME before its last swap still serves, as when the swap failed
# before it stopped it: the slot the swap started stops, and that unit serves on.
unswap() {
  local from="SWAPPED_FROM_$1" to="SWAPPED_TO_$1" served
  from=${!from:-} to=${!to:-}
  served=mh-$1${from:+@$from}
  systemctl is-active -q "$served" || return 1
  [ -z "$to" ] || stop_slot "mh-$1@$to"
  systemctl enable -q "$served" || true
  log "$served serves $1 on"
  return 0
}

# back_to_unit NAME: NAME goes back to its unit from before slots, which holds the port alone: the slots stop
# first, and the unit starts once the port is free.
back_to_unit() {
  local slot port
  port=$(shared_port "$1")
  log "$1 goes back to its unit from before slots"
  for slot in 1 2; do
    stop_slot "mh-$1@$slot"
  done
  port_free "$port" || return 1
  systemctl enable -q "mh-$1" || true
  systemctl start "mh-$1"
  healthy "mh-$1" "$port"
  return $?
}

# rollback_slot NAME BACK [PREPARE...]: after a failed update, puts NAME back as BACK, the release the rollback
# goes back to, runs it: the unit that served before the update serves on (unswap); else a swap starts BACK's
# release beside the new one, as an update does; else BACK ran NAME from its unit from before slots (back_to_unit).
rollback_slot() {
  local name=$1 back=$2
  shift 2
  unswap "$name" && return 0
  if [ -f "$back/deploy/vm/units/mh-$name@.service" ]; then
    swap_slot "$name" "$@"
    return $?
  fi
  back_to_unit "$name"
  return $?
}

# retire_chatroom: stops and disables both Chatroom slots of the release before, then removes their template, so no
# boot starts one. It does nothing on a server with no template, so it is safe to run again. An update runs it before
# the planner changes, since Chatroom calls the planner. A later release deletes it, once every server has run this one.
retire_chatroom() {
  local slot
  [ -f "$CHATROOM_UNIT" ] || return 0
  for slot in 1 2; do
    # An added server has the template and never ran a slot: a rollback starts none there.
    if systemctl is-enabled -q "mh-chatroom@$slot" 2>/dev/null || systemctl is-active -q "mh-chatroom@$slot"; then
      CHATROOM_RETIRED=yes
    fi
    stop_slot "mh-chatroom@$slot"
  done
  stopped mh-chatroom@1 || return 1
  stopped mh-chatroom@2 || return 1
  rm -f "$CHATROOM_UNIT" || return 1
  systemctl daemon-reload || return 1
  log "stopped Chatroom and removed its unit: this release has none"
}

# handover_of DIR: the launcher in the release at DIR. A release from before it moved into the package keeps it in
# deploy/vm, and a rollback to one copies that.
handover_of() {
  if [ -f "$1/src/meta_harness/handover.py" ]; then
    echo "$1/src/meta_harness/handover.py"
  else
    echo "$1/deploy/vm/gateway_serve.py"
  fi
}

# gateway_slot RELEASE SLOT: the gateway slot's file, naming RELEASE, the gateway's image, and the user its
# container runs as: mh-svc, by number, since the image has no such user. The launcher goes beside it, the slot's
# own copy, so a slot never reads a meta-harness release, which a rollback can move. Fails when RELEASE is not on
# this machine.
gateway_slot() {
  if ! gateway_ready "$1"; then
    log "the gateway release $1 is gone, so the gateway stays on the one it runs"
    return 1
  fi
  printf 'GATEWAY_RELEASE=%s\nGATEWAY_USER=%s:%s\n' "$1" "$(id -u mh-svc)" "$(id -g mh-svc)" \
    >"$GATEWAY_SLOTS/gateway-$2.env" || return 1
  install -m 644 "$(handover_of "$REL")" "$GATEWAY_SLOTS/gateway-$2-serve.py"
}

# swap_gateway RELEASE: swaps the gateway onto RELEASE, the gateway's image (swap_slot), and records the release it
# replaced in GATEWAY_REPLACED, for a rollback.
swap_gateway() {
  GATEWAY_REPLACED=$(serving_gateway_release)
  swap_slot gateway gateway_slot "$1"
}

# gateway_changed: true when the serving gateway runs another release than GW_REL, or its unit or launcher changed.
gateway_changed() {
  [ "$(serving_gateway_release)" != "$GW_REL" ] || changed deploy/vm/units/mh-gateway@.service src/meta_harness/handover.py
}

# prune_gateway_releases: removes every gateway image neither slot names, and every release the VM built from a
# clone before images.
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

# images_changed: true when the sandbox images' sources changed under this update.
images_changed() {
  changed images samples/temporal-run-task/Makefile samples/temporal-run-task/egress-proxy deploy/vm/units/mh-images.service
}

# egress_changed: true when the egress proxy's sources changed under this update.
egress_changed() {
  changed samples/temporal-run-task/egress-proxy samples/temporal-run-task/Makefile deploy/vm/units/mh-egress.service
}

# An in-place update. Postgres and Temporal keep running, the migrations are applied beside the running
# services (a migration only adds, so the old code runs against the new schema), the sandbox images are
# rebuilt only when their sources changed, and a new HTTP Gateway starts beside the old one only when it changed
# (swap_gateway). Each service the edge calls starts beside its old copy, one at a time, each serving before the
# next (swap_services), so none stops answering. Then the worker restarts.
# Then a new egress proxy starts beside the old one, which keeps its open connections until they end. The update
# fails, and rolls back, when the proxy then runs another image or allowlist than expected. With rollback, it goes
# back to the commit before one that failed its smoke task or its boot (boot.sh, MH_DEPLOY_MODE=rollback): it runs no
# migration, since the schema is the newer commit's and the older code runs against it (a migration only adds), and
# the older commit's row rules and functions must not replace the newer ones beside running services. System health
# then hears it ended rolled_back.
update_services() {
  local mode=${1:-update}
  deploy_window started
  systemctl start mh-postgres mh-temporal
  [ "$mode" = rollback ] || apply_migrations
  retire_chatroom
  # Units start from this commit's release from here on. Not before the migrations: a unit that crashed and
  # restarted then would run code a rollback does not restart.
  use_release "$REL"
  if images_changed; then
    log "the sandbox images changed: rebuilding (running sandboxes keep their images)"
    restart mh-images
  fi
  if gateway_changed; then
    swap_gateway "$GW_REL"
  fi
  swap_services
  local worker_started
  restart mh-worker
  worker_started=$(date +%s)
  # After the worker, so the worker that sees the replacement knows to ask again over its moment and to take
  # every proxy off a finished run's network. start_egress starts a new proxy beside one whose image or allowlist
  # differs. A proxy that differs with no change to its sources (an image rebuilt from a cleaned cache) is
  # replaced too: nothing else restarts it now that its unit only wants the images.
  if egress_changed || ! verify_egress; then
    restart mh-egress
  fi
  verify_egress
  retire_egress "$worker_started"
  prune_releases || log "could not remove the old releases: the next update tries again"
  prune_gateway_releases || log "could not remove the old gateway releases: the next update tries again"
  deploy_window ended "$([ "$mode" = rollback ] && echo rolled_back || echo updated)"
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
# its dependencies and units, and puts back every unit the update restarted or swapped, one at a time. A service
# or gateway the update swapped goes back beside the new one, as an update swaps it (rollback_slot).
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
    case "$unit" in
      # The gateway goes back after the others (rollback_gateway): it can wait minutes for running calls, and the
      # others need none of it.
      mh-gateway@*) continue ;;
      mh-*@*)
        unit=${unit#mh-}
        rollback_slot "${unit%@*}" "$back" || healthy_all=false
        continue
        ;;
    esac
    # A running proxy stays as the update left it: an older start_egress removes a proxy that differs, under
    # every running sandbox. The next update puts the expected one beside it. With none running, it starts one.
    if [ "$unit" = mh-egress ] && egress_runs; then
      log "the egress proxy stays as the update left it; the next update replaces it"
      continue
    fi
    systemctl restart "$unit"
    healthy "$unit" "$(port_of "$unit")" || healthy_all=false
  done
  # The update stopped Chatroom, and the release it goes back to has one: install_units put its template back.
  if [ -n "$CHATROOM_RETIRED" ] && [ -f "$back/deploy/vm/units/mh-chatroom@.service" ]; then
    swap_slot chatroom || healthy_all=false
  fi
  rollback_gateway "$back" || healthy_all=false
  if [ "$healthy_all" = true ]; then
    log "rolled back to $PREVIOUS"
    deploy_window ended rolled_back
    exit 3
  fi
  log "the rollback to $PREVIOUS left a service down"
  deploy_window ended failed
  exit 4
}

# rollback_gateway BACK: puts back the gateway an update swapped, when it swapped one, beside the new one
# (rollback_slot).
rollback_gateway() {
  [ -n "$GATEWAY_REPLACED" ] || return 0
  rollback_slot gateway "$1" gateway_slot "$GATEWAY_REPLACED"
  return $?
}
