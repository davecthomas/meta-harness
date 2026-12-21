# Created by the meta-harness in run t-e4b701ed9593:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""How long a page of tasks has run: each task's finished run time and the start of the run going now.

A run starts at its `run_prompt` event and ends at its `attempt_finished` event, as `performance.run_spans` pairs
them for every reader. The page's events are read in full, every page of them, since the newest hold the run going
now. One read covers up to pages.IDS_PER_READ tasks; a larger page takes one read per that many, so the URL stays short.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from meta_harness import kept, remote, work
from meta_harness.events import pages
from meta_harness.events.client import Events
from meta_harness.tasks import performance

EVENT_TYPES = performance.RUN_EVENT_TYPES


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
        recorded += pages.for_tasks(events.read, task_ids, event_type=",".join(EVENT_TYPES))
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


def seconds_run(reading: dict[str, Any] | None, now: datetime | None = None) -> float | None:
    """The seconds a task has run by one of `for_tasks`' readings, with a run going now counted up to `now`.
    None when there is nothing to sort by: the reading failed, or the task never ran."""
    if reading is None or reading["run_seconds"] is None:
        return None
    total = float(reading["run_seconds"])
    began = performance.time_of(reading["running_since"]) if reading["running_since"] else None
    if began is not None:
        began = began if began.tzinfo else began.replace(tzinfo=timezone.utc)
        total += max(0.0, ((now or datetime.now(timezone.utc)) - began).total_seconds())
    return total or None


class Kept:
    """Every visible task's run times, read once and kept until a run ends (kept.py), so a sort by run time reads
    the events once for all its pages, as the goal list keeps each goal's cost (planner/goal_costs.py). A reading
    that failed is not kept, so the next read tries again."""

    def __init__(self, events: Events) -> None:
        self._events = events
        self._answers = kept.Answers()

    def get(self, owner: str | None, every_task: Callable[[], list[str]]) -> dict[str, dict[str, Any]]:
        """Each task's reading (`for_tasks`), for the tasks `every_task` lists when nothing is kept. `owner` is part of the key, since the list
        is the owner's tasks."""

        def build() -> tuple[dict[str, dict[str, Any]], bool]:
            found = for_tasks(self._events, every_task())
            return found, all(reading["run_seconds"] is not None for reading in found.values())

        seen = work.current()
        return self._answers.answer(
            ("task run times", owner or ""), kept.audience(seen.role, seen.for_user or ""), build, kinds=("task",)
        )
