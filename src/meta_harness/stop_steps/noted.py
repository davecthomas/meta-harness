"""Whether the table offered the step that started a stopped task again, worked out once that start is saved.

Nothing acts on the answer. It is kept on the stop (`stops.note`), and `mh stop-steps` reads how the run after it ended,
before the table decides any step. So it holds nothing up and stops nothing: the start is saved and answered first, and
an answer that cannot be worked out leaves the stop as it is.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from meta_harness import db, passes
from meta_harness.stop_steps import decide, facts, steps, stops
from meta_harness.stop_steps.stops import Stop
from meta_harness.work import Work

log = logging.getLogger("meta_harness.stop_steps")

# How many are worked out at once. One more is left out: a turn of the Task Manager may start many tasks, one after
# another, and none of these reads is worth waiting for.
AT_ONCE = 2

_NOT_NOTED = "whether the table offered the step that started task %s again was not noted"
_going: set[asyncio.Task[Any]] = set()


async def started[T](events: Any, task_id: str, start: Callable[[], T]) -> T:
    """Runs what starts a stopped task again and returns what it returns, then has what was offered worked out behind
    the request. start: it blocks, so it runs in a thread. events: the event client."""
    before = await asyncio.to_thread(row_before, task_id)
    answer = await asyncio.to_thread(start)
    after(events, before)
    return answer


def row_before(task_id: str) -> dict[str, Any] | None:
    """The task's row before a start takes away what it says of the stop. None for no such task, and when it cannot be
    read: the start then says what is wrong."""
    from meta_harness.tasks import store

    try:
        with db.session(Work.for_deployment("the step that starts a stopped task"), autocommit=True) as conn:
            return store.rows_of(conn, [task_id]).get(task_id)
    except Exception as err:  # noqa: BLE001 - the start goes on whatever this meets
        log.info(f"{_NOT_NOTED}: %s: %s", task_id, type(err).__name__, err)
        return None


def after(events: Any, before: dict[str, Any] | None) -> None:
    """Has what was offered worked out, behind the request that started the task. before: the task's row before that,
    None when nothing read it."""
    if before is None or before["status"] not in stops.STOPPED:
        return
    if len(_going) >= AT_ONCE:
        log.info(f"{_NOT_NOTED}: %d others are being worked out", before["id"], len(_going))
        return
    # It writes only to the stop that this start answered, so it runs in a copy that does not lead too.
    work = passes.once("was the step offered", _worked_out(events, before), everywhere=True)
    _going.add(work)
    work.add_done_callback(_going.discard)


async def _worked_out(events: Any, before: dict[str, Any]) -> None:
    try:
        await asyncio.to_thread(_note, events, before)
    except Exception as err:  # noqa: BLE001 - the start is saved, and a stop with no answer says nothing wrong
        log.info(f"{_NOT_NOTED}: %s: %s", before["id"], type(err).__name__, err)


def _note(events: Any, before: dict[str, Any]) -> None:
    with Work.for_deployment("the step that started a stopped task").run():
        with db.session(autocommit=True) as conn:
            start = stops.left(conn, before)
        if start is None or not start.answered_by or start.answered_at is None:
            return
        offered = _offered(start, *facts.just_before(before, events, start.answered_at))
        if offered is None:
            return
        with db.session(autocommit=True) as conn:
            stops.note(conn, start, offered)


def _offered(start: Stop, stop: Stop | None, found: facts.Facts) -> bool | None:
    """Whether a step that this start may be was offered to whoever asked for it. start: the stop it answered. stop: the
    one that stood. None when such a step may be left out only because something could not be read."""
    request = stops.asked(start)
    may_be = {step for step in steps.STEPS if steps.among(request, (step,))}
    own = start.answered_who == stops.MUXXY
    if own:
        # It took the step, so today's rules left it a try. Its own list of tries may count this one by now.
        found = replace(found, own_left=found.own_left | may_be)
    comes = decide.offered(stop, found)
    if may_be & ({comes.own} if own else set(comes.names)):
        return True
    return None if any(decide.rests_on(step, comes.unread) for step in may_be) else False
