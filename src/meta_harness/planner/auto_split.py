"""The planner splits an issue it held as too large itself, instead of waiting for an operator.

After each sweep of an active goal, each issue the sweep held for its size (and that no one has split, run
anyway, or made a task of) is split the way an operator's Split would: one model call drafts the parts, each a
complete issue (splits.draft), and split_issue creates them, labeled, each with a `Split from` line, the
original told where its work went. Every try is a remedy in the supervisor's ledger, keyed by the issue's ref,
with why, what was done and what comes next. A try that fails counts too, so the planner stops at the task
policy's `remedies.auto_split` tries (default 1, 0 turns it off) and the held issue is the operator's, with its
Split and Run anyway buttons.

While Muxxy has a try left, the issue's Board card shows no Split or Run anyway and says Muxxy is splitting it
(`promises`, served with the goal's issues). If no split came within SPLITS_WITHIN of Muxxy first saying so, the
buttons come back with why. Muxxy and a person who presses a button as it splits both claim the split
(store.claim_split, store.run_anyway): one wins, and Muxxy leaves an issue someone else answered without counting
a try.

An issue whose task failed larger than one run is split the same way, and its task is closed once the parts
exist. Once Muxxy's tries for it are used, its card offers a person Split (`offers_split`), and the split routes
take it (`splittable`).
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from meta_harness.config.kinds import remedy_tries
from meta_harness.planner import splits, store
from meta_harness.planner.split_issue import SplitRefused, close_replaced, split_issue
from meta_harness.planner.sweep import goal_tracker, still_as_read
from meta_harness.run_service import routing
from meta_harness.supervisor import failures, ledger, moves
from meta_harness.supervisor.too_large import larger_than_a_run, too_large, tries_left
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError
from meta_harness import spend
from meta_harness import db
from meta_harness.said import capped

log = logging.getLogger("meta_harness.planner")
REMEDY = "auto_split"


def _held_large(goal_id: str, claimed: bool = False) -> list[dict]:
    """The goal's open issues held for their size that no one has split, run anyway or made a task of. With
    claimed, also those whose split is claimed and whose parts are still being made (split_into empty)."""
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal_id)
    return [
        link
        for link in links
        if link["state"] == "open"
        and failures.hold_of(link) == "size"
        and (link.get("split_into") is None or (claimed and link.get("split_into") == []))
        and not link.get("run_anyway")
        and link.get("split_undone") is None
        and not link.get("task_id")
        and not link.get("dropped")
    ]


# How long a split Muxxy says it is making may go unmade before the card's Split and Run anyway come back: the
# window of every step Muxxy says it is taking (moves.CLAIMED_FOR).
SPLITS_WITHIN = moves.CLAIMED_FOR
# What a held issue's card says in place of its buttons while Muxxy splits it, and with them once it did not.
SPLITTING = "Muxxy is splitting this issue."
NOT_SPLIT = "Muxxy did not split this issue within 2 minutes, so it is up to you now."


def promised_at(ref: str, attempt: int) -> datetime:
    """When Muxxy first said it makes this try at splitting the issue. The first time it is asked is that time."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO planner.auto_split_promise (ref, try) VALUES (%s, %s) "
            "ON CONFLICT (ref, try) DO UPDATE SET ref = EXCLUDED.ref RETURNING promised_at",
            (ref, attempt),
        ).fetchone()
    if row is None:
        raise RuntimeError(f"no auto split promise row for {ref} try {attempt}")
    return row[0]


def promises(goal: dict) -> dict[str, dict]:
    """For each held issue of the goal that Muxxy splits itself, by the checks `run` makes, what its Board card
    says: {splitting, says}. While splitting, the card has no Split or Run anyway. Once SPLITS_WITHIN has passed
    since Muxxy first said so and the issue is still not split, splitting is False and the buttons come back,
    saying why. An issue whose split is claimed and not yet made counts while Muxxy has a try left. Once its
    tries are used, the issue is the operator's and is not here."""
    if goal.get("status") != "active":
        return {}
    most = remedy_tries(routing.task_policy(), REMEDY)
    if most <= 0:
        return {}
    found = {}
    for link in _held_large(goal["id"], claimed=True):
        tried = ledger.tries_for_issue(link["ref"], REMEDY)
        if tried >= most:
            continue
        late = not moves.claim_holds(promised_at(link["ref"], tried + 1), datetime.now(UTC))
        found[link["ref"]] = {"splitting": not late, "says": NOT_SPLIT if late else SPLITTING}
    return found


def will_split(goal: dict) -> set[str]:
    """The refs of the goal's held issues Muxxy is splitting itself (`promises`): no need asks the operator to
    split or run one of them. Once its tries are used, or the split is late, the issue is theirs."""
    return {ref for ref, promise in promises(goal).items() if promise["splitting"]}


def mark(goal: dict, issues: list[dict]) -> None:
    """Give each of the goal's issues, as its page shows them, what Muxxy's own split of it says (`promises`):
    muxxy_split is {splitting, says}, or None when Muxxy is not splitting it. The page decides nothing itself."""
    found = promises(goal)
    for issue in issues:
        issue["muxxy_split"] = found.get(issue["ref"])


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


