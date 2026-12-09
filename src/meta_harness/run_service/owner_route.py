"""Routes a task on its goal's owner's own keys, through the HTTP Gateway's classify-only `POST /v1/route`.

The router's classifiers (OpenAI Decisions, then Gemini Decisions, then Claude Haiku) are model calls, so they are billed
like any other: to the user whose goal the task is for. The worker holds no user's key, so it sends the
router document to the gateway with the owner's model profile, and the gateway runs the classifiers on that
profile's keys, TypeSafe's for Jev included (ai-api-unified-http 1.37.0, ai-api-unified 3.45.0). A
classifier whose provider the owner has no key for is left out; with no key for the first, every task goes
to the default tier.

The deployment's own work, and a user whose work the deployment's keys pay for, still route in the worker
(routing.router).
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from meta_harness import retrying, user_keys
from meta_harness import errors
from meta_harness import environment
from meta_harness import remote

ROUTE_SECONDS = 30.0
# How hard a route is tried: a task waits on it, and the activity's own retries follow.
POLICY = retrying.DEFAULT


class RouteError(errors.OutsideError, RuntimeError):
    """The gateway could not route the task. `retryable` is False when asking again gets the same answer."""

    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Routed:
    """The gateway's answer: the tier, how it was picked, and the tier's candidates as `engine:model`."""

    tier: str
    method: str
    confidence: float | None
    thinking: str | None
    candidates: list[tuple[str, str]]
    classifier: str | None
    classifier_usd: str
    config_id: str | None


def document(config: Any) -> dict[str, Any]:
    """A router config as the document the gateway reads: models.json's `router`, tier candidates as objects."""
    return config.model_dump(mode="json", exclude={"pruned_tiers"}, exclude_none=True)


def _usd(value: Any) -> str:
    try:
        return str(Decimal(str(value if value is not None else "0")))
    except InvalidOperation:
        return "0"


async def classify(
    router: dict[str, Any],
    prompt: str,
    profile_id: str,
    provider_options: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Routed:
    """Asks the gateway for the task's tier and the tier's candidates, with the owner's profile paying.

    Raises:
        RouteError: The gateway is not set, cannot be reached, or refused the request.
    """
    url = environment.GATEWAY_URL().rstrip("/")
    key = environment.GATEWAY_API_KEY()
    if not (url and key):
        raise RouteError("set GATEWAY_URL and GATEWAY_API_KEY in the worker's environment, then restart it", False)
    body: dict[str, Any] = {"router": router, "prompt": prompt}
    if provider_options:
        body["provider_options"] = provider_options
    headers = {**remote.bearer(key), user_keys.PROFILE_HEADER: profile_id}
    try:
        # A classification changes nothing, so asking again after a lost answer is harmless.
        async with remote.connect(
            "gateway", url, headers, transport=transport, timeout=ROUTE_SECONDS, policy=POLICY, repeat=retrying.always
        ) as gateway:
            found = await gateway.post("/v1/route", json=body)
    except remote.Unreachable as err:
        raise RouteError("the HTTP Gateway could not be reached to route the task", True) from err
    except remote.Refused as err:
        retryable = err.status >= 500 or err.status == 429
        told = err.detail
        if err.status == 404:
            told = "it has no /v1/route: deploy ai-api-unified-http 1.37.0 or later (deploy/vm/gateway.ref)"
        raise RouteError(f"the HTTP Gateway answered {err.status} to the route: {told}", retryable) from err
    found = found if isinstance(found, dict) else {}
    candidates = []
    for pair in found.get("candidates") or []:
        engine, _, model = str(pair).partition(":")
        candidates.append((engine, model))
    confidence = found.get("confidence")
    return Routed(
        tier=str(found.get("tier") or ""),
        method=str(found.get("method") or ""),
        confidence=float(confidence) if confidence is not None else None,
        thinking=found.get("thinking") or None,
        candidates=candidates,
        classifier=found.get("classifier") or None,
        classifier_usd=_usd(found.get("usd_cost")),
        config_id=found.get("config_id") or None,
    )
