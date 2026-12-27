"""Every HTTP call Muxxy makes to another system (AGENTS.md).

A caller names the system, says where it is and how to sign the call, and gets a `Remote`. A call on it returns
the answer's data, or raises one error that names the system: `Unreachable` when no answer came, `Refused` when
the system answered with a failure. No caller builds an `httpx` client, picks a timeout, reads a status code or
catches an `httpx` error. A caller for whom a status is the answer (a 404 that means "none") reads
`Refused.status`.

Each system's timeout and retry policy are one row of `SYSTEMS`. Retries, their log lines and the outage record
are the retry transport's (retrying.py), which every `Remote` is built on.

    async with remote.connect("gateway", url, auth=remote.bearer(key)) as gateway:
        answer = await gateway.post("/v1/structured", json=body)

A WebSocket to a system is opened the same way, and raises the same two errors. Its handshake is a call like
any other, so it is signed, retried and logged as one. No other module imports a WebSocket client.

        async with gateway.socket("/v1/speech-to-speech") as socket:
            await socket.send(text)
            async for frame in socket:
                ...

A body too large for memory goes and comes in pieces, with the same two errors: `upload` sends one as it is read,
once, and `download` gives one as it arrives.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as _dial
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from meta_harness import errors, retrying, said


@dataclass(frozen=True)
class System:
    """What every call to one system shares: what a person calls it, how long a call may take, how it retries."""

    says: str
    timeout: float = 30.0
    policy: retrying.Policy = retrying.DEFAULT
    # How long connecting may take, when that is shorter than a call, and how many connections are kept.
    connect: float | None = None
    limits: httpx.Limits | None = None

    def client_options(self, timeout: float | None) -> dict[str, Any]:
        """The timeout and connection limits of a client for this system."""
        options: dict[str, Any] = {"timeout": httpx.Timeout(timeout or self.timeout, connect=self.connect)}
        if self.connect is None:
            options["timeout"] = timeout or self.timeout
        if self.limits is not None:
            options["limits"] = self.limits
        return options


SYSTEMS: dict[str, System] = {
    "gateway": System("the HTTP Gateway", 60.0),
    "github": System("GitHub", 30.0, connect=10.0),
    "github status": System("GitHub's status page", 10.0, retrying.QUICK),
    # All of Jira is one address, and the VM reaches it through Cloud NAT, which has a limited number of ports
    # for one destination and holds each for a while after its connection closes: connections are kept and few.
    "jira": System(
        "Jira",
        30.0,
        connect=10.0,
        limits=httpx.Limits(max_connections=10, max_keepalive_connections=5, keepalive_expiry=60.0),
    ),
    "google cloud": System("Google Cloud", 30.0),
    "model provider": System("the model provider", 15.0),
    "tasks": System("Muxxy's task service", 30.0, retrying.THROUGH_RESTART),
    "planner": System("Muxxy's planner", 30.0, retrying.THROUGH_RESTART),
    "events": System("Muxxy's event service", 10.0, retrying.THROUGH_RESTART),
    "scheduler": System("Muxxy's scheduler", 5.0, retrying.THROUGH_RESTART),
    # A long retry on an optional offer or note would tie up a handoff slot for later runs.
    "chatroom": System("Chatroom", 5.0, retrying.QUICK),
    "harness": System("the run's task sandbox", 10.0),
    "task sandbox agent": System(
        "the server that holds the task sandbox", 30.0, retrying.THROUGH_RESTART, connect=10.0
    ),
}


class Unreachable(errors.OutsideError):
    """The system gave no answer: the call could not connect, or timed out, after its retries."""

    def __init__(self, system: str, where: str) -> None:
        # The call, for a log line. A person's text never carries a method or a path.
        self.system, self.where = system, where
        super().__init__(f"{SYSTEMS[system].says} did not answer.", "Try again in a minute.")


class Refused(errors.OutsideError):
    """The system answered with a failure. `status` and `detail` are its answer, for a caller that reads them.
    `body` is the whole answer as text and `headers` its headers, for a system that says why in a form of its
    own, such as a rate limit told in a header. For a socket the system closed, `status` is the close's code
    and `detail` its reason."""

    retried = False

    def __init__(self, system: str, where: str, status: int, detail: str, body: str = "", headers: Any = None) -> None:
        self.system, self.where, self.status, self.detail, self.body = system, where, status, detail, body
        self.headers: dict[str, str] = {k.lower(): v for k, v in dict(headers or {}).items()}
        told = f": {said.capped(detail)}" if detail else ""
        super().__init__(f"{SYSTEMS[system].says} answered {status}{told}")

    def said(self) -> dict[str, Any]:
        """The answer's own fields when it is a JSON object, as Muxxy's services answer (errors.body), else none."""
        try:
            found = json.loads(self.body)
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}


def bearer(token: str) -> dict[str, str]:
    """The header that signs a call with a bearer token."""
    return {"Authorization": f"Bearer {token}"}


def _detail(response: httpx.Response) -> str:
    """What a failed answer says of itself: its `detail` or `message` when it is JSON with one, else its text."""
    try:
        body = response.json()
    except ValueError:
        return response.text.strip()
    if isinstance(body, dict):
        found = body.get("detail") or body.get("message") or body.get("error")
        if isinstance(found, str):
            return found
        if isinstance(found, dict) and isinstance(found.get("message"), str):
            return found["message"]
    return response.text.strip()


def _quiet(timeout: httpx.Timeout, quiet: float) -> httpx.Timeout:
    """The client's timeout, with a stream allowed to send nothing for `quiet` seconds."""
    return httpx.Timeout(timeout.connect, read=None if math.isinf(quiet) else quiet)


