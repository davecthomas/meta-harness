#!/bin/bash
# The VM's startup script, from its metadata (deploy/terraform/release). It runs at every boot, and
# again for every deploy that updates the running VM in place (MH_DEPLOY_MODE=update, started by the
# deploy workflow over IAP SSH): mount the data disk, get the meta-harness at the commit in the mh-ref
# metadata, and run its boot script. Output goes to /var/log/mh-boot.log, and the result to the guest
# attribute mh/boot, which the deploy waits for: "running", "ok <commit>", or "failed <commit>" with
# what happened after it (ending "rolled back to <commit>" when the VM runs that commit again, healthy).
# A server that holds only task sandboxes runs it too. Its metadata says so (mh-role). It has no data disk, and a
# boot script of its own (deploy/vm/boot-server.sh).
#
# A deploy whose commit, the one in mh-ref, failed its smoke task or its boot runs it once more
# (MH_DEPLOY_MODE=rollback, MH_ROLLBACK_FOR smoke or boot) to go back to MH_ROLLBACK_TO, the last commit whose smoke
# task passed: an update to that commit, the same one any deploy runs. Its reports name the commit that failed, and
# each says "back to <commit>", so the deploy tells them from the report before.
exec >>/var/log/mh-boot.log 2>&1
# One update at a time. A deploy whose SSH timed out leaves its update running here, and a second update would
# remove the releases the first one rolls back to.
exec 9>/run/mh-update.lock
flock 9
echo "[startup] $(date -u +%FT%TZ)"
MD=http://metadata.google.internal/computeMetadata/v1/instance
H="Metadata-Flavor: Google"
REF=$(curl -fs -H "$H" "$MD/attributes/mh-ref")
MODE=${MH_DEPLOY_MODE:-boot}
FAILED=
WHY=
if [ "$MODE" = rollback ]; then
  FAILED=${REF:-the commit in mh-ref}
  REF=${MH_ROLLBACK_TO:-}
  case ${MH_ROLLBACK_FOR:-} in
    smoke) WHY="the smoke task failed" ;;
    boot) WHY="its boot failed" ;;
    *) WHY="it failed" ;;
  esac
fi
report() { curl -fs -X PUT -H "$H" --data "$1" "$MD/guest-attributes/mh/boot" >/dev/null || echo "[startup] could not report: $1"; }
# result STATUS: the report for the boot script's exit STATUS: 0 done, 3 rolled back to the commit it replaced, 4 a
# rollback that left a service down, anything else failed. A rollback's update replaced the commit that failed, so
# when going back fails, the VM runs that one again.
result() {
  if [ "$MODE" = rollback ]; then
    case $1 in
      0) echo "failed $FAILED: $WHY; rolled back to $REF" ;;
      3) echo "failed $FAILED: $WHY, and going back to $REF failed, so the VM runs $FAILED again" ;;
      4) echo "failed $FAILED: $WHY, and going back to $REF left a service down" ;;
      *) echo "failed $FAILED: $WHY, and going back to ${REF:-no commit} failed" ;;
    esac
    return
  fi
  case $1 in
    0) echo "ok $REF" ;;
    3) echo "failed $REF: rolled back to $MH_PREVIOUS_COMMIT" ;;
    4) echo "failed $REF: rollback failed, a service is down" ;;
    *) echo "failed $REF" ;;
  esac
}
report running
if [ "$MODE" = rollback ] && ! [[ "$REF" =~ ^[0-9a-f]{40}$ ]]; then
  echo "[startup] a rollback needs the commit to go back to, and MH_ROLLBACK_TO holds '$REF'"
  report "$(result 1)"
  exit 1
fi

