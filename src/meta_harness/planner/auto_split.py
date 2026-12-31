"""The planner splits the issue of a task that stopped too large for one run itself, instead of waiting for an
operator.

After each sweep of an active goal, each open issue whose failed task is larger than one run (supervisor/too_large.py)
is split the way an operator's Split would: one model call drafts the parts, each a complete issue (splits.draft), and
split_issue creates them, labeled, each with a `Split from` line, the original told where its work went, and its task
is closed once the parts exist. Every try is a remedy in the supervisor's ledger, keyed by the issue's ref, with why,
what was done and what comes next (too_large.recorded). A try that fails counts too, so the planner stops at the task
policy's `remedies.auto_split` tries (default 1, 0 turns it off). Once they are used, the issue's card offers a person
Split (`offers_split`), and the split routes take it (`splittable`).

An issue too large for one run that a goal takes in is split as it is taken in, by the issue builder, under the same
cap (taking_in.py).
"""

import asyncio
import logging
from typing import Any

from meta_harness.config.kinds import remedy_tries
from meta_harness.health import authorization
from meta_harness.planner import muxxy_devs, remedy_permission, splits, store
from meta_harness.planner.split_issue import SplitRefused, close_replaced, split_issue
from meta_harness.planner.sweep import as_read, goal_tracker
from meta_harness.run_service import routing
from meta_harness.supervisor import ledger
from meta_harness.supervisor.too_large import larger_than_a_run, too_large, tries_left
from meta_harness.supervisor.too_large import recorded as too_large_record
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError
from meta_harness import spend
from meta_harness import db
from meta_harness.said import capped

log = logging.getLogger("meta_harness.planner")
REMEDY = "auto_split"


def _unsplit(link: dict, task: dict | None) -> bool:
    """Whether the issue is open, the goal's still, never split, and its task is this one."""
    return (
        task is not None
        and link.get("task_id") == task["id"]
        and link["state"] == "open"
        and link.get("split_into") is None
        and not link.get("dropped")
    )


def splittable(link: dict, task: dict | None, events: Any) -> bool:
    """Whether a person may split the issue in place of its failed task: the issue is open and not split, and
    its task stopped larger than one run with no pull request (too_large.larger_than_a_run). The split routes
    take such an issue, and its card offers Split once Muxxy no longer splits it itself (`offers_split`)."""
    return _unsplit(link, task) and larger_than_a_run(task or {}, events)


def offers_split(links: list[dict], tasks: list[dict], events: Any) -> set[str]:
    """The refs of the issues whose card offers a person Split for a failed task (`splittable`): those Muxxy
    does not split itself, its tries used or its split once undone. While Muxxy has a try left, it splits the
    issue after the goal's next sweep (`run`)."""
    by_id = {task["id"]: task for task in tasks}
    return {
        link["ref"]
        for link in links
        if splittable(link, by_id.get(link.get("task_id") or ""), events)
        and (link.get("split_undone") is not None or not tries_left(link["ref"]))
    }


def stopped(goal_id: str, tasks: Any, statuses: list[str]) -> list[tuple[dict, dict]]:
    """Each open issue of the goal that no one has split and whose task is in one of these statuses, with the task."""
    with db.session(autocommit=True) as conn:
        links = {link["task_id"]: link for link in store.links(conn, goal_id) if link.get("task_id")}
    return [
        (links[task["id"]], task)
        for task in tasks.list(statuses, goal_id, None)
        if task["id"] in links and _unsplit(links[task["id"]], task)
    ]


async def as_approved(goal: dict, link: dict, source: Any) -> Any | None:
    """The issue as its tracker (source, the goal's) has it now, or None when an outsider changed it since it was read:
    the sweep holds it to be read again, and nothing is drafted from the new text."""
    issue = await source.read(link["ref"])
    if not await as_read(issue, link, await muxxy_devs.outsider(issue, goal, source=source)):
        return None
    return issue


