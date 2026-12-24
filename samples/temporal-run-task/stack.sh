#!/usr/bin/env bash
# Starts the services the sample needs and runs tasks on them. The Makefile calls it.
#
#   stack.sh run    start everything, run one task, stop everything (make run and the demos)
#   stack.sh up     start Temporal, Redis, the gateway and a worker, and leave them running
#   stack.sh task   run one task on the services `up` started, and wait for it
#   stack.sh down   stop what `up` started
#   stack.sh egress-check   check the per-run sandbox network rules, with no model call
#   stack.sh server-check   run a task sandbox the way another server does, through a sandbox agent
#
# GATEWAY=fake starts src/meta_harness/run_service/fake_gateway.py, which makes no model calls,
# in place of ai-api-unified-http, and skips Redis. e2e.sh uses it.
#
# Every run gets its own per-run sandbox: a Docker container of the harness-pi
# image on its own internal network, which the run activity starts and removes
# (src/meta_harness/run_service/sandbox.py). Its only way out is the egress proxy (egress-proxy/),
# which this script starts. This script builds both images. The harness
# server's log and pi's workspace go in runs/<REF>/. Settings come from the
# environment, which the Makefile sets.

set -eo pipefail
cd "$(dirname "$0")"

STACK_DIR=stack
RUNS_DIR=${RUNS_DIR:-$PWD/runs}
# The local bare repos these runs use are made under RUNS_DIR, so the worker and the Task API take them.
export MH_LOCAL_REPO_ROOTS=${MH_LOCAL_REPO_ROOTS:-$RUNS_DIR}
# The meta-harness project at the repo root holds the run service code and its virtual environment.
ROOT=$(cd ../.. && pwd)
PY="$ROOT/.venv/bin/python"

temporal_pid=; redis_pid=; gateway_pid=; worker_pid=; tail_pid=; agent_pid=; egress_started=
# The refs of the tasks a demo runs besides REF, whose per-run sandboxes a stop removes too.
extra_refs=
EGRESS_PROXY=mh-egress-proxy
# A new proxy starts under this name beside the running one, and takes $EGRESS_PROXY once it serves.
EGRESS_NEXT=$EGRESS_PROXY-next
EGRESS_NET=mh-egress-net
# egress-retire removes a retired proxy this long after its replacement, whatever it still has open.
RETIRE_MAX_SECONDS=${RETIRE_MAX_SECONDS:-21600}
# How long egress-retire waits between its two looks at an idle retired proxy.
RETIRE_RECHECK_SECONDS=${RETIRE_RECHECK_SECONDS:-5}
# The control listener lets the worker reach only the per-run sandboxes' harness server port.
CONTROL_ALLOW='mh-sandbox-*:8090'
# Where the control listener is published: an address of this server and the ports Docker may pick from. The worker is
# on this machine unless this server holds only task sandboxes, which gives its private address and a range, such as
# 10.10.1.2:8091-8099: a replaced proxy keeps its port while the new one runs beside it.
EGRESS_CONTROL_PUBLISH=${EGRESS_CONTROL_PUBLISH:-127.0.0.1:}

log() { echo "[make] $*"; }

stop_group() {
  kill -TERM -- "-$1" 2>/dev/null || true
  wait "$1" 2>/dev/null || true
  log "$2 stopped"
}

wait_for() {
  local name=$1 check=$2 pid=$3 logfile=$4 second
  for second in $(seq 1 "$WAIT_SECONDS"); do
    "$check" && return 0
    kill -0 "$pid" 2>/dev/null || { log "$name exited during startup. See $logfile"; return 1; }
    sleep 1
  done
  log "$name did not answer within ${WAIT_SECONDS}s. See $logfile"
  return 1
}

check_docker() {
  command -v docker >/dev/null || { log "Docker is not installed. Install Docker Desktop."; exit 1; }
  docker info >/dev/null 2>&1 || { log "Docker is not running. Start Docker Desktop and try again."; exit 1; }
}

# with_retries CMD...: runs CMD up to 3 times, 10 seconds apart, until it succeeds. A base image's registry
# can drop one request: in CI ghcr.io answered the HEAD of uv's manifest with EOF, and the next build in the
# same job pulled it.
with_retries() {
  local try
  for try in 1 2 3; do
    "$@" && return 0
    [ "$try" -lt 3 ] || return 1
    log "$1 $2 failed (try $try of 3); trying again in 10 seconds" >&2
    sleep 10
  done
}

# The per-run sandbox image and the egress proxy image. Docker's layer cache makes a
# rebuild with no changes take a second or two.
build_image() {
  log "building the per-run sandbox image $HARNESS_IMAGE from $HARNESS_DIR"
  with_retries docker build --quiet --tag "$HARNESS_IMAGE" "$HARNESS_DIR" >/dev/null || {
    log "docker build failed. To see why, run: docker build -t $HARNESS_IMAGE $HARNESS_DIR"
    exit 1
  }
  with_retries docker build --quiet --tag "$EGRESS_IMAGE" egress-proxy >/dev/null || {
    log "docker build failed. To see why, run: docker build -t $EGRESS_IMAGE egress-proxy"
    exit 1
  }
}

# remove_sandboxes [REF]: removes per-run sandbox containers and networks this sample started,
# for one task or for all. The run activity removes each one when its run ends. This catches
# any a stopped run left behind.
remove_sandboxes() {
  local filter="label=meta-harness.ref=${1:-}" ids nets net proxy
  [ -n "${1:-}" ] || filter="label=meta-harness.sample=1"
  ids=$(docker ps --all --quiet --filter "$filter" 2>/dev/null | grep -vxF -f <(egress_proxies; echo none) || true)
  if [ -n "$ids" ]; then
    # shellcheck disable=SC2086
    docker rm --force $ids >/dev/null 2>&1 || true
    log "removed leftover per-run sandbox containers: $(echo $ids)"
  fi
  nets=$(docker network ls --quiet --filter "$filter" --filter name=mh-run- 2>/dev/null || true)
  for net in $nets; do
    for proxy in $(egress_proxies); do
      docker network disconnect --force "$net" "$proxy" >/dev/null 2>&1 || true
    done
    docker network rm "$net" >/dev/null 2>&1 || true
  done
  [ -z "$nets" ] || log "removed leftover per-run sandbox networks"
}

egress_up() { [ -n "$(docker ps --quiet --filter "name=^${EGRESS_PROXY}\$" 2>/dev/null)" ]; }

# check_control_publish: stops unless the control listener is published on one address. On every address, anyone who
# reaches this server could reach its task sandboxes.
check_control_publish() {
  [[ "$EGRESS_CONTROL_PUBLISH" =~ ^[0-9]+(\.[0-9]+){3}:([0-9]+(-[0-9]+)?)?$ && "$EGRESS_CONTROL_PUBLISH" != 0.0.0.0:* ]] || {
    log "EGRESS_CONTROL_PUBLISH is $EGRESS_CONTROL_PUBLISH. Set it to one address of this server and its ports, such as 10.10.1.2:8091-8099"
    exit 1
  }
}

# egress_settings: what the egress proxy runs with, one NAME=VALUE per line: the ID of the image behind
# $EGRESS_IMAGE and the allowlists it is given. deploy/vm/services.sh compares these with the running proxy's.
egress_settings() {
  echo "image=$(docker image inspect --format '{{.Id}}' "$EGRESS_IMAGE" 2>/dev/null || true)"
  echo "EGRESS_ALLOW=$EGRESS_ALLOW"
  echo "CONTROL_ALLOW=$CONTROL_ALLOW"
}

# The digest of those settings, kept as a label on the container.
egress_digest() { egress_settings | sha256sum | cut -d' ' -f1; }

# egress_proxies: every egress proxy container, running or not: the one named $EGRESS_PROXY, a new one
# starting beside it, and the ones a replacement retired.
egress_proxies() { docker ps --all --quiet --filter label=meta-harness.role=egress-proxy 2>/dev/null || true; }

# run_networks: the per-run sandbox networks the run activity made (sandbox.py names them mh-run-*).
run_networks() { docker network ls --quiet --filter label=meta-harness.sample=1 --filter name=mh-run- 2>/dev/null || true; }

