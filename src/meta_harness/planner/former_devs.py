"""What ends when a person may no longer work on Muxxy's own repo (docs/technical-design.md, "Users").

A sysadmin sets a Muxxy dev back to user, or ends the account. The person's goals on Muxxy's own repo then pause, their
tasks there are canceled, and their open pull requests there are closed, each with a comment that says why. The
GitHub App does it, since the change is no one's own any more. Making a Muxxy dev a sysadmin ends nothing: they may
still hold the repo (users.is_muxxy_dev).

`turn` finds that work from the records alone, so nothing depends on the press that took the role away: the press runs
one at once, and the planner runs one as it starts and when a role changes or an account ends. A turn that GitHub did
not let end it all runs again after a wait that grows (passes.on). Until then nothing of theirs lands, since a push and
a merge each ask who holds the repo (run_service/repo_holder.py), and their goal starts again only once they may hold it
(store.update).
"""

import asyncio
import functools
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from meta_harness import code_hosts, db, errors, outbound, passes, shown
from meta_harness.events.client import Events
from meta_harness.planner import goal_moves, muxxy_devs, store, sweep
from meta_harness.run_service import provenance
from meta_harness.supervisor import pulls
from meta_harness.tasks.client import TaskClient
from meta_harness.work import Work

log = logging.getLogger("meta_harness.planner")

NAME = "work of former Muxxy devs"
ONE_GOAL = "work of a former Muxxy dev on one goal"
# Why their goal paused, which they read at the top of its page, and why each of its tasks was canceled.
GOAL_WHY = "You no longer work on Muxxy's own repo as a Muxxy dev."
TASK_WHY = "its goal's owner no longer works on Muxxy's own repo as a Muxxy dev"
# The comment on each pull request. The repo is public, so it names no one and says nothing of their account.
CLOSED = (
    "Closed: the Muxxy dev whose goal this change is from no longer works on this repo. Muxxy canceled the change's "
    "task and deleted this branch."
)

Lock = Callable[[str], AbstractAsyncContextManager[Any]]


class NotEnded(errors.OutsideError):
    """Some of a goal's work could not be ended, since GitHub or the task service failed. The next turn tries again."""


def goals(conn: Any) -> list[dict]:
    """The goals on Muxxy's own repo whose owner is a console user who may no longer hold it, ended ones included,
    since an ended goal may have left a pull request open."""
    rows = conn.execute(
        "SELECT g.id FROM planner.goal g WHERE g.audience IS DISTINCT FROM 'sysadmin' "
        "AND planner.on_muxxy_repo(g.repos) AND NOT planner.muxxy_teammate(lower(COALESCE(g.owner, g.created_by))) "
        "AND EXISTS (SELECT 1 FROM planner.console_user u "
        "WHERE lower(u.email) = lower(COALESCE(g.owner, g.created_by))) ORDER BY g.created_at, g.id"
    ).fetchall()
    return [store.get(conn, goal_id) for (goal_id,) in rows]


async def turn(tasks: TaskClient, events: Events, lock: Lock, who: str = "planner") -> None:
    """Ends the work of every former Muxxy dev on Muxxy's own repo, one goal's failure never stopping the next. who:
    the sysadmin whose press took the role away, or the planner. lock: the goal's sweep lock, so no sweep in progress
    makes a task after its goal's tasks are ended."""

    def found() -> list[dict]:
        with db.session(autocommit=True) as conn:
            return goals(conn)

    with goal_moves.FOR_OWNER.run():
        for goal in await asyncio.to_thread(found):
            await passes.part(ONE_GOAL, functools.partial(_end, goal, tasks, events, lock, who))


async def _end(goal: dict, tasks: TaskClient, events: Events, lock: Lock, who: str) -> None:
    """Pauses the goal, then ends each of its tasks on Muxxy's own repo, one's failure never stopping the next."""
    failed: list[str] = []
    async with lock(goal["id"]):
        await asyncio.to_thread(_pause, goal["id"], events, who)
        every = await asyncio.to_thread(tasks.list, None, goal["id"], None)
        ended = await asyncio.to_thread(_pull_requests_ended, every)
        for task in every:
            if not muxxy_devs.on_muxxy([str(task.get("repo") or "")]):
                continue
            pr_url = str(task.get("pr_url") or "") if task["id"] not in ended else ""
            try:
                await _end_task(goal, task, pr_url, tasks, events, who)
            except errors.MuxxyError as err:
                failed.append(f"{task['id']}: {err}")
    if failed:
        raise NotEnded(f"goal {goal['id']}: could not end {'; '.join(failed)}")


def _pause(goal_id: str, events: Events, who: str) -> None:
    """Pauses the goal, and ends its wait for another goal, which would start it. One that stopped or ended already
    keeps its status."""
    with db.session(autocommit=True) as conn:
        now = store.get(conn, goal_id)
    if now["status"] not in (*goal_moves.PAUSABLE, "paused"):
        return
    waits: dict[str, Any] = {"start_after": [], "start_after_refs": []}
    goal_moves.pause_for(events, goal_id, who, now["status"], {**waits, "sysadmin_stop_reason": GOAL_WHY})


def _pull_requests_ended(every: list[dict]) -> set[str]:
    """The tasks whose pull request is known to have ended, so it is read no more."""
    held = {task["id"]: task["pr_url"] for task in every if task.get("pr_url")}
    if not held:
        return set()
    with db.session(autocommit=True) as conn:
        return store.ended_pull_requests(conn, held)


async def _end_task(goal: dict, task: dict, pr_url: str, tasks: TaskClient, events: Events, who: str) -> None:
    """Cancels the task and closes its pull request, when it has one whose end no one recorded (pr_url). A task whose
    run is live is canceled before GitHub is asked anything, so it stops whatever GitHub answers. A pull request that
    merged is left as it is, with its task when no run is live: its work is on the default branch, and the goal's watch
    records the merge."""

    async def cancel() -> None:
        if task["status"] in shown.CANCELABLE and not task.get("cancel_requested"):
            await asyncio.to_thread(tasks.cancel, task["id"], TASK_WHY, who, "paused")

    live = task["status"] in shown.LIVE
    if live:
        await cancel()
    host = code_hosts.of(Work.for_deployment(NAME))
    repo, number, pull = "", 0, {}
    if pr_url and task["status"] != "closed":
        repo, number = code_hosts.pr_number(pr_url)
        pull = await host.pull_request(repo, number)
        if pull.get("merged") or pull.get("merged_at"):
            return
    if not live:
        await cancel()
    if not pull or not pulls.closes(task):
        return
    body = await outbound.prepare(CLOSED, outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.FIXED))
    signed = provenance.Provenance(provenance.COMMENT, task=task["id"])
    branch = str((pull.get("head") or {}).get("ref") or "")
    did = await host.close_pull_request(repo, number, body, branch, provenance=signed)
    log.info("task %s: %s: %s", task["id"], pr_url, did)
    await sweep.record_pull_request_end(goal, task, await host.read_pull_request(repo, number), events)
