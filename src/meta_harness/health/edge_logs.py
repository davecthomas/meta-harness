"""Read the two restricted Cloud Logging views. Never keep a request URL, header or unrecognized route."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from meta_harness import console_links, environment, errors, remote, retrying
from meta_harness.edge import logs, measurements, read_routes, slow

ALLOWANCE = timedelta(minutes=5)
RECONCILE = timedelta(hours=1) + ALLOWANCE
WEEK = timedelta(days=7)
_HEX = re.compile("[0-9a-f]{32}")
_CLOUD = re.compile("[a-z0-9-]{1,63}")
_ROUTES = frozenset(read_routes.READS[: slow.MOST_PAGES])
_AUDIT_ONLY = re.compile(
    r'NOT\s+LOG_ID\("(?:cloud|external)audit\.googleapis\.com/(?:activity|system_event|access_transparency)"\)',
    re.I,
)


class Excluded(errors.OutsideError):
    """A later read cannot restore entries the sink discarded."""


class _Receipt:
    """Keep only the final try's observation ID, even if the first answer was a 503."""

    observation: str | None = None

    def headers(self) -> dict[str, str]:
        return {}

    def ended(self, sent: dict[str, str], answer: Any, headers: dict[str, str]) -> None:
        self.observation = headers.get(measurements.PROBE_HEADER.lower())


async def probe() -> str | None:
    """Only a successful call through the console's public address can prove we saw our own request."""
    origin = console_links.address()
    if not origin:
        return None
    receipt = _Receipt()
    try:
        async with remote.connect("google cloud", each_try=receipt, timeout=10) as edge:
            status, answer = await edge.answered("GET", f"{origin}/health")
    except (remote.Unreachable, remote.Refused):
        return None
    if status == 200 and answer == {"status": "ok"} and _HEX.fullmatch(receipt.observation or ""):
        return receipt.observation
    return None


def _require(condition: object) -> None:
    if not condition:
        raise errors.OutsideError("Cloud Logging did not provide a complete edge record.")