# join_run_networks CONTAINER: attaches CONTAINER to every per-run network under the name the sandboxes use for
# the proxy, so a running sandbox reaches it at the address it was given.
join_run_networks() {
  local net said
  for net in $(run_networks); do
    if ! said=$(docker network connect --alias "$EGRESS_PROXY" "$net" "$1" 2>&1); then
      case "$said" in
        *"already exists"*) ;;
        # A run that ended took its network away meanwhile.
        *) if docker network inspect "$net" >/dev/null 2>&1; then log "could not attach $1 to $net: $said"; fi ;;
      esac
    fi
  done
  return 0
}

# start_egress: keeps the egress proxy already running when its image and allowlists are the ones it would
# start with. Else it starts a new one beside it, on its own ordinary network, and joins it to every per-run
# network under the proxy's name. Once it serves, the old one is renamed away and the new one takes the name:
# Docker's DNS follows the name, so new connections go to the new proxy and the old one keeps the ones it has
# open until egress-retire removes it. The run activity attaches the proxy to each new run's network.
start_egress() {
  local digest
  check_control_publish
  digest=$(egress_digest)
  # One left by a start that failed may already serve sandboxes on the networks it joined: it takes the name when
  # no proxy has it (the start failed between the renames), and is retired when one does.
  if docker inspect "$EGRESS_NEXT" >/dev/null 2>&1; then
    if docker inspect "$EGRESS_PROXY" >/dev/null 2>&1; then
      local stale
      stale=$(retired_name)
      docker rename "$EGRESS_NEXT" "$stale"
      retire_proxy "$stale"
    else
      docker rename "$EGRESS_NEXT" "$EGRESS_PROXY"
    fi
  fi
  if egress_up; then
    if [ "$(docker inspect --format '{{index .Config.Labels "meta-harness.egress-settings"}}' "$EGRESS_PROXY" 2>/dev/null)" = "$digest" ]; then
      log "using the egress proxy already running ($EGRESS_PROXY)"
      return 0
    fi
    log "the egress proxy's image or allowlist changed: starting a new one beside it"
  else
    docker rm --force "$EGRESS_PROXY" >/dev/null 2>&1 || true
  fi
  docker network inspect "$EGRESS_NET" >/dev/null 2>&1 \
    || docker network create --label meta-harness.sample=1 "$EGRESS_NET" >/dev/null
  log "starting the egress proxy. Per-run sandboxes may reach only: $EGRESS_ALLOW"
  docker run --detach --name "$EGRESS_NEXT" --network "$EGRESS_NET" \
    --label meta-harness.sample=1 --label meta-harness.role=egress-proxy \
    --label "meta-harness.egress-settings=$digest" --label meta-harness.egress-retire=usr1 \
    --restart unless-stopped \
    --add-host=host.docker.internal:host-gateway \
    --publish "$EGRESS_CONTROL_PUBLISH:8091" \
    --env EGRESS_ALLOW="$EGRESS_ALLOW" --env CONTROL_ALLOW="$CONTROL_ALLOW" \
    "$EGRESS_IMAGE" >/dev/null
  egress_started=1
  local second served=
  for second in $(seq 1 "$WAIT_SECONDS"); do
    docker logs "$EGRESS_NEXT" 2>&1 | grep -q 'control listener' && { served=1; break; }
    [ -n "$(docker ps --quiet --filter "name=^${EGRESS_NEXT}\$")" ] || break
    sleep 1
  done
  if [ -z "$served" ]; then
    log "the egress proxy did not start, so the one running stays. See: docker logs $EGRESS_NEXT"
    exit 1
  fi
  join_run_networks "$EGRESS_NEXT"
  if egress_up; then
    local retired
    retired=$(retired_name)
    docker rename "$EGRESS_PROXY" "$retired"
    docker rename "$EGRESS_NEXT" "$EGRESS_PROXY"
    retire_proxy "$retired"
  else
    docker rename "$EGRESS_NEXT" "$EGRESS_PROXY"
  fi
  # A run that started meanwhile attached the old proxy to its network.
  join_run_networks "$EGRESS_PROXY"
  log "egress proxy control listener on $(docker port "$EGRESS_PROXY" 8091/tcp | head -n 1)"
}

# retired_name: a name for a proxy a replacement retires: when it retired, and a number that keeps two retired
# in one second apart.
retired_name() { echo "$EGRESS_PROXY-retired-$(date +%s)-$RANDOM"; }

# retire_proxy NAME: the replaced proxy NAME takes no new egress connection and serves the ones it has open. The
# rename took its old name from Docker's DNS. One this script started also answers to that name as an alias on
# the run networks, so it is told to close its egress listener (SIGUSR1, egress-proxy/proxy.py): a sandbox that
# tries it is refused and goes on to the new proxy's address. It is not started again if it stops.
retire_proxy() {
  docker update --restart no "$1" >/dev/null 2>&1 || true
  if [ "$(docker inspect --format '{{index .Config.Labels "meta-harness.egress-retire"}}' "$1" 2>/dev/null)" = usr1 ]; then
    docker kill --signal USR1 "$1" >/dev/null 2>&1 || log "could not tell $1 to take no new connections"
  fi
  log "the egress proxy it replaces is now $1: it keeps its open connections until egress-retire removes it"
}

# open_connections CONTAINER: how many TCP connections CONTAINER has open, read from its own /proc: every one but a
# listener (0A), one in TIME_WAIT (06) and one closed (07), so a half-closed tunnel still counts. Nothing when it
# cannot be read. A kernel with IPv6 off has no tcp6 table.
open_connections() {
  local tables
  tables=$(docker exec "$1" cat /proc/net/tcp 2>/dev/null) || return 0
  tables+=$'\n'$(docker exec "$1" cat /proc/net/tcp6 2>/dev/null || true)
  awk '$4 ~ /^[0-9A-F][0-9A-F]$/ && $4 != "0A" && $4 != "06" && $4 != "07"' <<<"$tables" | wc -l | tr -d ' '
}

# idle CONTAINER: true when CONTAINER has no open connection, at two looks RETIRE_RECHECK_SECONDS apart: a
# worker's call can close one connection a moment before it opens the next.
idle() {
  [ "$(open_connections "$1")" = 0 ] || return 1
  sleep "$RETIRE_RECHECK_SECONDS"
  [ "$(open_connections "$1")" = 0 ]
}

