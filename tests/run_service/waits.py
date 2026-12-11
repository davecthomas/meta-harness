"""The waits a run service test makes before it acts on a workflow.

Each waits for what the workflow did: an event in its history, or a call its stand-in activities recorded. None
waits for a length of time, which says nothing of where the workflow is, and a time-skipping test server can pass
it. The bound is only so a test that never gets there fails, naming what it waited for, instead of hanging.

An activity stand-in that sets an `asyncio.Event` as it is called needs no helper: the test awaits the event. A
stand-in run that waits for one heartbeats while it waits (`beating`).
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable

from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHandle

# How often a wait looks again, and how many times, so a wait gives up after about 30 seconds.
EVERY = 0.05
TRIES = 600


async def until(done: Callable[[], bool | Awaitable[bool]], what: str) -> None:
    """Waits until `done` says the workflow got to what the test acts on next. Fails naming `what` when it never
    does."""
    for _ in range(TRIES):
        answer = done()
        if await answer if inspect.isawaitable(answer) else answer:
            return
        await asyncio.sleep(EVERY)
    raise AssertionError(f"the workflow never got to {what}")


async def reached(handle: WorkflowHandle, event: "EventType.ValueType") -> None:
    """Waits until the workflow's history holds an event of the type."""

    async def found() -> bool:
        return any(e.event_type == event for e in (await handle.fetch_history()).events)

    await until(found, EventType.Name(event))


async def settled(handle: WorkflowHandle) -> None:
    """Waits until the workflow has nothing in flight: every activity it scheduled has completed, and so has its
    last workflow task. A paused task then waits for its goal to resume.

    A cancel sent while an activity's end is in flight can meet that end on the time-skipping test server, which
    then refuses the cancel's workflow task (ACTIVITY_UNKNOWN) and never gives the workflow another. Temporal's
    own server takes it."""

    async def quiet() -> bool:
        events = (await handle.fetch_history()).events
        scheduled = {e.event_id for e in events if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED}
        completed = {
            e.activity_task_completed_event_attributes.scheduled_event_id
            for e in events
            if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED
        }
        return scheduled <= completed and events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED

    await until(quiet, "a wait with nothing in flight")


async def beating(event: asyncio.Event, seconds: float = 30) -> bool:
    """Waits for `event` inside a stand-in run, heartbeating as a run does, so a wait the workflow times (a message
    offered again) does not end the run as gone. Returns whether the event was set."""
    deadline = asyncio.get_running_loop().time() + seconds
    while not event.is_set() and asyncio.get_running_loop().time() < deadline:
        activity.heartbeat()
        try:
            await asyncio.wait_for(event.wait(), timeout=0.5)
        except TimeoutError:
            pass
    return event.is_set()
