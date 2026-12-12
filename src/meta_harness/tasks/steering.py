# Created by the meta-harness in run t-a1307f64522b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Whether a message can steer a task now: only while a coding or fix run is in progress.

A task's status stays `running` after its agent run ends, while it waits for checks, a review or a merge. A
steering message sent then has no run to reach, so the Task API refuses it and says what the task waits for.
A run is in progress when its `run_prompt` has no `attempt_finished` for the same run after it, as
`performance.run_spans` pairs them.

A review run is in progress too while a model reviews the pull request, but a reviewer's agent does not change
the work, so a message sent to it would change nothing. Only the kinds of run that do the work take a steer
(shared.WORK_RUNS), the same kinds the console's Steer box offers it for and a paused goal stops.

Only a steer to a running task needs the task's run events. Pause, resume and choose act on the task itself, so
they never wait on the event service, and still reach the task while it is down.
"""

from collections.abc import Callable
from typing import Any

from meta_harness import inbound
from meta_harness.run_service.shared import WORK_RUNS
from meta_harness.tasks import performance

EVENT_TYPES = performance.RUN_EVENT_TYPES
# The messages that act on a run in progress. The others (pause, resume, choose) act on the task.
STEERS = frozenset({"next_turn", "after_stop", "stop"})
# Why a steer is refused: no run is going, or only a review is.
NO_RUN = "No agent run is in progress, so this message would reach nobody."
ONLY_REVIEW = "Only a review is running. A review does not change the work, so this message would change nothing."


def going(events: list[dict]) -> set[str]:
    """The kinds of the runs that have started and not finished, from the task's `run_prompt` and
    `attempt_finished` events."""
    return {run.kind for run in performance.run_spans(events) if run.ended is None}


def run_in_progress(events: list[dict]) -> bool:
    """Whether a run a message steers, a coding or fix run, has started and not finished."""
    return not going(events).isdisjoint(WORK_RUNS)


def waiting_for(task: dict[str, Any]) -> str:
    """What the task waits for between runs, in the words of its step as the task page shows it."""
    said = task.get("said") or {}
    return str(said.get("text") or "").strip()


def refuse_without_run(task: dict[str, Any], when: str, read: Callable[[], list[dict]]) -> None:
    """Refuse a steering message for a task with no coding or fix run in progress, naming what is going and what
    the task waits for. read: the task's run events, called only for a steer to a running task, the one message
    that needs them."""
    # A task that is not running is refused by the store, with its own answer.
    if when not in STEERS or task.get("status") != "running":
        return
    kinds = going(read())
    if not kinds.isdisjoint(WORK_RUNS):
        return
    waits = waiting_for(task)
    reason = ONLY_REVIEW if "review" in kinds else NO_RUN
    raise inbound.Refused([f"{reason} {waits}" if waits else reason])