def _data(system: str, response: httpx.Response) -> Any:
    where = f"{response.request.method} {response.request.url.path}"
    if response.status_code >= 400:
        raise Refused(system, where, response.status_code, _detail(response), response.text, response.headers)
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return response.text


# The close that ends a socket the ordinary way. Any other code is the system saying it failed.
DONE = 1000
# Where an answer to a socket's handshake carries the open wire (httpx's `extensions`).
WIRE = "mh_wire"
# The headers of a call that a handshake writes itself.
_OWN = frozenset({"host", "connection", "upgrade", "accept", "accept-encoding", "user-agent", "content-length"})


@dataclass(frozen=True)
class Closed:
    """The other side of a wire closed it. `code` is None when it was lost with no close."""

    code: int | None
    reason: str = ""


class Wire(Protocol):
    """What a `Socket` sends and receives on: the network's connection, or a test's stand-in (`Staged`). Once
    the other side has closed, `recv` gives the close and `send` returns it."""

    async def send(self, frame: str | bytes) -> Closed | None: ...

    async def recv(self) -> str | bytes | Closed: ...

    async def close(self, code: int, reason: str) -> None: ...


class _Net:
    """A wire over the network."""

    def __init__(self, connection: ClientConnection) -> None:
        self.connection = connection

    @staticmethod
    def _closed(err: ConnectionClosed) -> Closed:
        return Closed(err.rcvd.code, err.rcvd.reason) if err.rcvd else Closed(None)

    async def send(self, frame: str | bytes) -> Closed | None:
        try:
            await self.connection.send(frame)
        except ConnectionClosed as err:
            return self._closed(err)
        return None

    async def recv(self) -> str | bytes | Closed:
        try:
            return await self.connection.recv()
        except ConnectionClosed as err:
            return self._closed(err)

    async def close(self, code: int, reason: str) -> None:
        await self.connection.close(code, reason)


class Staged:
    """A test's stand-in for a wire, as `spend.Memory` is for the ledger. The test says what the system sends
    (`say`), when it closes (`end`) or is lost (`lose`), and reads what was sent to it in `sent`. `react` answers
    a frame as it arrives, for a system that speaks only when spoken to."""

    def __init__(self, react: Callable[[str | bytes], Iterable[str | bytes] | None] | None = None) -> None:
        self.sent: list[str | bytes] = []
        # The code and reason the caller closed it with, once it has.
        self.closed: tuple[int, str] | None = None
        self._react = react
        self._coming: asyncio.Queue[str | bytes | Closed] = asyncio.Queue()
        self._over: Closed | None = None

    def say(self, *frames: str | bytes) -> Staged:
        for frame in frames:
            self._coming.put_nowait(frame)
        return self

    def end(self, code: int = DONE, reason: str = "") -> Staged:
        self._coming.put_nowait(Closed(code, reason))
        return self

    def lose(self) -> Staged:
        self._coming.put_nowait(Closed(None))
        return self

    def answers(self, seen: list[httpx.Request] | None = None) -> httpx.MockTransport:
        """A network whose answer to a handshake is this wire, open. `seen` collects the handshakes."""

        def handshake(request: httpx.Request) -> httpx.Response:
            if seen is not None:
                seen.append(request)
            return httpx.Response(101, extensions={WIRE: self})

        return httpx.MockTransport(handshake)

    async def send(self, frame: str | bytes) -> Closed | None:
        if self._over is not None:
            return self._over
        self.sent.append(frame)
        for reply in (self._react(frame) if self._react else None) or ():
            self._coming.put_nowait(reply)
        return None

    async def recv(self) -> str | bytes | Closed:
        if self._over is not None:
            return self._over
        frame = await self._coming.get()
        if isinstance(frame, Closed):
            self._over = frame
        return frame

    async def close(self, code: int, reason: str) -> None:
        self.closed = (code, reason)
        self.end()


