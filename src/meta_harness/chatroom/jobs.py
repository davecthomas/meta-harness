"""Follow live work in the owner's room. The timer catches missed events and expired claims."""

import asyncio
from functools import partial

from meta_harness import db, owners, passes
from meta_harness.chatroom import agents, changes, decisions, drafts, notes
from meta_harness.planner import users
from meta_harness.work import Work

INTERVAL = 60
# The least time between two turns for one goal, so a burst of a run's events is one turn.
APART = 0.5


def _due(start: str | None, tasks: frozenset[str]) -> list[tuple[str, str]]:
    """Find active owners only. A handoff names a verified start, never its destination."""
    with db.session() as conn:
        if start:
            rows = conn.execute("SELECT owner FROM chatroom.chat_run WHERE start_event_id = %s", (start,)).fetchall()
        elif tasks:
            rows = conn.execute(
                "SELECT DISTINCT owner FROM chatroom.chat_run WHERE task_id = ANY(%s) "
                "AND (ended_at IS NULL OR ended_at >= now() - %s)",
                (list(tasks), notes.GRACE),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""SELECT owner FROM chatroom.chat_room WHERE revision > announced_revision
                   UNION SELECT owner FROM chatroom.chat_turn WHERE state IN ('queued', 'claimed')
                   UNION SELECT owner FROM chatroom.chat_note WHERE state = 'pending'
                   UNION SELECT owner FROM chatroom.chat_draft WHERE state = 'writing' AND started_at < now() - %s
                   UNION SELECT owner FROM ({drafts.DUE}) due
                   UNION SELECT owner FROM chatroom.chat_run WHERE ended_at IS NULL OR ended_at >= now() - %s""",
                (drafts.CUT_OFF, notes.GRACE),
            ).fetchall()
        if not rows:
            return []
        active = users.active_among(conn, [name for (name,) in rows])
        return [(name, users.role_of(conn, name)) for name in active]


async def _respond(owner: str, role: str) -> None:
    await passes.part("Chatroom replies", partial(agents.run, owner, role))
    await changes.announce(owner)


def wake(owner: str, *, replies: bool = False) -> None:
    """A signed-in post can show up before its first answer arrives."""
    passes.once("announce Chatroom", changes.announce(owner))
    if replies:
        passes.once("answer in Chatroom", _respond(owner, owners.asking_role()))


async def follow(woken: passes.Woken) -> None:
    """Use an event only to find the room. The verified start and current records decide what it can discuss."""
    if woken.everything or woken.tasks:
        await resume(tasks=frozenset() if woken.everything else woken.tasks)


async def resume(start: str | None = None, *, replies: bool = True, tasks: frozenset[str] = frozenset()) -> None:
    """Service work never reads a conversation or sends a model request under the service identity."""
    for owner, role in await asyncio.to_thread(_due, start, tasks):
        if not owner.strip() or owners.is_system(owner) or owners.is_service_actor(owner):
            continue
        with Work.as_user(owner, role).run():
            if not start:
                await passes.part("check Chatroom tasks", partial(notes.refresh, owner, tasks))
                await passes.part("end decisions cut off", partial(decisions.recover, owner))
            if replies:
                await passes.part("Chatroom replies", partial(agents.run, owner, role))
                await passes.part("offer decisions", partial(decisions.offer, owner, role))
            await passes.part("announce Chatroom", partial(changes.announce, owner))