# egress_retire [SECONDS] [BEFORE]: removes each egress proxy a replacement retired once it is stopped or idle,
# looking again every 5 seconds for up to SECONDS (default 0). One retired more than RETIRE_MAX_SECONDS ago is
# removed whatever it holds. Given BEFORE (seconds since the epoch), a running one retired at or after it stays:
# a worker started before then may still read through it. One that stays waits for a later call.
egress_retire() {
  local deadline name since open busy before=${2:-}
  deadline=$(( $(date +%s) + ${1:-0} ))
  while :; do
    busy=0
    for name in $(docker ps --all --format '{{.Names}}' --filter "name=^${EGRESS_PROXY}-retired-" 2>/dev/null); do
      since=${name##*-retired-}
      since=${since%%-*}
      if [ "$(docker inspect --format '{{.State.Running}}' "$name" 2>/dev/null)" != true ]; then
        open=stopped
      elif [ -n "$before" ] && [ "$since" -ge "$before" ]; then
        open=newer
      elif idle "$name"; then
        open=0
      else
        open=$(open_connections "$name")
      fi
      if [ "$open" = newer ]; then
        log "kept the retired egress proxy $name: the worker started before it retired"
        continue
      fi
      if [ "$open" = stopped ] || [ "$open" = 0 ] || [ $(( $(date +%s) - since )) -gt "$RETIRE_MAX_SECONDS" ]; then
        docker rm --force "$name" >/dev/null 2>&1 || true
        log "removed the retired egress proxy $name (open connections: ${open:-unknown})"
      else
        busy=$(( busy + 1 ))
      fi
    done
    [ "$busy" -gt 0 ] && [ "$(date +%s)" -lt "$deadline" ] || break
    sleep 5
  done
  [ "$busy" -eq 0 ] || log "$busy retired egress proxies still have open connections: a later call removes them"
}

# stop_egress LOG: saves the egress proxy's log, then removes it, any it replaced, and its network. Removing
# the containers ends their restart policy, so a stopped local stack stays stopped.
stop_egress() {
  local proxies
  proxies=$(egress_proxies)
  [ -n "$proxies" ] || return 0
  docker logs "$EGRESS_PROXY" >"$1" 2>&1 || true
  # shellcheck disable=SC2086
  docker rm --force $proxies >/dev/null 2>&1 || true
  docker network rm "$EGRESS_NET" >/dev/null 2>&1 || true
  log "egress proxy stopped, log: $PWD/$1"
}

install() {
  check_docker
  "$UV" sync --quiet --project "$ROOT"
  build_image
}

temporal_up() { temporal operator cluster health --address "$TEMPORAL_ADDRESS" >/dev/null 2>&1; }
redis_up() { [ "$(redis-cli -u "$REDIS_URL" ping 2>/dev/null)" = "PONG" ]; }
gateway_up() { curl -fsS "$GATEWAY_URL/healthz" >/dev/null 2>&1; }

# start_temporal LOG: uses a Temporal server already answering, or starts the dev server.
start_temporal() {
  if temporal_up; then
    log "using the Temporal server already running at $TEMPORAL_ADDRESS"
    return 0
  fi
  command -v temporal >/dev/null || { log "the Temporal CLI is not installed. Run: brew install temporal"; exit 1; }
  log "starting the Temporal dev server on port $TEMPORAL_PORT, log: $PWD/$1"
  local db_args=()
  [ -z "$TEMPORAL_DB" ] || db_args=(--db-filename "$TEMPORAL_DB")
  set -m
  nohup temporal server start-dev --port "$TEMPORAL_PORT" "${db_args[@]}" >"$1" 2>&1 </dev/null &
  temporal_pid=$!
  set +m
  wait_for "the Temporal dev server" temporal_up "$temporal_pid" "$1"
}

# start_redis LOG: uses a Redis already answering at REDIS_URL, or starts one on REDIS_PORT.
# The gateway keeps run grants in it. Nothing is saved to disk.
start_redis() {
  if redis_up; then
    log "using the Redis already running at $REDIS_URL"
    return 0
  fi
  command -v redis-server >/dev/null || { log "Redis is not installed. Run: brew install redis"; exit 1; }
  log "starting Redis on port $REDIS_PORT for the gateway's run grants, log: $PWD/$1"
  set -m
  nohup redis-server --port "$REDIS_PORT" --bind 127.0.0.1 --save '' --appendonly no >"$1" 2>&1 </dev/null &
  redis_pid=$!
  set +m
  wait_for "Redis" redis_up "$redis_pid" "$1"
}

# A grant request for a run id nobody holds: 404 means grants are on, 503 means the gateway has no Redis.
grants_on() {
  local code
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $GATEWAY_API_KEY" \
    "$GATEWAY_URL/v1/run-grants/stack-sh-check")
  [ "$code" = 404 ]
}

# start_redis_if_needed LOG: the real gateway keeps run grants in Redis. The fake keeps them in memory.
start_redis_if_needed() {
  [ "$GATEWAY" = fake ] || start_redis "$1"
}

# start_fake_gateway LOG: the fake HTTP Gateway, which makes no model calls. A real gateway on the
# same port is refused, so a zero-cost run never spends money by accident.
start_fake_gateway() {
  if gateway_up; then
    curl -fsS "$GATEWAY_URL/healthz" | grep -q '"service_version": *"fake"' || {
      log "a real gateway answers at $GATEWAY_URL. The fake needs a free port: set GATEWAY_PORT."
      exit 1
    }
    log "using the fake gateway already running at $GATEWAY_URL"
    return 0
  fi
  log "starting the fake HTTP Gateway on $FAKE_GATEWAY_HOST:$GATEWAY_PORT, no model calls, log: $PWD/$1"
  # Its grants go in a file, so the service-restart demo's gateway restart keeps them, as the real gateway's
  # Redis does. A gateway started fresh begins with none.
  mkdir -p "$RUNS_DIR"
  [ -n "${FAKE_GATEWAY_GRANTS:-}" ] || export FAKE_GATEWAY_GRANTS="$RUNS_DIR/fake-gateway-grants.json"
  [ -n "${GATEWAY_RESTARTING:-}" ] || rm -f "$FAKE_GATEWAY_GRANTS"
  set -m
  nohup "$PY" -m meta_harness.run_service.fake_gateway --host "$FAKE_GATEWAY_HOST" --port "$GATEWAY_PORT" \
    >"$1" 2>&1 </dev/null &
  gateway_pid=$!
  set +m
  wait_for "the fake gateway" gateway_up "$gateway_pid" "$1"
}

# start_gateway LOG: uses a gateway already answering, or starts one from GATEWAY_DIR with run grants on.
# With GATEWAY=fake, starts the fake instead.
start_gateway() {
  if [ "$GATEWAY" = fake ]; then
    start_fake_gateway "$1"
    log "gateway: $(curl -fsS "$GATEWAY_URL/healthz")"
    return 0
  fi
  if gateway_up; then
    log "using the gateway already running at $GATEWAY_URL"
  else
    [ -d "$GATEWAY_DIR" ] || { log "no gateway checkout at $GATEWAY_DIR. Set GATEWAY_DIR=<path to ai-api-unified-http>"; exit 1; }
    log "starting the gateway from $GATEWAY_DIR with run grants in $REDIS_URL, log: $PWD/$1"
    set -m
    HTTP_REDIS_URL="$REDIS_URL" nohup make --no-print-directory -C "$GATEWAY_DIR" serve \
      PORT="$GATEWAY_PORT" DEV_API_KEY="$GATEWAY_API_KEY" >"$1" 2>&1 </dev/null &
    gateway_pid=$!
    set +m
    wait_for "the gateway" gateway_up "$gateway_pid" "$1"
  fi
  log "gateway: $(curl -fsS "$GATEWAY_URL/healthz")"
  grants_on || {
    log "the gateway at $GATEWAY_URL does not issue run grants. It needs ai-api-unified-http 1.18.0 or later,"
    log "started with HTTP_REDIS_URL set. Stop it and let this script start one."
    exit 1
  }
}

# restart_gateway: restarts the fake gateway this run started, as an update does: it stops taking
# connections, waits for the calls in flight, exits, and a new one starts on the same port with the same
# grants. A call made in between is refused, and the harness tries it again.
restart_gateway() {
  [ -n "$gateway_pid" ] || { log "no gateway of this run to restart"; return 1; }
  log "restarting the gateway"
  kill -TERM -- "-$gateway_pid" 2>/dev/null || true
  wait "$gateway_pid" 2>/dev/null || true
  GATEWAY_RESTARTING=1 start_fake_gateway "gateway-restarted.log"
}

# stop_service NAME: stop one service as scripts/services.sh does, and wait until its port is free.
stop_service() {
  local name=$1 port pid second
  case "$name" in
    events) port=8301 ;;
    tasks) port=8302 ;;
    planner) port=8303 ;;
    scheduler) port=8304 ;;
    chatroom) port=8305 ;;
    *) log "no control-plane service named $name"; return 1 ;;
  esac
  pid=$(cat "$ROOT/stack/$name.pid" 2>/dev/null) || { log "$name has no pid file in $ROOT/stack"; return 1; }
  log "stopping $name"
  pkill -P "$pid" 2>/dev/null || true
  kill "$pid" 2>/dev/null || true
  for second in $(seq 1 30); do
    kill -0 "$pid" 2>/dev/null || curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 || return 0
    sleep 1
  done
  log "$name did not stop"
  return 1
}

# control_plane_down: true once no control-plane service answers, so a new one can take its port.
control_plane_down() {
  local port
  for port in 8300 8301 8302 8303 8304 8305; do
    ! curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 || return 1
  done
}

