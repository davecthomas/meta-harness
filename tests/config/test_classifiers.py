"""The router classifier's engines and models, as the tier form offers them."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import said as plain_words
from meta_harness.config import api as config_api

pytestmark = pytest.mark.usefixtures("model_catalog")


def _no_pool():
    raise AssertionError("listing the classifier engines reads no configuration")


def _client() -> TestClient:
    app = FastAPI()
    plain_words.install_scrubber(app)  # as every service does, so an error is text a person reads
    app.include_router(config_api.router(_no_pool, lambda: "op@example.com", events=None))
    return TestClient(app)


@pytest.mark.usefixtures("extra_model_providers")
def test_the_classifier_engines_are_the_gateways_each_with_its_models():
    response = _client().get("/v1/config/classifiers")
    assert response.status_code == 200
    engines = {e["engine"]: e["models"] for e in response.json()["engines"]}

    assert {"openai-decisions", "openai", "openai-responses", "claude", "google-gemini", "none"} <= set(engines)
    assert engines["openai-decisions"] and all("/" not in m for m in engines["openai-decisions"])
    assert engines["claude"] and all(m.startswith("claude-") for m in engines["claude"])
    assert engines["google-gemini"] and all(m.startswith("gemini-") for m in engines["google-gemini"])
    # In Gateway 3.3.0 this is an alias for the Bedrock engine, not a model-name prefix.
    assert engines["anthropic"] == engines["bedrock"] == ["deepseek.v3.2"]
    assert not any("embedding" in m for models in engines.values() for m in models)
    assert engines["none"] == [], "none turns the classifier off, so it has no model"
    assert engines["openai-compatible"] == [], "its server decides its models, so the model is typed"
    for models in engines.values():
        assert models == sorted(models)


def test_each_decisions_engine_lists_its_own_models_and_no_chat_engine_lists_them():
    engines = {e["engine"]: e["models"] for e in _client().get("/v1/config/classifiers").json()["engines"]}

    assert engines["google-gemini-decisions"] == ["gemini-decision-1"]
    assert "gemini-decision-1" not in engines["google-gemini"], "a Decisions model answers no chat request"
