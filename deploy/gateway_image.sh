#!/usr/bin/env bash
# The HTTP Gateway's image, for CI (.github/workflows/gateway-image.yml). The VM runs the image deploy/vm/gateway.ref
# names, by version and digest (deploy/vm/units/mh-gateway@.service).
#
#   deploy/gateway_image.sh smoke REF   starts REF as the VM's unit does, with Muxxy's launcher, and checks that it
#                                       answers /health on its shared port and its own, serves every gateway route
#                                       Muxxy calls, and stops when told to. It has no provider key, so no model is
#                                       called.
#   deploy/gateway_image.sh newest      prints the newest published release, as version=, ref=, pinned= and newer=
#                                       lines for $GITHUB_OUTPUT.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# The image's name comes from the pin itself, repo:version@digest, so it is written in one place.
PIN=$(tr -d '[:space:]' <"$ROOT/deploy/vm/gateway.ref")
REPO=${PIN%%:*}
REGISTRY=${REPO%%/*}
REGISTRY_NAME=${REPO#*/}
# Redis, so run grants and cost rollups start as they do on the VM. Pinned by digest, on a port of its own.
REDIS=redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe
REDIS_PORT=6390
# The gateway routes Muxxy calls: src/meta_harness/ai.py, user_keys.py, run_service/run_grants.py and routing.py, and
# the harness's model client (images/harness-pi/extension/model-client.ts). Talk's /v1/speech-to-speech is a WebSocket,
# which the gateway's OpenAPI document does not list; its capabilities route stands for it.
ROUTES=(
  /v1/catalog
  /v1/completions
  /v1/conversations/turn
  /v1/embeddings
  '/v1/model-profiles/{profile_id}'
  /v1/route
  /v1/run-grants
  '/v1/run-grants/{run_id}'
  /v1/speech-to-speech/capabilities
  /v1/structured
  /v1/transcriptions
  /v1/transcriptions/engines
)
SMOKE=mh-gateway-smoke

# health PORT: waits up to two minutes for the gateway to answer /health on PORT.
health() {
  for _ in $(seq 1 60); do
    curl -fsS "http://127.0.0.1:$1/health" >/dev/null 2>&1 && return 0
    sleep 2
  done
  echo "the gateway did not answer /health on port $1. Its log:" >&2
  docker logs "$SMOKE" 2>&1 | tail -n 40 >&2
  return 1
}

smoke() {
  local ref=$1 work
  work=$(mktemp -d)
  # Expanded now, on purpose: the trap runs at exit, once the function's own variables are gone.
  # shellcheck disable=SC2064
  trap "docker rm -f $SMOKE $SMOKE-redis >/dev/null 2>&1; rm -rf '$work'" EXIT
  # The container's user writes the cost log here, as mh-svc does on the VM.
  chmod 777 "$work"
  cp "$ROOT/src/meta_harness/handover.py" "$work/serve.py"
  docker pull -q "$ref" >/dev/null
  docker run -d --name "$SMOKE-redis" --network host "$REDIS" redis-server --port "$REDIS_PORT" --save '' >/dev/null
  # The VM unit's flags, with a short grace so the stop below ends quickly.
  docker run -d --name "$SMOKE" --init --network host \
    --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    -e HTTP_API_KEYS=meta-harness:smoke -e "HTTP_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/0" \
    -e HTTP_COST_LOG_PATH=/state/cost-events.jsonl -e HTTP_ARTIFACT_DIR=/state/artifacts \
    --volume "$work:/state" \
    --volume "$work/serve.py:/opt/mh-gateway-serve.py:ro" \
    --entrypoint /venv/bin/python "$ref" -P /opt/mh-gateway-serve.py 8080 5 --own 8081 >/dev/null
  health 8081
  health 8080
  curl -fsS http://127.0.0.1:8080/openapi.json >"$work/openapi.json"
  python3 - "$work/openapi.json" "${ROUTES[@]}" <<'EOF'
import json
import sys

served = set(json.load(open(sys.argv[1]))["paths"])
missing = [route for route in sys.argv[2:] if route not in served]
if missing:
    sys.exit(f"the gateway image does not serve these routes Muxxy calls: {', '.join(missing)}")
print(f"the gateway image serves all {len(sys.argv) - 2} routes Muxxy calls")
EOF
  # A stop must end the container, as an update's swap stops the old slot.
  docker stop --time 30 "$SMOKE" >/dev/null
  [ "$(docker inspect --format '{{.State.Running}}' "$SMOKE")" = false ]
  echo "the gateway image $ref starts with Muxxy's launcher, answers on both ports and stops when told to"
}

newest() {
  local token tags version digest pinned
  token=$(curl -fsS --retry 3 --retry-all-errors "https://$REGISTRY/token?scope=repository:$REGISTRY_NAME:pull" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')
  tags=$(curl -fsS --retry 3 --retry-all-errors -H "Authorization: Bearer $token" "https://$REGISTRY/v2/$REGISTRY_NAME/tags/list")
  # Only release versions: a release image is published once and never replaced.
  version=$(python3 -c '
import json, re, sys
versions = [t for t in json.loads(sys.argv[1])["tags"] if re.fullmatch(r"\d+\.\d+\.\d+", t)]
print(max(versions, key=lambda v: tuple(map(int, v.split(".")))))
' "$tags")
  digest=$(curl -fsSI --retry 3 --retry-all-errors -H "Authorization: Bearer $token" \
    -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json" \
    "https://$REGISTRY/v2/$REGISTRY_NAME/manifests/$version" | tr -d '\r' | sed -n 's/^docker-content-digest: //Ip')
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "the registry gave no digest for $version" >&2; return 1; }
  pinned=${PIN#*:}
  pinned=${pinned%%@*}
  echo "version=$version"
  echo "ref=$REPO:$version@$digest"
  echo "pinned=$pinned"
  python3 -c '
import sys
newest, pinned = (tuple(map(int, v.split("."))) for v in sys.argv[1:])
print(f"newer={str(newest > pinned).lower()}")
' "$version" "$pinned"
}

case "${1:-}" in
  smoke) smoke "$2" ;;
  newest) newest ;;
  *)
    echo "usage: $0 smoke REF | newest" >&2
    exit 2
    ;;
esac
