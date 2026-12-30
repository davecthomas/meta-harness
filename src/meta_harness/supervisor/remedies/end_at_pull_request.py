"""A task whose pull request merged or closed, with no workflow running for it, is closed or canceled to match: a
parked task no goal's sweep covers, and a queued task sent back to its pull request that a person merged or closed
since. A running task's end is its workflow's to write (stop_at_pull_request.py)."""

from meta_harness.planner import sweep
from meta_harness.supervisor.remedies import Context, Outcome, Remedy


class EndAtPullRequest(Remedy):
    id = "end_at_pull_request"

    async def apply(self, ctx: Context) -> Outcome | None:
        sup, task = ctx.supervisor, ctx.task
        ended = await sweep.end_by_pull_request(ctx.goal, task, ctx.pull, sup.tasks, sup.events, sweep.SweepResult(""))
        sup.forget_reads(task["id"])
        if not ended:
            # The task moved as this pass ran: the next pass decides from where it stands then.
            return None
        return Outcome("done", "ended it to match its pull request", "nothing: it is over")
