# Created by the meta-harness in run t-801af3b5285d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A run's disk limit: what a run may write, checked while it runs.

A sandbox has no disk quota of its own. Docker's `--storage-opt size` needs xfs with project quotas, and the
VM's disks are ext4. So the run's workspace and reads folders, on the data disk, and its container's writable
layer, on the boot disk, are measured at an interval. A run over the limit is stopped, and its container and
folders are removed. A run can go over the limit between two looks.
"""

import asyncio
import logging
import shutil
from collections.abc import Callable
from pathlib import Path

from meta_harness import display, remote
from meta_harness.run_service import run_folders, sandbox

log = logging.getLogger("meta_harness.run_service.disk_watch")

# The type of the error a run ends with when it went over its disk limit (workflows.ERROR_KINDS).
DISK_LIMIT = "DiskLimit"

GB = 1024**3


def limit_gb() -> int:
    """The most disk one run may use, in GB: Disk per run, on the Advanced settings, read now. Its default is
    RUN_DISK_LIMIT_GB, else 10; a bad value there is recorded and 10 is used (config/advanced.py). A run reads it once,
    as it takes its lease, and keeps it (activities.run_harness)."""
    from meta_harness.config import advanced

    return int(advanced.value("disk_per_run_gb"))


def limit_bytes() -> int:
    """The most disk one run may use, in bytes (limit_gb)."""
    return limit_gb() * GB


def folders_of(ref: str, run_id: str) -> tuple[Path, ...]:
    """Every folder the run owns on the data disk."""
    return (
        sandbox.workspace_for(ref, run_id),
        sandbox.reads_dir_for(ref, run_id),
        sandbox.git_dir_for(ref, run_id),
        sandbox.reads_git_dir_for(ref, run_id),
    )


async def used(ref: str, run_id: str) -> tuple[int, int]:
    """The bytes the run's workspace and reads folders hold, and the bytes its container wrote elsewhere."""
    files = sum(
        await asyncio.gather(
            *(
                asyncio.to_thread(run_folders.size_of, folder)
                for folder in (sandbox.workspace_for(ref, run_id), sandbox.reads_dir_for(ref, run_id))
            )
        )
    )
    return files, await sandbox.writable_layer(run_id)


def over(files: int, layer: int, limit: int) -> str:
    """Why the run is over its limit, or "" while it is under: what was used, where, and the limit."""
    for size, where in ((files, "its files and the repos it reads"), (layer, "what its container wrote")):
        if size > limit:
            return f"{where} hold {display.number(size / GB, 1)} GB, over the limit of {display.number(limit / GB)} GB"
    return ""


def free(ref: str, run_id: str) -> int:
    """Deletes the run's folders and returns the bytes freed. The harness log is not among them: it is saved
    apart, by `sandbox.destroy`."""
    freed = 0
    for folder in folders_of(ref, run_id):
        freed += run_folders.size_of(folder)
        shutil.rmtree(folder, ignore_errors=True)
    return freed


async def watch(
    client: remote.Remote,
    tag: str,
    run_id: str,
    ref: str,
    gb: int | None = None,
    saw: Callable[[str], None] | None = None,
    on: sandbox.Sandboxes | None = None,
) -> str:
    """Looks at the run's disk use until it is over the limit, then stops the run through the harness server
    and returns why. A look that fails is logged and tried at the next interval: it never stops the run. gb: the
    run's limit, as it read it at its lease; Disk per run now when left out. saw: told why before the harness server is
    asked, since the run's last event can be read before that answer, and nobody then waits for this. on: the
    sandboxes on the run's server; this one's when left out."""
    on = on or sandbox.at()
    limit = (limit_gb() if gb is None else gb) * GB
    while True:
        await asyncio.sleep(sandbox.SERVICE_WATCH_SECONDS)
        try:
            files, layer = await on.used(ref, run_id)
        except Exception as err:  # noqa: BLE001 - a look that fails is tried again; it never ends a run
            log.warning("could not measure the disk of run %s: %s", run_id, err, extra={"problem": "outside"})
            continue
        why = over(files, layer, limit)
        if not why:
            continue
        print(f"{tag} stopping the run: {why}", flush=True)
        if saw is not None:
            saw(why)
        try:
            await client.post("/cancel")
        except Exception as err:  # noqa: BLE001 - the run is ended below either way
            log.error("could not stop run %s over its disk limit: %s", run_id, err, extra={"problem": "outside"})
        return why
