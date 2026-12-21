"""Whether a change to Muxxy's own repo may still be pushed or merged: its goal's owner may hold the repo now
(muxxy_devs.may_hold).

A merge to Muxxy's own repo deploys, with every credential Muxxy keeps in reach. So the push (activities.publish) and
the merge (activities.merge_pr) each ask here, from the database at that moment and not from what the run was started
with: a person set back to user, or whose account ended, lands nothing more, though their task was already running,
reviewed or asked to merge, by anyone. What else of theirs ends is planner/former_devs.py. A task of no goal passes:
only the operator's key makes one.
"""

import asyncio

from meta_harness import db, errors
from meta_harness.planner import muxxy_devs

NOT_HELD = (
    "nothing was {done}: the owner of this task's goal is not a Muxxy dev, and only a Muxxy dev's goal changes {repo}, "
    "Muxxy's own repo. A sysadmin can make them one on the Users page, then retry the task"
)
PUSHED, MERGED = "pushed", "merged"


class NotHeld(errors.NotNow):
    """The change's goal is no Muxxy dev's, and the repo is Muxxy's own. A retry meets the same answer."""

    # The cause the task's record keeps (supervisor/failures.py CAUSES).
    activity_type = "NotAMuxxyDev"


def _held(goal_id: str, task_id: str, repo: str) -> bool:
    from meta_harness import owners

    with db.session(autocommit=True) as conn:
        # The task's own goal first: a request from a workflow started before it sent its goal names only the task.
        row = conn.execute(
            "SELECT COALESCE((SELECT goal_id FROM tasks.task WHERE id = %s), NULLIF(%s, ''))", (task_id, goal_id)
        ).fetchone()
        goal = row[0] if row else None
        if not goal:
            return True
        found = conn.execute("SELECT owner, created_by FROM planner.goal WHERE id = %s", (goal,)).fetchone()
        # A goal that is not there has no owner to hold the repo.
        owner = owners.owner_of({"owner": found[0], "created_by": found[1]}) if found else ""
        return muxxy_devs.may_hold(conn, owner, [repo])


async def check(goal_id: str, task_id: str, repo: str, done: str) -> None:
    """Refuses the push or merge (done: PUSHED or MERGED) of a change whose goal may not hold the repo. Reads nothing
    for any repo but Muxxy's own.

    Raises:
        NotHeld: The goal's owner is no Muxxy dev.
    """
    if not muxxy_devs.on_muxxy([repo]):
        return
    if not await asyncio.to_thread(_held, goal_id, task_id, repo):
        raise NotHeld(NOT_HELD.format(done=done, repo=muxxy_devs.own_repo()))