# stop_stack: stops everything a stop of the VM stops: the control-plane services, the worker, the gateway, the
# egress proxy and Temporal. Postgres stays up: this script did not start it.
stop_stack() {
  local second
  [ -n "$temporal_pid" ] && [ -n "$gateway_pid" ] && [ -n "$egress_started" ] \
    || { log "this run did not start Temporal, the gateway and the egress proxy itself, so it does not stop them. Stop yours and run it again"; exit 1; }
  "$ROOT/scripts/services.sh" stop
  stop_group "$worker_pid" worker
  stop_group "$gateway_pid" gateway
  stop_egress egress-proxy.log
  stop_group "$temporal_pid" "Temporal dev server"
  worker_pid=; gateway_pid=; egress_started=; temporal_pid=
  for second in $(seq 1 30); do
    control_plane_down && ! gateway_up && ! temporal_up && return 0
    sleep 1
  done
  log "part of the stack still answers 30 seconds after it was stopped"
  exit 1
}

# start_stack: starts what stop_stack stopped, as the VM's boot does. Temporal reads its workflows from its file, and
# the gateway its grants from theirs.
start_stack() {
  start_temporal temporal-restarted.log
  GATEWAY_RESTARTING=1 start_gateway gateway-restarted.log
  start_egress
  "$ROOT/scripts/services.sh" start
  start_worker worker.log
}

# start_worker LOG: starts a worker and waits until it polls the task queue.
start_worker() {
  local ready_count second
  ready_count=$(grep -c '^\[worker\] polling' "$1" 2>/dev/null || true)
  set -m
  # The route activity reads the router's tiers from ROUTER_CONFIG, with MODELS_ENV's entry applied.
  # The fake gateway's runs use the zero-cost entry, which turns the router's classifier off.
  local models_env=${MODELS_ENV:-}
  [ -n "$models_env" ] || [ "$GATEWAY" != fake ] || models_env=zero-cost
  local router_config=$ROUTER_CONFIG profiles=${HARNESS_PROFILES:-$ROOT/config/harness_profiles.json}
  if [ "$models_env" = fallback-demo ]; then
    # The demo's tiers and its profile with no image live here, not in config/, which seeds a deployment.
    mkdir -p "$RUNS_DIR/fallback-demo-config"
    "$PY" - "$router_config" "$profiles" fallback-demo.json "$RUNS_DIR/fallback-demo-config" <<'MERGE'
import json, pathlib, sys
models, profiles, demo = (json.loads(pathlib.Path(p).read_text()) for p in sys.argv[1:4])
models.setdefault("environments", {}).update(demo["environments"])
profiles["profiles"].update(demo["profiles"])
out = pathlib.Path(sys.argv[4])
(out / "models.json").write_text(json.dumps(models, indent=2))
(out / "harness_profiles.json").write_text(json.dumps(profiles, indent=2))
MERGE
    router_config=$RUNS_DIR/fallback-demo-config/models.json
    profiles=$RUNS_DIR/fallback-demo-config/harness_profiles.json
  fi
  AI_MODELS_CONFIG="$router_config" AI_MODELS_ENV="$models_env" HARNESS_PROFILES="$profiles" \
    nohup "$PY" -m meta_harness.run_service.worker >>"$1" 2>&1 </dev/null &
  worker_pid=$!
  set +m
  for second in $(seq 1 "$WAIT_SECONDS"); do
    [ "$(grep -c '^\[worker\] polling' "$1")" -gt "${ready_count:-0}" ] && return 0
    kill -0 "$worker_pid" 2>/dev/null || break
    sleep 1
  done
  log "the worker did not start. See $1"
  return 1
}

