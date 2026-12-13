"""Whether a person can talk with Muxxy: the job's model, and the key it runs on."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import said, user_keys, work
from meta_harness.config import ai_models
from meta_harness.planner import talk_api

MODEL = {"engine": "openai-realtime", "model": "gpt-talk"}


@pytest.fixture
def served(monkeypatch):
    """The route, with the model the deployment's file names for the job."""

    def make(filed: dict) -> TestClient:
        monkeypatch.setattr(talk_api, "_filed", lambda: filed)
        app = FastAPI()
        said.install_scrubber(app)
        talk_api.register(app, lambda: "dave@example.test", tasks=None)
        return TestClient(app)

    yield make
    user_keys.install(None)


def _as(client: TestClient, user: str = "dave@example.test") -> dict:
    with work.current().paid_by(user).run():
        return client.get("/v1/me/talk").json()


def test_the_shipped_file_names_the_model():
    assert talk_api.model(), "config/planner.json names the model a conversation runs on"


def test_with_no_model_chosen_nobody_can_talk(served):
    for filed in ({}, {"engine": "none", "model": ""}, {"engine": "openai-realtime", "model": ""}):
        assert served(filed).get("/v1/me/talk").json() == {"enabled": False, "chosen": False, "providers": []}


def test_a_person_with_the_models_key_can_talk_and_one_without_is_told_which_key(served):
    user_keys.install(lambda email: "profile", providers=lambda email: ["anthropic", "openai"])
    assert _as(served(MODEL)) == {
        "enabled": True,
        "chosen": True,
        "providers": [{"provider": "openai", "name": "OpenAI", "set": True}],
    }
    user_keys.install(lambda email: "profile", providers=lambda email: ["anthropic"])
    assert _as(served(MODEL)) == {
        "enabled": False,
        "chosen": True,
        "providers": [{"provider": "openai", "name": "OpenAI", "set": False}],
    }


def test_a_person_with_no_key_cannot_talk_and_one_the_deployment_pays_for_can(served):
    def no_keys(email: str) -> list[str]:
        raise user_keys.NoKeys(f"{email} has set no model key")

    user_keys.install(lambda email: None, providers=no_keys)
    assert _as(served(MODEL))["enabled"] is False
    # An admin with no key of their own: the deployment's keys pay for their work.
    user_keys.install(lambda email: None, providers=lambda email: None)
    assert _as(served(MODEL))["enabled"] is True
    # Users' own keys are off: every call runs on the deployment's.
    user_keys.install(None)
    assert _as(served(MODEL))["enabled"] is True


def test_the_jobs_model_is_the_one_the_ai_models_configuration_names(served, monkeypatch):
    served(MODEL)
    assert talk_api.model() == "openai-realtime:gpt-talk"
    # Where services read configuration from the database, the job's own model, and none turns talking off.
    monkeypatch.setattr(ai_models, "call_models", lambda job: ["openai-realtime:gpt-other"])
    assert talk_api.model() == "openai-realtime:gpt-other"
    monkeypatch.setattr(ai_models, "call_models", lambda job: [])
    assert talk_api.model() == "" and served(MODEL).get("/v1/me/talk").json()["chosen"] is False
