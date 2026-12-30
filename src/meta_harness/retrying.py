"""Retries for every HTTP call the meta-harness makes, as an httpx transport.

A transient failure (no connection, a timeout, a dropped reply, 429, 5xx) is tried again with exponential
backoff and jitter before anything reports it. Each client gets this by being built with `transport()` or
`async_transport()`, so no call site carries its own loop, and `tests/test_retrying.py` fails a client built
without one.

What may be sent again depends on whether the service can have acted on the first try:

- A request that never reached the service (no connection, a connect or pool timeout) is always repeated, and
  so is one the service turned away unread: 429, 503, or a 403 that says when to come back (GitHub's rate limits).
- A request that may have been acted on (a read timeout, a dropped reply, 500, 502, 504) is repeated only when
  repeating it is harmless: GET, HEAD, OPTIONS, PUT and DELETE, and a POST the client marks with `safe`, such as
  a search.
- A request its caller marks `ONCE` is repeated only when nothing can have acted on it, whatever its method. A
  service that stops answers 503 to a request it had begun (`RESTARTING`), so that one is not sent again either.
- An upload (`Remote.upload`) is passed on as it is read, so it is never whole in memory and is sent once. Its
  caller sends it again from the start.

A wait the service asks for (Retry-After, x-ratelimit-reset) is honored when it fits the deadline. A call no
person waits on is given the `PATIENT` policy, whose deadline fits a rate limit's whole window. Each retry is
logged as a warning, a call that recovers at info, and one that gives up as an error, so a recurring failure
shows in the logs even when no caller reports it. A query string is never logged: it can hold a value a caller
would not want there.

Each give-up, and each answer after one, is also counted for the outside system its host belongs to
(outside.py): three give-ups in five minutes with no answer between mean that system is down, and work that
needs it waits for it instead of failing into it.
"""

import asyncio
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from email.utils import parsedate_to_datetime

import httpx

from meta_harness import outside


def _stamp(request: httpx.Request) -> None:
    """Marks a call to the gateway with the keys that pay for it (user_keys.stamp). Read when called: user_keys
    reaches its key store through remote, which is built on this module."""
    from meta_harness import user_keys

    user_keys.stamp(request)


log = logging.getLogger("meta_harness.retrying")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
# Marks a service's answer to a request its stop cut short (inbound.answered_at_stop): the edge sends a request
# that is safe to repeat again once the service is back.
RESTARTING = "X-MH-Restarting"
# Marks a change its sender knows is harmless to send twice, such as a draft that saves nothing (console/src/client.ts,
# SAVES_NOTHING): the edge passes it on, and one a service's restart cut short is sent again once it is back.
REPEATABLE = "X-MH-Repeatable"
# Marks an answer to a request nothing acted on, which the console sends again after Retry-After.
NOT_SENT_HEADER = "X-MH-Not-Sent"
# Marks a request whose body is read as it is sent (httpx's `extensions`): remote.Remote.upload sets it. A body like
# that can be read only once, so the request has one try.
UPLOAD = "mh_upload"
# Marks a request that may be acted on once at most (httpx's `extensions`): a save that a repeat would find already
# made, or a goal a repeat would make twice.
ONCE = "mh_once"

# Never reached the service, so sending it again cannot do anything twice.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
TURNED_AWAY = frozenset({429, 503})
MAYBE_ACTED_ON = frozenset({408, 425, 500, 502, 504})

Safe = Callable[[httpx.Request], bool]


@dataclass(frozen=True)
class Policy:
    """How hard to try. deadline_seconds bounds the whole call: an operator's page is waiting on many of them,
    and Firebase Hosting ends a request at 60 seconds."""

    attempts: int = 5
    base_seconds: float = 0.5
    cap_seconds: float = 8.0
    deadline_seconds: float = 45.0


DEFAULT = Policy()
# For a call no person waits on (a sweep's, a pass's): long enough to wait out a rate limit's whole window,
# which a service may ask for. The HTTP Gateway's window is 60 seconds, and DEFAULT gives up on a wait that long.
PATIENT = Policy(attempts=5, base_seconds=1.0, cap_seconds=15.0, deadline_seconds=150.0)
# For a call made while someone waits on something else, with a fallback when it fails.
QUICK = Policy(attempts=3, base_seconds=0.2, cap_seconds=1.0, deadline_seconds=4.0)
# For a read that keeps a last answer to fall back on, made while a person waits: long enough to outlast a service
# restarting during a deploy, which refuses connections for a few seconds. QUICK gave up in 0.4s, and each deploy
# logged the edge's read of the planner's users as an error (System health, 112 in a week by 2026-12-05).
THROUGH_RESTART = Policy(attempts=6, base_seconds=0.5, cap_seconds=3.0, deadline_seconds=12.0)


def _never(request: httpx.Request) -> bool:
    return False


# The default: a request that may have been acted on is not sent again.
never = _never


def always(request: httpx.Request) -> bool:
    """For a client whose POSTs only read, or carry their own id so a repeat changes nothing."""
    return True


def asked_wait(response: httpx.Response) -> float | None:
    """How long the service asked to be left alone, in seconds; None when it did not say."""
    after = response.headers.get("retry-after")
    if after:
        try:
            return max(0.0, float(after))
        except ValueError:
            try:
                return max(0.0, parsedate_to_datetime(after).timestamp() - time.time())
            except (TypeError, ValueError):
                return None
    if response.headers.get("x-ratelimit-remaining") == "0" and (reset := response.headers.get("x-ratelimit-reset")):
        try:
            return max(0.0, float(reset) - time.time())
        except ValueError:
            return None
    return None


