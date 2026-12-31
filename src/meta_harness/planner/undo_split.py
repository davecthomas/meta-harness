"""Undoing a split: the original takes back the parts that have not started and runs as one issue again.

    POST /v1/goals/{id}/issues/undo-split   {ref}: take back an open split issue's parts that are not done

An issue split into many parts (before the cap on parts, say) could not be put back together. Undo split does
that. A part already done stays done: its work is merged. A part not done is closed in its tracker as won't do,
after a comment "Taken back into <original>" (closing.py), and leaves the goal (its task, if one waits, is
canceled). The original loses its split, gets a comment naming the parts it took back, and the goal's next
sweep makes it one task, whose brief names the parts done already (splits.with_done_parts) so it does not redo
them. It runs as one whatever its size, and Muxxy does not split it again by itself (split_undone,
auto_split.py).

Run as one task on an issue whose split is unfinished (splits.unfinished) is the same undo (`run_as_one`): the parts
filed before one could not be are taken back, so no work is done twice.

The undo is refused (409) while a part is at work, naming that part: taking it back would throw its run or its
pull request away. The card says the same (splits.undo_offer, served with the goal's issues by board.py).
"""

import asyncio
import logging
from functools import partial
from typing import Any, Callable

from fastapi import Depends, FastAPI
from psycopg.types.json import Jsonb

from meta_harness import access_levels, db, errors, inbound, outbound, passes, spoken, work
from meta_harness.planner import closing, issue_words, link_changes, membership, splits, store
from meta_harness.planner.sweep import goal_tracker
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.stop_steps import stops
from meta_harness.trackers.base import TrackerError, post_decision

log = logging.getLogger("meta_harness.planner")
# The statuses of a split issue's own task that the Task API makes over when the sweep submits the issue again.
RENEWABLE = ("failed", "canceled")


class UndoIn(issue_words.Named):
    pass


UNDO_SPLIT_SPOKEN = spoken.Spoken(
    "Takes back the parts of a split issue that are not done, so it runs as one task. Name the issue by its number or its title.",
    ("undo the split of {words}", "take back the parts of the issue {words}", "run the split issue {words} as one"),
    takes={"goal_id": spoken.Input.goal(), "words": spoken.Input.words()},
)


def _link(ref: str) -> dict | None:
    with db.session(work.current(), autocommit=True) as conn:
        return store.link(conn, ref)


def _record(goal_id: str, ref: str, parts: list[str], done: list[dict], back: list[str], events: Any, who: str) -> None:
    """Undo the split in one transaction: the original runs as one (run_anyway), with the parts done already
    recorded for its brief, and the parts taken back leave the goal. A task of its own that failed or was
    canceled is let go, so the sweep submits the issue again and the Task API remakes that task with the brief.
    Refuses (409) a split that changed since it
    was read, so two presses never undo it twice."""
    changed: list[link_changes.Change] = []
    with db.session(work.current(), autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            "SELECT split_into, run_anyway, state, dropped FROM planner.issue_link "
            "WHERE ref = %s AND goal_id = %s FOR UPDATE",
            (ref, goal_id),
        ).fetchone()
        if row is None or row[0] != parts or row[1] or row[2] != "open" or row[3]:
            raise store.GoalError(f"{ref} changed since the page read it. Reload the page and look again")
        with link_changes.noting(conn, ref, changed):
            conn.execute(
                "UPDATE planner.issue_link SET split_into = NULL, held_reason = NULL, held_kind = NULL, "
                "held_system = NULL, run_anyway = true, task_id = NULL, split_undone = %s WHERE ref = %s",
                (Jsonb(done), ref),
            )
        store.mark_removed(conn, goal_id, back)
    link_changes.record(events, changed, who)


def _closed(ref: str, events: Any, who: str) -> None:
    changed: list[link_changes.Change] = []
    with db.session(work.current(), autocommit=True) as conn:
        store.set_link_state(conn, ref, "closed", changed)
    link_changes.record(events, changed, who)


