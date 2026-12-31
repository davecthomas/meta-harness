"""Who is calling a service's API (AGENTS.md).

Every service read its caller in a dependency of its own: the same key lookup, the same refusal of `system`, the
same naming of the request's `Work`, written four times with small differences. `identify` builds that one
dependency. A route depends on it, gets a `Caller`, and from then on runs as the request's `Work`: the console
user the edge names is held to their own goals, and a service's own call reads everything.

A route raises an error of the family (meta_harness/errors.py) and the one translator answers it; `refuse` is
for the few refusals that are about the request itself, such as an unknown key.

A WebSocket a caller opens is read through `accept`, which gives a `Socket`: the caller is identified by the
same dependency, on the handshake.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, MutableMapping
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote

from fastapi import Depends, Header, HTTPException, WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection

from meta_harness import access_levels, auth, errors, owners, passes, retrying
from meta_harness.events import problem
from meta_harness.work import Work


class UnknownKey(errors.YoursToFix):
    """The request's API key is none this service knows."""

    answers_with = 401


NotAllowed = auth.NotAllowed

# The connected app a person asked through, by the name it gave itself. The edge alone sends it (edge/connect_tools.py):
# it passes on no such header from a browser.
FROM_APP = "X-MH-App"


def app_header(app: str) -> dict[str, str]:
    """The header that names the connected app a request came through. A name may hold any letter and a header may
    not, so it is sent percent-encoded."""
    return {FROM_APP: quote(app)}


@dataclass(frozen=True)
class Caller:
    """Who a request is from."""

    # The key's label.
    label: str
    # Whether the key is a control-plane service's, such as the edge's.
    service: bool
    # Who audit events name: the key's label, or for a service key the user it acts for.
    actor: str = ""
    # The signed-in user's role, which the edge sends on everything it forwards and no service does.
    role: str | None = None

    @property
    def from_browser(self) -> bool:
        """Whether the request came from a signed-in user through the edge."""
        return self.service and self.role is not None


def identify(
    services: dict[str, str],
    own: dict[str, str] | None = None,
    *,
    always_a_user: bool = False,
    unknown: str = "unknown API key",
) -> Callable[..., Coroutine[Any, Any, Caller]]:
    """The dependency that reads who is calling and names the request's `Work`.

    services: the control-plane services' keys. own: the keys of the service's own callers (operators, or the
    task service's callers), who act for themselves and read everything. always_a_user: a service key's named
    actor is a console user even with no role, as the planner reads it. unknown: what an unknown key is told.

    It is a coroutine so that the `Work` it names holds for the handler: a plain function would run in a thread
    of its own.
    """

    async def caller(
        connection: HTTPConnection,
        key: str = Depends(auth.bearer),
        actor: str | None = Header(default=None, alias="X-MH-Actor"),
        role: str | None = Header(default=None, alias="X-MH-Role"),
        for_user: str | None = Header(default=None, alias=owners.FOR_USER),
        for_admin: str | None = Header(default=None, alias=owners.FOR_ADMIN),
        for_reading: str | None = Header(default=None, alias=owners.FOR_READING),
        for_role: str | None = Header(default=None, alias=owners.FOR_ROLE),
        from_app: str | None = Header(default=None, alias=FROM_APP),
    ) -> Caller:
        # What the request's path names, for the record of the model calls it makes.
        about = {name: connection.path_params.get(name) for name in ("goal_id", "task_id")}
        if own and (label := auth.label_for(key, own)):
            Work.from_request(None).on(**about).begin()
            return Caller(label, service=False, actor=label)
        if label := auth.label_for(key, services):
            auth.not_system(actor)
            # The edge's request, which names a role, reads every goal for a sysadmin only when it is about one goal
            # or task, or lists every goal. A service's request reads so when the user's request it serves did
            # (for_reading), whatever it names.
            reads = reads_every_goal(connection) if role is not None else only_reads(connection)
            # Only the edge's request comes from a connected app.
            app = unquote(from_app or "") if role is not None else ""
            if always_a_user:
                said = role if role is not None else ""
                Work.from_request(actor, said, reading=reads, app=app).on(**about).begin()
            else:
                auth.not_system(for_user)
                request = Work.from_request(
                    actor, role, for_user, for_admin, reading=reads, for_reading=for_reading, for_role=for_role,
                    app=app,
                )  # fmt: skip
                request.on(**about).begin()
            return Caller(label, service=True, actor=actor or label, role=role)
        raise UnknownKey(unknown)

    return caller


