#!/usr/bin/env bash
# Brings the meta-harness VM to its running state. The VM's startup script (deploy/vm/startup.sh) runs
# it at every boot, and again for each deploy that updates the running VM in place. It is safe to run
# any number of times.
#
# At boot it starts everything. A deploy's update (MH_DEPLOY_MODE=update) keeps the VM serving
# (update_services in services.sh): Postgres and Temporal keep running, and each service the edge calls starts
# beside its old copy, one at a time, each serving before the next. Running sandboxes are containers, so they keep going, and the run
# activity re-attaches to them when the worker comes back. When any step of an update fails, rollback
# (services.sh) puts the previous commit back and restarts what the update restarted; the script then
# exits 3, or 4 when the rollback could not make every service healthy. A deploy whose smoke task failed goes
# back to the commit before it the same way (MH_DEPLOY_MODE=rollback): an update to that commit.
#
# The VM runs what a developer's machine runs: Postgres, the Temporal dev server (its history in a
# file on the disk), Redis for run grants, the HTTP Gateway, the event service, task service, planner,
# scheduler, Chatroom, the run worker, its per-run sandboxes and the egress proxy. Each is a systemd unit
# from deploy/vm/units, so it restarts after a crash or a reboot. Each commit runs from a release of its own,
# /opt/meta-harness-releases/<commit>, with its own virtual environment, and the units start from the link
# /opt/meta-harness-current (services.sh): a process keeps the tree it started from until it restarts. Secrets come from Secret Manager into
# /etc/meta-harness/env, readable by root and the mh user only. Everything that must outlive the VM
# is under /var/lib/meta-harness, the data disk the startup script mounted.

