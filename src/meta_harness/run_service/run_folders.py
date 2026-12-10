# Created by the meta-harness in run t-e7c8cdd8b629:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Deletes the run folders of ended tasks, and warns when the data disk runs low.

A task's run folder, runs/<task>, holds its clones, logs and tokens. Nothing deleted it, and on 2026-12-03
production held 886 of them, 61 GB of a 98 GB disk. A large run filled the disk and Postgres stopped.

Each pass (`sweep`, run by the worker every RUN_FOLDER_SWEEP_SECONDS) does two things:

- Deletes a folder once its task has ended and nothing in it has changed for a set time: the task policy's
  `closed_run_days` for a closed or canceled task (2), `failed_run_days` for a failed one (7, so a retry of a recent
  failure keeps its record) and `egress_check_run_days` for the egress check's folders (2). A task that is queued,
  blocked, running, taken over, ready or review_unresolved keeps its folder, whatever its age, and so does a folder
  no task owns. A bad setting falls back to its default (fallback.py).
- Logs an error when the data disk has less than 15% free, naming the space left and the largest run folders. The
  error reaches the sysadmin as a problem with a button to Logs (problems.py). Nothing is logged once space is back.

A run's own disk limit is separate (VL-14411) and unchanged.
"""

import asyncio
import logging
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from meta_harness import fallback
from meta_harness.run_service import sandbox

log = logging.getLogger(__name__)

DAY = 86400.0
# Policy key -> default days.
DEFAULT_DAYS = {"closed_run_days": 2, "failed_run_days": 7, "egress_check_run_days": 2}
EGRESS_PREFIX = "egress-check-"
# The task statuses whose folders may go, under the policy key of their time. Every other status keeps its folder.
ENDED = {"closed": "closed_run_days", "canceled": "closed_run_days", "failed": "failed_run_days"}
# Less than this share of the data disk free is a problem.
LOW_FREE = 0.15
# Where the VM's disks are listed and enlarged, for the Health card's button (problems.FIX_AT).
DISKS_PAGE = "https://console.cloud.google.com/compute/disks"
LARGEST = 5
SWEEP_SECONDS = fallback.seconds("RUN_FOLDER_SWEEP_SECONDS", 3600.0)


def days(policy: dict[str, Any]) -> dict[str, float]:
    """The retention days from the task policy, each default when left out or bad (with the fallback recorded)."""
    found: dict[str, float] = {}
    for key, default in DEFAULT_DAYS.items():
        value = policy.get(key)
        if value is None:
            found[key] = float(default)
        elif isinstance(value, bool) or not isinstance(value, int | float) or not value > 0 or value == float("inf"):
            found[key] = float(
                fallback.defaulted(f"task_policy.{key}", str(value), default, "a number of days above 0")
            )
        else:
            found[key] = float(value)
    return found


def changed_since(folder: Path, cutoff: float) -> bool:
    """Whether anything in the folder changed after the cutoff (a time). Stops at the first that did."""
    try:
        if folder.stat().st_mtime > cutoff:
            return True
    except OSError:
        return True
    stack = [str(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.stat(follow_symlinks=False).st_mtime > cutoff:
                            return True
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return False


def size_of(folder: Path) -> int:
    """The bytes under a folder, links not followed."""
    total = 0
    stack = [str(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _readable(size: float) -> str:
    return f"{size / 1e9:.1f} GB"


def delete_old(root: Path, statuses: dict[str, str], policy: dict[str, Any], now: float | None = None) -> list[str]:
    """Deletes the run folders under root that are past their time. statuses: each ended task's id and status.
    Returns the names deleted."""
    now = time.time() if now is None else now
    limits = days(policy)
    gone: list[str] = []
    if not root.is_dir():
        return gone
    for folder in sorted(root.iterdir()):
        if folder.is_symlink() or not folder.is_dir():
            continue
        if folder.name.startswith(EGRESS_PREFIX):
            key = "egress_check_run_days"
        elif folder.name in statuses and statuses[folder.name] in ENDED:
            key = ENDED[statuses[folder.name]]
        else:
            continue
        if changed_since(folder, now - limits[key] * DAY):
            continue
        try:
            shutil.rmtree(folder)
        except OSError as err:
            log.warning("run folder %s could not be deleted: %s", folder.name, err, extra={"problem": "defect"})
            continue
        gone.append(folder.name)
    if gone:
        log.info("deleted %d ended run folders: %s", len(gone), ", ".join(gone[:20]))
    return gone


def check_disk(root: Path, usage: Callable[[Any], Any] = shutil.disk_usage) -> bool:
    """Logs an error when the disk root is on has less than 15% free. Returns whether it did."""
    try:
        total, _, free = usage(root if root.exists() else root.parent)
    except OSError as err:
        log.warning("the data disk could not be read: %s", err, extra={"problem": "defect"})
        return False
    if not total or free / total >= LOW_FREE:
        return False
    sizes = sorted(((size_of(f), f.name) for f in root.iterdir() if f.is_dir()), reverse=True)[:LARGEST]
    largest = ", ".join(f"{name} {_readable(size)}" for size, name in sizes) or "none"
    log.error(
        "the data disk has %s free of %s (%.0f%%, below %.0f%%), and a full disk stops Postgres. Largest run "
        "folders: %s. Delete what is not needed or enlarge the disk",
        _readable(free),
        _readable(total),
        100 * free / total,
        100 * LOW_FREE,
        largest,
        extra={"problem": "setup", "fix_at": DISKS_PAGE},
    )
    return True


def ended_tasks() -> dict[str, str]:
    """Each ended task's id and status, from the Task API."""
    from meta_harness import clients

    tasks = clients.tasks(strict=True).list(statuses=list(ENDED), limit=None)
    return {t["id"]: t["status"] for t in tasks}


def sweep(
    root: Path | None = None,
    statuses: Callable[[], dict[str, str]] = ended_tasks,
    policy: Callable[[], dict[str, Any]] | None = None,
) -> list[str]:
    """One pass: deletes the old folders of ended tasks, then checks the disk. Nothing here raises."""
    root = root or sandbox.RUNS_DIR
    gone: list[str] = []
    try:
        if policy is None:
            from meta_harness.run_service import routing

            policy = routing.task_policy
        gone = delete_old(root, statuses(), policy())
    except Exception as err:  # noqa: BLE001 - a pass that fails is tried again at the next
        log.warning("the run folders could not be cleaned: %s", err, extra={"problem": "work"})
    try:
        check_disk(root)
    except Exception as err:  # noqa: BLE001
        log.warning("the data disk could not be checked: %s", err, extra={"problem": "defect"})
    return gone


async def sweep_async() -> None:
    """One pass, in a thread, for `passes.every`."""
    await asyncio.to_thread(sweep)