class _Upgrades(httpx.AsyncBaseTransport):
    """The network under a `Remote`. An ordinary request goes on to `inner`. One that asks to become a
    WebSocket is dialed here, and its answer is what any call's is: a 101 that carries the open wire, the
    system's own refusal, or httpx's error for a connection that was never made. The retry transport above this
    one therefore treats a handshake as it treats every call."""

    def __init__(self, proxy: str | None = None) -> None:
        # As httpx does under a transport of the caller's own, neither reads a proxy from the environment.
        self.inner, self.proxy = httpx.AsyncHTTPTransport(proxy=proxy), proxy

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("upgrade", "").lower() != "websocket":
            return await self.inner.handle_async_request(request)
        url = request.url.copy_with(scheme="wss" if request.url.scheme == "https" else "ws")
        headers = [(name, value) for name, value in request.headers.items() if name.lower() not in _OWN]
        timeout = (request.extensions.get("timeout") or {}).get("connect")
        try:
            connection = await _dial(
                str(url), additional_headers=headers, open_timeout=timeout, proxy=self.proxy or None
            )
        except InvalidStatus as err:
            answer = err.response
            return httpx.Response(
                answer.status_code,
                headers=list(answer.headers.raw_items()),
                content=bytes(answer.body or b""),
                request=request,
            )
        except (OSError, TimeoutError, InvalidHandshake) as err:
            raise httpx.ConnectError(str(err) or "the handshake did not finish", request=request) from err
        return httpx.Response(101, request=request, extensions={WIRE: _Net(connection)})

    async def aclose(self) -> None:
        await self.inner.aclose()


class EachTry(Protocol):
    """A caller that signs and records every try of its calls, not only the last (`connect`'s `each_try`). The retries
    send one call several times, and the system may act on, and charge for, each."""

    def headers(self) -> dict[str, str]:
        """The headers of the next try, and of no other."""
        ...

    def ended(self, sent: dict[str, str], answer: Any, headers: dict[str, str]) -> None:
        """What came of a try that was sent. sent: the headers it alone had. answer: what `Remote.call` gives for it:
        the answer's data, or the `Refused` or `Unreachable` it would raise. headers: the answer's own, in lower
        case."""
        ...


