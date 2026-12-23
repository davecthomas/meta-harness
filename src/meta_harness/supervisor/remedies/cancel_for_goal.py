"""A task of a goal that ended is canceled: nothing will ever start one that has not started. The task keeps how its
goal ended, so a goal reopened later does not take it for a task a person gave up (planner/aside.py)."""

import asyncio

from meta_harness.supervisor.remedies import Context, Outcome, Remedy


class CancelForGoal(Remedy):
    id = "cancel_for_goal"

    async def apply(self, ctx: Context) -> Outcome:
        ended = ctx.facts.goal if ctx.facts else (ctx.goal or {}).get("status") or "left"
        await asyncio.to_thread(ctx.supervisor.tasks.cancel, ctx.task["id"], ctx.decision.reason, "supervisor", ended)
        return Outcome("done", "canceled it", "nothing: its goal is over")
