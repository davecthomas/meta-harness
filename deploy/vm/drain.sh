#!/usr/bin/env bash
# Drains the meta-harness before a deploy replaces the VM, over IAP SSH from the deploy workflow:
#
#   drain.sh on [MINUTES]   no new task starts; the sandboxes alive finish. The drain ends by itself after MINUTES
#   drain.sh off [WHY]      tasks start again (the new VM's boot runs this). A drain a person set stays on
#   drain.sh running        the sandboxes alive, one per line with its run, task and server; nothing when none is
set -euo pipefail
set -a
# shellcheck source=/dev/null
source /etc/meta-harness/env
set +a
export MH_TASK_API_KEY=$MH_SERVICE_KEY
# The running release's code and environment; the clone's, on a VM from before releases.
cd /opt/meta-harness-current 2>/dev/null || cd /opt/meta-harness
case "${1:-}" in
  on) sudo -u mh -E .venv/bin/mh scheduler drain on ${2:+--minutes "$2"} ;;
  off) sudo -u mh -E .venv/bin/mh scheduler drain off ${2:+--reason "$2"} ;;
  running) sudo -u mh -E .venv/bin/mh scheduler sandboxes ;;
  *) echo "usage: drain.sh on [MINUTES] | off [WHY] | running" >&2; exit 2 ;;
esac
