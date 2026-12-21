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
# connection cannot stop it. Called once, after vm_login: a retry would start it twice.
vm_startup() {
  local unit=$1 mode=$2 pair setenv=""
  shift 2
  for pair in "$@"; do setenv+="--setenv=$pair "; done
  vm_ssh "sudo systemd-run --wait --collect --unit $unit --setenv=MH_DEPLOY_MODE=$mode $setenv--setenv=HOME=/root bash -c 'curl -fs -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/instance/attributes/startup-script > /run/mh-update.sh && bash /run/mh-update.sh'"
}

# vm_report: the VM's last boot or update report, the guest attribute mh/boot that the startup script writes:
# "running", "ok <commit>", or "failed <commit>" with what happened after it. Nothing when there is no VM or it
# cannot be read.
vm_report() {
  gcloud compute instances get-guest-attributes mh-vm --zone "$ZONE" --project "$PROJECT" \
    --query-path mh/boot --format='value(value)' 2>/dev/null || true
}