def backoff(policy: Policy, attempt: int) -> float:
    """The wait after a failed try: doubling up to the cap, jittered so callers that failed together spread out."""
    ceiling = min(policy.cap_seconds, policy.base_seconds * 2 ** (attempt - 1))
    return random.uniform(ceiling / 2, ceiling)


def wait_after(tries: int, first: timedelta, longest: timedelta) -> timedelta:
    """The wait after this many failed tries in a row of work that a later turn tries again: doubled each time, up to
    the longest. A failure that lasts days makes more tries than a timedelta can be doubled for, so the doubling itself
    is bounded: 20 times is past every longest wait."""
    return min(first * 2 ** min(max(tries - 1, 0), 20), longest)


class _Tries:
    """One call's retry decisions, shared by the sync and async transports."""

    def __init__(self, request: httpx.Request, policy: Policy, safe: Safe) -> None:
        self.request = request
        self.policy = policy
        self.once = bool(request.extensions.get(ONCE))
        self.repeatable = not self.once and (request.method in SAFE_METHODS or safe(request))
        self.started = time.monotonic()
        self.attempt = 0
        self.where = f"{request.method} {request.url.host}{request.url.path}"
        self.url = f"{request.url.scheme}://{request.url.host}" + (f":{request.url.port}" if request.url.port else "")

    def _wait(self, why: str, asked: float | None, err: Exception | None = None) -> float | None:
        """The wait before the next try, logged; None, also logged, when this call has run out of tries."""
        left = self.policy.deadline_seconds - (time.monotonic() - self.started)
        wait = asked if asked is not None else backoff(self.policy, self.attempt)
        if self.attempt >= self.policy.attempts or wait >= left:
            log.error(
                "%s failed after %d tries in %.1fs: %s (%s)",
                self.where,
                self.attempt,
                self.elapsed(),
                why,
                f"{type(err).__name__}: {err}" if err else "no exception",
                # Another system gave no answer, or a busy one, every try: Muxxy waits it out (health/rules.py).
                extra={"problem": "outside"},
            )
            outside.observe_url(self.url, False, why)
            return None
        log.warning(
            "%s: %s (%s); try %d of %d failed, trying again in %.1fs",
            self.where,
            why,
            f"{type(err).__name__}: {err}" if err else "no exception",
            self.attempt,
            self.policy.attempts,
            wait,
            extra={"problem": "outside"},
        )
        return wait

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def after_error(self, err: httpx.TransportError) -> float | None:
        why = "Muxxy got no answer"
        if not (isinstance(err, NOT_SENT) or self.repeatable):
            log.error(
                "%s failed and is not safe to repeat: %s (%s)",
                self.where,
                why,
                f"{type(err).__name__}: {err}",
                extra={"problem": "outside"},
            )
            outside.observe_url(self.url, False, why)
            return None
        return self._wait(why, None, err)

    def after_response(self, response: httpx.Response) -> tuple[bool, float | None]:
        """Whether the response is a transient failure, and the wait before trying again if there is one."""
        status = response.status_code
        if self.once and response.headers.get(RESTARTING) == "1":
            return False, None
        told_when = status == 403 and asked_wait(response) is not None
        if status in TURNED_AWAY or told_when or (status in MAYBE_ACTED_ON and self.repeatable):
            return True, self._wait(f"answered {status}", asked_wait(response))
        return False, None

    def finished(self) -> None:
        outside.observe_url(self.url, True)
        if self.attempt > 1:
            log.info("%s succeeded on try %d after %.1fs", self.where, self.attempt, self.elapsed())


# Named so tests can take the waiting out.
_sleep = time.sleep
_async_sleep = asyncio.sleep


class RetryTransport(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport, policy: Policy, safe: Safe) -> None:
        self.inner, self.policy, self.safe = inner, policy, safe

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.read()
        _stamp(request)
        tries = _Tries(request, self.policy, self.safe)
        while True:
            tries.attempt += 1
            try:
                response = self.inner.handle_request(request)
            except httpx.TransportError as err:
                wait = tries.after_error(err)
                if wait is None:
                    raise
            else:
                transient, wait = tries.after_response(response)
                if not transient:
                    tries.finished()
                    return response
                if wait is None:
                    return response
                response.close()
            _sleep(wait)

    def close(self) -> None:
        self.inner.close()


class AsyncRetryTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, policy: Policy, safe: Safe) -> None:
        self.inner, self.policy, self.safe = inner, policy, safe

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        policy = self.policy
        if request.extensions.get(UPLOAD):
            policy = replace(policy, attempts=1)
        else:
            await request.aread()
        _stamp(request)
        tries = _Tries(request, policy, self.safe)
        while True:
            tries.attempt += 1
            try:
                response = await self.inner.handle_async_request(request)
            except httpx.TransportError as err:
                wait = tries.after_error(err)
                if wait is None:
                    raise
            else:
                transient, wait = tries.after_response(response)
                if not transient:
                    tries.finished()
                    return response
                if wait is None:
                    return response
                await response.aclose()
            await _async_sleep(wait)

    async def aclose(self) -> None:
        await self.inner.aclose()


def transport(
    inner: httpx.BaseTransport | None = None, policy: Policy = DEFAULT, safe: Safe = _never
) -> RetryTransport:
    """A retrying transport for an `httpx.Client`, over the given one (a test's) or the network."""
    return RetryTransport(inner or httpx.HTTPTransport(), policy, safe)


def async_transport(
    inner: httpx.AsyncBaseTransport | None = None, policy: Policy = DEFAULT, safe: Safe = _never
) -> AsyncRetryTransport:
    """A retrying transport for an `httpx.AsyncClient`, over the given one (a test's) or the network."""
    return AsyncRetryTransport(inner or httpx.AsyncHTTPTransport(), policy, safe)
