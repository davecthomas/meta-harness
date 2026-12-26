"""Classifier choices for consoles opened before the shared catalog shipped."""

from typing import Any

from ai_api_unified.routing.router_config import STR_ROUTER_CLASSIFIER_NONE

from meta_harness.config import catalog


def classifier_engines() -> list[dict[str, Any]]:
    """Every engine the router's classifier can name, by name, each with its models."""
    kept = catalog.current()
    choices: dict[str, list[str]] = {}
    if kept:
        choices = {e.engine: [] for e in kept.engines if catalog.configured(e.provider)}
        for model in kept.models.values():
            if model.model and "classification" in model.kinds and model.available:
                choices[model.engine].append(model.model)
    listed = [{"engine": engine, "models": sorted(models)} for engine, models in sorted(choices.items())]
    return listed + [{"engine": STR_ROUTER_CLASSIFIER_NONE, "models": []}]
