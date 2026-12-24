"""Which server a run's task sandbox is on, for every step that acts on one.

A step has the run's id and no more: a message to its agent comes hours after the sandbox started, from another
activity. Each asks here, so the answer is found in one way.
"""

from __future__ import annotations

from meta_harness.run_service import sandbox


async def of(run_id: str) -> sandbox.Server | None:
    """The server the run's sandbox is on, or is to start on. None: this one, where every run's is today."""
    return None


async def sandboxes(run_id: str) -> sandbox.Sandboxes:
    """The sandboxes on that server, the run's own among them (sandbox.at)."""
    return sandbox.at(await of(run_id))
