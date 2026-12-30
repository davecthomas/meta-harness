"""Each test client's request ends only once the work behind it has ended (passes.settled).

A request that starts work with `passes.once` answers before that work is done. A test that read the state right
after the answer passed or failed by timing: Plan again after Approve sometimes planned an issue the approval's sweep
had not yet given a task, and a voice session's last line was sometimes not yet kept. Starlette's test client waits
for the app before it hands back an HTTP answer, so the app here waits for its work first. A WebSocket session is
cancelled as it closes, so its close waits too. Installed once for every test (tests/conftest.py); a test that
overlaps requests on purpose turns it off with the `overlapping` mark.

A pass an event wakes (passes.hear) is waited for the same way: `passes.settled` returns once the turn it woke has
ended, and woken turns wait for no gap between them here.
"""

import contextlib
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

import anyio
from starlette import testclient

from meta_harness import passes

Scope = MutableMapping[str, Any]
App = Callable[[Scope, Callable[[], Awaitable[Any]], Callable[[Any], Awaitable[None]]], Awaitable[None]]

# Whether requests wait for their work: off for a test marked `overlapping`.
enabled = True
# Where the app leaves the event a WebSocket session's close waits on.
_SETTLED = "meta_harness.settled"
# How long a closing session waits for its app, beyond what `passes.settled` itself waits.
_CLOSE_SECONDS = passes.SETTLE_SECONDS + 5.0


def settling(app: App) -> App:
    """The app, answering an HTTP request or ending a WebSocket session only once the work it started has ended."""

    async def settling_app(
        scope: Scope, receive: Callable[[], Awaitable[Any]], send: Callable[[Any], Awaitable[None]]
    ) -> None:
        if scope.get("type") not in ("http", "websocket") or not enabled:
            await app(scope, receive, send)
            return
        done = anyio.Event()
        scope[_SETTLED] = done
        since = passes.mark()
        try:
            try:
                await app(scope, receive, send)
            except BaseException:
                # The app's own failure is what the test sees: work still running after it does not replace it.
                with contextlib.suppress(Exception):
                    await passes.settled(since=since)
                raise
            await passes.settled(since=since)
        finally:
            done.set()

    settling_app.__wrapped__ = app  # type: ignore[attr-defined]
    return settling_app


async def _ended(done: anyio.Event) -> None:
    with anyio.fail_after(_CLOSE_SECONDS):
        await done.wait()


def install() -> None:
    """Makes every test client built from now on wait for the work behind each request, and an event's turn start at
    once."""
    passes.WOKEN_APART_SECONDS = 0.0
    transport = testclient._TestClientTransport
    if getattr(transport.__init__, "settles", False):
        return
    made, closed = transport.__init__, testclient.WebSocketTestSession.close

    def __init__(self: Any, app: App, *args: Any, **kwargs: Any) -> None:
        made(self, settling(app), *args, **kwargs)

    def close(self: Any, code: int = 1000, reason: str | None = None) -> None:
        closed(self, code, reason)
        done = self.scope.get(_SETTLED)
        if done is not None and not done.is_set():
            self.portal.call(_ended, done)

    __init__.settles = True  # type: ignore[attr-defined]
    transport.__init__ = __init__  # type: ignore[method-assign]
    testclient.WebSocketTestSession.close = close  # type: ignore[method-assign]
