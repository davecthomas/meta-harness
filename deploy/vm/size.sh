#!/usr/bin/env bash
# Prints the machine type an admin asked the VM to run at, from the Scale and cost page's Restart button, and
# counts this deploy's try (src/meta_harness/costs/restart.py). Prints nothing when no ask is open. The deploy
# workflow runs it over IAP SSH before it plans the VM:
#
#   size.sh [MINUTES]   an ask that waits for a quiet moment is printed only when no sandbox is alive. The drain is
#                       then on, so none starts before the VM moves, and ends by itself after MINUTES
set -euo pipefail
set -a
# shellcheck source=/dev/null
source /etc/meta-harness/env
set +a
# The running release's code and environment; the clone's, on a VM from before releases.
cd /opt/meta-harness-current 2>/dev/null || cd /opt/meta-harness
sudo -u mh -E .venv/bin/mh deploy size ${1:+--minutes "$1"}