def _too_large_for_a_run(goal_id: str, tasks: Any, events: Any) -> list[tuple[dict, dict]]:
    """Each open issue of the goal whose failed task is too large for one run (supervisor.too_large),
    and that no one has split. Keep the attempt and revision that stopped."""
    return [
        (link, task)
        for link, task in stopped(goal_id, tasks, ["failed"])
        # A person undid its split: it runs as one, and Muxxy does not split it again by itself.
        if link.get("split_undone") is None and too_large(task, events, link["ref"])
    ]


@spend.records("split_drafted")
async def run(goal: dict, tracker: Any, events: Any, tasks: Any = None) -> list[str]:
    """Split the issue of each task of the active goal that failed for being too large for one run, whose task is
    then closed. Returns the refs split."""
    if goal["status"] != "active" or tasks is None:
        return []
    most = remedy_tries(routing.task_policy(), REMEDY)
    done = []
    try:
        candidates = await asyncio.to_thread(_too_large_for_a_run, goal["id"], tasks, events)
    except TaskApiError as err:
        log.warning(
            "goal %s: could not read its failed tasks to split them: %s",
            goal["id"],
            err,
            extra={"problem": "outside"},
        )
        return []
    for link, task in candidates:
        failed_task = task["id"]
        tried = await asyncio.to_thread(ledger.tries_for_issue, link["ref"], REMEDY)
        if tried >= most:
            continue
        record = {
            "ref": link["ref"],
            "goal_id": goal["id"],
            "situation": "failed_too_large",
            "remedy": REMEDY,
            "try": tried + 1,
            "of": most,
            "because": "its task ran out of turns or time, so the issue is split into smaller ones",
        }
        try:
            async with remedy_permission.remedy(link["ref"], goal, failed_task, task):
                issue = await as_approved(goal, link, goal_tracker(tracker, goal))
                if issue is None:
                    continue
                await authorization.before()
                drafts, model, cost = await splits.draft(issue, list((link.get("sizing") or {}).get("split") or []))
                events.emit(
                    "split_drafted",
                    {"goal_id": goal["id"], "ref": link["ref"], "parts": len(drafts), "model": model, "usd_cost": cost},
                    actor="planner",
                    tags={"goal_id": goal["id"]},
                )
                await authorization.before()
                created = await split_issue(
                    goal, link, [(d["title"], d["body"]) for d in drafts], tracker, events, "planner", failed_task
                )
                await authorization.before()
                await close_replaced(tasks, goal["id"], link["ref"], failed_task, created)
        except authorization.Stale:
            # Losing permission is not a failed split and does not use up a try.
            continue
        except SplitRefused as err:
            if err.status != 409:
                await _failed(events, goal, link, record, tried, most, err)
                continue
            # Someone pressed Split as Muxxy drafted the parts, and theirs went first: their answer stands, Muxxy
            # makes no second split, and the try is not counted against the issue.
            log.info("goal %s: %s was answered while Muxxy split it: %s", goal["id"], link["ref"], err)
            continue
        except (splits.SplitError, TrackerError) as err:
            await _failed(events, goal, link, record, tried, most, err)
            continue
        names = ", ".join(splits.short(r) for r in created)
        await too_large_record(
            events,
            {
                **record,
                "outcome": "done",
                "did": f"split it into {len(created)} smaller issues: {names}",
                "next": "they run in its place, and it closes once they are all done",
                "error": None,
            },
        )
        done.append(link["ref"])
    return done


async def _failed(events: Any, goal: dict, link: dict, record: dict, tried: int, most: int, err: Exception) -> None:
    # Most often the model or the tracker failed (SplitError, TrackerError, a 502 SplitRefused).
    log.warning(
        "goal %s: could not split %s itself: %s. It waits for an operator",
        goal["id"],
        link["ref"],
        err,
        extra={"problem": "outside"},
    )
    await too_large_record(
        events,
        {
            **record,
            "outcome": "failed",
            "did": "could not split it",
            "next": "split it, or run it as one, from the goal's page" if tried + 1 >= most else "I try again later",
            "error": capped(str(err)),
        },
    )
