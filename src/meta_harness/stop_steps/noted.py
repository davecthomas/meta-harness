"""Whether the table offered the step that started a stopped task again, worked out once that start is saved.

Nothing acts on the answer. It is kept on the stops the start answered (`stops.note`), and `mh stop-steps` reads how the
run after it ended, before the table decides any step. So it holds nothing up and stops nothing: the start reads nothing
more for it, is saved and answered first, and an answer that cannot be worked out leaves its stops as they are.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from meta_harness import db, passes
from meta_harness.stop_steps import decide, facts, steps, stops
from meta_harness.stop_steps.stops import Answered, Stop
from meta_harness.work import Work

log = logging.getLogger("meta_harness.stop_steps")

# How many are worked out at once. One more is left out: a turn of the Task Manager may start many tasks, one after
# another, and none of these reads is worth waiting for.
AT_ONCE = 2

_NOT_NOTED = "whether the table offered the step that started task %s again was not noted"
_going: set[asyncio.Task[Any]] = set()


async def started[T](events: Any, start: Callable[[], T]) -> T:
    """Runs what starts a stopped task again and returns what it returns, then has what was offered worked out behind
    the request. start: it blocks, so it runs in a thread. events: the event client."""
    with stops.answers() as given:
        # The thread has a copy of this context, and so the same list.
        answer = await asyncio.to_thread(start)
    for each in given:
        _after(events, each)
    return answer


def _after(events: Any, start: Answered) -> None:
    task_id = start.before["id"]
    if len(_going) >= AT_ONCE:
        log.info(f"{_NOT_NOTED}: %d others are being worked out", task_id, len(_going))
        return
    # It writes only to the stops that this start answered, so it runs in a copy that does not lead too.
    work = passes.once("was the step offered", _worked_out(events, start), everywhere=True)
    _going.add(work)
    work.add_done_callback(_going.discard)


async def _worked_out(events: Any, start: Answered) -> None:
    try:
        await asyncio.to_thread(_note, events, start)
    except Exception as err:  # noqa: BLE001 - the start is saved, and a stop with no answer says nothing wrong
        log.info(f"{_NOT_NOTED}: %s: %s", start.before["id"], type(err).__name__, err)


def _note(events: Any, start: Answered) -> None:
    from meta_harness.tasks import store

    with Work.for_deployment("the step that started a stopped task").run():
        offered = _offered(start, *facts.just_before(store.as_got(start.before), events, start.at))
        if offered is None:
            return
        with db.session(autocommit=True) as conn:
            stops.note(conn, start, offered)


def _offered(start: Answered, stop: Stop | None, found: facts.Facts) -> bool | None:
    """Whether a step that this start may be was offered to whoever asked for it. stop: the one that stood. None when such
    a step may be left out only because something could not be read."""
    request = stops.asked(start.step, start.who)
    may_be = {step for step in steps.STEPS if steps.among(request, (step,))}
    comes = decide.offered(stop, found)
    if may_be & ({comes.own} if start.who == stops.MUXXY else set(comes.names)):
        return True
    return None if any(decide.rests_on(step, comes.unread) for step in may_be) else False