async def _linked(goal_id: str, ref: str, writer: Any, events: Any, who: str) -> dict | None:
    """The link of a part. One filed since the goal last looked has none yet, and gets it here: a part with no link
    could not be taken from the goal, whose next sweep would take it in."""
    if link := await asyncio.to_thread(_link, ref):
        return link
    with inbound.reading(splits.short(ref), "Try again"):
        part = await writer.read(ref)

    def save() -> dict | None:
        changed: list[link_changes.Change] = []
        with db.session(work.current(), autocommit=True) as conn:
            store.save_link(
                conn, ref, goal_id, part.repo, part.state, part.depends_on, title=part.title[:300], changed=changed
            )
            link = store.link(conn, ref)
        link_changes.record(events, changed, who)
        return link

    return await asyncio.to_thread(save)


async def _part_rows(goal_id: str, parts: list[str], writer: Any, tasks: Any, events: Any, who: str) -> list[dict]:
    """Each part the goal still holds, as the Board has it: its link with its task's status and pull request."""
    rows = []
    for ref in parts:
        link = await _linked(goal_id, ref, writer, events, who)
        if link is None or link["goal_id"] != goal_id or link.get("dropped"):
            continue
        task: dict = {}
        if link["task_id"]:
            with inbound.reading(f"the task of {splits.short(ref)}", "Try again"):
                task = await asyncio.to_thread(tasks.get, link["task_id"])
        rows.append(
            {
                **link,
                "task_status": task.get("status"),
                "pr_url": task.get("pr_url"),
                "replaced": splits.is_replaced(link),
            }
        )
    return rows


async def _body(ref: str, said: str, goal_id: str, who: str) -> str:
    """A fixed comment as the tracker gets it, signed with the goal and who undid the split."""
    return await outbound.for_tracker(
        said, ref, outbound.COMMENT, outbound.FIXED, provenance=Provenance(COMMENT, goal=goal_id, by=who)
    )


async def undo(goal: dict, link: dict, tracker: Any, tasks: Any, events: Any, who: str) -> dict[str, Any]:
    """Undo the split of `link`, an open split issue of the open `goal`. Returns the parts taken back, the
    parts done, and what the tracker refused, each said with what to do. The undo stands whatever the tracker
    says: a part it would not close has left the goal, and its error says to close it by hand."""
    goal_id, ref = goal["id"], link["ref"]
    parts = list(link["split_into"])
    if link["task_id"]:
        with inbound.reading(f"the task of {splits.short(ref)}", "Try again"):
            own = await asyncio.to_thread(tasks.get, link["task_id"])
        if own["status"] not in RENEWABLE:
            # An issue is one task, and a closed task is never made over: nothing is left to run it as one.
            raise errors.NotNow(
                f"{ref} has a task of its own, {own['id']}, which is {own['status']}, and an issue has one task.",
                "Its parts run in its place. To do their work as one, open a new issue for it.",
            )
    writer = goal_tracker(tracker, goal)
    rows = await _part_rows(goal_id, parts, writer, tasks, events, who)
    stands = {row["ref"]: splits.part_stands(row) for row in rows}
    if busy := [r for r, stand in stands.items() if stand == "at_work"]:
        # The full ref, as every route's errors name an issue: the answer's scrubber keeps it whole.
        raise errors.NotNow(f"{busy[0]} is at work.", f"Wait for {busy[0]} to finish, or cancel it.")
    if nested := [r for r, stand in stands.items() if stand == "split"]:
        raise errors.NotNow(f"{nested[0]} was split too.", "Undo its split first.")
    back = [row for row in rows if stands[row["ref"]] == "back"]
    done = [{"ref": row["ref"], "title": row.get("title")} for row in rows if stands[row["ref"]] == "done"]
    if not back and not splits.unfinished(link):
        raise errors.NotNow(f"every part of {ref} is done.", "It closes by itself, so nothing is left to undo.")
    # A part's task that waits to start is canceled first: one left would start after its issue left the goal.
    for row in back:
        if row.get("task_id"):
            task = {"id": row["task_id"], "status": row.get("task_status") or ""}
            why = f"its issue was taken back into {splits.short(ref)}"
            await asyncio.to_thread(membership.end_task, tasks, task, why, who, stops.PERSON, "cancel")
    taken = [row["ref"] for row in back]
    await asyncio.to_thread(_record, goal_id, ref, parts, done, taken, events, who)
    membership.left(events, goal_id, taken, who)
    events.emit(
        "issue_split_undone",
        {"ref": ref, "goal_id": goal_id, "taken_back": taken, "done": [d["ref"] for d in done]},
        actor=who,
        tags={"goal_id": goal_id},
    )
    refused: list[str] = []
    said = splits.taken_back(ref)
    for row in back:
        part = row["ref"]
        body = partial(_body, part, said, goal_id, who)
        try:
            # The comment first, and the close only once the tracker took it (closing.py).
            if not await closing.close_with_reason(writer, row, said, body, partial(writer.close_unplanned, part)):
                refused.append(f"{splits.short(part)}: its comment was skipped, so it is still open. Close it by hand")
                continue
        except (TrackerError, ValueError) as err:
            refused.append(f"{splits.short(part)} is still open: {err}. Close it by hand")
            continue
        await asyncio.to_thread(_closed, part, events, who)
    try:
        summary = splits.undone(taken, [d["ref"] for d in done])
        await post_decision(writer, ref, await _body(ref, summary, goal_id, who))
    except (TrackerError, ValueError) as err:
        # The undo stands: the goal's page shows it, and the comment is only for the tracker's readers.
        # One goal's issue in its tracker: that goal's work, so Muxxy Health counts it as work, not a defect.
        log.warning("could not tell %s its split was undone: %s", ref, err, extra={"problem": "work"})
    return {"ref": ref, "taken_back": taken, "done": [d["ref"] for d in done], "errors": refused}