def only_reads(connection: HTTPConnection) -> bool:
    """Whether a request only reads: an HTTP request whose method changes nothing (READS). What counts is the
    method's alone, as for a deploy's lead (changes_wait_for_the_lead). A WebSocket is no read: Talk with Muxxy
    changes goals over one."""
    return connection.scope["type"] == "http" and connection.scope.get("method") in READS


# What a request names when it is about one goal or task, in its path or its query.
NAMES_ONE = ("goal_id", "task_id", "run_id")


def lists_every_goal(route: Callable[..., Any]) -> Callable[..., Any]:
    """Marks a route that lists every goal a sysadmin may read, or their tasks, as the Goals page does: it reads every
    user's goal for them (reads_every_goal), where any other list holds their own."""
    route.lists_every_goal = True  # type: ignore[attr-defined]
    return route


def reads_every_goal(connection: HTTPConnection) -> bool:
    """Whether a sysadmin's request reads every user's goal: it only reads, and it is about one goal or task (its
    path or query names one, NAMES_ONE) or its route lists every goal (lists_every_goal: the Goals page, the
    Repos page's Activity tab and the servers on Scale and cost). Every other read holds to their own work, so a
    list outside one goal's page, such as the Tasks page or Search, shows what is theirs (Work.reading)."""
    if not only_reads(connection):
        return False
    named = any(connection.path_params.get(name) or connection.query_params.get(name) for name in NAMES_ONE)
    return named or bool(getattr(connection.scope.get("endpoint"), "lists_every_goal", False))


class Socket:
    """A WebSocket a caller opened on this service: text and bytes both ways, until either side closes it."""

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        # The route it was opened on, for a log line.
        self.path = websocket.url.path
        # Whether the caller has gone, or this service has closed it.
        self.gone = False

    async def receive(self) -> str | bytes | None:
        """The caller's next frame, or None once they have gone."""
        if self.gone:
            return None
        message = await self._websocket.receive()
        if message["type"] == "websocket.disconnect":
            self.gone = True
            return None
        sound = message.get("bytes")
        return sound if sound is not None else message.get("text") or ""

    async def send(self, frame: str | bytes) -> None:
        """Sends one frame. A frame for a caller who has gone goes nowhere: `receive` is what says they went."""
        if self.gone:
            return
        try:
            if isinstance(frame, bytes):
                await self._websocket.send_bytes(frame)
            else:
                await self._websocket.send_text(frame)
        except (WebSocketDisconnect, RuntimeError):
            self.gone = True

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Closes it. Closing it twice, or after the caller went, is harmless."""
        if self.gone:
            return
        self.gone = True
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await self._websocket.close(code, reason)


async def accept(websocket: WebSocket) -> Socket:
    """Accepts a caller's WebSocket and gives it as a `Socket`."""
    await websocket.accept()
    return Socket(websocket)


class Refused(errors.YoursToFix):
    """A request refused for several reasons at once, such as a configuration document: the answer lists each
    (`reasons`), and a caller shows them beside what they are about."""

    lists_reasons = True

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


class TooLarge(errors.YoursToFix):
    """What the person sent is larger than the route takes."""

    answers_with = 413


class TooMany(errors.YoursToFix):
    """A limit on how much may be asked is reached. `retry_after`: seconds until it resets, which the answer
    carries as Retry-After."""

    answers_with = 429

    def __init__(self, what: object, retry_after: int) -> None:
        super().__init__(what)
        self.retry_after = retry_after

    def answer_headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.retry_after)}