def _too_large_for_a_run(goal_id: str, tasks: Any, events: Any) -> list[tuple[dict, str]]:
    """Each open issue of the goal whose failed task is too large for one run (supervisor.too_large),
    and that no one has split. With the task's id."""
    with db.session(autocommit=True) as conn:
        links = {link["task_id"]: link for link in store.links(conn, goal_id) if link.get("task_id")}
    found = []
    for task in tasks.list(["failed"], goal_id, None):
        link = links.get(task["id"])
        if (
            link
            and _unsplit(link, task)
            # A person undid its split: it runs as one, and Muxxy does not split it again by itself.
            and link.get("split_undone") is None
            and too_large(task, events, link["ref"])
        ):
            found.append((link, task["id"]))
    return found


@spend.records("split_drafted")
async def run(goal: dict, tracker: Any, events: Any, tasks: Any = None) -> list[str]:
    """Split each issue of the active goal held for its size, and each whose task failed for being too large
    for one run, whose task is then closed. Returns the refs split."""
    if goal["status"] != "active":
        return []
    most = remedy_tries(routing.task_policy(), REMEDY)
    done = []
    candidates: list[tuple[dict, str | None]] = [
        (link, None) for link in await asyncio.to_thread(_held_large, goal["id"])
    ]
    if tasks is not None:
        try:
            candidates += await asyncio.to_thread(_too_large_for_a_run, goal["id"], tasks, events)
        except TaskApiError as err:
            log.warning(
                "goal %s: could not read its failed tasks to split them: %s",
                goal["id"],
                err,
                extra={"problem": "outside"},
            )
    for link, failed_task in candidates:
        tried = await asyncio.to_thread(ledger.tries_for_issue, link["ref"], REMEDY)
        if tried >= most:
            continue
        record = {
            "ref": link["ref"],
            "goal_id": goal["id"],
            "situation": "held_large" if failed_task is None else "failed_too_large",
            "remedy": REMEDY,
            "try": tried + 1,
            "of": most,
            "because": "the issue is too large for one pull request"
            if failed_task is None
            else "its task ran out of turns or time, so the issue is split into smaller ones",
        }
        if failed_task is None and not await asyncio.to_thread(_still_held, goal["id"], link["ref"]):
            # Someone split it or ran it anyway since the list was read: nothing to draft, and no try is used.
            continue
        try:
            issue = await goal_tracker(tracker, goal).read(link["ref"])
            if not await still_as_read(issue, link):
                # An outsider changed it after an operator read it: the sweep holds it to be read again, and
                # nothing is drafted from the new text.
                continue
            drafts, model, cost = await splits.draft(issue, list((link.get("sizing") or {}).get("split") or []))
            events.emit(
                "split_drafted",
                {"goal_id": goal["id"], "ref": link["ref"], "parts": len(drafts), "model": model, "usd_cost": cost},
                actor="planner",
                tags={"goal_id": goal["id"]},
            )
            created = await split_issue(
                goal, link, [(d["title"], d["body"]) for d in drafts], tracker, events, "planner", failed_task
            )
        except SplitRefused as err:
            if err.status != 409:
                await _failed(events, goal, link, record, tried, most, err)
                continue
            # Someone pressed Split or Run anyway as Muxxy drafted the parts, and theirs went first: their answer
            # stands, Muxxy makes no second split, and the try is not counted against the issue.
            log.info("goal %s: %s was answered while Muxxy split it: %s", goal["id"], link["ref"], err)
            continue
        except (splits.SplitError, TrackerError) as err:
            await _failed(events, goal, link, record, tried, most, err)
            continue
        names = ", ".join(splits.short(r) for r in created)
        if failed_task:
            await close_replaced(tasks, goal["id"], link["ref"], failed_task, created)
        await _record(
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


def _still_held(goal_id: str, ref: str) -> bool:
    """Whether the issue still waits for a split: held for its size, not split, run anyway or claimed."""
    return any(link["ref"] == ref for link in _held_large(goal_id))


async def _failed(events: Any, goal: dict, link: dict, record: dict, tried: int, most: int, err: Exception) -> None:
    # Most often the model or the tracker failed (SplitError, TrackerError, a 502 SplitRefused).
    log.warning(
        "goal %s: could not split %s itself: %s. It waits for an operator",
        goal["id"],
        link["ref"],
        err,
        extra={"problem": "outside"},
    )
    await _record(
        events,
        {
            **record,
            "outcome": "failed",
            "did": "could not split it",
            "next": "split it, or run it as one, from the goal's page" if tried + 1 >= most else "I try again later",
            "error": capped(str(err)),
        },
    )


async def _record(events: Any, record: dict) -> None:
    await asyncio.to_thread(ledger.write, record)
    payload = {k: record[k] for k in ("situation", "remedy", "try", "outcome", "because", "did", "next")}
    payload |= {"of": record["of"] or 0, "ref": record["ref"]}
    if record.get("error"):
        payload["error"] = record["error"]
    events.emit("remedy_applied", payload, actor="planner", tags={"goal_id": record["goal_id"]})