async def run_as_one(
    goal: dict, link: dict, tracker: Any, tasks: Any, events: Any, who: str, read: str | None = None
) -> None:
    """A person lets a held issue run whatever its size and gaps, recorded as `issue_released`. READ: as
    store.run_anyway says. One held with some parts of an unfinished split takes them back first (`undo`)."""
    goal_id, ref = goal["id"], link["ref"]

    def release() -> None:
        with db.session(work.current(), autocommit=True) as conn:
            store.run_anyway(conn, goal_id, ref, read)

    if splits.unfinished(link):
        undone = await undo(goal, link, tracker, tasks, events, who)
        for left in undone["errors"]:
            # Most often the tracker did not take the close. The part has left the goal, so nothing works on it.
            log.warning("%s runs as one task, and a part of it is open: %s", ref, left, extra={"problem": "outside"})
    else:
        await asyncio.to_thread(release)
    events.emit(
        "issue_released",
        {"ref": ref, "goal_id": goal_id, "held_reason": link["held_reason"]},
        actor=who,
        tags={"goal_id": goal_id},
    )


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    tracker: Any,
    tasks: Any,
    swept: Callable[[dict], Any],
) -> None:
    """Adds the Undo split route. swept(goal) sweeps an active goal at once, so the original's task is made now."""

    @app.post("/v1/goals/{goal_id}/issues/undo-split", openapi_extra=spoken.route(UNDO_SPLIT_SPOKEN))
    async def undo_split(goal_id: str, body: UndoIn, who: str = Depends(operator)) -> dict:
        """Take back an open split issue's parts that are not done, and run it as one issue. 404 for an issue
        the goal does not hold, 409 while a part is at work (naming it) or for an issue not split, 502 when a
        waiting part's task could not be canceled."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] in ("met", "canceled"):
            raise errors.NotNow(f"the goal is {goal['status']}: reopen it first")
        ref = await issue_words.ref_of(goal_id, body.ref, body.words)
        link = await asyncio.to_thread(_link, ref)
        if link is None or link["goal_id"] != goal_id or link.get("dropped"):
            raise errors.NotThere(f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
        if link["state"] != "open" or not splits.is_replaced(link):
            raise errors.NotNow(f"{ref} is not split into parts that run in its place. Reload the page")
        answer = await undo(goal, link, tracker, tasks, events, who)
        if goal["status"] == "active":
            passes.once("sweep of one goal", swept(goal))
        return {"goal_id": goal_id, **answer}
