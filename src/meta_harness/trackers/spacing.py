# Created by the meta-harness in run t-3d5285b20872:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Spaces out the calls that a service limits by the minute, for a turn of work that makes many of them."""

import asyncio
import time
from collections.abc import Awaitable, Callable

# GitHub allows 30 searches a minute for each user: one every 2 seconds stays under it.
GITHUB_SEARCH_GAP = 2.0


class Spacer:
    """Lets a call start only when `gap` seconds have passed since the last one started. One spacer is shared by
    every call of a turn, so the turn keeps under the limit however many goals make them."""

    def __init__(
        self,
        gap: float = GITHUB_SEARCH_GAP,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.gap = gap
        self.clock = clock
        self.sleep = sleep
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        """Returns when the caller may start its call, and counts that start."""
        async with self._lock:
            late = self._next - self.clock()
            if late > 0:
                await self.sleep(late)
            self._next = max(self.clock(), self._next) + self.gap
