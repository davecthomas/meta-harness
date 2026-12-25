"""Tell the owner's console when to read Chatroom again."""

import asyncio
from contextlib import closing

from meta_harness import clients, db, owners
from meta_harness.events.client import new_event, stable_event_id

EVENT = "chatroom_changed"


async def announce(owner: str) -> None:
    """Announce the latest change under the owner's work. The timer retries any unconfirmed revision."""
    if not owner or owners.is_system(owner) or owner != owners.asking():
        return
    await asyncio.to_thread(_announce, owner)


def _announce(owner: str) -> None:
    """Release the connection while sending. A newer change or a faster sender may win the race."""
    with db.session() as conn:
        row = conn.execute(
            "SELECT revision FROM chatroom.chat_room WHERE owner = %s AND revision > announced_revision",
            (owner,),
        ).fetchone()
    if row is None:
        return

    revision = row[0]
    event = new_event(
        EVENT,
        "chatroom",
        {"owner": owner, "revision": revision},
        event_id=stable_event_id(owner, EVENT, revision),
    )
    with closing(clients.events("chatroom")) as events:
        if not events.append([event]):
            return

    with db.session() as conn:
        conn.execute(
            "UPDATE chatroom.chat_room SET announced_revision = %s WHERE owner = %s AND announced_revision < %s",
            (revision, owner, revision),
        )