# What this server is for. The main server's metadata names no role, which answers 404, and one that holds only task
# sandboxes reads "server". A read that fails is tried again. With no answer at all the data disk tells, since only the
# main server has one: another must never be set up as the main server.
DEV=/dev/disk/by-id/google-data
ROLE=
for wait in 1 2 4 8 0; do
  case $(curl -s --max-time 10 -o /run/mh-role -w '%{http_code}' -H "$H" "$MD/attributes/mh-role") in
    200) ROLE=$(cat /run/mh-role) ;;
    404) ROLE=main ;;
  esac
  [ -z "$ROLE" ] || break
  sleep "$wait"
done
[ -n "$ROLE" ] || [ ! -e "$DEV" ] || ROLE=main
case $ROLE in
  main) BOOT=boot.sh ;;
  server) BOOT=boot-server.sh ;;
  *)
    echo "[startup] this server's metadata holds '$ROLE' as its role (mh-role), and only 'server' is one. Nothing was changed. Run the deploy again."
    report "$(result 1)"
    exit 1
    ;;
esac

# The data disk (device name "data" in the release stack) holds Postgres, Temporal's history and run
# workspaces. A new disk has no file system and gets one; a disk from the last VM is mounted as it is.
if [ "$ROLE" = main ]; then
  STATE=/var/lib/meta-harness
  if ! blkid "$DEV" >/dev/null 2>&1; then
    mkfs.ext4 -q -F "$DEV"
  fi
  mkdir -p "$STATE"
  grep -qs " $STATE " /proc/mounts || mount -o discard,defaults "$DEV" "$STATE"
  grep -qs "$STATE" /etc/fstab || echo "$DEV $STATE ext4 discard,defaults,nofail 0 2" >>/etc/fstab
fi

command -v git >/dev/null || { apt-get update -q && apt-get install -y -q git; }
# The checkout belongs to the mh user and this script runs as root, which git refuses without a
# safe.directory entry. A startup script has no HOME, so the entry goes in the system config.
git config --system --get-all safe.directory 2>/dev/null | grep -qx /opt/meta-harness ||
  git config --system --add safe.directory /opt/meta-harness
if [ ! -d /opt/meta-harness/.git ]; then
  git clone -q https://github.com/davecthomas/meta-harness.git /opt/meta-harness
fi
# The commit being replaced, so an update restarts only what changed since it, and rolls back to it: the one
# whose release the units run. The clone names a commit that never ran when an update failed before its rollback
# was set; it is the running one only on a VM from before releases.
export MH_PREVIOUS_COMMIT
if [ -L /opt/meta-harness-current ]; then
  MH_PREVIOUS_COMMIT=$(basename "$(readlink -f /opt/meta-harness-current)")
else
  MH_PREVIOUS_COMMIT=$(git -C /opt/meta-harness rev-parse HEAD 2>/dev/null || true)
fi
if ! git -C /opt/meta-harness fetch -q origin "$REF"; then
  echo "[startup] could not fetch $REF"
  report "$(result 1)"
  exit 1
fi
git -C /opt/meta-harness checkout -q -f FETCH_HEAD
bash "/opt/meta-harness/deploy/vm/$BOOT" "$REF"
status=$?
# A rollback after the smoke task runs the older boot.sh. Before Chatroom it knew nothing of the new
# slots, so stop them here once the older commit is back. A failed boot may never have installed them.
if [ "$status" = 0 ] && [ "$MODE" = rollback ] && [ -f /etc/systemd/system/mh-chatroom@.service ] \
  && [ ! -f /opt/meta-harness/deploy/vm/units/mh-chatroom@.service ]; then
  systemctl disable --now mh-chatroom@1 mh-chatroom@2 || status=1
fi
case $status in
  0) [ "$MODE" != rollback ] || echo "[startup] $FAILED failed ($WHY): back on $REF" ;;
  3) echo "[startup] $BOOT failed and rolled back to $MH_PREVIOUS_COMMIT" ;;
  4) echo "[startup] $BOOT failed and could not roll back to ${MH_PREVIOUS_COMMIT:-a previous commit}" ;;
  *) echo "[startup] $BOOT failed" ;;
esac
report "$(result "$status")"
[ "$status" = 0 ]
