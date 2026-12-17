"""Splitting a held issue into the parts that run in its place: one path for the operator's Split and the
planner's own (auto_split.py).

Each part must be a complete issue (splits.lacking), gets the goal's label, a `Split from` line and a
`Depends on:` line naming the earlier parts it waits for (splits.order), and is created in the held issue's repo,
under the held issue's parent when it has one (a Jira epic, say), through the issue builder (issue_builder.py), which
moves it to its project's pick-up status and assigns it. A parent the tracker refuses is left off the part
and recorded as an `issue_parent_refused` event, which says to set it by hand; the split goes on. The split is
claimed first, so it happens once. Each part is recorded in the split, and taken in by a goal with no label, in one
step as soon as it exists and before the builder moves it, so the goal's page and its sweep know it once it is in
its pick-up status, and nothing is created twice when the tracker refuses partway. The original gets a comment naming
its parts (splits.announce).
"""

import asyncio
import logging
from typing import Any

from meta_harness import db
from meta_harness.planner import assignees, issue_builder, splits, store
from meta_harness.planner.sweep import goal_tracker
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError
from meta_harness import errors

log = logging.getLogger("meta_harness.planner")


class SplitRefused(errors.NotNow):
    """A split that did not happen, or happened only partly. status is the HTTP status for an API to answer
    with; the message says why and what to do."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status

    def answers(self) -> int:
        return self.status


async def split_issue(
    goal: dict,
    link: dict,
    parts: list[tuple[str, str]],
    tracker: Any,
    events: Any,
    who: str,
    failed_task: str | None = None,
) -> list[str]:
    """Create the parts (title, body) the held issue `link` splits into. Returns their refs. With failed_task,
    `link` is an issue whose task (that id) failed for being too large for one run."""
    ref, goal_id = link["ref"], goal["id"]
    short = [f"{title}: needs {' and '.join(lack)}" for title, body in parts if (lack := splits.lacking(body))]
    if short:
        raise SplitRefused(
            422, f"each part must be a complete issue. Add what each lacks, then split again: {'; '.join(short)}"
        )
    repo, label = link["repo"], goal["label"]

    def claim() -> bool:
        with db.session(autocommit=True) as conn:
            return store.claim_split(conn, goal_id, ref, failed_task)

    def record(created: list[str]) -> list[str]:
        """Records the parts created so far as the split, and a goal with no label takes the newest in by ref, as an
        operator's pick, in one step. None created lets the claim go, so the issue may be split again."""
        with db.session(autocommit=True) as conn, conn.transaction():
            added = [] if label or not created else store.add_refs(conn, goal_id, [(created[-1], repo)])
            store.record_split(conn, ref, created, splits.reason(created) if created else None)
            return added

    if link.get("split_into") is not None or not await asyncio.to_thread(claim):
        done = ", ".join(link.get("split_into") or [])
        raise SplitRefused(409, f"{ref} was split already" + (f" into {done}" if done else ""))

    def told(created: list[str]) -> None:
        """The split's event, naming each part it created."""
        if created:
            events.emit(
                "issue_split", {"ref": ref, "goal_id": goal_id, "issues": created}, actor=who, tags={"goal_id": goal_id}
            )

    writer = goal_tracker(tracker, goal)
    created: list[str] = []
    try:
        if label:
            await writer.ensure_label(repo, label)
        where = getattr(writer, "scheme", "") or ref
        # Each part goes where the original is in the tracker's hierarchy: under its parent, if it has one.
        parent = getattr(await writer.read(ref), "parent", None) or ""

        async def made(part: Any, _: issue_builder.Part | None) -> None:
            """Records the part in the split the moment it exists, before the builder moves it to its pick-up status,
            so a split cut short records it as made."""
            if part.ref in created:
                return
            created.append(part.ref)
            for taken in await asyncio.to_thread(record, list(created)):
                events.emit("issue_added", {"ref": taken, "goal_id": goal_id}, actor=who, tags={"goal_id": goal_id})
            if parent and part.parent != parent:
                issue_builder.parent_refused(
                    events,
                    goal_id,
                    part.ref,
                    parent,
                    ref,
                    f"The tracker refused to make {parent} the parent of {part.ref}, split from {ref}, so {part.ref} "
                    f"has no parent. Set its parent to {parent} in the tracker, or move it where it belongs.",
                )

        for index, (title, body) in enumerate(parts):
            # The part's own words go through the writing pass; its Depends on: line, Split from line and
            # provenance are added after, and the whole goes out as composed. The Depends on: line names the
            # earlier parts it waits for as "part N" in the draft, written here as the issues they became, so the
            # tracker holds it until they close and the parts run in order.
            own, named = splits.take_depends(body)
            checked = await issue_builder.checked(own, where, goal_id, events)
            ordered = splits.with_depends(str(checked), splits.depends_names(named, created))
            # Each part says it came from the goal, and who split it: an operator, or the planner itself. A split cut
            # short and asked again with the same part finds the issue it filed (filings.py). The title had its
            # writing pass when the parts were drafted (splits.draft), and the operator may have edited it since:
            # it is filed as it stands. Its parts are complete already: a split without checks and paths is refused
            # above. A part is not split again (splits.is_part): one too large is refused by the builder.
            draft = issue_builder.Draft(
                f"split:{goal_id}:{ref}:{index}:{title.strip()}",
                repo,
                title.strip(),
                splits.with_origin(ordered, ref),
                (label,) if label else (),
                parent=parent,
                goal_id=goal_id,
                by=who,
                where=ref,
                goal=goal,
            )
            await issue_builder.write(draft, writer, events, made)
        # The original's own task never starts, so it is assigned here, if it has no assignee.
        if created:
            await assignees.assign_original(goal, writer, ref, events, who)
    except TrackerError as err:
        # Each part created is recorded as the split already, so a retry never creates it twice; none: the claim is
        # let go, and it may be split again.
        if not created:
            await asyncio.to_thread(record, [])
        told(created)
        if isinstance(err, issue_builder.Incomplete):
            done = f" It created {', '.join(created)} first." if created else ""
            then = err.do or ("" if created else f"Split it again {err.later}.")
            raise SplitRefused(502, f"{err.what}{done} {then}".strip()) from err
        done = f"; created before it refused: {', '.join(created)}" if created else ""
        raise SplitRefused(502, f"the tracker refused an issue: {err}{done}") from err
    except BaseException:
        # Any other stop, a planner's restart too: what was created is the split, and with none its claim is let go.
        # Left claimed, the issue could never be split again.
        if not created:
            await asyncio.shield(asyncio.to_thread(record, []))
        told(created)
        raise
    told(created)
    await splits.announce(writer, ref, created, goal_id=goal_id, by=who)
    return created


async def close_replaced(tasks: Any, goal_id: str, ref: str, task_id: str, created: list[str]) -> None:
    """Close the failed task whose issue was split, naming the parts that run in its place: Muxxy's own split
    (auto_split.py) and a person's Split both end it here. A Task API that does not answer is logged, and the
    parts run whatever becomes of the task."""
    if not created:
        return
    names = ", ".join(splits.short(r) for r in created)
    try:
        await asyncio.to_thread(
            tasks.set_status, task_id, "closed", f"its issue was split into {names}, which run in its place"
        )
    except TaskApiError as err:
        log.warning(
            "goal %s: split %s, and could not close its task %s: %s",
            goal_id,
            ref,
            task_id,
            err,
            extra={"problem": "outside"},
        )
