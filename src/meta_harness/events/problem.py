"""The occurrence times and identity of a service_problem batch, shared by the writer and both readers."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from typing import Any
from uuid import UUID, uuid4

EVENT = "service_problem"
VERSION = 7
BATCH_RECORDS = 1000
INTERVAL = "service_problem_interval"
MAX_RECEIPTS = 1000
# Allow small clock differences between services without letting one bad clock stall the health cursor.
CLOCK_SKEW = timedelta(minutes=1)

_UTC = {"type": "string", "pattern": r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$"}
_NAMES = {"type": "array", "items": {"type": "string", "pattern": "^[tg]-[0-9a-f]{12}$"}, "uniqueItems": True}
_SOURCE = {"type": "string", "pattern": "^[a-z][a-z0-9_-]*(?: [a-z0-9_-]+)*$", "maxLength": 100}
_ID = "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_UUID = {"type": "string", "pattern": f"^{_ID}$", "maxLength": 36}
INTERVAL_FIELDS = {
    "source_id": _SOURCE,
    "process_id": _UUID,
    "since": _UTC,
    "through": _UTC,
    "observations": {"type": "array", "items": _UUID, "uniqueItems": True, "maxItems": MAX_RECEIPTS},
    "incomplete": {"type": "boolean"},
    "stopped": {"type": "boolean"},
}
PROPERTIES = {
    "service": _SOURCE,
    "source_id": _SOURCE,
    "observation_id": _UUID,
    "failure": {
        "type": "object",
        "properties": {
            "failure_id": _UUID,
            "scoped_key": {"type": "string", "pattern": f"^worker:{_ID}$", "maxLength": 43},
            "cause": {"type": "string", "minLength": 1, "maxLength": 200},
            "final_attempt": {"type": "integer", "minimum": 1, "maximum": 2147483647},
        },
        "required": ["failure_id", "scoped_key", "cause"],
        "additionalProperties": False,
    },
    "first_at": _UTC,
    "last_at": _UTC,
    "level": {"type": "string"},
    "signature": {"type": "string", "pattern": "^[0-9a-f]{24}$"},
    "template_signature": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
    "message": {"type": "string"},
    "count": {"type": "integer", "minimum": 1, "maximum": BATCH_RECORDS},
    "logger": {"type": "string"},
    "path": {"type": "string"},
    "line": {"type": "integer", "minimum": 0, "maximum": 2147483647},
    "mark": {"enum": ["setup", "work", "defect", "outside"]},
    "fix_at": {"type": "string"},
    "frames": {"type": "array", "items": {"type": "string"}},
    "named": _NAMES,
    "earlier_named": _NAMES,
    "last_named": _NAMES,
    "held_since": _UTC,
}
REQUIRED = [key for key in PROPERTIES if key not in {"mark", "fix_at", "frames", "held_since", "failure"}]


@dataclass
class Operation:
    """One service request or pass, not each retry, log line or reporter batch."""

    id: UUID = field(default_factory=uuid4)
    edge_errors: set[str] = field(default_factory=set)


current: ContextVar[Operation | None] = ContextVar("health_operation", default=None)


@contextmanager
def operation() -> Iterator[None]:
    """Keep one ID across retries and nested parts of a turn. Never trust a caller's ID."""
    if current.get() is not None:
        yield
        return
    token = current.set(Operation())
    try:
        yield
    finally:
        current.reset(token)


def _operation_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        found = UUID(value)
    except ValueError:
        return None
    return value if str(found) == value and found.version == 4 else None


def operations(event: dict[str, Any], times: tuple[datetime, datetime]) -> list[tuple[str, str | None]]:
    """Only credit operations when the whole list agrees with the validated batch count and times."""
    payload = event["payload"]
    first, last = times
    if failure := payload.get("failure"):
        return [(last.isoformat(), failure["failure_id"])]
    tags = event.get("tags")
    if not isinstance(tags, dict):
        return []
    if payload["count"] == 1:
        identity = _operation_id(tags.get("health_operation"))
        return [(last.isoformat(), identity)] if identity else []
    items = tags.get("health_operations")
    if not isinstance(items, list) or len(items) != payload["count"]:
        return []
    result = []
    for item in items:
        if not isinstance(item, list) or len(item) != 2:
            return []
        stamp, identity = item
        if not isinstance(stamp, str) or not stamp.endswith(("Z", "+00:00")):
            return []
        if identity is not None and not _operation_id(identity):
            return []
        try:
            at = datetime.fromisoformat(stamp)
        except ValueError:
            return []
        if at.tzinfo is None or not first <= at <= last:
            return []
        result.append((at.isoformat(), identity))
    stamps = [stamp for stamp, _ in result]
    return result if min(stamps) == first.isoformat() and max(stamps) == last.isoformat() else []


def source_id(service: str) -> str:
    """Use the same source for a service's log receipts and its scheduled delivery checks."""
    return {"run service": "worker", "task service": "tasks"}.get(service, service)


@cache
def _validator(name: str = EVENT, version: int = VERSION) -> Any:
    # A service that only writes events need not load jsonschema.
    import jsonschema

    from meta_harness.events import types

    return jsonschema.Draft202012Validator(types.by_key()[(name, version)].json_schema)


def valid_interval(payload: dict[str, Any], sent: datetime, source: str) -> bool:
    """A reporting interval can vouch for only its own process and time before its send."""
    if not _validator(INTERVAL, 1).is_valid(payload) or payload["source_id"] != source:
        return False
    try:
        return datetime.fromisoformat(payload["since"]) <= datetime.fromisoformat(payload["through"]) <= sent
    except (ValueError, TypeError):
        return False


def interval(payload: dict[str, Any], sent: datetime, source: str) -> tuple[datetime, datetime] | None:
    """The UTC interval a batch proves, or None if the fields disagree or the batch is malformed."""
    if not _validator().is_valid(payload) or type(payload["count"]) is not int:
        return None
    if source_id(payload["service"]) != payload["source_id"] or source != payload["source_id"]:
        return None
    if "failure" in payload:
        failure = payload["failure"]
        if (
            source != "worker"
            or payload["count"] != 1
            or failure["failure_id"] != payload["observation_id"]
            or type(failure.get("final_attempt", 1)) is not int
        ):
            return None
    try:
        first, last = datetime.fromisoformat(payload["first_at"]), datetime.fromisoformat(payload["last_at"])
        if not first <= last <= sent:
            return None
        if "held_since" in payload and datetime.fromisoformat(payload["held_since"]) != first:
            return None
    except (ValueError, TypeError):
        return None
    if payload["count"] == 1 and (first != last or payload["earlier_named"]):
        return None
    if set(payload["named"]) != set(payload["earlier_named"]) | set(payload["last_named"]):
        return None
    return first, last


def observed(event: dict[str, Any], sent: datetime) -> tuple[datetime, datetime] | None:
    """What the report proves happened. Older held batches say when they began, but not whether a final
    record triggered the send or the service just stopped. Keep their count at the one time they prove."""
    version = event.get("schema_version", 1)
    payload = event.get("payload")
    if not isinstance(payload, dict) or type(version) is not int or not 1 <= version <= VERSION:
        return None
    if version == VERSION:
        return interval(payload, sent, event.get("source", ""))
    if "held_since" not in payload:
        return sent, sent
    try:
        first = datetime.fromisoformat(payload["held_since"])
        return (first, first) if first <= sent else None
    except (ValueError, TypeError):
        return None
