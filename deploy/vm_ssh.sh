# How the deploy workflow reaches the VM: over IAP SSH as the deploy account, through OS Login, and through the
# guest attribute the VM reports on. Each step that reaches it sources this file. ZONE and PROJECT come from the
# job's environment.

# vm_ssh COMMAND [SECONDS]: runs COMMAND on the VM, and drops the connection after SECONDS (default 1500).
vm_ssh() {
  timeout "${2:-1500}" gcloud compute ssh mh-vm --zone "$ZONE" --project "$PROJECT" --tunnel-through-iap --quiet \
    --command "$1"
}

# vm_login: a login that does nothing, tried until it works: this job's SSH key is new each run, and the VM refuses
# it (Permission denied (publickey)) until the key has reached it, which can take a while. Fails after 6 tries.
vm_login() {
  local try
  for try in 1 2 3 4 5 6; do
    vm_ssh true 120 && return 0
    [ "$try" = 6 ] && break
    echo "the VM refused the login (try $try); trying again in 20 seconds"
    sleep 20
  done
  echo "could not log in to the VM in 6 tries"
  return 1
}

# vm_startup UNIT MODE [NAME=VALUE...]: runs the VM's startup script (deploy/vm/startup.sh), from the metadata the
# apply set, with MH_DEPLOY_MODE=MODE and each NAME=VALUE, as a unit of its own named UNIT, so a dropped SSH
# connection cannot stop it. Called once, after vm_login: a retry would start it twice. The connection lasts up to
# VM_STARTUP_SECONDS (default 1500), and the unit goes on past it, so a caller that needs the result reads the report
# with vm_await. This exit status says only how the connection ended.
vm_startup() {
  local unit=$1 mode=$2 pair setenv=""
  shift 2
  for pair in "$@"; do setenv+="$(printf -- '--setenv=%q ' "$pair")"; done
  vm_ssh "sudo systemd-run --wait --collect --unit $(printf %q "$unit") --setenv=MH_DEPLOY_MODE=$(printf %q "$mode") $setenv--setenv=HOME=/root bash -c 'curl -fs -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/instance/attributes/startup-script > /run/mh-update.sh && bash /run/mh-update.sh'" "${VM_STARTUP_SECONDS:-1500}"
}

# vm_report: the VM's last boot or update report, the guest attribute mh/boot that the startup script writes:
# "running", "ok <commit>", or "failed <commit>" with what happened after it. Nothing when there is no VM or it
# cannot be read.
vm_report() {
  gcloud compute instances get-guest-attributes mh-vm --zone "$ZONE" --project "$PROJECT" \
    --query-path mh/boot --format='value(value)' 2>/dev/null || true
}

# vm_read: the VM's report, read up to three times, ten seconds apart, while a read gives nothing: one failed read is
# no answer. Nothing when there is no VM.
vm_read() {
  local try report
  for try in 1 2 3; do
    report=$(vm_report)
    [ -n "$report" ] && break
    [ "$try" = 3 ] || sleep 10
  done
  echo "$report"
}

# vm_await_change SECONDS REPORT: reads the VM's report every 5 seconds until it reads something other than REPORT,
# for up to SECONDS, and prints the last one read on one line. A read that gives nothing is read again: it is no
# report. Fails when the report did not change in time. A deploy that starts the VM again calls it before vm_await.
# The report of the boot before stays until the startup script's first line writes "running", and for a restart on
# the commit the VM already ran, that report reads the same as this boot's.
vm_await_change() {
  local until=$(($(date +%s) + $1)) report
  while :; do
    report=$(vm_report)
    report=${report//$'\n'/ }
    if [ -n "$report" ] && [ "$report" != "$2" ]; then
      echo "$report"
      return 0
    fi
    if [ "$(date +%s)" -ge "$until" ]; then
      echo "$report"
      return 1
    fi
    sleep 5
  done
}

# vm_await SECONDS PATTERN...: reads the VM's report every 15 seconds until it matches one of the glob PATTERNs, for
# up to SECONDS, and prints the last one read on one line. A read that fails, "running" and every other report are
# read again: one failed read is no result. Fails when none matched in time.
vm_await() {
  local until=$(($(date +%s) + $1)) report pattern
  shift
  while :; do
    report=$(vm_report)
    report=${report//$'\n'/ }
    for pattern in "$@"; do
      # shellcheck disable=SC2254 # the pattern is a glob on purpose
      case "$report" in $pattern) echo "$report" && return 0 ;; esac
    done
    if [ "$(date +%s)" -ge "$until" ]; then
      echo "$report"
      return 1
    fi
    sleep 15
  done
}
