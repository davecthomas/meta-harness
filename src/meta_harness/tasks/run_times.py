# Created by the meta-harness in run t-e4b701ed9593:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""How long a page of tasks has run: each task's finished run time and the start of the run going now.

A run starts at its `run_prompt` event and ends at its `attempt_finished` event, as `performance.run_spans` pairs
them for every reader. The page's events are read in full, every page of them, since the newest hold the run going
now. One read covers up to IDS_PER_READ tasks; a larger page takes one read per that many, so the URL stays short.
"""

from datetime import datetime
from typing import Any

from meta_harness import remote
from meta_harness.events import pages
from meta_harness.events.client import Events
from meta_harness.tasks import performance

EVENT_TYPES = performance.RUN_EVENT_TYPES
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
            recorded += pages.every(events.read, task_id=ids, event_type=",".join(EVENT_TYPES))
    except remote.Unreachable:
        return {task_id: {"run_seconds": None, "running_since": None} for task_id in task_ids}
    newest: dict[str, datetime] = {}
    for run in performance.run_spans(recorded):
        task_id = str(run.task_id or "")
        if task_id not in found:
            continue
        if run.ended is not None:
            found[task_id]["run_seconds"] += run.seconds
        elif run.started is not None and (task_id not in newest or run.started >= newest[task_id]):
            # The newest of the runs going now.
            newest[task_id] = run.started
            found[task_id]["running_since"] = run.started_utc
    return {task_id: {**t, "run_seconds": round(t["run_seconds"], 3)} for task_id, t in found.items()}