class _Told(httpx.AsyncBaseTransport):
    """The network under the retries, which tells an `EachTry` of each try. One that never reached the system is not
    told, nor is a handshake that opened a socket: what comes of that is what the socket says. A call its caller
    stopped waiting for counts as sent, with no answer."""

    def __init__(self, system: str, inner: httpx.AsyncBaseTransport, caller: EachTry) -> None:
        self.system, self.inner, self.caller = system, inner, caller

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        sent = self.caller.headers()
        request.headers.update(sent)
        try:
            response = await self.inner.handle_async_request(request)
            # Read here, so an answer cut short is a try that got none.
            await response.aread()
        except retrying.NOT_SENT:
            raise
        except (httpx.RequestError, asyncio.CancelledError):
            self.caller.ended(sent, Unreachable(self.system, f"{request.method} {request.url.path}"), {})
            raise
        if WIRE in response.extensions:
            return response
        response.request = request
        answer: Any
        try:
            answer = _data(self.system, response)
        except Refused as err:
            answer = err
        self.caller.ended(sent, answer, {name.lower(): value for name, value in response.headers.items()})
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class Socket:
    """One WebSocket to a system: text and bytes both ways, until either side closes it. Use it in an
    `async with`, which opens it and closes it."""

    def __init__(self, system: str, http: httpx.AsyncClient, path: str, kwargs: dict[str, Any]) -> None:
        self.system = system
        self.where = f"WS {httpx.URL(path).path}"
        self._http, self._path, self._kwargs = http, path, kwargs
        self._wire: Wire | None = None
        self._closed = False

    async def __aenter__(self) -> Socket:
        """Opens it.

        Raises:
            Unreachable: It could not connect, after its retries.
            Refused: The system refused the handshake.
        """
        headers = {**(self._kwargs.pop("headers", None) or {}), "Upgrade": "websocket"}
        try:
            answer = await self._http.request("GET", self._path, headers=headers, **self._kwargs)
        except httpx.HTTPError as err:
            raise Unreachable(self.system, self.where) from err
        self._wire = answer.extensions.get(WIRE)
        if self._wire is None:
            raise Refused(self.system, self.where, answer.status_code, _detail(answer), answer.text, answer.headers)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    def _over(self, end: Closed) -> None:
        """Raises what a close means to the caller: nothing for the ordinary one, else the error that names the
        system."""
        if end.code is None:
            raise Unreachable(self.system, self.where)
        if end.code != DONE:
            raise Refused(self.system, self.where, end.code, end.reason)

    async def send(self, frame: str | bytes) -> None:
        """Sends one frame. A frame sent after the system closed the socket the ordinary way goes nowhere:
        `receive` is what says it closed.

        Raises:
            Unreachable: The socket was lost.
            Refused: The system closed it with a failure.
        """
        assert self._wire is not None, "open the socket in an `async with` first"
        if (end := await self._wire.send(frame)) is not None:
            self._over(end)

    async def receive(self) -> str | bytes | None:
        """The next frame, or None once the system has closed the socket the ordinary way. Raises as `send`."""
        assert self._wire is not None, "open the socket in an `async with` first"
        frame = await self._wire.recv()
        if isinstance(frame, Closed):
            self._over(frame)
            return None
        return frame

    def __aiter__(self) -> Socket:
        return self

    async def __anext__(self) -> str | bytes:
        frame = await self.receive()
        if frame is None:
            raise StopAsyncIteration
        return frame

    async def close(self, code: int = DONE, reason: str = "") -> None:
        """Closes it, with a code and a reason when it is not the ordinary close. Closing it twice is harmless."""
        if self._wire is None or self._closed:
            return
        self._closed = True
        with contextlib.suppress(OSError):
            await self._wire.close(code, reason)