class NotReady(errors.MuxxyError):
    """What was asked for is being made and is not there to show yet: the caller asks again shortly. Nobody's
    fault and nothing to fix, so it marks no problem."""

    kind = errors.OUTSIDE
    answers_with = 503
    marks = None
    retried = True


# How long a request that changes something waits for this copy to lead its service. A deploy's old copy lets the
# lead go once its work has ended, within its unit's fifteen-second stop (deploy/vm/units), and the new copy takes
# over what it left in a few seconds more.
LEAD_WAIT_SECONDS = 30.0
# The methods that change nothing: a request with one only reads (only_reads), and asks the access table for read.
READS = access_levels.READS


class NotLeading(NotReady):
    """A change waited for this copy to lead its service, and it did not in time. Nothing acted on it, so the caller
    sends it again (retrying.NOT_SENT_HEADER)."""

    def answer_headers(self) -> dict[str, str]:
        return {"Retry-After": "2", retrying.NOT_SENT_HEADER: "1"}


async def changes_wait_for_the_lead(connection: HTTPConnection) -> AsyncIterator[None]:
    """Holds a request that may change something until this copy leads its service (passes.lead), so two copies a
    deploy runs side by side never change the same thing at once, and counts it while it runs, so the copy lets its
    lead go only once none runs (passes.resign). A read and a WebSocket go on at once. What counts as a change is
    the method's alone: a header the caller sends never lets one through, so no client's mistake can run a change
    on both copies. Past LEAD_WAIT_SECONDS the caller is told to send it again."""
    if connection.scope["type"] != "http" or only_reads(connection):
        yield
        return
    try:
        await asyncio.wait_for(passes.leading(), LEAD_WAIT_SECONDS)
    except TimeoutError:
        raise NotLeading("Muxxy is restarting this service. Try again in a few seconds.") from None
    async with passes.changing():
        yield


class Missing(errors.NotThere):
    """What a route was asked for is not there, or is not the caller's to see."""


def found[T](row: T | None, what: str) -> T:
    """The row, or the standard not-found for it: `found(store.find(conn, ref), "task")` answers 404 "no such
    task". A route says what it looked for and nothing about statuses."""
    if row is None:
        raise Missing(f"no such {what}")
    return row


@contextmanager
def reading(what: str, do: str) -> Iterator[None]:
    """A route's read of something another service or system holds. A failure answers 502 "could not read
    <what>: <why>." and then what to do, so no route words that again. The person's own refusal
    and a setting to fix pass through as they are."""
    try:
        yield
    except (errors.YoursToFix, errors.SettingError, HTTPException):
        raise
    except Exception as err:
        raise errors.OutsideError(f"could not read {what}: {err}.", do) from err


Asgi = Callable[
    [MutableMapping[str, Any], Callable[[], Awaitable[Any]], Callable[[Any], Awaitable[None]]], Awaitable[None]
]
# What a request its service's stop cut short is told (answered_at_stop).
STOPPED = "Muxxy is restarting this service, as a deploy does. Reload the page to see whether the change was saved"


def answered_at_stop(app: Asgi) -> Asgi:
    """The service's app, answering a request its stop cut short with a 503 marked `retrying.RESTARTING`, where
    uvicorn would answer 500: a deploy restarts each service and gives open requests 5 seconds. The edge sends a
    request that is safe to repeat again once the service is back; any other is told it may have been saved."""

    async def served(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        started = False

        async def sending(message: Any) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            with problem.operation():
                await app(scope, receive, sending)
        except asyncio.CancelledError:
            if started:
                raise
            headers = [
                (b"content-type", b"application/json"),
                (b"retry-after", b"5"),
                (retrying.RESTARTING.lower().encode(), b"1"),
            ]
            await send({"type": "http.response.start", "status": 503, "headers": headers})
            await send({"type": "http.response.body", "body": json.dumps({"detail": STOPPED}).encode()})

    return served
