"""The edge's side of a conversation with Muxxy: the console's socket, passed on to the planner.

The console opens WS /v1/me/talk on the edge's own address (MH_STREAM_ORIGIN), as it opens the event stream:
Firebase Hosting ends a request at 60 seconds. No session cookie reaches that address, so a signed-in console
first asks POST /auth/talk-ticket for a ticket: for this socket only, good for five minutes. It sends the ticket
in the socket's first frame, so no log holds it. The edge takes the socket from the console's own addresses
only, checks the person against the access list as on every request, then opens the planner's WS /v1/me/talk
as that person and passes every frame both ways until either side closes.

A socket the edge does not pass on ends as a conversation does: one `ended` frame that says why and what to
do, then the close. So the console draws one ending, whoever ended it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from meta_harness import errors, inbound, passes, remote, talk_frames

log = logging.getLogger("meta_harness.edge")

PATH = "/v1/me/talk"
# What a talk ticket is for: it opens this socket and nothing else.
SCOPE = "talk"
# How long the console has to send its ticket once the socket is open, and the longest frame that may hold one.
TICKET_WITHIN, TICKET_MOST = 10.0, 4096

NO_TICKET = (
    "This conversation could not be opened as you.",
    "Press Talk with Muxxy again. If this goes on, sign out and sign in again.",
)
# The planner's side of an open conversation went away, as it does for a few seconds when Muxxy updates. What
# was said is gone with it, so the person starts another.
CUT_OFF = (
    "The conversation was cut off: Muxxy's planner stopped answering, as it does for a few seconds when Muxxy "
    "updates. Press Talk with Muxxy to start another."
)


def ticket_of(frame: str | bytes | None) -> str | None:
    """The ticket a first frame holds ("" when it holds none, as with no sign-in), or None when the frame is
    not a ticket frame at all."""
    if not isinstance(frame, str) or len(frame) > TICKET_MOST:
        return None
    try:
        sent = json.loads(frame)
    except ValueError:
        return None
    if not isinstance(sent, dict) or sent.get("type") != talk_frames.TICKET:
        return None
    return str(sent.get("ticket") or "")


async def _pass(read: Callable[[], Any], write: Callable[[Any], Any]) -> None:
    """Passes each frame one side sends to the other, until the side that sends has closed."""
    while (frame := await read()) is not None:
        await write(frame)


async def carry(
    person: inbound.Socket,
    admit: Callable[[str], dict[str, str]],
    planner: remote.Remote,
) -> None:
    """Carries one conversation between the console's socket and the planner's, and closes both.

    admit: gives the headers the planner is sent for the person a ticket names, or raises why the ticket opens
        nothing (it may read the access list, so it runs off the event loop).
    planner: where the planner is.
    """
    opened = False
    try:
        frame = await asyncio.wait_for(person.receive(), TICKET_WITHIN)
        if frame is None:
            return
        ticket = ticket_of(frame)
        if ticket is None:
            raise inbound.UnknownKey(*NO_TICKET)
        headers = await asyncio.to_thread(admit, ticket)
        async with planner.socket(PATH, headers=headers) as held:
            opened = True
            ended = await passes.first(
                passes.awaited(
                    "talk: the console's frames to the planner", _pass(person.receive, held.send), everywhere=True
                ),
                passes.awaited(
                    "talk: the planner's frames to the console", _pass(held.receive, person.send), everywhere=True
                ),
            )
            # A lost planner is this side's failure to report. A person who left is nobody's.
            ended.result()
    except TimeoutError:
        await person.send(talk_frames.ended(talk_frames.OFF, " ".join(NO_TICKET)))
    except errors.MuxxyError as err:
        # No valid ticket, not on the access list, or the planner refused, was lost or is restarting. The planner
        # says its own endings in its own `ended` frame, so this is told only when the planner could not. It is
        # logged and worded as an API's answer is (errors.told).
        text = errors.told(err, "WS", person.path)[1]
        await person.send(
            talk_frames.ended(talk_frames.FAILED, CUT_OFF) if opened else talk_frames.ended(talk_frames.OFF, text)
        )
    finally:
        await person.close()