# check_ref: REF names the task's directory and its workflow id, so it must be plain and unused.
check_ref() {
  [ -n "$REF" ] || REF=$(uuidgen | cut -c1-8 | tr 'A-Z' 'a-z')
  if [[ ! "$REF" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
    log "REF must be letters, digits, '.', '_' or '-', up to 64 characters, starting with a letter or digit"
    exit 1
  fi
  if [ -e "$RUNS_DIR/$REF" ]; then
    log "task $REF ran before, and runs/$REF holds its workspace. Use another REF."
    exit 1
  fi
}

# starter ARGS: runs the starter and returns its exit status. A crash (status 139, a segmentation fault) after it
# printed that the workflow completed is the process failing on exit, not the task: it is logged and the step is
# judged by the task's result, as the steps' own checks do.
starter() {
  local check_args=() out status
  [ -z "$CHECKS" ] || check_args=(--check "$CHECKS")
  out=$(mktemp)
  { "$PY" -m meta_harness.run_service.starter --ref "$REF" --pin "$PIN" --floor "$FLOOR" --ceiling "$CEILING" \
      --spend-limit "$SPEND_LIMIT" --task "$TASK" --repo "$REPO" --ticket "$TICKET" "${check_args[@]}" "$@" \
      && echo 0 >"$out.status" || echo $? >"$out.status"; } 2>&1 | tee "$out"
  status=$(cat "$out.status")
  if [ "$status" -eq 139 ] && grep -q '^\[starter\] workflow .* completed$' "$out"; then
    log "the starter crashed on exit (status 139) after the workflow completed; the step is judged by its result"
    status=0
  fi
  rm -f "$out" "$out.status"
  return "$status"
}

wait_for_log() {
  local tick
  for tick in $(seq 1 $((WAIT_SECONDS * 5))); do
    grep -qF -- "$1" worker.log && return 0
    sleep 0.2
  done
  log "worker.log never showed: $1"
  return 1
}

# wait_for_turn REF: waits until worker.log shows turn 1 of task REF's first run starting.
wait_for_turn() {
  local tick
  for tick in $(seq 1 $((WAIT_SECONDS * 5))); do
    # The second grep reads all of the first's lines (no -q), so no SIGPIPE fails the pipe under pipefail.
    grep -F "[run-task-$1:run-1 attempt " worker.log | grep -F "turn 1 starts" >/dev/null && return 0
    sleep 0.2
  done
  log "worker.log never showed turn 1 of task $1 starting"
  return 1
}

# wait_for_reattach REF ATTEMPT: waits until worker.log shows that attempt of task REF's first run re-attaching
# to the run in its per-run sandbox.
wait_for_reattach() {
  local tick
  for tick in $(seq 1 $((WAIT_SECONDS * 5))); do
    grep -F "[run-task-$1:run-1 attempt $2]" worker.log | grep -F "Re-attaching after event" >/dev/null && return 0
    sleep 0.2
  done
  log "worker.log never showed attempt $2 of task $1's run re-attaching to its run"
  return 1
}

# restart_worker: restarts the worker as a deploy does (systemctl restart mh-worker, deploy/vm/units/mh-worker.service).
# SIGINT goes to the worker alone. After up to 90 seconds, SIGKILL ends what is left of it, and a new worker starts.
# The stopping worker gives its runs worker.GRACEFUL_STOP to finish before it stops them.
restart_worker() {
  local second
  log "restarting the worker as a deploy does: SIGINT to the worker alone, then a new worker once it has stopped"
  kill -INT "$worker_pid"
  for second in $(seq 1 90); do
    kill -0 "$worker_pid" 2>/dev/null || break
    sleep 1
  done
  kill -0 "$worker_pid" 2>/dev/null && log "the worker did not stop within 90s: killing it, as systemd does"
  kill -KILL -- "-$worker_pid" 2>/dev/null || true
  wait "$worker_pid" 2>/dev/null || true
  log "the worker stopped after ${second}s; starting a new worker"
  start_worker worker.log
}

cmd_run() {
  if stack_alive worker; then
    log "make up is running, and its worker would take some of this run's work. Use make task, or run make down first."
    exit 1
  fi
  check_ref
  install
  stop_all() {
    [ -z "$worker_pid" ] || stop_group "$worker_pid" worker
    [ -z "$tail_pid" ] || { sleep 1; kill "$tail_pid" 2>/dev/null || true; wait "$tail_pid" 2>/dev/null || true; }
    [ -z "$agent_pid" ] || { "$PY" placed_task.py remove || true; stop_group "$agent_pid" "sandbox agent"; }
    remove_sandboxes "$REF"
    local other
    for other in $extra_refs; do remove_sandboxes "$other"; done
    [ -z "$egress_started" ] || stop_egress egress-proxy.log
    [ -z "$gateway_pid" ] || stop_group "$gateway_pid" gateway
    [ -z "$redis_pid" ] || stop_group "$redis_pid" Redis
    [ -z "$temporal_pid" ] || stop_group "$temporal_pid" "Temporal dev server"
  }
  trap stop_all EXIT
  trap 'exit 130' INT TERM
  if [ "$DEMO" = stack-restart ]; then
    # Temporal keeps its workflows in a file, as on the VM, since this demo stops it.
    mkdir -p "$RUNS_DIR"
    TEMPORAL_DB="$RUNS_DIR/$REF-temporal.db"
  fi
  start_temporal temporal.log
  start_redis_if_needed redis.log
  start_gateway gateway.log
  start_egress
  : >worker.log
  tail -n +1 -F worker.log 2>/dev/null &
  tail_pid=$!
  start_worker worker.log
  local workflow_id="run-task-$REF" starter_pid status
  case "$DEMO" in
    cancel)
      starter &
      starter_pid=$!
      wait_for_log "$CANCEL_AT"
      log "temporal workflow cancel --workflow-id $workflow_id"
      temporal workflow cancel --address "$TEMPORAL_ADDRESS" --workflow-id "$workflow_id" >/dev/null
      status=0
      wait "$starter_pid" || status=$?
      [ "$status" -eq 3 ] || { log "expected the workflow to end canceled, starter exit $status"; exit 1; }
      ;;
    restart)
      starter &
      starter_pid=$!
      wait_for_log "$RESTART_AT"
      log "killing the worker with SIGKILL (process group $worker_pid). pi keeps running in the per-run sandbox."
      kill -KILL -- "-$worker_pid"
      wait "$worker_pid" 2>/dev/null || true
      log "Temporal retries run_harness once 10s pass with no heartbeat, plus the 2s retry interval"
      log "starting a new worker"
      start_worker worker.log
      wait "$starter_pid"
      ;;
    worker-restart)
      # Three tasks at once, and the worker restarts under them three times, as three deploys restart it. The
      # stopping worker stops each run_harness attempt, and the next attempt, on the new worker, re-attaches to the
      # run in its own per-run sandbox. Seven runs taken up at once outlasted their heartbeat timeout in production
      # (2026-12-10). A stop spends none of the run's three tries, so three stops leave Temporal's fourth attempt
      # of the same activity to finish the run, from its last heartbeat. e2e.sh sets FAKE_TURN_SECONDS so each run
      # outlasts all three stops.
      local n k dir="$RUNS_DIR/$REF" pids=() failed=0
      mkdir -p "$dir"
      for n in 1 2 3; do
        extra_refs="$extra_refs $REF-$n"
        REF="$REF-$n" starter >"$dir/starter-$n.log" 2>&1 &
        pids+=($!)
      done
      for n in 1 2 3; do
        wait_for_turn "$REF-$n" || exit 1
      done
      for k in 1 2 3; do
        if [ "$k" -gt 1 ]; then
          for n in 1 2 3; do
            wait_for_reattach "$REF-$n" "$k" || exit 1
          done
        fi
        log "deploy $k of 3"
        restart_worker
      done
      for n in 1 2 3; do
        wait "${pids[$((n - 1))]}" || { log "task $REF-$n did not finish"; failed=1; }
        echo "[make] --- task $REF-$n"
        cat "$dir/starter-$n.log"
      done
      for n in 1 2 3; do
        grep -q 'status=FINISHED' "$dir/starter-$n.log" && grep -q 'reattached=True' "$dir/starter-$n.log" \
          || { log "expected task $REF-$n to finish on its run taken up again"; failed=1; }
        [ "$(grep -cE '^\[result\] run [0-9]+: ' "$dir/starter-$n.log")" = 1 ] \
          || { log "expected task $REF-$n to finish with one run"; failed=1; }
        # No try spent: Temporal's fourth attempt of the run's one activity took it up after the third stop. With
        # the stops counted as tries, the third would have used the last of three, and the workflow would have
        # started the run's activity anew, logging that the worker restarted.
        grep -qF 'run_harness, attempt 4, previous attempt: Worker is shutting down' "$dir/starter-$n.log" \
          || { log "expected Temporal's fourth attempt to finish task $REF-$n's run after three stops"; failed=1; }
        if grep -qF "the worker restarted under run run-task-$REF-$n:run-1;" worker.log; then
          log "expected no stop to use up task $REF-$n's tries, but the workflow took its run up again"
          failed=1
        fi
        grep -F "[run-task-$REF-$n:run-1 attempt " worker.log | grep -F 'still running from an earlier attempt' >/dev/null \
          || { log "expected task $REF-$n's run to re-attach to its own per-run sandbox"; failed=1; }
        # Each attempt goes on from its last heartbeat: it reads no event a stopped attempt already read.
        if grep -F "[run-task-$REF-$n:run-1 attempt " worker.log | grep -F 'Re-attaching after event 0,' >/dev/null; then
          log "expected each attempt of task $REF-$n's run to go on from its last heartbeat, but one read every event again"
          failed=1
        fi
      done
      if grep -qF 'Heartbeat timeout' worker.log "$dir"/starter-*.log; then
        log "a run outlasted its heartbeat timeout:"
        grep -hF 'Heartbeat timeout' worker.log "$dir"/starter-*.log | sed 's/^/    /'
        failed=1
      fi
      [ "$failed" = 0 ] || exit 1
      log "the worker restarted three times under three running tasks. Each run re-attached to its own per-run sandbox from its last heartbeat, spent none of its tries and finished with one run"
      ;;
    spend-limit)
      status=0
      starter || status=$?
      [ "$status" -eq 1 ] || { log "expected the task to fail at its spend limit, starter exit $status"; exit 1; }
      grep -qF "spend_limit" worker.log || { log "the task failed, but not at its spend limit. See worker.log"; exit 1; }
      log "the run stopped at its \$$SPEND_LIMIT spend limit, as expected"
      ;;
    repo)
      local origin="$RUNS_DIR/$REF/origin.git"
      make_origin "$origin"
      REPO="$origin"
      TASK=${TASK:-"Create hello.txt containing one short friendly greeting."}
      CHECKS=${CHECKS:-"test -s hello.txt"}
      starter
      git --git-dir "$origin" cat-file -e "mh/$REF:hello.txt" \
        || { log "expected branch mh/$REF with hello.txt in $origin"; exit 1; }
      [ -s "$RUNS_DIR/$REF/pull-request.md" ] || { log "expected the pull request record runs/$REF/pull-request.md"; exit 1; }
      # The review loop: a review run on another model, its verdict posted as runs/$REF/review-1.md.
      grep -qF '`clean`' "$RUNS_DIR/$REF/review-1.md" 2>/dev/null \
        || { log "expected a clean review posted to runs/$REF/review-1.md. See worker.log"; exit 1; }
      log "branch mh/$REF in $origin holds hello.txt, runs/$REF/pull-request.md the pull request, and review-1.md its clean review"
      ;;
    checks)
      # The repo's own acceptance checks, run by pi's bash tool in a per-run sandbox on a clone of this
      # checkout: what a task's agent does when it runs them. IMAGE_CHECKS is the command.
      local origin="$RUNS_DIR/$REF/origin.git" marker file result
      marker=$("$PY" -c 'from meta_harness.run_service.fake_gateway import CHECKS_MARKER; print(CHECKS_MARKER)')
      file=$("$PY" -c 'from meta_harness.run_service.fake_gateway import CHECKS_FILE; print(CHECKS_FILE)')
      make_checkout_origin "$origin"
      REPO="$origin"
      TASK="Check that this repository's acceptance checks run in the sandbox. $marker $IMAGE_CHECKS"
      CHECKS=
      starter
      result=$(git --git-dir "$origin" show "mh/$REF:$file" 2>/dev/null) \
        || { log "expected $file on branch mh/$REF in $origin. See worker.log"; exit 1; }
      if [ "$(head -n 1 <<<"$result")" != passed ]; then
        log "the checks did not pass in the sandbox. $file:"
        sed 's/^/    /' <<<"$result"
        exit 1
      fi
      log "the sandbox ran the checks, and they passed: $IMAGE_CHECKS"
      ;;
    fallback)
      starter
      grep -qF "escalates to" worker.log || { log "the task finished, but did not escalate a tier. See worker.log"; exit 1; }
      log "the first tier's candidates failed without a per-run sandbox, and the next tier finished the task"
      ;;
    task-api)
      # A repo task submitted through the Task API, as a caller would: the task service and event
      # service must be up (make serve at the repo root), and the RunTask workflow starts from the task id.
      # It reads a second repo besides its own, which the run clones read-only at /repos/local/reads.
      local origin="$RUNS_DIR/$REF/origin.git" reads="$RUNS_DIR/$REF/reads.git" task_id
      make_origin "$origin"
      make_origin "$reads"
      task_id=$("$PY" -m meta_harness.cli task create --ref "$REF" --repo "$origin" --type feature --read "$reads" \
        --title "Create hello.txt" --description "Create hello.txt containing one short friendly greeting." \
        --check "test -s hello.txt" | awk '{print $1}')
      [ -n "$task_id" ] || { log "the Task API did not create the task"; exit 1; }
      log "the Task API created task $task_id"
      "$PY" -m meta_harness.cli run start "$task_id" --wait
      git --git-dir "$origin" cat-file -e "mh/$task_id:hello.txt" \
        || { log "expected branch mh/$task_id with hello.txt in $origin"; exit 1; }
      "$PY" -m meta_harness.cli task get "$task_id" | grep -q '"status": "ready"' \
        || { log "expected task $task_id to be ready with its pull request"; exit 1; }
      "$PY" -m meta_harness.cli task get "$task_id" | grep -q 'The review passed' \
        || { log "expected task $task_id to be ready because its review came back clean"; exit 1; }
      grep -F "cloned $reads (main) into" worker.log | grep -qF "/$task_id/run-1/repos/local/reads" \
        || { log "expected the run to clone $reads, the repo it reads, under repos/local/reads. See worker.log"; exit 1; }
      [ -z "$(git --git-dir "$reads" branch --list 'mh/*')" ] \
        || { log "expected no branch pushed to $reads, a repo the task only reads"; exit 1; }
      check_task_events "$task_id"
      log "task $task_id is ready, branch mh/$task_id holds hello.txt, it read $reads, and the event service has its events"
      ;;
    server)
      # A whole task on another server, where the scheduler (make serve at the repo root) places it: that server has
      # room for more task sandboxes than the main one. This machine plays both, as in server-check.
      local origin="$RUNS_DIR/$REF/origin.git" other_runs="$RUNS_DIR/$REF/other-server" task_id
      make_origin "$origin"
      start_agent "$other_runs" "$("$PY" -c 'from meta_harness import clients; print(clients.server_key("mh-server-1"))')" 20
      "$PY" placed_task.py add 127.0.0.1:8306
      task_id=$("$PY" -m meta_harness.cli task create --ref "$REF" --repo "$origin" --path hello.txt \
        --title "Create hello.txt" --description "Create hello.txt containing one short friendly greeting." \
        --check "test -s hello.txt" | awk '{print $1}')
      [ -n "$task_id" ] || { log "the Task API did not create the task"; exit 1; }
      extra_refs=$task_id
      log "the Task API created $task_id; waiting for the scheduler to run it"
      wait_for_status "$task_id" ready
      git --git-dir "$origin" cat-file -e "mh/$task_id:hello.txt" \
        || { log "expected branch mh/$task_id with hello.txt in $origin"; exit 1; }
      "$PY" placed_task.py ran "$task_id" "$other_runs"
      log "the scheduler placed $task_id on another server, and its change came back and is on branch mh/$task_id"
      ;;
    admission)
      # Two tasks on one repo area, submitted through the Task API and started by nobody here: the
      # meta-harness scheduler (make serve at the repo root) admits them one at a time, since both
      # name hello.txt. The second waits until the first's pull request closes: a pull request closed
      # unmerged cancels its task, as the planner's sweep does. Tasks that name no paths would run side by side.
      local origin="$RUNS_DIR/$REF/origin.git" first second
      make_origin "$origin"
      first=$("$PY" -m meta_harness.cli task create --ref "$REF-1" --repo "$origin" --priority 1 --path hello.txt \
        --title "Create hello.txt" --description "Create hello.txt containing one short friendly greeting." \
        --check "test -s hello.txt" | awk '{print $1}')
      second=$("$PY" -m meta_harness.cli task create --ref "$REF-2" --repo "$origin" --path hello.txt \
        --title "Create hello.txt again" --description "Create hello.txt containing one short friendly greeting." \
        --check "test -s hello.txt" | awk '{print $1}')
      [ -n "$first" ] && [ -n "$second" ] || { log "the Task API did not create both tasks"; exit 1; }
      log "the Task API created $first and $second; waiting for the scheduler to run $first"
      wait_for_status "$first" ready
      wait_for_pull_request_hold "$second" "$first"
      "$PY" -m meta_harness.cli task cancel "$first" --reason "the e2e closed its pull request" >/dev/null
      wait_for_status "$second" ready
      check_in_turn "$first" "$second"
      log "the scheduler ran $first, held $second while $first's pull request was open, then ran $second once it closed"
      ;;
    service-restart)
      # A task through the Task API, as in task-api. While its agent runs, the gateway restarts, and then
      # each control-plane service, in the deploy order of deploy/vm/services.sh. The task must still finish
      # with one run, no failed turn, and a ready status. e2e.sh sets FAKE_TURN_SECONDS so the run lasts.
      local origin="$RUNS_DIR/$REF/origin.git" task_id run_pid status=0 service
      make_origin "$origin"
      task_id=$("$PY" -m meta_harness.cli task create --ref "$REF" --repo "$origin" --type feature \
        --title "Create hello.txt" --description "Create hello.txt containing one short friendly greeting." \
        --check "test -s hello.txt" | awk '{print $1}')
      [ -n "$task_id" ] || { log "the Task API did not create the task"; exit 1; }
      log "the Task API created task $task_id"
      "$PY" -m meta_harness.cli run start "$task_id" --wait >"$RUNS_DIR/$REF/run-start.log" 2>&1 &
      run_pid=$!
      wait_for_log "$CANCEL_AT"
      restart_gateway
      for service in events tasks planner scheduler chatroom; do
        stop_service "$service"
        "$ROOT/scripts/services.sh" start
      done
      wait "$run_pid" || status=$?
      cat "$RUNS_DIR/$REF/run-start.log"
      [ "$status" -eq 0 ] || { log "run start ended with status $status"; exit 1; }
      # The review loop adds a review run, so count the runs that are not reviews.
      [ "$(grep '^run: run ' "$RUNS_DIR/$REF/run-start.log" | grep -vc 'tier review')" = 1 ] \
        || { log "expected exactly one run besides the review"; exit 1; }
      grep -q '^run: run 1 on .*: finished' "$RUNS_DIR/$REF/run-start.log" \
        || { log "expected run 1 to finish"; exit 1; }
      ! grep -q 'model call failed' worker.log || { log "a turn failed. See worker.log"; exit 1; }
      "$PY" -m meta_harness.cli task get "$task_id" | grep -q '"status": "ready"' \
        || { log "expected task $task_id to be ready, not stuck"; exit 1; }
      log "task $task_id finished with one run and no failed turn, across a restart of the gateway, events, tasks, planner, scheduler and Chatroom"
      ;;
    stack-restart)
      # The VM stops and starts, as a resize does it, while a task is between its runs: its first run opened the pull
      # request, its review ran, and its workflow waits for the verdict of the person who took the review over. No
      # sandbox is alive then, so a deploy's drain has nothing to wait for. The task must go on where it stood: the
      # verdict makes it ready, with one run besides the review.
      local origin="$RUNS_DIR/$REF/origin.git" task_id
      make_origin "$origin"
      task_id=$("$PY" -m meta_harness.cli task create --ref "$REF" --repo "$origin" --type feature \
        --title "Create hello.txt" --description "Create hello.txt containing one short friendly greeting." \
        --check "test -s hello.txt" | awk '{print $1}')
      [ -n "$task_id" ] || { log "the Task API did not create the task"; exit 1; }
      log "the Task API created task $task_id; waiting for its pull request, to take its review over"
      take_review_over "$task_id"
      wait_for_verdict_wait "$task_id" || exit 1
      "$PY" -m meta_harness.cli scheduler drain on --minutes 10 --reason "the e2e stops the stack"
      wait_for_no_sandbox
      log "stopping the whole stack"
      stop_stack
      log "starting the whole stack again"
      start_stack
      "$PY" -m meta_harness.cli scheduler drain off --reason "the e2e started the stack again"
      wait_for_verdict_wait "$task_id" || { log "expected $task_id to wait where it stood after the restart"; exit 1; }
      review_api "$task_id" verdict '{"verdict": "clean"}' >/dev/null \
        || { log "the Task API did not take the verdict on $task_id's review"; exit 1; }
      wait_for_status "$task_id" ready
      check_one_run "$task_id"
      git --git-dir "$origin" cat-file -e "mh/$task_id:hello.txt" \
        || { log "expected branch mh/$task_id with hello.txt in $origin"; exit 1; }
      log "the whole stack stopped and started while $task_id was between its runs, and the task went on to ready with one run"
      ;;
    planned-goal)
      # A goal with no issue tracker, driven through the planner as the console would (planned_goal.py):
      # planned by a planning task, approved, and run to a pushed branch for each of its tasks. ORIGIN
      # is the bare repo e2e.sh named in the planner's registry before it started the planner.
      [ -n "${ORIGIN:-}" ] || { log "planned-goal needs ORIGIN, the bare repo in the planner's registry"; exit 1; }
      make_origin "$ORIGIN"
      # Planning and runs must finish with Chatroom down. Stop only a copy this check started.
      local status=0
      if [ -n "${E2E_STARTED_CHATROOM:-}" ]; then stop_service chatroom; fi
      "$PY" planned_goal.py "$ORIGIN" || status=$?
      if [ -n "${E2E_STARTED_CHATROOM:-}" ]; then "$ROOT/scripts/services.sh" start; fi
      return "$status"
      ;;
    *) starter ;;
  esac
}

