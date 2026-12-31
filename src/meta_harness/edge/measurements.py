"""One stdout record per HTTP request, independent of warning limits and the event sender.

Cloud Run can stop the CPU between requests. Write the line now, even for a stream that stays open
for an hour. Only the collector can say whether a trace matched exactly one platform request.
"""

import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from itertools import count
from time import monotonic_ns
from uuid import uuid4

import httpx
from starlette.requests import Request
from starlette.responses import Response

from meta_harness import environment
from meta_harness.edge import read_routes, slow
from meta_harness.events import problem

PROBE_HEADER = "X-MH-Observation-ID"
_METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT"}
_TRACE = re.compile(r"([a-fA-F0-9]{32})(?:/([0-9]{1,20}))?(?:;o=[01])?")
_CLOUD_NAME = re.compile(r"[a-z0-9-]{1,63}")
# Only this process can order its observations when the wall clock gives them the same timestamp.
_SOURCE = uuid4().hex
_SEQUENCE = count(1)


def _correlation(request: Request) -> tuple[str | None, str | None]:
    """Take only Cloud Trace's hex ID and optional unsigned decimal span. Never trust a caller's request ID."""
    headers = request.headers.getlist("x-cloud-trace-context")
    match = _TRACE.fullmatch(headers[0]) if len(headers) == 1 else None
    if not match or not int(match[1], 16):
        return None, None
    if match[2] is None:
        return match[1].lower(), None
    span = int(match[2])
    if not 0 < span < 2**64:
        return None, None
    return match[1].lower(), f"{span:016x}"


def _outcome(status: int | None, error: BaseException | None) -> str:
    """Distinguish a final failure from a refusal, even when the handler logged nothing."""
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    if isinstance(error, (TimeoutError, httpx.TimeoutException)) or status in (408, 504):
        return "timeout"
    if status is None:
        return "exception"
    if status >= 500:
        return "failure"
    return "refused" if status >= 400 else "response"


def _write(
    request: Request, response: Response | None, error: BaseException | None, duration_ns: int, read: str | None
) -> None:
    """Record response start or the error that prevented it. A missing line leaves a gap in coverage."""
    occurred_at = datetime.now(UTC).isoformat()
    path = request.scope["path"]
    method = request.method if request.method in _METHODS else "OTHER"
    probe = method == "GET" and path == "/health"
    # For other requests use only a declared route, including catch-alls for writes and console assets.
    route = read or getattr(request.scope.get("route"), "path", "/{other}")
    status = response.status_code if response is not None else None
    operation = problem.current.get()
    observation = operation.id.hex if operation else uuid4().hex
    if probe and response is not None:
        # A public GET is no proof the planner made it. Let the planner keep the ID it actually received.
        response.headers[PROBE_HEADER] = observation
        response.headers["Cache-Control"] = "no-store"
    trace, span = _correlation(request)
    revision = environment.K_REVISION()
    record = {
        # Cloud Logging views can filter labels, but cannot restrict access by JSON payload.
        "logging.googleapis.com/labels": {"mh_measurement": "edge_request"},
        "event": "edge_request",
        "measurement_version": 1,
        "source_id": _SOURCE,
        "source_sequence": next(_SEQUENCE),
        "observation_id": observation,
        "request_id": trace,
        "span_id": span,
        "revision": revision if _CLOUD_NAME.fullmatch(revision) else None,
        "occurred_at": occurred_at,
        "method": method,
        "route": route,
        "overflow": route == slow.OTHER,
        "probe": probe,
        "status": status,
        "duration_ns": duration_ns,
        "outcome": "timeout" if getattr(request.state, "upstream_timeout", False) else _outcome(status, error),
    }
    # Cloud Run can stop the event sender before it flushes. Include only log signatures.
    if operation and operation.edge_errors:
        record["errors"] = sorted(operation.edge_errors)
    project = environment.MH_PROJECT()
    if trace and _CLOUD_NAME.fullmatch(project):
        record["logging.googleapis.com/trace"] = f"projects/{project}/traces/{trace}"
    sys.stdout.write(json.dumps(record, separators=(",", ":")) + "\n")
    sys.stdout.flush()


async def measure(
    request: Request, call_next: Callable[[Request], Awaitable[Response]], warnings: slow.SlowReads
) -> Response:
    """Use the same response start for the record and the existing slow-read warning.

    Starlette's call_next returns at http.response.start, before it reads the body. A later stream
    error cannot turn that start into a second read.
    """
    started = monotonic_ns()
    response = None
    error = None
    try:
        response = await call_next(request)
    except (Exception, asyncio.CancelledError) as exc:
        error = exc
        raise
    finally:
        duration_ns = monotonic_ns() - started
        path = request.scope["path"]
        read = read_routes.route_of(path) if request.method == "GET" and path.startswith("/v1/") else None
        try:
            _write(request, response, error, duration_ns, read)
        except Exception:  # A broken stdout must neither break the request nor hide its original error.
            pass
    assert response is not None  # A failed call_next has already raised.
    if read:
        warnings.saw(read, duration_ns / 1_000_000_000, response.status_code)
    return response
