# Created by the meta-harness in run t-e4b701ed9593:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""How long a page of tasks has run: each task's finished run time and the start of the run going now.

A run starts at its `run_prompt` event and ends at its `attempt_finished` event, the pairing
`tasks/performance.py` uses for hours. One read serves a page of up to IDS_PER_READ tasks; a larger page takes one read per that many, so the URL stays short.
"""

from datetime import datetime
from typing import Any

from meta_harness import remote
from meta_harness.events.client import Events
from meta_harness.tasks import performance

EVENT_TYPES = ("run_prompt", "attempt_finished")
READ_LIMIT = 5000
IDS_PER_READ = 200  # keeps the events URL far below the 16 KB the events service accepts


def for_tasks(events: Events, task_ids: list[str]) -> dict[str, dict[str, Any]]:
    """For each task id, `run_seconds` (the total of its finished runs) and `running_since` (the start of
    the run going now, as the event recorded it, or None). A task that never ran gets 0 and None.

    An event service that does not answer leaves both unknown, as None: the task is still shown, and a send
    that worked still answers. The failed call is logged and recorded where it was made (retrying.py)."""
    found: dict[str, dict[str, Any]] = {task_id: {"run_seconds": 0.0, "running_since": None} for task_id in task_ids}
    if not task_ids:
        return found
    recorded: list[dict[str, Any]] = []
    try:
        for start in range(0, len(task_ids), IDS_PER_READ):
            ids = ",".join(task_ids[start : start + IDS_PER_READ])
            recorded += events.read(0, READ_LIMIT, task_id=ids, event_type=",".join(EVENT_TYPES))["events"]
    except remote.Unreachable:
        return {task_id: {"run_seconds": None, "running_since": None} for task_id in task_ids}
    started: dict[tuple[str, str], tuple[datetime, Any]] = {}
    for event in sorted(recorded, key=lambda e: e.get("position", 0)):
        task_id, payload = event.get("task_id"), event.get("payload") or {}
        run = payload.get("run_id") or event.get("run_id")
        at = performance._at(event.get("time_utc"))
        if task_id not in found or not run or not at:
            continue
        if event["event_type"] == "run_prompt":
            started.setdefault((task_id, run), (at, event.get("time_utc")))
        elif (begun := started.pop((task_id, run), None)) is not None:
            found[task_id]["run_seconds"] += max(0.0, (at - begun[0]).total_seconds())
    for (task_id, _), (at, shown) in sorted(started.items(), key=lambda item: item[1][0]):
        found[task_id]["running_since"] = shown
    return {task_id: {**t, "run_seconds": round(t["run_seconds"], 3)} for task_id, t in found.items()}
