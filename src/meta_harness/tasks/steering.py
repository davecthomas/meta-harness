# Created by the meta-harness in run t-a1307f64522b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Whether a message can steer a task now: only while an agent run is in progress.

A task's status stays `running` after its agent run ends, while it waits for checks, a review or a merge. A
steering message sent then has no run to reach, so the Task API refuses it and says what the task waits for.
A run is in progress when its `run_prompt` has no `attempt_finished` for the same run after it, the pairing
`performance.per_task` uses.
"""

from typing import Any

from meta_harness import inbound

EVENT_TYPES = ("run_prompt", "attempt_finished")
# The messages that act on a run in progress. The others (pause, resume, choose) act on the task.
STEERS = frozenset({"next_turn", "after_stop", "stop"})


def run_in_progress(events: list[dict]) -> bool:
    """Whether a run has started and not finished, from the task's `run_prompt` and `attempt_finished` events."""
    open_runs: set[str] = set()
    for event in sorted(events, key=lambda e: e.get("position", 0)):
        payload = event.get("payload") or {}
        run = str(payload.get("run_id") or event.get("run_id") or "")
        if not run:
            continue
        if event["event_type"] == "run_prompt":
            open_runs.add(run)
        elif event["event_type"] == "attempt_finished":
            open_runs.discard(run)
    return bool(open_runs)


def waiting_for(task: dict[str, Any]) -> str:
    """What the task waits for between runs, in the words of its step as the task page shows it."""
    said = task.get("said") or {}
    return str(said.get("text") or "").strip()


def refuse_without_run(task: dict[str, Any], when: str, events: list[dict]) -> None:
    """Refuse a steering message for a task with no run in progress, naming what the task waits for."""
    # A task that is not running is refused by the store, with its own answer.
    if when not in STEERS or task.get("status") != "running" or run_in_progress(events):
        return
    waits = waiting_for(task)
    reason = "No agent run is in progress, so this message would reach nobody."
    raise inbound.Refused([f"{reason} {waits}" if waits else reason])
