"""Asking for a run's sandbox slot before the run starts, and giving it up when the run does not start after all.

At most so many sandboxes are alive at once (the task policy's max_parallel). A run asks the scheduler for its
sandbox's slot from its workflow, which waits until an admission pass gives it (workflows.py RunTask._take_slot,
scheduler/slots.py). Its Lease step asks again as the sandbox starts, and gives the slot back once the sandbox is
gone (activities._lease and _release).

A run service with no service key has no scheduler to ask, so its runs wait for nothing.
"""

import asyncio

from temporalio import activity

from meta_harness import clients
from meta_harness.run_service.shared import SlotRequest


@activity.defn
async def ask_run_slot(request: SlotRequest) -> bool:
    """Asks for the slot of the run's sandbox, and returns whether the run has it. When it does not, the scheduler
    signals this workflow once it does. A scheduler that does not answer is asked again by Temporal."""
    if not clients.has_key():
        return True
    workflow_id = activity.info().workflow_id
    return await asyncio.to_thread(
        lambda: clients.scheduler().ask_slot(request.run_id, request.task_id, workflow_id, may_wait=True)
    )


@activity.defn
async def give_up_run_slot(run_id: str) -> None:
    """Gives up the slot of a run that does not start now, or its wait for one."""
    if clients.has_key():
        await asyncio.to_thread(lambda: clients.scheduler().release_slot(run_id))
