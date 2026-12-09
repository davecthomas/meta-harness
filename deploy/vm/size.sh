#!/usr/bin/env bash
# Prints the machine type an admin asked the VM to run at, from the Scale and cost page's Restart button, and
# counts this deploy's try (src/meta_harness/costs/restart.py). Prints nothing when no ask is open. The deploy
# workflow runs it over IAP SSH before it plans the VM.
set -euo pipefail
set -a
# shellcheck source=/dev/null
source /etc/meta-harness/env
set +a
# The running release's code and environment; the clone's, on a VM from before releases.
cd /opt/meta-harness-current 2>/dev/null || cd /opt/meta-harness
sudo -u mh -E .venv/bin/mh deploy size
