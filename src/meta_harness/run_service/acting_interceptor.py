"""Names the operator an activity acts as before it runs: its `Work.acts_as`, which the code host reads.

Every activity runs in one task's RunTask workflow, whose id is the task's. The worker reads whose GitHub access that
work uses here, once per activity, so no activity or code host call has to pass it along: the goal or the task the
activity's arguments name, or else the workflow's own task (`acting.of_activity`). A goal with no operator uses the
GitHub App. An activity is never left on the App because its arguments are a bare id or name nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from meta_harness import acting
from meta_harness import work
from meta_harness.run_service.shared import WORKFLOW_ID_PREFIX


class _Inbound(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        workflow_id = activity.info().workflow_id or ""
        # A task's workflow has the task's id (run_service/start.py). The local starter's has a REF that names no task
        # (run_service/starter.py), so it is not looked up.
        task = "" if workflow_id.startswith(WORKFLOW_ID_PREFIX) else workflow_id
        who = await asyncio.to_thread(acting.of_activity, input.fn, input.args, task)
        with work.current().acting(who).run():
            return await super().execute_activity(input)


class ActingInterceptor(Interceptor):
    """Sets the acting operator around each activity."""

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Inbound(next)
