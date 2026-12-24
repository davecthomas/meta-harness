"""A running task whose pull request merged or closed outside Muxxy: its run is stopped, and the task ends as merged
or as closed.

Its workflow may be anywhere: mid-run, waiting for checks, held for budget or a review, or waiting while its goal
is paused. Nothing it does now counts, and while it runs it holds its paths, so every task on them waits. The Task
Manager cancels the workflow with a reason that names the end (supervisor/pulls.py cancel_reason). The run stops
and is counted as for any cancel, and the workflow ends the task as pulls.end_of says, not as canceled. The end of
the pull request is recorded as the goal sweep records it.
"""

import asyncio
import functools
import logging
from typing import Any

from meta_harness.code_hosts import PullRequest
from meta_harness.planner import sweep
from meta_harness.stop_steps.stops import Commits
from meta_harness.supervisor import pulls
from meta_harness.supervisor.remedies import Context, Outcome, Remedy
from meta_harness.tasks.client import TaskClient

log = logging.getLogger(__name__)


async def _stood(task: dict[str, Any], pull: PullRequest) -> Commits | None:
    """Where a closed pull request stood: a person may have pushed before they closed it, and the run knows only the
    commits it saw itself. None when that fails or is slow, since the run is stopped either way."""
    try:
        return await asyncio.wait_for(sweep.stands_at(task, pull), pulls.STOOD_SECONDS)
    except Exception as err:  # noqa: BLE001 - only the record of the stop is less exact
        log.info("where the closed pull request of %s stood could not be read: %r", task["id"], err)
        return None


async def _still(tasks: TaskClient, task: dict[str, Any]) -> bool:
    """Whether the task has not moved since the pass listed it. A pass reads many tasks, and a task that starts again
    meanwhile may keep its pull request's address: its new run is not the one that this end is for."""
    now = await asyncio.to_thread(tasks.get, task["id"])
    return all(now.get(each) == task.get(each) for each in ("status", "status_changed_at", "retries", "pr_url"))


class StopAtPullRequest(Remedy):
    id = "stop_at_pull_request"

    async def apply(self, ctx: Context) -> Outcome | None:
        sup, task, pull = ctx.supervisor, ctx.task, ctx.pull
        stands = functools.partial(_stood, task, pull) if pull.state == "closed" and pull.head_sha else None
        still = functools.partial(_still, sup.tasks, task)
        if not await sup.workflows.end_at_pull_request(task["id"], pull.state, task["pr_url"], stands, still):
            # Its workflow ended or the task moved on as this pass ran: the next pass decides from where it stands then.
            return None
        await sweep.record_pull_request_end(ctx.goal, task, pull, sup.events)
        sup.forget_reads(task["id"])
        return Outcome(
            "started",
            f"stopped its run: its pull request {pull.state} outside Muxxy",
            "its run ends the task as merged" if pull.state == "merged" else "its run ends the task as closed",
        )
