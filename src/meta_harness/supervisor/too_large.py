# Created by the meta-harness in run t-30372f9daa0d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""One decision, shared by the supervisor, the planner's auto split and a person's Split: whether a failed task
is too large for one run. All read it here, so the Task Manager never hands a task to the Goal Planner that the
planner then leaves alone, and a person's Split takes exactly the tasks Muxxy's own would."""

import asyncio
from typing import Any

from meta_harness.config.kinds import remedy_tries
from meta_harness.run_service import routing
from meta_harness.supervisor import failures, ledger

REMEDY = "auto_split"


def _out_of_run(task: dict) -> bool:
    """Whether the task failed with no pull request at a turn or time limit: the facts its record holds, read
    before any event."""
    return task.get("status") == "failed" and not task.get("pr_url") and failures.of(task).out_of_run


def larger(task: dict, events: Any, strongest: bool = False) -> bool:
    """Whether the task's work is larger than one run, whatever its status: of high complexity, last routed to the complex
    tier, or past its size's turns on any tier. strongest: its last run was on the strongest tier it may use, which a
    task held to its pair or to a lower tier reaches below the complex one. Only stop_steps/facts.py says so yet: the
    routes that split an issue refuse such a task until part 3 of docs/specs/actions-that-fix-the-cause.md."""
    # Imported here: the supervisor's loop imports this module.
    from meta_harness.supervisor import loop

    return (
        strongest
        or task.get("complexity") == "high"
        or loop.last_tier(events, task["id"]) == "complex"
        or loop.over_turns(events, task)
    )


def larger_than_a_run(task: dict, events: Any) -> bool:
    """Whether the failed task has no pull request, stopped at a turn or time limit, and is larger than one
    run. Its issue may then be split into smaller ones that run in its place, whoever splits it."""
    return _out_of_run(task) and larger(task, events)


def tries_left(ref: str) -> bool:
    """Whether Muxxy has an auto_split try left on the issue: the task policy's tries, less those the ledger
    counts."""
    return ledger.tries_for_issue(ref, REMEDY) < remedy_tries(routing.task_policy(), REMEDY)


def too_large(task: dict, events: Any, ref: str | None = None) -> bool:
    """Whether Muxxy splits the failed task's issue itself: the task is larger than one run (larger_than_a_run)
    and an auto_split try is left on its issue (ref, or the task's own). A task that fails any of these is the
    operator's to retry, split or cancel."""
    ref = ref or task.get("external_ref") or ""
    if not ref or not _out_of_run(task) or not tries_left(ref):
        return False
    return larger(task, events)


async def recorded(events: Any, record: dict[str, Any]) -> None:
    """Records one of Muxxy's own splits of an issue, done or failed, in the supervisor's ledger, which counts the
    tries (`tries_left`), and as `remedy_applied` under the issue's goal: why, what Muxxy did and what comes next.
    The planner's split of an issue a goal took in (planner/taking_in.py) and of a failed task's issue
    (planner/auto_split.py) both record theirs here."""
    await asyncio.to_thread(ledger.write, record)
    payload = {k: record[k] for k in ("situation", "remedy", "try", "outcome", "because", "did", "next")}
    payload |= {"of": record["of"] or 0, "ref": record["ref"]}
    if record.get("error"):
        payload["error"] = record["error"]
    events.emit("remedy_applied", payload, actor="planner", tags={"goal_id": record["goal_id"]})
