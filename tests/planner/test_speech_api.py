"""The microphone's routes: which keys turn speech on, and a recording written by the gateway."""

import base64
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import said, user_keys
from meta_harness.planner import speech_api
from meta_harness import work


class Gateway(httpx.AsyncBaseTransport):
    """The gateway's speech routes: the caller's profile holds a key for `available`."""

    def __init__(self, available: list[str], status: int = 200) -> None:
        self.available, self.status = available, status
        self.heard: list[dict] = []
        self.profiles: list[str | None] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer k"
        self.profiles.append(request.headers.get(user_keys.PROFILE_HEADER))
        if request.url.path == speech_api.ENGINES_PATH:
            return httpx.Response(200, json={"engines": ["openai", "google"], "available": self.available})
        assert request.url.path == speech_api.HEARD_PATH
        self.heard.append(json.loads(request.content))
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "every engine failed: openai: rejected key"})
        return httpx.Response(200, json={"text": " Fix the login page. ", "engine": "google", "attempts": []})


@pytest.fixture
def served(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")

    def make(gateway: Gateway) -> TestClient:
        app = FastAPI()
        said.install_scrubber(app)
        speech_api.register(app, lambda: "dave@example.test", gateway)
        return TestClient(app)

    yield make
    user_keys.install(None)


def test_the_providers_with_speech_are_listed_with_the_callers_keys(served):
    found = served(Gateway(["google"])).get("/v1/me/speech").json()
    assert found == {
        "enabled": True,
        "providers": [
            {"provider": "openai", "name": "OpenAI", "set": False},
            {"provider": "google", "name": "Google", "set": True},
        ],
        "max_seconds": 120,
    }
    none = served(Gateway([])).get("/v1/me/speech").json()
    assert not none["enabled"] and [p["set"] for p in none["providers"]] == [False, False]


def test_a_caller_with_no_model_key_still_reads_which_keys_turn_it_on(served, monkeypatch):
    def no_keys(email: str) -> str | None:
        raise user_keys.NoKeys(f"{email} has set no model key")

    monkeypatch.setenv("MH_USER_KEYS", "file:/tmp/none")
    user_keys.install(no_keys)
    gateway = Gateway(["openai", "google"])
    with work.current().paid_by("dave@example.test").run():
        found = served(gateway).get("/v1/me/speech").json()
    # The deployment's own keys are not the caller's: nothing is set for them.
    assert not found["enabled"] and [p["name"] for p in found["providers"]] == ["OpenAI", "Google"]
    assert all(not p["set"] for p in found["providers"]) and gateway.profiles == [None]


def test_a_recording_is_sent_under_the_callers_profile_and_its_text_comes_back(served):
    user_keys.install(lambda email: "aiapi-profile-dave")
    gateway = Gateway(["google"])
    with work.current().paid_by("dave@example.test").run():
        answer = served(gateway).post(
            "/v1/me/speech", content=b"sound", headers={"Content-Type": "audio/webm;codecs=opus"}
        )
    assert answer.status_code == 200 and answer.json() == {"text": "Fix the login page."}
    [sent] = gateway.heard
    assert base64.b64decode(sent["audio_base64"]) == b"sound" and sent["mime_type"] == "audio/webm;codecs=opus"
    assert gateway.profiles == ["aiapi-profile-dave"]


def test_a_recording_that_cannot_be_used_or_written_says_what_to_do(served):
    client = served(Gateway(["openai"], status=502))
    failed = client.post("/v1/me/speech", content=b"sound", headers={"Content-Type": "audio/mp4"})
    assert failed.status_code == 502 and "no model could write what was said" in failed.json()["detail"]
    assert "rejected key" in failed.json()["detail"]

    empty = client.post("/v1/me/speech", content=b"", headers={"Content-Type": "audio/webm"})
    assert empty.status_code == 422 and "Record it again" in empty.json()["detail"]
    text = client.post("/v1/me/speech", content=b"{}", headers={"Content-Type": "application/json"})
    assert text.status_code == 422 and "audio Content-Type" in text.json()["detail"]
    long = client.post(
        "/v1/me/speech", content=b"x" * (speech_api.MAX_BYTES + 1), headers={"Content-Type": "audio/webm"}
    )
    assert long.status_code == 413 and "Record a shorter one" in long.json()["detail"]


def test_a_gateway_from_before_speech_offers_no_microphone(served):
    class Old(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"detail": "Not Found"})

    assert served(Old()).get("/v1/me/speech").json() == {"enabled": False, "providers": [], "max_seconds": 120}
