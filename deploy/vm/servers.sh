#!/usr/bin/env bash
# What a deploy asks the main server about the servers that hold only task sandboxes (`mh deploy servers`,
# src/meta_harness/cli.py). The deploy workflow runs it over IAP SSH once the main server runs the commit:
#
#   servers.sh                 prints the ones an admin asked for, as JSON, each name with its machine type, and counts
#                              this deploy's try. Prints nothing when no ask is open, and while a server the ask
#                              removes still holds a task sandbox
#   servers.sh --keys NAMES    prints the key of each, as JSON. Only the main server holds the secret they come from
#   servers.sh --there JSON    records which there are, each with its address and machine type. When one that is not
#                              among them still answers, and no ask removes it, this records nothing, prints why and
#                              fails
#   servers.sh --over SECONDS  records that the deploy that began this many seconds ago is over
set -euo pipefail
set -a
# shellcheck source=/dev/null
source /etc/meta-harness/env
set +a
# The running release's code and environment; the clone's, on a server from before releases.
cd /opt/meta-harness-current 2>/dev/null || cd /opt/meta-harness
sudo -u mh -E .venv/bin/mh deploy servers "$@"
