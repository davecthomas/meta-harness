"""What a person or Muxxy may do next with a stopped task: one home for it (docs/specs/actions-that-fix-the-cause.md).

`of` answers for many tasks. Nothing acts on it yet. `mh stop-steps` compares it with today's rules, and the Task API
notes on a stop whether it offered the step that started the task again."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from meta_harness.stop_steps.decide import Next
    from meta_harness.stop_steps.facts import Facts
    from meta_harness.stop_steps.stops import Stop


def of(tasks: Iterable[dict[str, Any]], events: Any = None, now: datetime | None = None) -> dict[str, Next]:
    """What comes next for each of these tasks that is stopped: the stop that stands, its sentence's key, who has the
    task and the steps offered in order. What could not be read is named, and its steps are left out.

    tasks: their rows, as the Task API serves them. events: the event client, else this service's own. It reads the
    database and the events, so a caller in an async function gives it a thread."""
    from meta_harness import clients
    from meta_harness.stop_steps import facts

    events = events or clients.events("stop_steps")
    return offers(facts.read(tasks, events, now), events, now)


def offers(read: dict[str, tuple[Stop | None, Facts]], events: Any, now: datetime | None) -> dict[str, Next]:
    """What comes next for each of these tasks, from what was read of it."""
    from meta_harness.stop_steps import decide

    blocking = {found.change.way_task for _, found in read.values() if found.change.way_task}
    helped = _with_steps(blocking, events, now) if blocking else set()
    return {task_id: decide.offered(stop, _linked(found, helped)) for task_id, (stop, found) in read.items()}


def _linked(found: Facts, helped: set[str]) -> Facts:
    """The facts, with the task in the way named only when it has a step of its own to link to."""
    if found.change.way_task in helped:
        return found
    return replace(found, change=replace(found.change, way_task=""))


def _with_steps(task_ids: set[str], events: Any, now: datetime | None) -> set[str]:
    """Which of these stopped tasks have a step of their own, of those whoever asks may see. One that only opens another
    goal has none, as two tasks that wait on each other."""
    from meta_harness import db, work
    from meta_harness.stop_steps import decide, facts, steps
    from meta_harness.tasks import store

    rows = []
    with db.session(work.current(), autocommit=True) as conn:
        for task_id in sorted(task_ids):
            try:
                rows.append(store.get(conn, task_id))
            except store.NotFound:
                # The goal is linked in its place, which says no more than the issue does.
                continue
    read: dict[str, tuple[Stop | None, Facts]] = facts.read(rows, events, now)
    return {
        task_id for task_id, (stop, found) in read.items() if set(decide.offered(stop, found).names) - {steps.OPEN_GOAL}
    }