# review_api TASK_ID STEP [BODY]: a person's step on a task's review through the Task API, as the console sends it.
review_api() {
  local body=${3:-}
  [ -n "$body" ] || body='{}'
  curl -fsS -X POST -H "Authorization: Bearer $MH_TASK_API_KEY" -H 'content-type: application/json' \
    -d "$body" "http://127.0.0.1:8302/v1/tasks/$1/review/$2"
}

# take_review_over TASK_ID: claims the task's review as soon as its pull request is open. Its round then waits for a
# verdict. The Task API refuses the claim until the pull request is open.
take_review_over() {
  local tick
  for tick in $(seq 1 240); do
    review_api "$1" claim >/dev/null 2>&1 && { log "took the review of $1 over"; return 0; }
    sleep 0.5
  done
  log "$1 opened no pull request within 2 minutes, so its review could not be taken over"
  "$PY" -m meta_harness.cli task get "$1" | sed 's/^/    /'
  exit 1
}

# wait_for_verdict_wait TASK_ID: waits until the task runs, held only by the verdict of the person who took its
# review over.
wait_for_verdict_wait() {
  local tick
  for tick in $(seq 1 120); do
    if "$PY" -m meta_harness.cli task get "$1" | "$PY" -c '
import json, sys
task = json.load(sys.stdin)
sys.exit(0 if (task["status"], task["waiting_on"]) == ("running", "operator_review") else 1)
'; then
      log "$1 waits for the verdict on its review"
      return 0
    fi
    sleep 1
  done
  log "expected $1 to wait for the verdict on its review"
  "$PY" -m meta_harness.cli task get "$1" | sed 's/^/    /'
  return 1
}

