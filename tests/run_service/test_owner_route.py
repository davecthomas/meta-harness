"""A task whose goal's owner pays with their own keys is routed on those keys, Jev's TypeSafe key included,
through the HTTP Gateway's POST /v1/route (owner_route.py). The worker's own router runs only for work the
deployment's keys pay for."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import retrying, user_keys
from meta_harness.run_service import activities, owner_route, routing
from meta_harness.run_service.shared import RouteRequest

ANSWER = {
    "tier": "standard",
    "method": "classifier",
    "confidence": 0.82,
    "classifier": "jev:jev-latest",
    "candidates": ["harness:pi-lean/claude:claude-sonnet-5-5"],
    "thinking": "medium",
    "usd_cost": "0.000015",
    "config_id": "cfg-1",
}


def _run(work):
    found = ActivityEnvironment().run(*work)
    return asyncio.run(found) if asyncio.iscoroutine(found) else found


class Config:
    tiers = [SimpleNamespace(name="standard"), SimpleNamespace(name="complex")]
    on_exhausted = "escalate"

    def model_dump(self, **_):
        return {"tiers": [{"name": "standard", "candidates": [{"engine": "harness", "model": "pi-lean/c:m"}]}]}


class LocalRouter:
    """The worker's own router: it must not be asked when the owner pays."""

    config = Config()
    asked = 0

    async def aclassify_route(self, prompt, provider_options=None):
        LocalRouter.asked += 1
        raise AssertionError("the deployment's classifier ran for a user's task")


def test_a_users_task_is_routed_by_the_gateway_on_their_profile_and_never_on_the_deployments_keys(monkeypatch):
    asked = []

    async def who_pays(task_id):
        return {"owner": "ana@example.com", "profile_id": "u-abc", "models": None, "providers": ["anthropic"]}

    async def classify(router, prompt, profile_id, provider_options=None, transport=None):
        asked.append((router, prompt, profile_id, provider_options))
        return owner_route.Routed(
            tier="standard", method="classifier", confidence=0.82, thinking="medium",
            candidates=[("harness", "pi-lean/claude:claude-sonnet-5-5")], classifier="jev:jev-latest",
            classifier_usd="0.000015", config_id="cfg-1",
        )  # fmt: skip

    monkeypatch.setattr(activities, "_who_pays", who_pays)
    monkeypatch.setattr(routing, "router", lambda models=None: LocalRouter())
    monkeypatch.setattr(owner_route, "classify", classify)

    result = _run((activities.route, RouteRequest(task_id="t-1", prompt="Fix the typo", ceiling="complex")))

    assert LocalRouter.asked == 0
    [(router, prompt, profile_id, options)] = asked
    assert (prompt, profile_id, options) == ("Fix the typo", "u-abc", {"route_ceiling": "complex"})
    assert router == Config().model_dump(), "the owner's router document, their own models included"
    assert (result.tier, result.classifier, result.classifier_usd, result.thinking) == (
        "standard", "jev:jev-latest", "0.000015", "medium",
    )  # fmt: skip
    assert [c.label for c in result.candidates] == ["harness:pi-lean/claude:claude-sonnet-5-5"]
    assert result.tiers == ["standard", "complex"]


def test_a_routed_task_keeps_only_the_models_its_owner_has_a_key_for(monkeypatch):
    async def who_pays(task_id):
        return {"owner": "ana@example.com", "profile_id": "u-abc", "models": None, "providers": ["openai"]}

    async def classify(router, prompt, profile_id, provider_options=None, transport=None):
        return owner_route.Routed(
            tier="standard", method="classifier", confidence=0.82, thinking="medium",
            candidates=[
                ("harness", "pi-lean/claude:claude-sonnet-5-5"),
                ("harness", "pi-lean/openai-responses:gpt-6-sol"),
            ],
            classifier="jev:jev-latest", classifier_usd="0.000015", config_id="cfg-1",
        )  # fmt: skip

    monkeypatch.setattr(activities, "_who_pays", who_pays)
    monkeypatch.setattr(routing, "router", lambda models=None: LocalRouter())
    monkeypatch.setattr(owner_route, "classify", classify)

    result = _run((activities.route, RouteRequest(task_id="t-1", prompt="Fix the typo")))

    assert [c.label for c in result.candidates] == ["harness:pi-lean/openai-responses:gpt-6-sol"]


def _gateway(monkeypatch, status: int, body: dict | str, seen: list) -> httpx.MockTransport:
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gateway-key")

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        text = json.dumps(body) if isinstance(body, dict) else body
        return httpx.Response(status, text=text)

    return httpx.MockTransport(answer)


def test_the_gateway_is_asked_with_the_owners_profile_and_its_answer_read(monkeypatch):
    seen: list[httpx.Request] = []
    transport = _gateway(monkeypatch, 200, ANSWER, seen)
    document = {"tiers": []}

    routed = asyncio.run(owner_route.classify(document, "Fix it", "u-abc", None, transport=transport))

    [request] = seen
    assert (request.method, request.url.path) == ("POST", "/v1/route")
    assert request.headers[user_keys.PROFILE_HEADER] == "u-abc"
    assert json.loads(request.content) == {"router": document, "prompt": "Fix it"}
    assert routed.candidates == [("harness", "pi-lean/claude:claude-sonnet-5-5")]
    assert (routed.tier, routed.classifier, routed.classifier_usd, routed.confidence) == (
        "standard", "jev:jev-latest", "0.000015", 0.82,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("status", "retryable", "said"),
    [
        (400, False, "answered 400"),
        (404, False, "deploy ai-api-unified-http 1.37.0 or later"),
        (503, True, "answered 503"),
    ],
)
def test_a_refused_or_failed_route_says_whether_to_try_again(monkeypatch, status, retryable, said):
    transport = _gateway(monkeypatch, status, "no", [])
    monkeypatch.setattr(owner_route, "POLICY", retrying.Policy(attempts=1))

    with pytest.raises(owner_route.RouteError) as err:
        asyncio.run(owner_route.classify({}, "x", "u-abc", transport=transport))

    assert err.value.retryable is retryable and said in str(err.value)


def test_a_worker_with_no_gateway_set_says_what_to_set(monkeypatch):
    monkeypatch.delenv("GATEWAY_URL", raising=False)
    with pytest.raises(owner_route.RouteError, match="set GATEWAY_URL and GATEWAY_API_KEY"):
        asyncio.run(owner_route.classify({}, "x", "u-abc"))
