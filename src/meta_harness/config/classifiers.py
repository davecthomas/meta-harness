"""The router classifier's engines and their models, from ai-api-unified, for the tier form's classifier fields.

The engines are those ai-api-unified's provider registry lists for
classification, the engines AiRouteClassifier can build, and `none`, which
routes without a classifier. Each engine's models come from the library's
model registry, by the provider the engine reaches: a Decisions engine
(`openai-decisions`, `google-gemini-decisions`) takes its provider's Decisions
models, the structured-output engines the priced completions models of their
provider. An engine whose models the registry
cannot know, such as `openai-compatible`, whose server decides, lists none,
so its model is typed.
"""

from typing import Any

from ai_api_unified.ai_provider_registry import (
    AI_PROVIDER_CAPABILITY_CLASSIFICATION,
    DICT_TUPLE_AI_PROVIDER_REGISTRY,
)
from ai_api_unified.pricing.pricing_registry import DICT_MODEL_INFO
from ai_api_unified.routing.router_config import STR_ROUTER_CLASSIFIER_NONE

# Each Decisions engine: the registry provider it reaches, the start of its models' names there, and whether the
# console names a model without that start. OpenAI's are listed as "decisions/<model>"; Google's keep their names.
DECISIONS_ENGINES: dict[str, tuple[str, str, bool]] = {
    "openai-decisions": ("openai", "decisions/", True),
    "google-gemini-decisions": ("google", "gemini-decision-", False),
}
# The registry provider each structured-output engine reaches, and the text a model's name must hold there:
# `anthropic` is Anthropic's models on Bedrock.
PROVIDER_FOR_ENGINE: dict[str, tuple[str, str]] = {
    "openai": ("openai", ""),
    "openai-responses": ("openai", ""),
    "claude": ("anthropic", ""),
    "google-gemini": ("google", ""),
    "bedrock": ("bedrock", ""),
    "anthropic": ("bedrock", "anthropic."),
    # TypeSafe's Jev, a classifier made for routing: it prices input only, so its models have no output price.
    "jev": ("typesafe", ""),
}


def _decisions_model(provider: str, model: str) -> bool:
    """Whether a registry model is one a Decisions engine answers with, so no structured-output engine lists it."""
    return any(provider == want and model.startswith(start) for want, start, _ in DECISIONS_ENGINES.values())


def _models(engine: str) -> list[str]:
    """The models the registry names for one classifier engine, by name."""
    found = set()
    for (provider, model), info in DICT_MODEL_INFO.items():
        if engine in DECISIONS_ENGINES:
            want, start, strip = DECISIONS_ENGINES[engine]
            if provider == want and model.startswith(start):
                found.add(model.removeprefix(start) if strip else model)
            continue
        if engine not in PROVIDER_FOR_ENGINE or _decisions_model(provider, model):
            continue
        want, holds = PROVIDER_FOR_ENGINE[engine]
        rates = info.pricing.token_rates if info.pricing is not None else None
        # No output price: an embedding or image model, except Jev's, which answers a choice and is billed only
        # for what it reads.
        priced = rates is not None and (rates.output_per_1m is not None or engine == "jev")
        if provider != want or holds not in model or not priced or "/" in model:
            continue
        found.add(model)
    return sorted(found)


def classifier_engines() -> list[dict[str, Any]]:
    """Every engine the router's classifier can name, by name, each with its models."""
    engines = sorted(
        {
            spec.str_engine
            for (capability, _), spec in DICT_TUPLE_AI_PROVIDER_REGISTRY.items()
            if capability == AI_PROVIDER_CAPABILITY_CLASSIFICATION
        }
    )
    listed = [{"engine": engine, "models": _models(engine)} for engine in engines]
    return listed + [{"engine": STR_ROUTER_CLASSIFIER_NONE, "models": []}]
