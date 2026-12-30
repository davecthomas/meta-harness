"""Other harnesses compares costs using the installed library. Jobs use the gateway's catalog instead.

The registry catalogs models by provider. A harness candidate names an
engine, so each provider maps to the engine a harness reaches it through:
OpenAI's through `openai-responses`, since every harness turn sends tools
with a reasoning level (meta_harness.run_service.routing.REPLACED_ENGINES).
Only completions models with token prices are offered: the gateway refuses
a run grant on a model it cannot price.

Keep the earlier list shapes for consoles open during a deploy.
"""

from functools import cache
from typing import Any

from ai_api_unified.pricing.pricing_registry import DICT_MODEL_INFO

from meta_harness.config import catalog as gateway

# The engine a harness candidate uses for each registry provider.
ENGINE_FOR_PROVIDER = {"anthropic": "claude", "openai": "openai-responses", "google": "google-gemini"}


def _row(engine: str, model: str, info: Any) -> dict[str, Any]:
    """One priced model as a catalog lists it: `<engine>:<model>`, its lifecycle status and its token prices."""
    rates = info.pricing.token_rates
    row = {
        "name": f"{engine}:{model}",
        "engine": engine,
        "model": model,
        "status": info.status.value,
        "input_per_1m": str(rates.input_per_1m),
    }
    if rates.output_per_1m is not None:
        row["output_per_1m"] = str(rates.output_per_1m)
    return row


def _by_name(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(found, key=lambda m: (m["engine"], m["model"]))


@cache
def _speech() -> dict[tuple[str, str], str]:
    """The HTTP Gateway's speech-to-speech engine for each model that takes and gives speech, by the registry's
    provider and model. The list is the library's own: the registry prices such a model by the token, as it
    prices a completions model, so its prices cannot tell the two apart. Only providers a user can hold a key
    for are here (user_keys.PROVIDERS), since a conversation runs on the person's own key."""
    from ai_api_unified.speech_to_speech.ai_openai_speech_to_speech import AIOpenAIRealtimeSpeechToSpeech as OpenAI

    return {("openai", model): OpenAI.PROVIDER_ENGINE_TOKEN for model in OpenAI.SUPPORTED_SPEECH_TO_SPEECH_MODELS}


@cache
def _video() -> frozenset[tuple[str, str]]:
    """Each model that makes video, by the registry's provider and model, for the providers a harness reaches.
    The list is the library's own: the registry prices some of them by the token, as it prices a completions
    model, so its prices cannot tell the two apart."""
    from ai_api_unified.videos.ai_google_gemini_videos import AIGoogleGeminiVideos as Google
    from ai_api_unified.videos.ai_openai_videos import AIOpenAIVideos as OpenAI

    google = {("google", model) for model in Google.SUPPORTED_VIDEO_MODELS}
    return frozenset(google | {("openai", model) for model in OpenAI.SUPPORTED_VIDEO_MODELS})


def embedding_catalog() -> list[dict[str, Any]]:
    """Keep the picker working for consoles opened before the shared catalog shipped."""
    kept = gateway.current()
    if not kept:
        return []
    return _by_name([m.served() for m in kept.models.values() if "embedding" in m.kinds and m.available])


def catalog() -> list[dict[str, Any]]:
    """Every priced completions model, as `<engine>:<model>` with its lifecycle status, by engine then name."""
    found = []
    for (provider, model), info in DICT_MODEL_INFO.items():
        engine = ENGINE_FOR_PROVIDER.get(provider)
        rates = info.pricing.token_rates if info.pricing is not None else None
        # No output price: an embedding or image model. A "decisions/" model is a classifier. A model that
        # takes and gives speech, or makes video, answers no completions call, so no run can use it.
        if not engine or rates is None or rates.output_per_1m is None or "/" in model:
            continue
        if (provider, model) in _speech() or (provider, model) in _video():
            continue
        found.append(_row(engine, model, info))
    return _by_name(found)
