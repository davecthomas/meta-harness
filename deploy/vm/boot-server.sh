#!/usr/bin/env bash
# Brings a server that holds only task sandboxes to its running state. The startup script (deploy/vm/startup.sh) runs
# it in place of boot.sh at every boot of a server whose metadata names the role "server", and again for each deploy
# that updates the running server in place. It is safe to run any number of times.
#
# Such a server runs three things: Docker with the images a run's sandbox needs, the egress proxy, and the sandbox
# agent the main server calls (src/meta_harness/run_service/sandbox_agent.py). It gets the agent's key and nothing
# else that opens anything: no secret, no data disk, no other service. A run's sandbox reaches the HTTP Gateway on the
# main server, through this server's egress proxy.
#
# The agent starts last, once the network rules hold (egress_check.py), and nothing starts it before this script does.
# So a server whose check fails takes no run. An update keeps the task sandboxes on it running. When a step of an
# update fails, the commit before comes back (rollback in services.sh): exit 3, or 4 when that failed too. The
# scheduler gives a run only to a server on the main server's commit, so one that went back gets none until the next
# deploy.

# -E: functions inherit the ERR trap that rolls an update back.
set -eEuo pipefail
REF=${1:-}
MH=/opt/meta-harness
# Only the main server has a clone of the gateway, which services.sh's functions name.
GW=/nonexistent
STATE=/var/lib/meta-harness
ETC=/etc/meta-harness
log() { echo "[boot] $*"; }
# shellcheck source=deploy/vm/services.sh
source "$(dirname "${BASH_SOURCE[0]}")/services.sh"
# How long to wait for the main server's HTTP Gateway: both start at once after a pause.
MAIN_TRIES=${MAIN_TRIES:-180}
# What stack.sh may publish the egress proxy's control listener on. A replaced proxy keeps its port beside the new one.
CONTROL_PORTS=8091-8099
# What a task sandbox must not reach on this server: its agent and the control listener (host-firewall.sh).
GUARDED_PORTS=8306,8091:8099

# metadata NAME: a value of this server's metadata (deploy/terraform/release/main.tf).
metadata() {
  curl -fsS --retry 5 --retry-connrefused --max-time 10 -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/$1" && return 0
  log "this server's metadata gives no $1, which the deploy that makes a server sets. Run the deploy again." >&2
  return 1
}

# egress_allow MAIN: what a task sandbox may reach, as the main server's may: the Makefile's own list, with the HTTP
# Gateway at the main server's address in place of this machine's. The list is read as text, and never run.
egress_allow() {
  local allow
  allow=$(sed -n 's/^EGRESS_ALLOW ?= //p' "$MH/samples/temporal-run-task/Makefile")
  allow=${allow/host.docker.internal:\$(GATEWAY_PORT)/$1:8080}
  if [[ "$allow" != *"$1:8080"* ]] || ! [[ "$allow" =~ ^[A-Za-z0-9.*:,-]+$ ]]; then
    log "the Makefile of samples/temporal-run-task gives '$allow' as EGRESS_ALLOW, which does not name the HTTP Gateway as host.docker.internal:\$(GATEWAY_PORT) among plain host:port entries. Write it that way and deploy again." >&2
    return 1
  fi
  echo "$allow"
}

# server_env ADDRESS MAIN KEY: this server's settings. The agent stops when it finds a secret among them other than its
# own key, which the main server made for this server alone (clients.server_key).
server_env() {
  local allow room
  allow=$(egress_allow "$2")
  # The most runs here, from this server's memory by the one rule. capacity.py is a file a task's pull request can
  # change, so it runs as mh, and what it prints is used only when it is a number.
  room=$(sudo -u mh python3 -I "$MH/src/meta_harness/capacity.py" server || true)
  if ! [[ "$room" =~ ^[1-9][0-9]*$ ]]; then
    log "capacity.py printed '$room', not how many runs this server holds. Give it a machine type with more memory, or fix capacity.py." >&2
    return 1
  fi
  echo "MH_SERVICE_KEYS=control:$3"
  echo "MH_SERVER_ADDRESS=$1"
  echo "MH_MAX_SANDBOXES=$room"
  echo "SANDBOX_GATEWAY_URL=http://$2:8080"
  echo "EGRESS_ALLOW=$allow"
  echo "EGRESS_CONTROL_PUBLISH=$1:$CONTROL_PORTS"
  echo "MH_GUARDED_PORTS=$GUARDED_PORTS"
  echo "RUNS_DIR=$STATE/runs"
  # mh-images writes each image's programs here. Nothing on this server reads them.
  echo "MH_IMAGE_PROGRAMS_DIR=$STATE/programs"
}

