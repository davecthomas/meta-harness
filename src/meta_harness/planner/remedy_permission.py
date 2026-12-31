"""Keep a stopped task's remedy on the repair that authorized it."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass

import psycopg

from meta_harness import db, errors
from meta_harness.health import authorization, dispatch, settings
from meta_harness.planner import filings, goal_types, store
from meta_harness.tasks import store as tasks


@dataclass(frozen=True, kw_only=True)
class _Stopped(authorization.Permit):
    """Every recheck must still authorize the same attempt, not just the issue it worked on."""

    ref: str
    task_id: str
    attempt: int
    revision: int

    def require(self, conn: psycopg.Connection) -> None:
        try:
            result = dispatch.check(conn, self.task_id, self.attempt, self.revision, "retry")
        except errors.NotThere as err:
            raise authorization.Stale() from err
        if result["state"] != "allowed":
            raise authorization.Stale()
        super().require(conn)


def bound(ref: str, task_id: str | None = None) -> authorization.Permit | None:
    """Never exchange a stopped task's permit for one that only checks the issue."""
    active = authorization.active()
    if isinstance(active, _Stopped):
        if ref != active.ref or task_id and task_id != active.task_id:
            raise authorization.Stale()
        return active
    return None


def _permit(ref: str, goal: dict | None, task_id: str | None, task: dict | None) -> authorization.Permit | None:
    """Check the issue and the exact stopped attempt. A valid issue alone cannot retry a failed repair."""
    if active := bound(ref, task_id):
        return active
    if goal is None:
        # The operator's split draft names only the issue. Recover its goal and task before asking the model.
        with db.session() as conn:
            link = store.link(conn, ref)
            if not link:
                raise authorization.Stale()
            goal = store.get(conn, link["goal_id"])
            task_id = link.get("task_id")
    label = goal.get("label")
    health = dispatch.repair_goal(goal) or goal_types.is_health_label(label) or label == settings.OLD_LABEL
    permit = filings.permit_for(ref, health=health)
    if not task_id:
        return permit
    with db.session() as conn:
        if not dispatch.live(conn):
            return permit
        stopped = task or tasks.get(conn, task_id)
        attempt, revision = stopped.get("retries", -1), stopped.get("status_revision", -1)
        if not permit:
            # A missing issue receipt is not an exemption for a task linked by its goal or parent.
            if dispatch.check(conn, task_id, attempt, revision, "retry")["state"] != "ordinary":
                raise authorization.Stale()
            return None
        if stopped["external_ref"] != ref or stopped["status"] not in ("failed", "review_unresolved"):
            raise authorization.Stale()
        return _Stopped(**vars(permit), ref=ref, task_id=task_id, attempt=attempt, revision=revision)


@asynccontextmanager
async def remedy(
    ref: str, goal: dict | None = None, task_id: str | None = None, task: dict | None = None
) -> AsyncIterator[None]:
    """Carry the same permission from the first model call through the last write, without holding a lock."""
    try:
        permit = await asyncio.to_thread(_permit, ref, goal, task_id, task)
    except errors.NotThere as err:
        raise authorization.Stale() from err
    with authorization.working(permit) if permit else nullcontext():
        await authorization.before()
        yield
