"""Whether a person can talk with Muxxy (docs/technical-design.md, "Talk with Muxxy").

A conversation runs on one model, the Talk with Muxxy job's (config/ai_models.py), under the person's own model
profile, so their key pays for it, as it does for every model call of theirs (meta_harness.ai.converse).
`GET /v1/me/talk` says whether the caller can talk now and which provider's key turns it on when they cannot,
as `GET /v1/me/speech` does for the field microphones. No model and no provider is named here: the job names
the model, and the model's engine says whose key it runs on.
"""

from collections.abc import Callable
from functools import cache
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import ai, user_keys
from meta_harness.config import ai_models
from meta_harness.run_service import routing


@cache
def _filed() -> dict[str, Any]:
    return ai_models.planner_file().get(ai.TALK) or {}


def model() -> str:
    """The model a conversation runs on, <engine>:<model>: the job's where services read configuration from
    the database, else config/planner.json's. "" when none is chosen, which turns talking off."""
    chosen = ai_models.with_model(ai.TALK, _filed())
    engine, name = str(chosen.get("engine") or ""), str(chosen.get("model") or "")
    return f"{engine}:{name}" if name and engine != "none" else ""


def standing() -> dict[str, Any]:
    """Whether the caller can talk with Muxxy: {enabled, chosen, providers}. chosen: the job has a model.
    providers: the provider whose key that model runs on, and whether the caller's work has a key for it."""
    chosen = model()
    if not chosen:
        return {"enabled": False, "chosen": False, "providers": []}
    provider = routing.provider_of(chosen.partition(":")[0])
    can = user_keys.can_pay(provider)
    named = [{"provider": provider, "name": user_keys.NAMES.get(provider, provider), "set": can}] if provider else []
    return {"enabled": can, "chosen": True, "providers": named}


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the route that says whether the caller can talk with Muxxy."""

    @app.get("/v1/me/talk")
    async def my_talk(who: str = Depends(operator)) -> dict:
        """Whether the caller can talk with Muxxy, and the provider whose key turns that on."""
        return standing()