# as_mh COMMAND: COMMAND in this commit's release, as the mh user with this server's settings.
as_mh() { sudo -u mh -H bash -c "set -a; . $ETC/env; set +a; cd $REL && $1"; }

# database_image: the image of a run's Postgres. The agent pulls none, so a run that needs it would not start here.
database_image() {
  local image
  image=$(as_mh ".venv/bin/python -c 'from meta_harness.run_service.sandbox import DATABASE_IMAGE; print(DATABASE_IMAGE)'")
  docker image inspect "$image" >/dev/null 2>&1 || pull_image "the database image" "$image"
}

# main_answers ADDRESS: waits up to MAIN_TRIES times ten seconds for the main server's HTTP Gateway.
main_answers() {
  for _ in $(seq 1 "$MAIN_TRIES"); do
    curl -fs --max-time 5 "http://$1:8080/healthz" >/dev/null && return 0
    sleep 10
  done
  log "the main server's HTTP Gateway did not answer at $1:8080, so nothing here could be checked. Start the main server, then deploy again."
  return 1
}

# start_server MAIN: starts what this server runs, on the release REL. An update builds the images and starts a new
# egress proxy only when they changed, and never touches a running task sandbox.
start_server() {
  local began
  began=$(date +%s)
  use_release "$REL"
  install_units
  retire_chatroom
  if [ "$MODE" = boot ] || images_changed; then
    restart mh-images
  fi
  database_image
  if [ "$MODE" = boot ] || egress_changed || ! verify_egress; then
    restart mh-egress
  fi
  verify_egress
  main_answers "$1"
  as_mh ".venv/bin/python -m meta_harness.run_service.egress_check"
  restart mh-sandbox-agent
  # A proxy replaced just now may still serve the main server's worker, which started before this. The next update
  # removes it.
  retire_egress "$began"
  prune_releases || log "could not remove the old releases: the next update tries again"
}

main() {
  log "packages"
  export DEBIAN_FRONTEND=noninteractive
  if ! command -v docker >/dev/null || ! command -v make >/dev/null; then
    apt-get update -q
    apt-get install -y -q git make curl ca-certificates python3 docker.io
  fi
  systemctl enable --now docker
  TOOLS_TMP=$(mktemp -d)
  trap 'rm -rf "$TOOLS_TMP"' EXIT
  install_uv
  mh_user
  mkdir -p "$STATE/runs" "$STATE/programs" "$ETC"
  chown mh:mh "$STATE" "$STATE/runs" "$STATE/programs"

  MODE=${MH_DEPLOY_MODE:-boot}
  PREVIOUS=$(running_commit) || PREVIOUS=
  # A server whose agent does not run, as after a boot that failed, takes no runs: it boots, and has no commit that
  # works to go back to.
  systemctl is-active -q mh-sandbox-agent || MODE=boot
  [ "$MODE" = boot ] || trap rollback ERR

  log "code at $REF ($MODE)"
  trust "$MH"
  checkout "$MH" https://github.com/davecthomas/meta-harness.git "$REF"
  REL=$(release_dir "$(git -C "$MH" rev-parse HEAD)")

  log "settings into $ETC/env"
  local address main_server key
  address=$(metadata network-interfaces/0/ip)
  main_server=$(metadata attributes/mh-main-address)
  key=$(metadata attributes/mh-server-key)
  if ! [[ "$key" =~ ^[0-9a-f]{64}$ ]]; then
    log "this server's metadata holds no key of its own, so the main server cannot call it. Delete this server in Google Cloud, then run the deploy again."
    false
  fi
  # Where the agent answers, for the check of its health (services.sh).
  HEALTH_ADDRESS=$address
  umask 077
  server_env "$address" "$main_server" "$key" >"$ETC/env.new"
  mv "$ETC/env.new" "$ETC/env"
  chown root:mh "$ETC/env"
  chmod 640 "$ETC/env"
  umask 022

  log "dependencies"
  prepare_release
  # Before anything starts: a run's sandbox must reach neither the agent nor the control listener on this server.
  log "host firewall"
  MH_GUARDED_PORTS=$GUARDED_PORTS "$MH/deploy/vm/host-firewall.sh"
  start_server "$main_server"
  ops_agent || log "ops agent: not installed or not configured; logs stay in the server's journal"
  log "done: this server takes $(sed -n 's/^MH_MAX_SANDBOXES=//p' "$ETC/env") runs"
}

# Sourced by a test, it only defines its functions.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
