# Created by the meta-harness in run t-a1307f64522b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Whether a message can steer a task now: only while an agent run is in progress.

A task's status stays `running` after its agent run ends, while it waits for checks, a review or a merge. A
steering message sent then has no run to reach, so the Task API refuses it and says what the task waits for.
A run is in progress when its `run_prompt` has no `attempt_finished` for the same run after it, as
`performance.run_spans` pairs them.

Only a steer to a running task needs the task's run events. Pause, resume and choose act on the task itself, so
they never wait on the event service, and still reach the task while it is down.
"""

from collections.abc import Callable
from typing import Any

from meta_harness import inbound
from meta_harness.tasks import performance

EVENT_TYPES = performance.RUN_EVENT_TYPES
# The messages that act on a run in progress. The others (pause, resume, choose) act on the task.
STEERS = frozenset({"next_turn", "after_stop", "stop"})


def run_in_progress(events: list[dict]) -> bool:
    """Whether a run has started and not finished, from the task's `run_prompt` and `attempt_finished` events."""
    return any(run.ended is None for run in performance.run_spans(events))


def waiting_for(task: dict[str, Any]) -> str:
    """What the task waits for between runs, in the words of its step as the task page shows it."""
    said = task.get("said") or {}
    return str(said.get("text") or "").strip()


def refuse_without_run(task: dict[str, Any], when: str, read: Callable[[], list[dict]]) -> None:
    """Refuse a steering message for a task with no run in progress, naming what the task waits for. read: the
    task's run events, called only for a steer to a running task, the one message that needs them."""
    # A task that is not running is refused by the store, with its own answer.
    if when not in STEERS or task.get("status") != "running" or run_in_progress(read()):
        return
    waits = waiting_for(task)
    reason = "No agent run is in progress, so this message would reach nobody."
    raise inbound.Refused([f"{reason} {waits}" if waits else reason])
