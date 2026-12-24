"""Whether the table offered the step that starts a stopped task again, worked out before the Task API moves the task.

Nothing acts on the answer. The Task API keeps it on the stop (`stops.answer`), and `mh stop-steps` reads how the run
after it ended, before the table decides any step. So it never stops or holds up a start: one that fails, or takes longer
than WITHIN, is logged and gives None, and the stop says nothing about it.
"""

import asyncio
import functools
import logging
import time
from decimal import Decimal
from typing import Any

import anyio.from_thread

from meta_harness import db, passes, stop_steps
from meta_harness.stop_steps import decide, steps, stops
from meta_harness.work import Work

log = logging.getLogger("meta_harness.stop_steps")

# The most seconds a start waits for the answer.
WITHIN = 2.0
# How long nothing is worked out after one that took longer. Its thread still runs, and a turn of the Task Manager may
# start many tasks, one after another.
REST_SECONDS = 60.0
# What the table's answer always rests on, whatever step was asked for.
_ALWAYS = {"stops", "tries", "today"}

_NOT_NOTED = "whether the table offered the step that starts task %s again was not noted"

_rests_until = 0.0


async def was_offered(
    events: Any, task_id: str, action: str, complexity: str | None = None, max_usd: Decimal | None = None
) -> bool | None:
    """Whether the step this request asks for was offered, or was Muxxy's own next one. None for a task that is not
    stopped, and when it could not be worked out. events: the event client. The rest: what was asked of the Task API."""
    global _rests_until
    if time.monotonic() < _rests_until:
        return None
    asked = functools.partial(_offered, events, task_id, action, complexity, max_usd)
    # It changes nothing, so it runs in a copy that does not lead too.
    work = passes.awaited("was the step offered", asyncio.to_thread(asked), everywhere=True)
    try:
        return await asyncio.wait_for(work, WITHIN)
    except TimeoutError:
        _rests_until = time.monotonic() + REST_SECONDS
        log.warning(f"{_NOT_NOTED}: it took longer than %g seconds", task_id, WITHIN, extra={"problem": "defect"})
    except Exception as err:  # noqa: BLE001 - the start goes on whatever this meets
        log.warning(f"{_NOT_NOTED}: %s: %s", task_id, type(err).__name__, err, extra={"problem": "defect"})
    return None


def in_a_route(
    events: Any, task_id: str, action: str, complexity: str | None = None, max_usd: Decimal | None = None
) -> bool | None:
    """`was_offered` for a route that is no async function, which runs in a thread of its own."""
    return anyio.from_thread.run(was_offered, events, task_id, action, complexity, max_usd)


def _offered(events: Any, task_id: str, action: str, complexity: str | None, max_usd: Decimal | None) -> bool | None:
    from meta_harness.tasks import store

    with db.session(Work.for_deployment("the step that starts a stopped task"), autocommit=True) as conn:
        task = store.get(conn, task_id)
    if task["status"] not in stops.STOPPED:
        return None
    limit = task.get("max_usd")
    more = max_usd is not None and limit is not None and max_usd > Decimal(str(limit))
    found = stop_steps.of([task], events)[task_id]
    offered = (*found.names, found.own) if found.own else found.names
    request = steps.request_of(action, complexity, more)
    if steps.among(request, offered):
        return True
    # The step may be left out only because something could not be read.
    rests_on = {fact for step in steps.STEPS if steps.among(request, (step,)) for fact in decide.reads(step)}
    return None if set(found.unread) & (rests_on | _ALWAYS | {found.condition}) else False
