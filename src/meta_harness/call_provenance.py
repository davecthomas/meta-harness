"""Which model call gave an answer, in the one form Muxxy keeps it: the HTTP Gateway's id for the request, and the
model that answered with its exact version.

It never holds a prompt, an answer, an error message or a name of a goal, a task or a user. Each text must read as an
identifier, and one that does not becomes "". So whatever a sandbox sends in these fields, none of it is prose.
"""

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from typing import Any

_IDENTIFIER = re.compile(r"[A-Za-z0-9._:/@-]{1,200}")
# The event of a model call holds these fields itself. A review and a plan summary hold those of the call that made
# them under `call`.
MODEL_CALL = "model_call"
MADE_BY_A_CALL = ("review_submitted", "plan_summarized")


def identifier(value: object) -> str:
    """The value when it reads as an identifier, else ""."""
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else ""


@dataclass(frozen=True)
class CallProvenance:
    """One model call. A text is "" when the gateway did not say it, or when it does not read as an identifier."""

    # The gateway's id for the request, which its cost log and its own log name too.
    request_id: str = ""
    provider: str = ""
    # The exact model the provider reported, such as claude-haiku-4-5-20251001.
    model_version: str = ""
    # engine:model that answered. "" for a call that failed.
    served_by: str = ""
    # The provider's own id for the answer.
    response_id: str = ""
    fell_back: bool = False
    # The gateway gave a kept answer to the same request (its response cache), and asked no model.
    cache_hit: bool = False
    # When the call ended, as a UTC ISO time.
    at: str = ""

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            object.__setattr__(self, field.name, value is True if field.type is bool else identifier(value))


def of_gateway(body: Mapping[str, Any], request_id: str = "", at: datetime | None = None) -> CallProvenance:
    """The provenance of the call the gateway answered with this body, an answer or an error. request_id: the
    X-Request-Id header, for a body that names none. at: when the call ended, now when left out."""
    # An error's body can name the engine that failed. No model answered it.
    served = [] if "error" in body else [body.get("engine"), body.get("model")]
    return CallProvenance(
        request_id=body.get("request_id") or request_id,
        provider=body.get("provider") or "",
        model_version=body.get("provider_reported_model") or "",
        served_by=":".join(str(part) for part in served if part),
        response_id=body.get("provider_response_id") or "",
        fell_back=body.get("served_by_fallback") is True,
        cache_hit=body.get("cache_hit") is True,
        at=(at or datetime.now(UTC)).astimezone(UTC).isoformat().replace("+00:00", "Z"),
    )


def read(stored: object) -> CallProvenance | None:
    """The provenance a stored dict holds, each value checked again. None when it holds none, as an event from before
    these fields does."""
    if not isinstance(stored, Mapping):
        return None
    found = {field.name: stored[field.name] for field in fields(CallProvenance) if field.name in stored}
    return CallProvenance(**found) if found else None


def shown(stored: object) -> dict[str, Any] | None:
    """What an API serves of a stored call, under `provenance`: always the call that made the thing it is served on.
    None when there is no call, or it names neither a version, a model nor a request. The provider's own ID for the
    answer stays inside Muxxy."""
    call = read(stored)
    model = call.served_by.partition(":")[2] if call else ""
    if call is None or not (call.model_version or model or call.request_id):
        return None
    return {
        "model_version": call.model_version,
        "model": model,
        "provider": call.provider,
        "at": call.at,
        "request_id": call.request_id,
        "fell_back": call.fell_back,
    }


def served(event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """An event's payload as the event service sends it, to a page or another service: without the provider's own ID
    for the answer, which its row keeps."""
    if event_type == MODEL_CALL:
        return {key: value for key, value in data.items() if key != "response_id"}
    if event_type in MADE_BY_A_CALL and isinstance(data.get("call"), Mapping):
        return {**data, "call": {key: value for key, value in data["call"].items() if key != "response_id"}}
    return data


def _sent(stored: object) -> dict[str, Any]:
    """The provenance a sandbox sent, each value checked. A field it left out stays out, so a record never says of a
    call what nobody said of it."""
    if not isinstance(stored, Mapping) or (found := read(stored)) is None:
        return {}
    return {name: value for name, value in asdict(found).items() if name in stored}


def checked(event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """A run's event with its provenance checked, for the control plane to store. A sandbox sent it, so it can hold
    anything. The rest of the event is kept as it came."""
    if event_type == MODEL_CALL:
        return {**data, **_sent(data)}
    if event_type in MADE_BY_A_CALL and "call" in data:
        call = _sent(data["call"])
        return {**{k: v for k, v in data.items() if k != "call"}, **({"call": call} if call else {})}
    return data