# wait_for_no_sandbox: waits as a deploy's drain does, until no sandbox is alive, and checks that Docker agrees.
wait_for_no_sandbox() {
  local tick alive containers
  for tick in $(seq 1 60); do
    alive=$("$PY" -m meta_harness.cli scheduler sandboxes)
    [ -n "$alive" ] || break
    sleep 1
  done
  [ -z "$alive" ] || { log "expected no sandbox alive while the task is between its runs: $alive"; exit 1; }
  containers=$(docker ps --quiet --filter label=meta-harness.sample=1 | grep -vxF -f <(egress_proxies; echo none) || true)
  [ -z "$containers" ] || { log "the scheduler counts no sandbox alive, but these containers run: $containers"; exit 1; }
  log "no sandbox is alive"
}

# check_one_run TASK_ID: the task has one finished run besides its review, so the restart cost it no other.
check_one_run() {
  local runs
  runs=$("$PY" -m meta_harness.cli events read --task "$1" --type attempt_finished --limit 2000)
  [ "$(grep -vc '"tier": "review"' <<<"$runs")" = 1 ] \
    || { log "expected exactly one run of $1 besides the review:"; sed 's/^/    /' <<<"$runs"; exit 1; }
}

# wait_for_status TASK_ID STATUS: polls the Task API until the task reaches STATUS, for up to 5 minutes.
wait_for_status() {
  local tick status
  for tick in $(seq 1 300); do
    status=$("$PY" -m meta_harness.cli task get "$1" | sed -n 's/.*"status": "\([a-z_]*\)".*/\1/p' | head -n 1)
    [ "$status" = "$2" ] && { log "$1 is $2"; return 0; }
    case "$status" in failed|canceled) log "$1 ended $status"; exit 1 ;; esac
    sleep 1
  done
  log "$1 did not become $2 within 5 minutes (it is $status)"
  exit 1
}

# wait_for_pull_request_hold SECOND FIRST: SECOND is queued, held because FIRST's pull request on its paths is open.
wait_for_pull_request_hold() {
  local tick
  for tick in $(seq 1 60); do
    if "$PY" -m meta_harness.cli task get "$1" | "$PY" -c '
import json, sys
task = json.load(sys.stdin)
held = task.get("held") or {}
opened = (held.get("detail") or {}).get("pull_requests") or {}
sys.exit(0 if task["status"] == "queued" and held.get("kind") == "repo_area" and sys.argv[1] in opened else 1)
' "$2"; then
      log "$1 waits for the open pull request of $2"
      return 0
    fi
    sleep 1
  done
  log "expected $1 to be queued and held by the open pull request of $2"
  "$PY" -m meta_harness.cli task get "$1" | sed 's/^/    /'
  exit 1
}

# check_in_turn FIRST SECOND: SECOND started running only once FIRST's pull request had closed. A task holds its
# paths until its pull request merges or closes, so no second change to the same files is written meanwhile.
check_in_turn() {
  local first_ended second_running
  first_ended=$("$PY" -m meta_harness.cli events read --task "$1" --type task_status_changed \
    | grep '"to": "canceled"' | awk '{print $1}' | head -n 1)
  second_running=$("$PY" -m meta_harness.cli events read --task "$2" --type task_status_changed \
    | grep '"to": "running"' | awk '{print $1}' | head -n 1)
  [ -n "$first_ended" ] && [ -n "$second_running" ] && [ "$second_running" -gt "$first_ended" ] \
    || { log "expected $2 to start after $1's pull request closed (positions $first_ended and $second_running)"; exit 1; }
}

# make_origin PATH: a bare repo with one commit on main, standing in for the code host.
make_origin() {
  local origin=$1 seed="$1.seed"
  git init --quiet --bare --initial-branch=main "$origin"
  git init --quiet --initial-branch=main "$seed"
  printf '# demo repo\n\nA repo the repo demo clones.\n' >"$seed/README.md"
  git -C "$seed" add README.md
  git -C "$seed" -c user.name=demo -c user.email=demo@localhost commit --quiet -m "first commit"
  git -C "$seed" push --quiet "$origin" main
}

# make_checkout_origin PATH: a bare repo whose main is this checkout as it stands, uncommitted changes and
# all, standing in for the code host, so the sandbox's checks run on the code under test.
make_checkout_origin() {
  local origin=$1 seed="$1.seed" root
  root=$(git -C "$ROOT" rev-parse --show-toplevel)
  git init --quiet --bare --initial-branch=main "$origin"
  git init --quiet --initial-branch=main "$seed"
  # Every tracked file, and untracked ones git does not ignore, as they are now.
  (cd "$root" && git ls-files -z --cached --others --exclude-standard | xargs -0 tar -cf - 2>/dev/null) | tar -xf - -C "$seed"
  git -C "$seed" add --all
  git -C "$seed" -c user.name=demo -c user.email=demo@localhost commit --quiet -m "the checkout under test"
  git -C "$seed" push --quiet "$origin" main
}