class Remote:
    """One system, called asynchronously. Use it in an `async with`, or call `aclose` when done."""

    def __init__(self, system: str, http: httpx.AsyncClient) -> None:
        self.system = system
        self.http = http

    async def call(self, method: str, path: str, **kwargs: Any) -> Any:
        """One call: the answer's data (parsed JSON, text when it is not JSON, None when it is empty).

        Raises:
            Unreachable: No answer came.
            Refused: The system answered 400 or above.
        """
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.HTTPError as err:
            raise Unreachable(self.system, f"{method} {httpx.URL(path).path}") from err
        return _data(self.system, response)

    async def answered(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any]:
        """One call whose status is part of the answer, such as a 202 that means started and a 200 that means
        already there: the status and the data. Raises as `call`."""
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.HTTPError as err:
            raise Unreachable(self.system, f"{method} {httpx.URL(path).path}") from err
        return response.status_code, _data(self.system, response)

    async def lines(self, path: str, quiet: float | None = None, **kwargs: Any) -> AsyncGenerator[str, None]:
        """A streamed answer to a GET, line by line, from a system that sends events as they happen.

        quiet: how many seconds the stream may send nothing before it counts as lost; `math.inf` for a stream
            that may stay quiet for as long as it likes.

        Raises:
            Refused: The system answered 400 or above.
            Unreachable: No answer came, or the stream was lost.
        """
        if quiet is not None:
            kwargs["timeout"] = _quiet(self.http.timeout, quiet)
        async with self._streamed(path, **kwargs) as stream:
            async for line in stream.aiter_lines():
                yield line

    async def upload(self, path: str, pieces: AsyncIterable[bytes], **kwargs: Any) -> Any:
        """A PUT whose body is sent piece by piece as it is read, so a large file is never whole in memory. It is sent
        once (retrying.UPLOAD): the pieces are gone once read, so the caller sends them again from the start. The
        answer and the errors are `call`'s."""
        return await self.call("PUT", path, content=pieces, extensions={retrying.UPLOAD: True}, **kwargs)

    async def download(self, path: str, **kwargs: Any) -> AsyncGenerator[bytes, None]:
        """The answer to a GET piece by piece as it arrives, for a file too large for memory. An answer that is cut
        short raises, so a caller that read to the end has all of it.

        Raises:
            Refused: The system answered 400 or above.
            Unreachable: No answer came, or it was cut short.
        """
        async with self._streamed(path, **kwargs) as stream:
            async for piece in stream.aiter_bytes():
                yield piece

    @contextlib.asynccontextmanager
    async def _streamed(self, path: str, **kwargs: Any) -> AsyncGenerator[httpx.Response, None]:
        """The open answer to a GET, for `lines` and `download`, with their errors."""
        where = f"GET {httpx.URL(path).path}"
        try:
            async with self.http.stream("GET", path, **kwargs) as stream:
                if stream.status_code >= 400:
                    await stream.aread()
                    raise Refused(self.system, where, stream.status_code, _detail(stream), stream.text, stream.headers)
                yield stream
        except httpx.HTTPError as err:
            raise Unreachable(self.system, where) from err

    def socket(self, path: str, **kwargs: Any) -> Socket:
        """A WebSocket to the system at this path, for an `async with`, which opens it."""
        return Socket(self.system, self.http, path, kwargs)

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.call("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return await self.call("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> Any:
        return await self.call("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> Any:
        return await self.call("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> Any:
        return await self.call("DELETE", path, **kwargs)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def __aenter__(self) -> Remote:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


class SyncRemote:
    """One system, called from code that does not await. Use it in a `with`, or call `close` when done."""

    def __init__(self, system: str, http: httpx.Client) -> None:
        self.system = system
        self.http = http

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        """One call, as `Remote.call`."""
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.HTTPError as err:
            raise Unreachable(self.system, f"{method} {httpx.URL(path).path}") from err
        return _data(self.system, response)

    def lines(self, path: str, quiet: float | None = None, **kwargs: Any) -> Iterator[str]:
        """A streamed answer to a GET, line by line, as `Remote.lines`."""
        where = f"GET {httpx.URL(path).path}"
        if quiet is not None:
            kwargs["timeout"] = _quiet(self.http.timeout, quiet)
        try:
            with self.http.stream("GET", path, **kwargs) as stream:
                if stream.status_code >= 400:
                    stream.read()
                    raise Refused(self.system, where, stream.status_code, _detail(stream))
                yield from stream.iter_lines()
        except httpx.HTTPError as err:
            raise Unreachable(self.system, where) from err

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.call("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.call("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self.call("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs: Any) -> Any:
        return self.call("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.call("DELETE", path, **kwargs)

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> SyncRemote:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def connect(
    system: str,
    base_url: str = "",
    auth: dict[str, str] | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    repeat: retrying.Safe | None = None,
    timeout: float | None = None,
    policy: retrying.Policy | None = None,
    proxy: str | None = None,
    follow_redirects: bool = False,
    each_try: EachTry | None = None,
) -> Remote:
    """A `Remote` for one system.

    base_url, auth: where it is and the headers that sign a call, which the caller knows: an installation's
        token, a connection's host, a run's address.
    transport: a test's stand-in for the network.
    proxy: the proxy every call goes through, for a system reached only by one, such as a run's sandbox.
    follow_redirects: for an answer the system keeps at another address, such as a stored log.
    repeat: says a request that may have been acted on is harmless to send again (retrying.always for a read
        sent as a POST).
    timeout, policy: for the one call that differs from its system's row, such as a long model call.
    each_try: signs each try of a call and hears what came of it, the ones the retries send again included.
    """
    row = SYSTEMS[system]
    # A test's network answers a handshake itself (`Staged.answers`). The real one dials it.
    network = transport or _Upgrades(proxy)
    if each_try is not None:
        network = _Told(system, network, each_try)
    http = httpx.AsyncClient(
        transport=retrying.async_transport(network, policy or row.policy, repeat or retrying.never),
        base_url=base_url.rstrip("/"),
        headers=auth or {},
        follow_redirects=follow_redirects,
        **row.client_options(timeout),
    )
    return Remote(system, http)


def connect_sync(
    system: str,
    base_url: str = "",
    auth: dict[str, str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    repeat: retrying.Safe | None = None,
    timeout: float | None = None,
    policy: retrying.Policy | None = None,
) -> SyncRemote:
    """A `SyncRemote` for one system, as `connect`."""
    row = SYSTEMS[system]
    http = httpx.Client(
        transport=retrying.transport(transport, policy or row.policy, repeat or retrying.never),
        base_url=base_url.rstrip("/"),
        headers=auth or {},
        **row.client_options(timeout),
    )
    return SyncRemote(system, http)
