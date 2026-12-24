"""A running task whose pull request merged or closed outside Muxxy: its run is stopped, and the task ends as merged
or as closed.

Its workflow may be anywhere: mid-run, waiting for checks, held for budget or a review, or waiting while its goal
is paused. Nothing it does now counts, and while it runs it holds its paths, so every task on them waits. The Task
Manager cancels the workflow with a reason that names the end (supervisor/pulls.py cancel_reason). The run stops
and is counted as for any cancel, and the workflow ends the task as pulls.end_of says, not as canceled. The end of
the pull request is recorded as the goal sweep records it.
"""

from meta_harness.planner import sweep
from meta_harness.supervisor.remedies import Context, Outcome, Remedy


class StopAtPullRequest(Remedy):
    id = "stop_at_pull_request"

    async def apply(self, ctx: Context) -> Outcome | None:
        sup, task, pull = ctx.supervisor, ctx.task, ctx.pull
        # A person may have pushed before they closed it, and the run knows only the commits it saw itself.
        stood = await sweep.stands_at(task, pull) if pull.state == "closed" and pull.head_sha else None
        if not await sup.workflows.end_at_pull_request(task["id"], pull.state, task["pr_url"], stood):
            # Its workflow ended as this pass ran: the next pass finds no run, and decides from there.
            return None
        await sweep.record_pull_request_end(ctx.goal, task, pull, sup.events)
        sup.forget_reads(task["id"])
        return Outcome(
            "started",
            f"stopped its run: its pull request {pull.state} outside Muxxy",
            "its run ends the task as merged" if pull.state == "merged" else "its run ends the task as closed",
        )