# check_task_events TASK_ID: the event service holds the task's events, from the task service and the
# run service. The run service sends them through its outbox, so give it a few seconds.
check_task_events() {
  local wanted="task_created task_status_changed task_routed turn_started model_call run_finished attempt_finished pull_request_opened pull_request_checks review_submitted pull_request_reviewed"
  local out missing tick
  for tick in $(seq 1 20); do
    out=$("$PY" -m meta_harness.cli events read --task "$1" --limit 2000)
    missing=
    for type in $wanted; do
      grep -q " $type " <<<"$out" || missing="$missing $type"
    done
    [ -z "$missing" ] && { log "the event service holds $(wc -l <<<"$out" | tr -d ' ') events for $1"; return 0; }
    sleep 0.5
  done
  log "the event service is missing these events for $1:$missing"
  exit 1
}

# The stack file lists "name pid" for each service `up` started.
stack_pid() {
  [ -f "$STACK_DIR/pids" ] || return 0
  awk -v name="$1" '$1 == name { print $2 }' "$STACK_DIR/pids" | tail -n 1
}
stack_alive() { local pid; pid=$(stack_pid "$1"); [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; }

cmd_up() {
  if stack_alive worker; then
    log "the stack is already up. Logs are in $PWD/$STACK_DIR. Run: make down"
    return 0
  fi
  install
  mkdir -p "$STACK_DIR"
  # Keep the file: after a worker was killed, `up` starts only a new worker, and
  # `down` still needs the ids of the services an earlier `up` started.
  touch "$STACK_DIR/pids"
  # If startup fails partway, stop what this command started.
  up_failed() {
    [ -z "$worker_pid" ] || kill -TERM -- "-$worker_pid" 2>/dev/null || true
    cmd_down
  }
  trap '[ $? -eq 0 ] || up_failed' EXIT
  start_temporal "$STACK_DIR/temporal.log"
  [ -z "$temporal_pid" ] || echo "temporal $temporal_pid" >>"$STACK_DIR/pids"
  start_redis_if_needed "$STACK_DIR/redis.log"
  [ -z "$redis_pid" ] || echo "redis $redis_pid" >>"$STACK_DIR/pids"
  start_gateway "$STACK_DIR/gateway.log"
  [ -z "$gateway_pid" ] || echo "gateway $gateway_pid" >>"$STACK_DIR/pids"
  start_egress
  start_worker "$STACK_DIR/worker.log"
  echo "worker $worker_pid" >>"$STACK_DIR/pids"
  log "the stack is up. Worker log: $PWD/$STACK_DIR/worker.log"
  log "Temporal web UI: $TEMPORAL_UI_URL"
  log "next: make task TASK=\"...\" REF=<name>, then make down when you are done"
}

cmd_down() {
  local name pid second
  remove_sandboxes
  mkdir -p "$STACK_DIR"
  stop_egress "$STACK_DIR/egress-proxy.log"
  if [ ! -s "$STACK_DIR/pids" ]; then
    log "the stack is not up"
    return 0
  fi
  # Stop in reverse start order: worker, gateway, Redis, Temporal.
  for name in worker gateway redis temporal; do
    pid=$(stack_pid "$name")
    [ -n "$pid" ] || continue
    kill -TERM -- "-$pid" 2>/dev/null || true
    for second in $(seq 1 15); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    log "$name stopped"
  done
  : >"$STACK_DIR/pids"
}

cmd_task() {
  if ! stack_alive worker; then
    log "the stack is not up. Run: make up"
    exit 1
  fi
  check_ref
  check_docker
  build_image
  start_egress
  trap 'remove_sandboxes "$REF"' EXIT
  trap 'exit 130' INT TERM
  local status=0
  starter --follow || status=$?
  # The starter exits 3 for a canceled task. A cancel is an outcome, not an error here.
  [ "$status" -eq 3 ] && return 0
  return "$status"
}

# The per-run sandbox network rules, checked from inside a throwaway per-run sandbox. No model call.
cmd_egress_check() {
  install
  stop_checked() {
    remove_sandboxes
    [ -z "$egress_started" ] || stop_egress egress-proxy.log
    [ -z "$gateway_pid" ] || stop_group "$gateway_pid" gateway
    [ -z "$redis_pid" ] || stop_group "$redis_pid" Redis
  }
  trap stop_checked EXIT
  trap 'exit 130' INT TERM
  start_redis_if_needed redis.log
  start_gateway gateway.log
  start_egress
  "$PY" -m meta_harness.run_service.egress_check
}

agent_up() { curl -fsS "http://127.0.0.1:8306/health" >/dev/null 2>&1; }

# start_agent RUNS KEY [ROOM]: the sandbox agent of another server, whose part this machine plays: with its own folder of
# runs, its own key and room for ROOM task sandboxes, and none of the main server's secrets.
start_agent() {
  ! agent_up || { log "a sandbox agent already answers on port 8306. Stop it and run this again"; exit 1; }
  log "starting the sandbox agent on port 8306, log: $PWD/sandbox-agent.log"
  local secrets
  secrets=$("$PY" -c 'from meta_harness import environment; print(*(one.name for one in environment.secrets()))')
  set -m
  (
    # One name each.
    # shellcheck disable=SC2086
    unset $secrets
    export RUNS_DIR=$1 MH_SERVICE_KEYS="control:$2" MH_MAX_SANDBOXES=${3:-1}
    exec nohup "$PY" -m meta_harness.cli sandbox-agent serve
  ) >sandbox-agent.log 2>&1 </dev/null &
  agent_pid=$!
  set +m
  wait_for "the sandbox agent" agent_up "$agent_pid" sandbox-agent.log
}

# A run whose task sandbox is on another server (server_run.py). Both servers are this machine: they share its Docker,
# and each has its own folder of runs.
cmd_server_check() {
  check_ref
  install
  stop_checked() {
    [ -z "$agent_pid" ] || stop_group "$agent_pid" "sandbox agent"
    remove_sandboxes
    [ -z "$egress_started" ] || stop_egress egress-proxy.log
    [ -z "$gateway_pid" ] || stop_group "$gateway_pid" gateway
    [ -z "$redis_pid" ] || stop_group "$redis_pid" Redis
  }
  trap stop_checked EXIT
  trap 'exit 130' INT TERM
  local database
  database=$("$PY" -c 'from meta_harness.run_service.sandbox import DATABASE_IMAGE; print(DATABASE_IMAGE)')
  # The agent pulls no image, so a run's database image is here before it starts.
  docker image inspect "$database" >/dev/null 2>&1 || with_retries docker pull --quiet "$database" >/dev/null
  start_redis_if_needed redis.log
  start_gateway gateway.log
  start_egress
  MH_SERVERS_KEY=$("$PY" -c 'import secrets; print(secrets.token_hex(32))')
  export MH_SERVERS_KEY
  start_agent "$RUNS_DIR/$REF/other-server" \
    "$("$PY" -c 'from meta_harness import clients; print(clients.server_key("mh-server-1"))')"
  make_origin "$RUNS_DIR/$REF/origin.git"
  # With no service key it asks no scheduler, which this check does not start.
  env -u MH_SERVICE_KEY "$PY" server_run.py "$REF" 127.0.0.1:8306 "$RUNS_DIR/$REF/other-server" "$RUNS_DIR/$REF/origin.git"
}

# The pieces a long-lived host (the cloud VM) runs under systemd instead of `up`:
#   stack.sh images   build the per-run sandbox image and the egress proxy image
#   stack.sh egress   start the egress proxy container and its network, and leave them running
#   stack.sh egress-retire [SECONDS]   remove the proxies a replacement retired, once their connections end
cmd_images() {
  check_docker
  build_image
}

cmd_egress() {
  check_docker
  start_egress
  egress_started=
}

case "${1:-}" in
  egress-settings) egress_settings ;;
  run) cmd_run ;;
  up) cmd_up ;;
  down) cmd_down ;;
  task) cmd_task ;;
  egress-check) cmd_egress_check ;;
  server-check) cmd_server_check ;;
  images) cmd_images ;;
  egress) cmd_egress ;;
  egress-retire) egress_retire "${2:-0}" "${3:-}" ;;
  *) echo "usage: stack.sh run|up|down|task|egress-check|server-check|images|egress|egress-retire|egress-settings" >&2; exit 2 ;;
esac