def _time(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    _require(at.utcoffset() is not None)
    return at.astimezone(UTC)


def _record(entry: dict[str, Any], measured: bool, now: datetime) -> dict[str, Any] | None:
    """Keep only known fields. Trace sampling is unrelated to dropping log entries."""
    labels = entry["resource"]["labels"]
    revision = labels["revision_name"]
    _require(labels["service_name"] == "mh-edge" and _CLOUD.fullmatch(revision))
    if measured:
        data = entry["jsonPayload"]
        _require(data["revision"] == revision and data["event"] == "edge_request")
        _require(type(data["measurement_version"]) is int and data["measurement_version"] == 1)
        identity, trace, span = data["observation_id"], data["request_id"], data["span_id"]
        _require(_HEX.fullmatch(identity) and _HEX.fullmatch(data["source_id"]))
        _require(type(data["source_sequence"]) is int and data["source_sequence"] > 0)
        _require(type(data["duration_ns"]) is int and 0 <= data["duration_ns"] < 2**63)
        at, method, status = _time(data["occurred_at"]), data["method"], data["status"]
        outcome = data["outcome"]
        _require(outcome in {"response", "refused", "timeout", "failure", "exception", "cancelled"})
        route = data["route"]
        _require(isinstance(route, str) and route.startswith("/") and "?" not in route)
        _require(data["probe"] is (method == "GET" and route == "/health"))
        _require(data["overflow"] is (route == slow.OTHER))
        if method != "GET" or not route.startswith("/v1/"):
            route = None
        else:
            _require(route in _ROUTES or route == slow.OTHER)
        facts = {
            "route": route,
            "probe": data["probe"],
            "outcome": outcome,
            "duration_ns": data["duration_ns"],
            "source": data["source_id"],
            "sequence": data["source_sequence"],
            "version": data["measurement_version"],
        }
    else:
        request = entry["httpRequest"]
        method, status = request["requestMethod"], request["status"]
        if status == 101:  # A WebSocket upgrade never enters the HTTP middleware.
            return None
        identity = entry["insertId"]
        _require(re.fullmatch("[a-zA-Z0-9_.-]{1,128}", identity))
        trace = entry["trace"].rsplit("/", 1)[-1]
        span = entry.get("spanId")
        at = _time(entry["timestamp"])  # Cloud Run timestamps the start, even for a stream.
        facts = {"probe": method == "GET" and urlsplit(request.get("requestUrl", "")).path == "/health"}
    _require(_HEX.fullmatch(trace) and int(trace, 16))
    _require(span is None or (re.fullmatch("[0-9a-f]{16}", span) and int(span, 16)))
    _require(isinstance(method, str) and method and at <= now)
    _require((status is None and measured) or (type(status) is int and 100 <= status < 600))
    return {
        "measured": measured,
        "identity": identity,
        "revision": revision,
        "trace": trace,
        "occurred_at": at.isoformat(),
        "facts": {
            **facts,
            "span": span,
            "method": method if method in measurements._METHODS else "OTHER",
            "status": status,
        },
    }


def _complete(sink: dict[str, Any], bucket: str) -> bool:
    """A probe cannot detect a sink that silently samples traffic. Accept only the default audit exclusions."""
    return (
        sink.get("destination") == f"logging.googleapis.com/{bucket}"
        and not sink.get("disabled")
        and all(item.get("disabled") is True for item in sink.get("exclusions", []))
        and all(_AUDIT_ONLY.fullmatch(term.strip()) for term in re.split(r"\s+AND\s+", sink.get("filter", "")) if term)
    )


async def records(started: datetime, checked: datetime, now: datetime) -> list[dict[str, Any]]:
    """Read all pages, including empty ones. Re-read by start time at settlement and by receipt for late records."""
    project = environment.MH_PROJECT().strip()
    _require(_CLOUD.fullmatch(project))
    bucket = f"projects/{project}/locations/global/buckets/_Default"
    since = max(started, now - WEEK)
    overlap = checked - ALLOWANCE
    start, end = since.isoformat(), now.isoformat()
    received = overlap.isoformat()
    settle_from, settle_to = (overlap - RECONCILE).isoformat(), (now - RECONCILE).isoformat()
    query = (
        'resource.type="cloud_run_revision" AND resource.labels.service_name="mh-edge" '
        f'AND timestamp>="{start}" AND timestamp<"{end}" '
        f'AND (timestamp>="{received}" OR receiveTimestamp>="{received}" '
        f'OR (timestamp>="{settle_from}" AND timestamp<"{settle_to}"))'
    )
    found = []
    async with remote.connect("google cloud", repeat=retrying.always) as cloud:
        token = await cloud.get(logs.METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
        _require(isinstance(token, dict) and re.fullmatch(r"[!-~]+", token.get("access_token", "")))
        auth = remote.bearer(token["access_token"])
        sink = await cloud.get(f"https://logging.googleapis.com/v2/projects/{project}/sinks/_Default", headers=auth)
        if not _complete(sink, bucket):
            raise Excluded("Cloud Logging may have left out edge requests.")
        for view, measured in (("mh-edge-measurements", True), ("mh-edge-requests", False)):
            body: dict[str, Any] = {
                "resourceNames": [f"{bucket}/views/{view}"],
                "filter": query,
                "pageSize": logs.PAGE_SIZE,
                "orderBy": "timestamp asc",
            }
            seen: set[str] = set()
            while True:
                page = await cloud.post(logs.ENTRIES_LIST, json=body, headers=auth)
                _require(isinstance(page, dict) and isinstance(page.get("entries", []), list))
                for entry in page.get("entries", []):
                    try:
                        row = _record(entry, measured, now)
                    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                        # A parse error can contain raw input. Do not copy it into the pass's error log.
                        raise errors.OutsideError("Cloud Logging sent an invalid edge record.") from None
                    if row:
                        found.append(row)
                token = page.get("nextPageToken", "")
                _require(isinstance(token, str) and token not in seen)
                if not token:
                    break
                seen.add(token)
                body["pageToken"] = token
    return found
