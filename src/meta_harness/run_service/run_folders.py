# Created by the meta-harness in run t-e7c8cdd8b629:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Deletes the run folders of ended tasks, and warns when the data disk runs low.

A task's run folder, runs/<task>, holds its clones, logs and tokens. Nothing deleted it, and on 2026-12-03
production held 886 of them, 61 GB of a 98 GB disk. A large run filled the disk and Postgres stopped.

Each pass (`sweep`, run by the worker every RUN_FOLDER_SWEEP_SECONDS) does two things:

- Deletes a folder once no task may still use it (`in_use`, the one place that decides) and nothing in it has
  changed for a set time: the task policy's `closed_run_days` for a closed or canceled task (2), `failed_run_days`
  for a failed one (7, so a retry of a recent failure goes on from the work its last run kept) and
  `egress_check_run_days` for the egress check's folders (2). A task that is queued, blocked, running, taken over,
  ready or review_unresolved keeps its folder, whatever its age, and so does a folder no task owns. A bad setting
  falls back to its default (fallback.py).
- Logs an error when the data disk has less than 15% free, naming the space left and the largest run folders. The
  error reaches the sysadmin as a problem with a button to Logs (problems.py). Nothing is logged once space is back.

A pass reads the ended tasks once, then walks the folders, so a task retried during the walk is still on its list.
So a folder about to go is read again under its task's row lock, the lock every send-back takes before it moves the
task to queued, and moved aside while that lock is held (`claim`). A retry either comes first and keeps the folder,
or waits for the move and starts from the base, as after a folder's days ran out. The folder moved aside is deleted
once the lock is let go. A pass a deploy cuts short leaves it for the next pass to delete.

A run's own disk limit is separate (VL-14411) and unchanged.
"""

import asyncio
import logging
import os
import shutil
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import psycopg

from meta_harness import db, fallback
from meta_harness.run_service import sandbox

log = logging.getLogger(__name__)

DAY = 86400.0
# Policy key -> default days.
DEFAULT_DAYS = {"closed_run_days": 2, "failed_run_days": 7, "egress_check_run_days": 2}
EGRESS_PREFIX = "egress-check-"
# A folder about to be deleted is first moved aside under this prefix (`claim`): no run of a task reads it after that.
GONE_PREFIX = ".gone-"
# The task statuses whose folders may go, under the policy key of their time. Every other status keeps its folder.
ENDED = {"closed": "closed_run_days", "canceled": "closed_run_days", "failed": "failed_run_days"}
# The task as `claim` reads it, under the lock each send-back takes (tasks/store.py). NOWAIT: a row another change
# holds now counts as in use, since that change may be a retry.
LOCKED_TASK = "SELECT status, status_changed_at FROM tasks.task WHERE id = %s FOR SHARE NOWAIT"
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


def in_use(task: Mapping[str, Any] | None, limits: dict[str, float], now: float) -> bool:
    """Whether a task may still use its run folder, so no pass deletes it: the one place that decides.

    task: the task's status and status_changed_at from the task store, or None when no task owns the folder, which
    keeps it. A task that has not ended keeps it. Queued or running covers a retry just sent back, the workflow that
    goes on from the work its last run kept, and a run held by its paused goal. An ended task keeps it until its days
    have passed since it ended: a retry of a failure that was not the work's goes on from that work
    (failures.goes_on), and a task that failed again after a retry counts from its last end. limits: `days`. now: the
    pass's time."""
    if task is None:
        return True
    key = ENDED.get(str(task.get("status")))
    if key is None:
        return True
    ended = task.get("status_changed_at")
    return ended is not None and ended.timestamp() > now - limits[key] * DAY


def move_aside(folder: Path) -> Path:
    """Moves a folder to a name no task has, on the same disk, and returns where it went. A rename takes no time."""
    target = folder.with_name(f"{GONE_PREFIX}{folder.name}-{time.time_ns()}")
    folder.rename(target)
    return target


def claim(task_id: str, folder: Path, limits: dict[str, float], now: float) -> Path | None:
    """Moves an ended task's run folder aside to be deleted, and returns where it went. None, and the folder stays,
    when the task may still use it (`in_use`) or another change holds the task's row now.

    The task is read again under its row lock, held until the folder is moved. Each send-back (tasks/store.py
    requeue, drive, recover) takes that lock before it moves the task to queued. So a retry either comes first, and
    this reads the task as queued, or waits for the move, and its workflow then finds no folder and starts from the
    base."""
    try:
        with db.session(autocommit=True) as conn, conn.transaction():
            row = conn.execute(LOCKED_TASK, (task_id,)).fetchone()
            task = {"status": row[0], "status_changed_at": row[1]} if row else None
            if in_use(task, limits, now):
                return None
            return move_aside(folder)
    except psycopg.errors.LockNotAvailable:
        return None


def _delete(folder: Path, name: str) -> bool:
    """Deletes a folder, and returns whether it is gone. One that could not be is logged, and the next pass tries
    again."""
    try:
        shutil.rmtree(folder)
    except OSError as err:
        log.warning("run folder %s could not be deleted: %s", name, err, extra={"problem": "defect"})
        return False
    return True


def delete_old(
    root: Path,
    tasks: Mapping[str, Mapping[str, Any]],
    policy: dict[str, Any],
    now: float | None = None,
    take: Callable[[str, Path, dict[str, float], float], Path | None] = claim,
) -> list[str]:
    """Deletes the run folders under root that no task may still use and that are past their time. tasks: each
    ended task's status and status_changed_at by id, as the pass read them before its walk. take: moves a task's
    folder aside once the task, read again under its lock, may not use it (`claim`). Returns the names deleted."""
    now = time.time() if now is None else now
    limits = days(policy)
    gone: list[str] = []
    if not root.is_dir():
        return gone
    for folder in sorted(root.iterdir()):
        if folder.is_symlink() or not folder.is_dir():
            continue
        if folder.name.startswith(GONE_PREFIX):
            # Moved aside by a pass that stopped before it deleted the folder.
            _delete(folder, folder.name)
            continue
        target: Path | None = folder
        if folder.name.startswith(EGRESS_PREFIX):
            if changed_since(folder, now - limits["egress_check_run_days"] * DAY):
                continue
        else:
            task = tasks.get(folder.name)
            if task is None or in_use(task, limits, now):
                continue
            if changed_since(folder, now - limits[ENDED[task["status"]]] * DAY):
                continue
            try:
                target = take(folder.name, folder, limits, now)
            except OSError as err:
                log.warning("run folder %s could not be deleted: %s", folder.name, err, extra={"problem": "defect"})
                continue
        if target is not None and _delete(target, folder.name):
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


def ended_tasks() -> dict[str, dict[str, Any]]:
    """Each ended task's status and status_changed_at by id, from the task store, whose rows `claim` locks."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT id, status, status_changed_at FROM tasks.task WHERE status = ANY(%s)", (list(ENDED),)
        ).fetchall()
    return {row[0]: {"status": row[1], "status_changed_at": row[2]} for row in rows}


def sweep(
    root: Path | None = None,
    tasks: Callable[[], Mapping[str, Mapping[str, Any]]] = ended_tasks,
    policy: Callable[[], dict[str, Any]] | None = None,
) -> list[str]:
    """One pass: deletes the old folders of ended tasks, then checks the disk. Nothing here raises."""
    root = root or sandbox.RUNS_DIR
    gone: list[str] = []
    try:
        if policy is None:
            from meta_harness.run_service import routing

            policy = routing.task_policy
        gone = delete_old(root, tasks(), policy())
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
