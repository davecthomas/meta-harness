"""Every HTTP call Muxxy makes to another system (docs/specs/service-classes/04-outbound-http.md).

A caller names the system, says where it is and how to sign the call, and gets a `Remote`. A call on it returns
the answer's data, or raises one error that names the system: `Unreachable` when no answer came, `Refused` when
the system answered with a failure. No caller builds an `httpx` client, picks a timeout, reads a status code or
catches an `httpx` error. A caller for whom a status is the answer (a 404 that means "none") reads
`Refused.status`.

Each system's timeout and retry policy are one row of `SYSTEMS`. Retries, their log lines and the outage record
are the retry transport's (retrying.py), which every `Remote` is built on.

    async with remote.connect("gateway", url, auth=remote.bearer(key)) as gateway:
        answer = await gateway.post("/v1/structured", json=body)
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx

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
    "harness": System("the run's sandbox", 10.0),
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
    own, such as a rate limit told in a header."""

    retried = False

    def __init__(self, system: str, where: str, status: int, detail: str, body: str = "", headers: Any = None) -> None:
        self.system, self.where, self.status, self.detail, self.body = system, where, status, detail, body
        self.headers: dict[str, str] = {k.lower(): v for k, v in dict(headers or {}).items()}
        told = f": {said.capped(detail)}" if detail else ""
        super().__init__(f"{SYSTEMS[system].says} answered {status}{told}")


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

    async def lines(self, path: str, quiet: float | None = None, **kwargs: Any) -> AsyncIterator[str]:
        """A streamed answer to a GET, line by line, from a system that sends events as they happen.

        quiet: how many seconds the stream may send nothing before it counts as lost; `math.inf` for a stream
            that may stay quiet for as long as it likes.

        Raises:
            Refused: The system answered 400 or above.
            Unreachable: No answer came, or the stream was lost.
        """
        where = f"GET {httpx.URL(path).path}"
        if quiet is not None:
            kwargs["timeout"] = _quiet(self.http.timeout, quiet)
        try:
            async with self.http.stream("GET", path, **kwargs) as stream:
                if stream.status_code >= 400:
                    await stream.aread()
                    raise Refused(self.system, where, stream.status_code, _detail(stream))
                async for line in stream.aiter_lines():
                    yield line
        except httpx.HTTPError as err:
            raise Unreachable(self.system, where) from err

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
    """
    row = SYSTEMS[system]
    if proxy and transport is None:
        transport = httpx.AsyncHTTPTransport(proxy=proxy)
    http = httpx.AsyncClient(
        transport=retrying.async_transport(transport, policy or row.policy, repeat or retrying.never),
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