# -E: functions inherit the ERR trap that rolls an update back.
set -eEuo pipefail
REF=${1:-$(curl -fs -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/attributes/mh-ref" || echo main)}
PROJECT=$(curl -fs -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/project/project-id")
HOME_DIR=/opt
MH=$HOME_DIR/meta-harness
GW=$HOME_DIR/ai-api-unified-http
STATE=/var/lib/meta-harness
ETC=/etc/meta-harness
log() { echo "[boot] $*"; }
# When this run began: a boot's window for System health starts then (deploy_window).
STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)

log "packages"
export DEBIAN_FRONTEND=noninteractive
if ! command -v docker >/dev/null || ! command -v redis-server >/dev/null; then
  apt-get update -q
  apt-get install -y -q git make curl jq ca-certificates python3 docker.io redis-server
fi
systemctl enable --now docker redis-server
# fetch_archive URL SHA256 FILE: downloads a release archive to FILE and checks its SHA-256 against the hash
# written in this script. A wrong hash stops the boot, and the log names the file that failed. The archive is
# unpacked by the caller, never run.
fetch_archive() {
  local url=$1 sha=$2 file=$3
  curl -sSfL --retry 3 -o "$file" "$url"
  if ! echo "$sha  $file" | sha256sum --check --status; then
    log "the SHA-256 of $file does not match the hash in boot.sh (downloaded from $url). Nothing was installed."
    return 1
  fi
}
TOOLS_TMP=$(mktemp -d)
trap 'rm -rf "$TOOLS_TMP"' EXIT
UV_VERSION=0.12.5
UV_SHA256=68a509da24b06b4223a1c0175fb5eb5bc79342b76cbeff0cfe51ac3f5b17b6b2
if [ ! -x /usr/local/bin/uv ]; then
  fetch_archive "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" \
    "$UV_SHA256" "$TOOLS_TMP/uv.tar.gz"
  tar -xzf "$TOOLS_TMP/uv.tar.gz" -C /usr/local/bin --strip-components=1 \
    uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx
fi
TEMPORAL_VERSION=1.10.0
TEMPORAL_SHA256=521f461f3d108902763bb71e85cd0fd382dc9357b59604ae03da6ae734d16890
if [ ! -x /usr/local/bin/temporal ]; then
  fetch_archive "https://github.com/temporalio/cli/releases/download/v${TEMPORAL_VERSION}/temporal_cli_${TEMPORAL_VERSION}_linux_amd64.tar.gz" \
    "$TEMPORAL_SHA256" "$TOOLS_TMP/temporal.tar.gz"
  mkdir -p /usr/local/temporal/bin
  tar -xzf "$TOOLS_TMP/temporal.tar.gz" -C /usr/local/temporal/bin temporal
  ln -sf /usr/local/temporal/bin/temporal /usr/local/bin/temporal
fi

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

log "the mh user"
id mh >/dev/null 2>&1 || useradd --create-home --shell /bin/bash mh
usermod -aG docker mh
# The services that answer requests (the HTTP Gateway, the planner, Chatroom, and the task, event and scheduler services)
# run as mh-svc, which is outside the docker group: access to Docker is control of this machine, and none of
# them needs it (VL-14400). It is in the mh group, so it reads the environment file, the repo registry, the
# GitHub App keys and the checkouts, and writes none of them.
id mh-svc >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin mh-svc
usermod -aG mh mh-svc
if id -nG mh-svc | tr ' ' '\n' | grep -qx docker; then
  log "the mh-svc user is in the docker group, which gives the services that answer requests control of this machine. Take it out (gpasswd -d mh-svc docker) and deploy again."
  false
fi

# Poetry, for the HTTP Gateway. Its Python goes in /opt, not root's home, so the mh user can run it.
if ! sudo -u mh /usr/local/bin/poetry --version >/dev/null 2>&1; then
  UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin \
    /usr/local/bin/uv tool install --force --python 3.12 poetry==2.1.4
  chmod -R a+rX /opt/uv-python /opt/uv-tools
fi
mkdir -p "$STATE/runs" "$STATE/postgres" "$STATE/programs" "$ETC"
chown mh:mh "$STATE" "$STATE/runs" "$STATE/programs"
# What the HTTP Gateway writes, its cost log and artifacts (deploy/vm/units/mh-gateway.service), in a directory
# mh-svc owns. A cost log from when it was in the gateway's checkout is copied here once, to keep its history.
install -d -o mh-svc -g mh -m 750 "$STATE/gateway"
if [ -f "$GW/cost-events.jsonl" ] && [ ! -e "$STATE/gateway/cost-events.jsonl" ]; then
  install -o mh-svc -g mh -m 640 "$GW/cost-events.jsonl" "$STATE/gateway/cost-events.jsonl"
fi

MODE=${MH_DEPLOY_MODE:-boot}
PREVIOUS=${MH_PREVIOUS_COMMIT:-}
# shellcheck source=deploy/vm/services.sh
source "$(dirname "${BASH_SOURCE[0]}")/services.sh"
# The commit the units run, once they run from releases: the clone's can be one that never ran.
PREVIOUS=$(running_commit) || PREVIOUS=${MH_PREVIOUS_COMMIT:-}
# From here on, a failed update goes back to the commit it replaced. A boot has nothing to go back to.
[ "$MODE" = boot ] || trap rollback ERR

log "code at $REF ($MODE)"
# This script runs as root and the checkouts belong to mh, which git refuses without a safe.directory
# entry. It goes in the system config, because the startup script that runs this has no HOME.
for dir in "$MH" "$GW"; do
  git config --system --get-all safe.directory 2>/dev/null | grep -qx "$dir" || git config --system --add safe.directory "$dir"
done
# checkout DIR URL REF: the repo at that ref, cloned first when it is not there.
checkout() {
  local dir=$1 url=$2 ref=$3
  [ -d "$dir/.git" ] || git clone -q "$url" "$dir"
  git -C "$dir" fetch -q origin "$ref"
  git -C "$dir" checkout -q -f FETCH_HEAD
  chown -R mh:mh "$dir"
}
checkout "$MH" https://github.com/davecthomas/meta-harness.git "$REF"
REL=$(release_dir "$(git -C "$MH" rev-parse HEAD)")
# The HTTP Gateway runs with the provider keys, and none of this repo's checks covers its code. So the VM runs
# the one image of it this checkout names (deploy/vm/gateway.ref, which only an operator's merge changes), by
# version and digest: the image the gateway's CI built for that release, never a newer one.
GW_REL=$(tr -d '[:space:]' <"$MH/deploy/vm/gateway.ref")
if ! gateway_image "$GW_REL" || ! [[ "$GW_REL" =~ :[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}$ ]]; then
  log "deploy/vm/gateway.ref must name the gateway's image by version and digest, as $GATEWAY_IMAGE_REPO:2.3.0@sha256:<64 hex characters>, and holds '$GW_REL'. The gateway's publish run prints the line to use. Fix the file and deploy again."
  # A failing command, not exit: that is what rolls an update back.
  false
fi
log "the HTTP Gateway at $GW_REL"

log "secrets from Secret Manager into $ETC/env"
# read_secret NAME: the secret's value on stdout. A read that fails is tried again, five times over about a
# minute, before it counts as failed: Secret Manager and the metadata server both have brief outages. Returns
# 2, with nothing more tried, when the secret or its version does not exist.
SECRET_WAITS=(2 4 8 16 32)
read_secret() {
  local name=$1 try value err
  err=$(mktemp)
  for try in 0 1 2 3 4; do
    if value=$(gcloud secrets versions access latest --secret="$name" --project="$PROJECT" 2>"$err"); then
      rm -f "$err"
      printf '%s' "$value"
      return 0
    fi
    if grep -q "NOT_FOUND" "$err"; then
      rm -f "$err"
      return 2
    fi
    log "reading the secret $name failed (try $((try + 1)) of 5): $(tr '\n' ' ' <"$err" | cut -c1-200)" >&2
    [ "$try" -lt 4 ] && sleep "${SECRET_WAITS[$try]}"
  done
  rm -f "$err"
  return 1
}
# secret NAME: a secret the deployment cannot run without. A missing, unreadable or empty one stops the boot,
# and rolls an update back, saying which: a service started with an empty key fails later and less clearly.
secret() {
  local value
  if ! value=$(read_secret "$1") || [ -z "$value" ]; then
    log "the secret $1 could not be read or is empty. Give it a value (gcloud secrets versions add $1 --data-file=- --project=$PROJECT), check that the VM's service account may read it, and deploy again." >&2
    return 1
  fi
  printf '%s' "$value"
}
# optional_secret NAME: a secret a deployment may leave without a value. Nothing when it does not exist; a
# read that fails for any other reason stops the boot, so an outage never turns a feature off quietly.
optional_secret() {
  local value code=0
  value=$(read_secret "$1") || code=$?
  if [ "$code" -eq 1 ]; then
    log "the optional secret $1 exists but could not be read. Check the VM's service account may read it, and deploy again." >&2
    return 1
  fi
  printf '%s' "$value"
}
umask 077
{
  pw=$(secret MH_POSTGRES_PASSWORD)
  service_key=$(secret MH_SERVICE_KEY)
  gateway_key=$(secret MH_GATEWAY_API_KEY)
  echo "MH_POSTGRES_PASSWORD=$pw"
  echo "MH_DATABASE_URL=postgresql://mh:$pw@127.0.0.1:5444/mh"
  echo "MH_SERVICE_KEYS=service:$service_key"
  echo "MH_SERVICE_KEY=$service_key"
  # Which GitHub App serves which repo owner is this deployment's data, from the MH_GITHUB_APPS secret:
  # owner=app_id pairs, comma-separated. Each owner's key is the secret MH_GITHUB_APP_KEY_<owner>.
  apps=
  # Read into a variable first: a failed read inside the loop's word list would go unnoticed.
  github_apps=$(secret MH_GITHUB_APPS)
  for pair in ${github_apps//,/ }; do
    owner=${pair%%=*}
    app_key=$(secret "MH_GITHUB_APP_KEY_$owner")
    printf '%s\n' "$app_key" >"$ETC/github-app-$owner.pem.new"
    apps="$apps${apps:+,}$pair:$ETC/github-app-$owner.pem"
  done
  echo "MH_GITHUB_APPS=$apps"
  echo "MH_REPOS_CONFIG=$ETC/repos.json"
  # The Jira tracker's sign-in, when the deployment has one: both or neither, since one alone signs in nothing.
  jira_email=$(optional_secret MH_JIRA_EMAIL)
  jira_token=$(optional_secret MH_JIRA_TOKEN)
  if [ -n "$jira_email" ] && [ -n "$jira_token" ]; then
    echo "MH_JIRA_EMAIL=$jira_email"
    echo "MH_JIRA_TOKEN=$jira_token"
  fi
  # An operator's own GitHub connection, when the deployment has one: the OAuth app's id and secret and the key
  # stored tokens are encrypted with. All three or none: with one missing, connecting stays off.
  github_oauth_id=$(optional_secret MH_GITHUB_OAUTH_CLIENT_ID)
  github_oauth_secret=$(optional_secret MH_GITHUB_OAUTH_CLIENT_SECRET)
  github_token_key=$(optional_secret MH_GITHUB_TOKEN_KEY)
  if [ -n "$github_oauth_id" ] && [ -n "$github_oauth_secret" ] && [ -n "$github_token_key" ]; then
    echo "MH_GITHUB_OAUTH_CLIENT_ID=$github_oauth_id"
    echo "MH_GITHUB_OAUTH_CLIENT_SECRET=$github_oauth_secret"
    echo "MH_GITHUB_TOKEN_KEY=$github_token_key"
  fi
  # The commit's version, worked out from main's history (versioning.py), for every service.
  # versioning.py is a file a task's pull request can change, so it runs as mh, not as root, and what it
  # prints is used only when it is a version: anything else would be written into the services' environment.
  version=$(sudo -u mh python3 "$MH/src/meta_harness/versioning.py" 2>/dev/null || true)
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || version=$(head -n 1 "$MH/VERSION" | tr -cd '0-9.')
  echo "MH_VERSION=$version"
  # The console's addresses, from the VM's metadata (deploy/terraform/release/main.tf), for the links the services
  # write to a task's or a goal's page. A VM from before the metadata had them reads none, and writes no link.
  console_origin=$(curl -fs -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/mh-console-origin" || true)
  echo "MH_CONSOLE_ORIGIN=$console_origin"
  # The most runs at once, worked out from this VM's memory by the one rule (src/meta_harness/capacity.py), so the
  # machine type in deploy/terraform/release/variables.tf is the only edit a resize needs. capacity.py is a file a
  # task's pull request can change, so it runs as mh, and what it prints is used only when it is a number.
  slots=$(sudo -u mh python3 -I "$MH/src/meta_harness/capacity.py" || true)
  if ! [[ "$slots" =~ ^[1-9][0-9]*$ ]]; then
    log "capacity.py printed '$slots', not how many runs this VM holds. Pick a machine type with more memory in deploy/terraform/release/variables.tf, or fix capacity.py." >&2
    false
  fi
  echo "MH_MAX_SANDBOXES=$slots"
  # The secret each added server's key is made from (src/meta_harness/clients.py server_key). Until the platform stack
  # has made it there are no added servers, and an empty one says so.
  servers_key=$(optional_secret MH_SERVERS_KEY)
  echo "MH_SERVERS_KEY=$servers_key"
  # Every run gets a Postgres beside its sandbox, for its task's tests, unless its harness profile says otherwise.
  echo "MH_SANDBOX_SERVICES=postgres"
  # Each into a variable first: echo "NAME=$(secret NAME)" succeeds whatever the read did, and wrote an
  # empty key that only the smoke task found, after the window in which an update rolls back.
  anthropic_key=$(secret ANTHROPIC_API_KEY)
  openai_key=$(secret OPENAI_API_KEY)
  gemini_key=$(secret GOOGLE_GEMINI_API_KEY)
  # Jev's key, for the router's second classifier (docs/technical-design.md). Optional: with none, the
  # router skips Jev.
  typesafe_key=$(optional_secret TYPESAFE_API_KEY)
  echo "ANTHROPIC_API_KEY=$anthropic_key"
  echo "OPENAI_API_KEY=$openai_key"
  echo "GOOGLE_GEMINI_API_KEY=$gemini_key"
  echo "TYPESAFE_API_KEY=$typesafe_key"
  echo "HTTP_API_KEYS=meta-harness:$gateway_key"
  echo "GATEWAY_API_KEY=$gateway_key"
  echo "GATEWAY_URL=http://127.0.0.1:8080"
  echo "HTTP_REDIS_URL=redis://127.0.0.1:6379/0"
  # Each user's own model keys (docs/technical-design.md, "Users"): the planner writes a user's key to Secret Manager,
  # and the gateway reads it from there for a call that names that user's profile. Both read these.
  echo "MH_USER_KEYS=gcp:$PROJECT"
  echo "HTTP_SECRET_BACKEND=gcp"
  echo "HTTP_SECRET_GCP_PROJECT=$PROJECT"
  echo "TEMPORAL_ADDRESS=127.0.0.1:7233"
  # AI_MODELS_CONFIG is not shared. The worker's models.json holds the router's harness candidates, which
  # only the classify-only router can read; the HTTP Gateway reads its own config/models.json. Each unit
  # that needs the variable sets it (deploy/vm/units/mh-worker.service).
  echo "RUNS_DIR=$STATE/runs"
  # Where mh-images.service writes each built image's programs, and the planner, which cannot use Docker,
  # reads them for a harness profile's bash allowlist (src/meta_harness/config/programs.py).
  echo "MH_IMAGE_PROGRAMS_DIR=$STATE/programs"
  # Router tiers, harness profiles and the repo registry are the versions operators edit in the console,
  # seeded from the files on the first read.
  echo "MH_CONFIG_SOURCE=db"
  # The deployment's own project: the cost service keeps only its rows of the Google Cloud bill, and runs its
  # queries here, where the VM may run them (the platform stack's vm_runs_queries).
  echo "MH_PROJECT=$PROJECT"
  # Where the cost service reads the bill (deploy/README.md, Cloud costs): the MH_BILLING_EXPORT_TABLE secret's
  # dataset, table or view when the deployment gives it a value, else this project's billing_export dataset,
  # in which the cost service finds the export's table.
  billing_export=$(optional_secret MH_BILLING_EXPORT_TABLE)
  echo "MH_BILLING_EXPORT_TABLE=${billing_export:-$PROJECT.billing_export}"
} >"$ETC/env.new"
repos_config=$(secret MH_REPOS_CONFIG)
printf '%s\n' "$repos_config" >"$ETC/repos.json.new"
mv "$ETC/env.new" "$ETC/env"
mv "$ETC/repos.json.new" "$ETC/repos.json"
# Postgres's own settings, which docker run reads with --env-file (units/mh-postgres.service), so its password is on
# no command line: the journal records each process's, and the Ops Agent sends the journal to Cloud Logging. Root's
# alone, as umask 077 makes it.
printf 'POSTGRES_USER=mh\nPOSTGRES_PASSWORD=%s\nPOSTGRES_DB=mh\n' "$pw" >"$ETC/postgres.env.new"
mv "$ETC/postgres.env.new" "$ETC/postgres.env"
for new in "$ETC"/github-app-*.pem.new; do mv "$new" "${new%.new}"; done
chown root:mh "$ETC"/env "$ETC"/repos.json "$ETC"/github-app-*.pem
chmod 640 "$ETC"/env "$ETC"/repos.json "$ETC"/github-app-*.pem
umask 022

log "dependencies"
install_dependencies

# Before any service starts: a run's sandbox must not reach them on this machine (deploy/vm/host-firewall.sh).
log "host firewall"
"$MH/deploy/vm/host-firewall.sh"
# /run starts empty at every boot. An enabled Chatroom slot must wait for this boot's firewall.
touch /run/mh-host-firewall-ready
# Two copies of a service share a port while one replaces the other (src/meta_harness/handover.py). A call waiting
# to be accepted by the one that stops moves to the other, so no call is dropped as its socket closes.
echo "net.ipv4.tcp_migrate_req = 1" >/etc/sysctl.d/60-mh-gateway.conf
sysctl -q -p /etc/sysctl.d/60-mh-gateway.conf

log "systemd units"
# A boot starts every unit on this commit's release. An update moves the link once its migrations ran
# (update_services); the first update to releases has no link yet, and the new units need one.
if [ "$MODE" = boot ] || [ ! -L "$CURRENT" ]; then
  use_release "$REL"
fi
install_units
# The serving slot of the gateway and of each service is enabled by its swap (swap_slot).
systemctl enable mh-postgres mh-temporal mh-images mh-egress mh-migrate mh-worker

if [ "$MODE" = boot ]; then
  # A boot starts everything.
  systemctl restart mh-postgres mh-temporal
  systemctl restart mh-images mh-egress mh-migrate
  # A boot has nothing to roll back to: a service that does not start is logged, and the rest start all the same,
  # so the drain below still ends. The boot then fails, naming it.
  started=0
  swap_gateway "$GW_REL" || { log "the gateway did not start in a slot"; started=1; }
  swap_services keep-going || started=1
  systemctl restart mh-worker
  # Every service started at once: what they logged meanwhile is the boot's, and never a defect.
  deploy_window started "" "$STARTED_AT"
  deploy_window ended booted
  # A deploy that replaced the VM drained the scheduler first; this VM ends the drain once it is up.
  drained=
  for try in $(seq 1 30); do bash "$MH/deploy/vm/drain.sh" off && { drained=1; break; }; sleep 5; done
  [ -n "$drained" ] || log "could not end the drain: run deploy/vm/drain.sh off once the scheduler is up"
  prune_releases || log "could not remove the old releases: the next update tries again"
  prune_gateway_releases || log "could not remove the old gateway releases: the next update tries again"
else
  update_services "$MODE"
fi
# After the code is checked out, so the config is this commit's. In a || list, a failure stops nothing.
ops_agent || log "ops agent: not installed or not configured; logs stay in the VM's journal"
serving=
for name in gateway $SLOTTED; do serving+="$name slot $(serving_slot "$name"), "; done
log "done: $serving$(systemctl is-active mh-postgres mh-temporal mh-worker | tr '\n' ' ')"
# A boot whose services did not all start fails last, once everything that could start has.
[ "${started:-0}" = 0 ] || { log "a service did not start in a slot: see above"; exit 1; }
