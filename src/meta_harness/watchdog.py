"""Tells systemd that this service's event loop still turns, so systemd restarts a service whose event loop stopped
(docs/technical-design.md, "Background work").

systemd ends and restarts a service that has sent no message for its unit's `WatchdogSec` (deploy/vm/units). The
message proves only that the event loop turns. A service whose database is down still sends it, and so does one with
a pass stuck in a thread, so neither is restarted.
"""

import asyncio
import faulthandler
import socket
from typing import Any

from meta_harness import environment, passes

# How often a service sends the message: ten times in the five minutes its unit allows, so a few lost ones do no harm.
TELL_SECONDS = 30.0


async def tell() -> None:
    """One turn: sends systemd the message. It sends on the event loop, never in a thread, so a full thread pool cannot
    stop it, and it looks at nothing else, so no other fault can bring a restart."""
    name = environment.NOTIFY_SOCKET()
    # A name that starts with @ is a Linux abstract socket, whose address starts with a NUL byte in its place.
    address = f"\0{name[1:]}" if name.startswith("@") else name
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.setblocking(False)
        sender.sendto(b"WATCHDOG=1", address)


def start() -> asyncio.Task[Any] | None:
    """Starts the pass and returns its task, which the service stops as it ends. Returns None, with no pass started,
    when systemd gave this process no socket: a test, a laptop, or a unit with no watchdog. systemd ends a stuck
    service with SIGABRT, so Python is also told to write where each thread was to the journal when that comes."""
    if not environment.NOTIFY_SOCKET():
        return None
    faulthandler.enable()
    return passes.every(
        "systemd watchdog",
        TELL_SECONDS,
        tell,
        everywhere=True,
        why="systemd must hear from this service on time, even when no event comes.",
    )
