"""A user's own model provider keys (docs/specs/multi-user.md): set, see and remove them. Never a key back."""

import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import user_keys
from meta_harness.planner import user_keys_api
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db
KEY = "sk-ant-" + "a1B2" * 10 + "WXYZ"


def _as(user: str) -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


class Gateway:
    """The HTTP Gateway's profile route: records each profile registered, and can be told to refuse."""

    def __init__(self) -> None:
        self.profiles: dict[str, dict] = {}
        self.refuse: str | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer gateway-key"
        if self.refuse:
            return httpx.Response(424, json={"error": self.refuse})
        self.profiles[request.url.path.rsplit("/", 1)[1]] = json.loads(request.content)
        return httpx.Response(200, json={"content_hash": "abc123"})


@pytest.fixture
def keys(tmp_path, monkeypatch):
    """The planner with users' keys kept as files, and a gateway that records the profiles it is sent."""
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gateway-key")
    gateway, events = Gateway(), Events()
    app = create_app(
        events,
        FakeTracker(),
        FakeTasks(),
        operator_keys={},
        service_keys={"svc": "console"},
        sweep_seconds=0,
        titler=_no_title,
        gateway_transport=httpx.MockTransport(gateway),
    )
    with TestClient(app) as client:
        yield client, gateway, events, tmp_path


def test_a_key_id_is_the_users_own_and_holds_none_of_their_address():
    ana, bo = "Ana@Example.com", "bo@example.com"
    assert user_keys.credential_ref(ana, "anthropic") == user_keys.credential_ref("ana@example.com", "anthropic")
    assert user_keys.credential_ref(ana, "anthropic") != user_keys.credential_ref(bo, "anthropic")
    ref = user_keys.credential_ref(ana, "openai")
    assert ref.endswith("-openai") and "ana" not in ref and "@" not in ref
    with pytest.raises(user_keys.KeyError_):
        user_keys.credential_ref(ana, "mistral")


def test_a_user_sets_a_key_and_reads_back_only_that_it_is_set(keys):
    client, gateway, events, store = keys
    ana = _user("ana")

    before = client.get("/v1/me/keys", headers=_as(ana)).json()
    assert before["enabled"] is True and [k["set"] for k in before["keys"]] == [False, False, False]

    saved = client.put("/v1/me/keys/anthropic", json={"key": f"  {KEY}\n"}, headers=_as(ana))

    assert saved.status_code == 200, saved.text
    mine = {k["provider"]: k for k in saved.json()["keys"]}
    assert mine["anthropic"]["set"] is True and mine["anthropic"]["hint"] == "WXYZ" and not mine["openai"]["set"]
    assert KEY not in saved.text, "the key is never sent back"
    ref = user_keys.credential_ref(ana, "anthropic")
    assert (store / "meta-harness" / ref).read_text() == KEY, "stored trimmed, where the gateway reads it"
    assert gateway.profiles[user_keys.user_id(ana)] == {"providers": {"anthropic": {"credential_ref": ref}}}
    assert ("user_key_set", {"provider": "anthropic"}) in events.events
    assert KEY not in json.dumps(events.events), "nor is it in an event"


def test_one_users_keys_are_not_anothers(keys):
    client, gateway, _, _ = keys
    ana, bo = _user("ana"), _user("bo")
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))

    theirs = client.get("/v1/me/keys", headers=_as(bo)).json()

    assert [k["set"] for k in theirs["keys"]] == [False, False, False]
    assert user_keys.user_id(bo) not in gateway.profiles


def test_removing_a_key_takes_it_out_of_the_store_and_the_profile(keys):
    client, gateway, events, store = keys
    ana = _user("ana")
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))

    gone = client.delete("/v1/me/keys/anthropic", headers=_as(ana))

    assert gone.status_code == 200 and not {k["provider"]: k for k in gone.json()["keys"]}["anthropic"]["set"]
    assert not (store / "meta-harness" / user_keys.credential_ref(ana, "anthropic")).exists()
    assert list(gateway.profiles[user_keys.user_id(ana)]["providers"]) == ["openai"]
    assert ("user_key_removed", {"provider": "anthropic"}) in events.events
    assert client.delete("/v1/me/keys/anthropic", headers=_as(ana)).status_code == 200, "already removed"


def test_a_bad_key_an_unknown_provider_and_a_gateway_that_refuses_each_say_what_to_do(keys):
    client, gateway, _, _ = keys
    ana = _user("ana")

    short = client.put("/v1/me/keys/anthropic", json={"key": "sk with spaces"}, headers=_as(ana))
    assert short.status_code == 422 and "paste the whole key" in short.json()["detail"]
    unknown = client.put("/v1/me/keys/mistral", json={"key": KEY}, headers=_as(ana))
    assert unknown.status_code == 404 and "Use one of anthropic, openai, google" in unknown.json()["detail"]

    gateway.refuse = "credential_rejected"
    refused = client.put("/v1/me/keys/google", json={"key": KEY}, headers=_as(ana))
    assert refused.status_code == 502
    assert "the key is saved" in refused.json()["detail"] and "credential_rejected" in refused.json()["detail"]


def test_with_users_keys_off_nothing_is_stored_and_the_refusal_names_the_setting(tmp_path, monkeypatch):
    monkeypatch.delenv(user_keys.SETTING, raising=False)
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        ana = _user("ana")
        assert client.get("/v1/me/keys", headers=_as(ana)).json()["enabled"] is False
        refused = client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
        assert refused.status_code == 409 and user_keys.SETTING in refused.json()["detail"]


def test_a_setting_that_is_none_of_its_values_stops_the_service(monkeypatch):
    monkeypatch.setenv(user_keys.SETTING, "yes")
    with pytest.raises(RuntimeError, match="Set it to off, gcp:<project> or file:<directory>"):
        user_keys.backend()


def test_a_key_goes_to_secret_manager_as_a_secret_named_for_the_gateway_to_read(monkeypatch):
    monkeypatch.setenv(user_keys.SETTING, "gcp:my-project")
    asked: list[tuple[str, str, dict]] = []

    def cloud(request: httpx.Request) -> httpx.Response:
        if "metadata.google.internal" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok"})
        asked.append((request.method, str(request.url), json.loads(request.content or b"{}")))
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(409 if request.url.path.endswith("/secrets") else 200, json={})

    ref = user_keys.store("ana@example.com", "anthropic", KEY, httpx.MockTransport(cloud))

    name = f"aiapi-meta-harness--{ref}"
    assert asked[0][:2] == (
        "POST",
        f"https://secretmanager.googleapis.com/v1/projects/my-project/secrets?secretId={name}",
    )
    assert asked[1][1] == f"https://secretmanager.googleapis.com/v1/projects/my-project/secrets/{name}:addVersion"
    import base64

    assert base64.b64decode(asked[1][2]["payload"]["data"]).decode() == KEY


def test_profile_registration_is_skipped_for_a_user_with_no_key(keys):
    import asyncio

    _, gateway, _, _ = keys
    assert asyncio.run(user_keys_api.register(_user("nobody"), httpx.MockTransport(gateway))) is None
    assert gateway.profiles == {}
