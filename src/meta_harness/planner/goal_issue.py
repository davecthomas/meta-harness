"""One issue Muxxy files for a goal on its own, for work the goal's records found, which the goal's next sweep makes a
task: the fix of a failing base (planner/base_fix.py) and the raise of a check's time limit that is too low
(planner/check_limits.py). Both file it the same way, here: in the goal's tracker, Muxxy's own when the goal's
tracker keeps one beside it, signed with the goal, the person who started it and the filing's mark, under the goal's
label, once for its key, through the issue builder (issue_builder.py), and taken into the goal's plan as it is before
the builder moves it to its project's pick-up status and assigns it to the goal's person. One the builder split for
being too large for one run is taken in as its parts, each waiting for the earlier parts its text names.
"""

import asyncio
from typing import Any

from meta_harness import db
from meta_harness.planner import issue_builder, link_changes, store
from meta_harness.planner.sweep import goal_tracker


async def file(
    goal: dict,
    tracker: Any,
    events: Any,
    repo: str,
    key: str,
    title: str,
    body: str,
    who: str,
    *,
    of_repo: bool = False,
    prerequisite_for: str = "",
) -> str:
    """Files the issue for the goal in repo, once for key, and takes it into the goal's plan. Returns its ref: for
    an issue the builder split, the ref of its last part, which what waited for the issue waits for.

    of_repo: what the issue fixes is the repo's, whichever goal files it, so its filing names no goal and every
    goal's next try finds it (filings.py): a second goal that files the same key gets the open issue back, not a
    second one.

    Raises:
        TrackerError: The tracker refused the issue. Nothing is taken in, and the next try files it.
        ValueError: The tracker has no place for it.
        GoalError: Another open goal already holds the issue the key names.
    """
    writer = goal_tracker(tracker, goal)
    # Kept in Muxxy when the goal's tracker carries its own beside it: nobody asked for this in theirs.
    writer = getattr(writer, "own", None) or writer
    labels = (goal["label"],) if goal.get("label") else ()

    async def keep(made: Any, part: issue_builder.Part | None) -> None:
        def taken() -> None:
            changed: list[link_changes.Change] = []
            with db.session(autocommit=True) as conn:
                store.add_refs(conn, goal["id"], [(made.ref, repo)], changed=changed)
                # Taken in as it is: work the goal's records found is not held for its size or for naming no paths.
                # A part waits for the earlier parts it names.
                after = list(part.after) if part else []
                store.plan_keep(conn, goal["id"], made.ref, repo, after, changed=changed)
            link_changes.record(events, changed, who)

        await asyncio.to_thread(taken)

    draft = issue_builder.Draft(
        key,
        repo,
        title,
        body,
        labels,
        goal_id=goal["id"],
        by=who,
        of_repo=of_repo,
        goal=goal,
        prerequisite_for=prerequisite_for,
    )
    return (await issue_builder.write(draft, writer, events, keep, ensure_label=True)).issues[-1].ref
