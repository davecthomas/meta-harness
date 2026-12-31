"""A scheduler restart must settle any previous repair dispatch before it frees a path or slot."""

import asyncio
import logging
from collections.abc import Callable

from meta_harness import passes
from meta_harness.health import dispatch
from meta_harness.planner.client import GoalsClient
from meta_harness.run_service import start
from meta_harness.scheduler import slots
from meta_harness.scheduler.holds import Hold
from meta_harness.stop_steps.checked import Seen
from meta_harness.tasks.client import TaskClient

log = logging.getLogger("meta_harness.scheduler")


async def reconcile(planner: GoalsClient, unlock: Callable[[str], None]) -> dict[str, Hold]:
    """Only the scheduler leader dispatches and reconciles, in consecutive admission passes."""
    pending: dict[str, Hold] = {}
    for item in await asyncio.to_thread(planner.health_pending):
        task_id = item["task_id"]
        try:
            accepted = item["state"] == "sending" and await start.accepted(item["workflow_id"], item["attempt"])
            if not accepted:
                await asyncio.to_thread(slots.drop_kept, task_id)
                await asyncio.to_thread(unlock, task_id)
            await asyncio.to_thread(planner.health_outcome, item["claim"], accepted)
        except Exception:  # noqa: BLE001 - the next pass checks the same workflow, never starts a replacement
            reason = dispatch.PENDING
            if item["overdue"]:
                reason = "Muxxy still cannot confirm the repair start. Check Temporal for this task."
                log.error(
                    "System health cannot confirm whether Temporal started task %s",
                    task_id,
                    exc_info=True,
                    extra={"problem": "outside"},
                )
            pending[task_id] = Hold("start_failed", reason)
    return pending


async def screen(
    planner: GoalsClient, tasks: TaskClient, queued: list[dict], found: dict[str, Hold]
) -> tuple[list[dict], set[str]]:
    """Retire even blocked children. A delayed retirement must never cancel a run that already began."""
    repairs: set[str] = set()
    ready: list[dict] = []
    blocked = await asyncio.to_thread(tasks.list, ["blocked"], None, None)
    for task in [*queued, *blocked]:
        task_id = task["id"]
        if task_id in found:
            continue
        answer = await passes.part(
            "repair admission", lambda task=task: asyncio.to_thread(planner.health_start, task, "check")
        )
        if answer and answer["state"] == "expired":
            await passes.part(
                "retire expired repair",
                lambda task=task: asyncio.to_thread(
                    tasks.set_status, task["id"], "canceled", dispatch.EXPIRED, seen=Seen.of(task)
                ),
            )
        elif task["status"] == "queued":
            if not answer or answer["state"] not in ("ordinary", "allowed"):
                found[task_id] = Hold("issue", answer["reason"] if answer else dispatch.CHANGED)
                continue
            if answer["state"] == "allowed":
                repairs.add(task_id)
            ready.append(task)
    return ready, repairs
