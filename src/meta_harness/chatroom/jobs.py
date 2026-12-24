"""Wake a room after a commit. The timer recovers missed wakes without creating new invitations."""

import asyncio
from functools import partial

from meta_harness import db, owners, passes
from meta_harness.chatroom import agents, changes, notes
from meta_harness.planner import users
from meta_harness.work import Work

INTERVAL = 60


def _due(start: str | None) -> list[tuple[str, str]]:
    """Find active owners only. A handoff names a verified start, never its destination."""
    with db.session() as conn:
        if start:
            rows = conn.execute("SELECT owner FROM chatroom.chat_run WHERE start_event_id = %s", (start,)).fetchall()
        else:
            rows = conn.execute(
                """SELECT owner FROM chatroom.chat_room WHERE revision > announced_revision
                   UNION SELECT owner FROM chatroom.chat_turn WHERE state IN ('queued', 'claimed')
                   UNION SELECT owner FROM chatroom.chat_note WHERE state = 'pending'
                   UNION SELECT owner FROM chatroom.chat_run WHERE ended_at IS NULL"""
            ).fetchall()
        if not rows:
            return []
        active = conn.execute(
            "SELECT email FROM planner.console_user WHERE status = 'active' AND email = ANY(%s)",
            ([name for (name,) in rows],),
        ).fetchall()
        return [(name, users.role_of(conn, name)) for (name,) in active]


async def _respond(owner: str, role: str) -> None:
    await passes.part("Chatroom replies", partial(agents.run, owner, role))
    await changes.announce(owner)


def wake(owner: str, *, replies: bool = False) -> None:
    """A signed-in post can show up before its first answer arrives."""
    passes.once("announce Chatroom", changes.announce(owner))
    if replies:
        passes.once("answer in Chatroom", _respond(owner, owners.asking_role()))


async def resume(start: str | None = None, *, replies: bool = True) -> None:
    """Service work never reads a conversation or sends a model request under the service identity."""
    for owner, role in await asyncio.to_thread(_due, start):
        if not owner.strip() or owners.is_system(owner) or owners.is_service_actor(owner):
            continue
        with Work.as_user(owner, role).run():
            if not start:
                await passes.part("check Chatroom tasks", partial(notes.refresh, owner))
            if replies:
                await passes.part("Chatroom replies", partial(agents.run, owner, role))
            await passes.part("announce Chatroom", partial(changes.announce, owner))
