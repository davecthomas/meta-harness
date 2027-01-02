"""A user's own model provider keys (docs/technical-design.md, "Users"): set, see and remove them. Never a key back."""

import contextvars
import json
import time
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import user_keys
from meta_harness.planner import user_keys_api
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from meta_harness import work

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


class Providers:
    """The model providers: each request each was sent, and what it answers (200 unless told otherwise)."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: int | Exception = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        # As a provider may, the answer repeats part of the key.
        return httpx.Response(self.answer, json={"error": f"Incorrect API key provided: {KEY}"})


@pytest.fixture
def keys(tmp_path, monkeypatch):
    """The planner with users' keys kept as files, a gateway that records the profiles it is sent, and stand-ins
    for the model providers."""
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gateway-key")
    gateway, events, tasks = Gateway(), Events(), FakeTasks()
    providers = Providers()
    app = create_app(
        events,
        FakeTracker(),
        tasks,
        operator_keys={},
        service_keys={"svc": "console"},
        sweep_seconds=0,
        titler=_no_title,
        gateway_transport=httpx.MockTransport(gateway),
        provider_transport=httpx.MockTransport(providers),
    )
    with TestClient(app) as client:
        client.fake_tasks = tasks
        client.providers = providers
        yield client, gateway, events, tmp_path
    user_keys.install(None)
    user_keys_api._standing.clear()


def test_a_key_id_is_the_users_own_and_holds_none_of_their_address():
    ana, bo = "Ana@Example.com", "bo@example.com"
    assert user_keys.credential_ref(ana, "anthropic") == user_keys.credential_ref("ana@example.com", "anthropic")
    assert user_keys.credential_ref(ana, "anthropic") != user_keys.credential_ref(bo, "anthropic")
    ref = user_keys.credential_ref(ana, "openai")
    assert ref.endswith("-openai") and "ana" not in ref and "@" not in ref
    with pytest.raises(user_keys.KeyError_):
        user_keys.credential_ref(ana, "mistral")


def test_a_user_sets_a_key_and_reads_back_only_that_it_is_set(keys, monkeypatch):
    client, gateway, events, store = keys
    ana = _user("ana")

    before = client.get("/v1/me/keys", headers=_as(ana)).json()
    assert before["enabled"] is True and [k["set"] for k in before["keys"]] == [False, False, False, False]

    # What was kept of them is dropped before the event, whose turn asks whether they have a key.
    kept: list[bool] = []
    emit = events.emit
    monkeypatch.setattr(events, "emit", lambda *said, **more: (kept.append(ana in user_keys_api._standing), emit(*said, **more)))  # fmt: skip
    user_keys_api._standing[ana] = (time.monotonic(), user_keys_api.NONE)

    saved = client.put("/v1/me/keys/anthropic", json={"key": f"  {KEY}\n"}, headers=_as(ana))

    assert saved.status_code == 200, saved.text
    assert kept and not any(kept)
    mine = {k["provider"]: k for k in saved.json()["keys"]}
    assert mine["anthropic"]["set"] is True and mine["anthropic"]["hint"] == "WXYZ" and not mine["openai"]["set"]
    assert KEY not in saved.text, "the key is never sent back"
    ref = user_keys.credential_ref(ana, "anthropic")
    assert (store / "meta-harness" / ref).read_text() == KEY, "stored trimmed, where the gateway reads it"
    assert gateway.profiles[user_keys.user_id(ana)] == {"providers": {"anthropic": {"credential_ref": ref}}}
    assert ("user_key_set", {"provider": "anthropic"}) in events.events
    assert KEY not in json.dumps(events.events), "nor is it in an event"


def test_a_typesafe_key_for_jev_is_the_users_own_and_goes_in_their_profile(keys):
    """Jev, the router's classifier, runs on the user's own TypeSafe key, as every other model does."""
    client, gateway, _, store = keys
    ana = _user("ana")

    listed = {k["provider"]: k["name"] for k in client.get("/v1/me/keys", headers=_as(ana)).json()["keys"]}
    assert listed["typesafe"] == "TypeSafe (Jev)"
    assert client.put("/v1/me/keys/typesafe", json={"key": KEY}, headers=_as(ana)).status_code == 200
    ref = user_keys.credential_ref(ana, "typesafe")
    assert ref != user_keys.credential_ref(_user("bo"), "typesafe"), "no two users share one"
    assert (store / "meta-harness" / ref).read_text() == KEY
    assert gateway.profiles[user_keys.user_id(ana)] == {"providers": {"typesafe": {"credential_ref": ref}}}


@pytest.mark.parametrize(
    ("provider", "host", "header"),
    [
        ("anthropic", "api.anthropic.com", "x-api-key"),
        ("openai", "api.openai.com", "authorization"),
        ("google", "generativelanguage.googleapis.com", "x-goog-api-key"),
        ("typesafe", "api.typesafe.ai", "authorization"),
    ],
)
def test_a_key_is_checked_with_its_own_provider_in_a_header_and_never_in_the_address(keys, provider, host, header):
    client = keys[0]
    assert client.put(f"/v1/me/keys/{provider}", json={"key": KEY}, headers=_as(_user("ana"))).status_code == 200
    [asked] = client.providers.asked
    assert (asked.method, asked.url.host) == ("GET", host)
    assert KEY in asked.headers[header] and KEY not in str(asked.url)


@pytest.mark.parametrize(
    ("provider", "answer", "status", "said"),
    [
        ("anthropic", 401, 422, "Anthropic refused this key"),
        ("anthropic", 403, 422, "Anthropic refused this key"),
        ("openai", 401, 422, "OpenAI refused this key"),
        ("google", 400, 422, "Google refused this key"),
        ("typesafe", 401, 422, "TypeSafe (Jev) refused this key"),
        ("anthropic", 404, 502, "Anthropic could not check the key"),
        ("openai", httpx.ConnectError("down"), 502, "OpenAI could not be reached"),
    ],
)
def test_a_key_refused_or_not_checked_is_not_saved_and_the_one_before_stays(
    keys, monkeypatch, caplog, provider, answer, status, said
):
    async def at_once(_seconds: float) -> None:
        return None

    client, gateway, events, store = keys
    ana = _user("ana")
    assert client.put(f"/v1/me/keys/{provider}", json={"key": KEY}, headers=_as(ana)).status_code == 200
    kept = store / "meta-harness" / user_keys.credential_ref(ana, provider)
    recorded = len(events.events)
    monkeypatch.setattr("asyncio.sleep", at_once)
    client.providers.answer = answer
    other = KEY.replace("WXYZ", "9999")

    refused = client.put(f"/v1/me/keys/{provider}", json={"key": other}, headers=_as(ana))

    assert refused.status_code == status and said in refused.json()["detail"]
    assert "was not saved" in refused.json()["detail"]
    assert kept.read_text() == KEY and len(events.events) == recorded, "the key before it is still theirs"
    for text in (refused.text, caplog.text):
        assert KEY not in text and other not in text, "neither the key nor the provider's answer is repeated"


def test_an_openai_key_limited_to_model_calls_is_saved(keys):
    client = keys[0]
    client.providers.answer = 403
    assert client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(_user("ana"))).status_code == 200


def test_the_keys_needed_are_for_the_providers_the_configured_models_use(keys, monkeypatch):
    from meta_harness.config import store as config_store

    current = config_store.current_document
    models = {
        "router": {
            "classifier": {"engine": "openai-decisions", "fallbacks": [{"engine": "jev", "model": "jev-latest"}]},
            "tiers": [{"name": "standard", "models": ["harness:pi-lean/claude:c"]}],
        },
        "jobs": {"similar_goals": {"models": ["google-gemini:e"]}, "pr_review": {"models": ["openai-responses:o"]}},
    }
    monkeypatch.setattr(config_store, "current_document", lambda kind: models if kind == "ai_models" else current(kind))

    def asked_for() -> list[str]:
        shown = keys[0].get("/v1/me/keys", headers=_as(_user("ana"))).json()["keys"]
        return [k["provider"] for k in shown if k["needed"]]

    # The router's classifiers run on the user's keys, Jev on TypeSafe's. A search of goals is the deployment's
    # to pay for, so Google's key is not asked for.
    assert asked_for() == ["anthropic", "openai", "typesafe"]
    models["jobs"]["write"] = {"models": ["google-gemini:w"]}
    assert asked_for() == ["anthropic", "openai", "google", "typesafe"]


def test_one_users_keys_are_not_anothers(keys):
    client, gateway, _, _ = keys
    ana, bo = _user("ana"), _user("bo")
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))

    theirs = client.get("/v1/me/keys", headers=_as(bo)).json()

    assert [k["set"] for k in theirs["keys"]] == [False, False, False, False]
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
    assert unknown.status_code == 404 and "Use one of anthropic, openai, google, typesafe" in unknown.json()["detail"]

    gateway.refuse = "credential_rejected"
    refused = client.put("/v1/me/keys/google", json={"key": KEY}, headers=_as(ana))
    assert refused.status_code == 502
    assert "the key is saved" in refused.json()["detail"] and "credential_rejected" in refused.json()["detail"]


def _planner() -> FastAPI:
    """The planner as it starts, with the settings in effect."""
    return create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip


def test_with_users_keys_off_nothing_is_stored_and_the_refusal_names_the_setting(tmp_path, monkeypatch):
    monkeypatch.delenv(user_keys.SETTING, raising=False)
    app = _planner()
    with TestClient(app) as client:
        ana = _user("ana")
        assert client.get("/v1/me/keys", headers=_as(ana)).json()["enabled"] is False
        refused = client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
        assert refused.status_code == 409 and user_keys.SETTING in refused.json()["detail"]


# A word that is no value, a store Muxxy does not have, and each store it has with no place named.
@pytest.mark.parametrize("value", ["yes", "vault:x", "gcp:", "file:"])
def test_a_setting_that_is_none_of_its_values_stops_the_service(monkeypatch, value: str):
    monkeypatch.setenv(user_keys.SETTING, value)
    with pytest.raises(RuntimeError, match="Set it to off, gcp:<project> or file:<directory>"):
        user_keys.backend()
    with pytest.raises(RuntimeError, match="Set it to off, gcp:<project> or file:<directory>"):
        _planner()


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


# --- Whose keys pay ------------------------------------------------------------------------------------


def _admin(email: str) -> None:
    from meta_harness import db

    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'admin', 'active', 'test') "
            "ON CONFLICT (email) DO UPDATE SET role = 'admin', status = 'active'",
            (email,),
        )


def test_the_sets_of_keys_people_hold_leave_out_a_classifier_key_and_a_person_whose_access_ended(keys):
    from meta_harness import db

    client, _, _, _ = keys
    ana, bo, cy, gone, admin = _user("ana"), _user("bo"), _user("cy"), _user("gone"), _user("admin")
    _admin(admin)
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.user_key")
    assert user_keys_api.key_sets() == {}, "an admin with no key uses the deployment's, so they are in no set"

    for person, providers in ((ana, ["anthropic", "typesafe"]), (bo, ["anthropic"]), (cy, ["typesafe"])):
        for provider in providers:
            client.put(f"/v1/me/keys/{provider}", json={"key": KEY}, headers=_as(person)).raise_for_status()
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(gone)).raise_for_status()
    _admin(gone)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.console_user SET status = 'deprovisioned' WHERE email = %s", (gone,))

    assert user_keys_api.key_sets() == {frozenset({"anthropic"}): 2}


def test_a_first_key_that_nothing_can_review_shows_on_the_ai_models_page_and_its_event_reads_the_page_again(
    keys, model_catalog
):
    from meta_harness import db
    from meta_harness.events import types

    client, _, events, _ = keys
    ana, admin = _user("ana"), _user("admin")
    _admin(admin)
    sysadmin = {**_as(admin), "X-MH-Role": "admin"}
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.user_key")
    document = client.get("/v1/config/ai_models", headers=sysadmin).json()["document"]
    document["jobs"]["pr_review"]["models"] = ["openai-responses:gpt-6-sol"]
    assert client.put("/v1/config/ai_models", json={"document": document}, headers=sysadmin).status_code == 200
    assert client.get("/v1/config/ai-models", headers=sysadmin).json()["state"]["warnings"] == []

    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana)).raise_for_status()

    warnings = client.get("/v1/config/ai-models", headers=sysadmin).json()["state"]["warnings"]
    assert [(warning["at"], warning["says"]) for warning in warnings] == [
        ("job:pr_review", "1 person has only an Anthropic key. Their pull requests would get no reviews.")
    ]
    # An open AI models page reads again when a key is saved or removed: the events change configuration.
    assert ("user_key_set", {"provider": "anthropic"}) in events.events
    assert "config" in types.CHANGES["user_key_set"] and "config" in types.CHANGES["user_key_removed"]


def test_a_users_own_keys_pay_an_admin_with_none_uses_the_deployments_and_anyone_else_is_refused(keys):
    client, _, _, _ = keys
    ana, admin, bo = _user("ana"), _user("admin"), _user("bo")
    _admin(admin)
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))

    assert user_keys_api.standing(ana) == "profile" and user_keys_api.resolve(ana) == user_keys.user_id(ana)
    assert user_keys_api.standing(admin) == "deployment" and user_keys_api.resolve(admin) is None
    assert user_keys_api.standing(None) == "deployment", "the deployment's own work"
    with pytest.raises(user_keys.NoKeys, match="Add a model key in Settings"):
        user_keys_api.resolve(bo)
    shown = client.get("/v1/me/keys", headers=_as(admin)).json()
    assert shown["deployment_keys"] is True
    assert client.get("/v1/me/keys", headers=_as(ana)).json()["deployment_keys"] is False


def test_a_model_call_to_the_gateway_names_the_payers_profile_and_no_other_call_does(keys):
    """Every HTTP client passes one place, so no caller names a profile itself."""

    client, _, _, _ = keys
    ana = _user("ana")
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))

    def stamped(url: str, token: str = "gateway-key") -> str | None:
        request = httpx.Request("POST", url, headers={"Authorization": f"Bearer {token}"})
        user_keys.stamp(request)
        return request.headers.get(user_keys.PROFILE_HEADER)

    with work.current().paid_by(ana).run():
        assert stamped("http://gateway.test/v1/structured") == user_keys.user_id(ana)
        assert stamped("http://gateway.test/v1/conversations/turn") == user_keys.user_id(ana)
        assert stamped("http://gateway.test/v1/embeddings") is None, "a call the gateway takes no profile on"
        assert stamped("http://elsewhere.test/v1/structured") is None, "not the gateway"
        assert stamped("http://gateway.test/v1/structured", token="a-runs-grant-key") is None, "the grant names it"
    with work.current().paid_by(None).run():
        assert stamped("http://gateway.test/v1/structured") is None, "the deployment's own work, named as such"
    with work.current().seen_by(None).run():
        assert stamped("http://gateway.test/v1/structured") is None, "a service's own request"
    # Work that names nobody, not even the deployment, would put a user's work on the deployment's keys.
    # In a context that never named anyone, as a loop a service starts: another test's request may have named
    # someone in this thread's own context.
    with pytest.raises(user_keys.NoPayer, match="named nobody to pay"):
        contextvars.Context().run(stamped, "http://gateway.test/v1/structured")
    assert stamped("http://elsewhere.test/v1/structured") is None, "only a model call to the gateway is refused"
    with work.current().seen_by(ana).run():
        assert stamped("http://gateway.test/v1/structured") == user_keys.user_id(ana), "a console user pays"
    with work.current().paid_by(_user("bo")).run(), pytest.raises(user_keys.NoKeys):
        stamped("http://gateway.test/v1/structured")


def test_a_user_with_no_key_cannot_start_a_goal_and_is_told_where_to_add_one(keys):
    from .test_planner import REPO, _label

    client, _, _, _ = keys
    bo, ana = _user("bo"), _user("ana")
    body = {"statement": "Add exports.", "repos": [REPO], "label": _label(), "start": False}

    refused = client.post("/v1/goals", json=body, headers=_as(bo))
    assert refused.status_code == 409
    assert (
        "add a model key first" in refused.json()["detail"] and "Settings, under Model keys" in refused.json()["detail"]
    )

    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
    assert client.post("/v1/goals", json={**body, "label": _label()}, headers=_as(ana)).status_code == 201


def test_the_run_service_is_told_whose_profile_pays_for_a_task(keys):
    from .test_planner import REPO, _label

    client, gateway, _, _ = keys
    ana = _user("ana")
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
    body = {"statement": "Add exports.", "repos": [REPO], "label": _label(), "start": False}
    goal = client.post("/v1/goals", json=body, headers=_as(ana)).json()
    service = {"Authorization": "Bearer svc"}

    # A task of her goal: her profile, registered with the gateway as the run service asks.
    gateway.profiles.clear()
    fake = client.fake_tasks
    fake.tasks["t-1"] = {"id": "t-1", "goal_id": goal["id"]}
    fake.tasks["t-2"] = {"id": "t-2", "goal_id": None}
    told = client.get("/v1/payer?task_id=t-1", headers=service).json()
    assert told == {
        "owner": ana,
        "profile_id": user_keys.user_id(ana),
        "models": {},
        "reviews_pick": None,
        "providers": ["anthropic"],
        # Her profile for each job with a second model she can use: none here, with one key.
        "job_profiles": {},
    }, "her profile, and what the router needs: her own models, and the providers she has a key for"
    assert user_keys.user_id(ana) in gateway.profiles
    # The model she picked for reviews, while her keys can run it.
    mine = client.get("/v1/me/settings", headers=_as(ana)).json()
    policy = client.get("/v1/me/defaults", headers=_as(ana)).json()["job_models"][1]["models"]
    for pick, runs in ((policy[-1], policy[-1]), ("openai-responses:gpt-6-sol", None)):
        mine["overrides"]["job_models"] = {"reviews": [pick]}
        assert client.put("/v1/me/settings", json=mine, headers=_as(ana)).status_code == 200
        assert client.get("/v1/payer?task_id=t-1", headers=service).json()["reviews_pick"] == runs
    assert client.get("/v1/payer?task_id=t-2", headers=service).json() == {"owner": None, "profile_id": None}
    assert client.get("/v1/payer?task_id=t-1", headers=_as(ana)).status_code == 403, "not a console user's to ask"


# --- A job's second model ------------------------------------------------------------------------------


@pytest.fixture
def jobs(keys, monkeypatch):
    """The keys fixture with a job's models named, and the gateway's profile route for a job profile."""
    from meta_harness.config import ai_models

    client, gateway, events, store = keys
    named = {"report": ["claude:claude-haiku-5-5", "openai-responses:gpt-5.6-luna", "google-gemini:gemini-3-flash"]}
    monkeypatch.setattr(ai_models, "call_models", lambda job: named.get(job))
    monkeypatch.setattr(user_keys_api, "job_transport", httpx.MockTransport(gateway))
    user_keys_api._registered.clear()
    yield client, gateway, named
    user_keys_api._registered.clear()


def test_a_job_profile_holds_the_jobs_models_the_user_has_a_key_for_in_order(jobs):
    client, gateway, _ = jobs
    ana = _user("ana")
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))

    found = user_keys_api.job_profile(ana, "report")

    assert found == f"{user_keys.user_id(ana)}.report"
    sent = gateway.profiles[found]
    # The Google model is left out: they gave no Google key.
    assert sent["completions"] == {"fallbacks": ["claude:claude-haiku-5-5", "openai-responses:gpt-5.6-luna"]}
    assert set(sent["providers"]) == {"anthropic", "openai"}


def test_a_job_profile_is_sent_once_and_again_when_the_models_change(jobs):
    client, gateway, named = jobs
    ana = _user("ana")
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))
    found = user_keys_api.job_profile(ana, "report")

    gateway.profiles.clear()
    assert user_keys_api.job_profile(ana, "report") == found
    assert found not in gateway.profiles, "the same profile is not sent twice"

    named["report"] = ["openai-responses:gpt-5.6-luna", "claude:claude-haiku-5-5"]
    assert user_keys_api.job_profile(ana, "report") == found
    assert gateway.profiles[found]["completions"]["fallbacks"][0] == "openai-responses:gpt-5.6-luna"


def test_a_job_with_one_model_the_user_can_use_has_no_profile_of_its_own(jobs):
    client, gateway, _ = jobs
    ana = _user("ana")
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))

    assert user_keys_api.job_profile(ana, "report") is None, "one usable model: nothing to try second"
    assert user_keys_api.job_profile(ana, "size") is None, "a job with no models named"
    assert not [name for name in gateway.profiles if name.endswith(".report")]


def test_a_job_profile_the_gateway_refuses_leaves_the_call_on_its_first_model(jobs, caplog):
    client, gateway, _ = jobs
    ana = _user("ana")
    client.put("/v1/me/keys/anthropic", json={"key": KEY}, headers=_as(ana))
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))
    gateway.refuse = "no"

    assert user_keys_api.job_profile(ana, "report") is None
    assert "could not be registered" in caplog.text
    gateway.refuse = None
    assert user_keys_api.job_profile(ana, "report") is not None, "tried again at the next call"


def test_a_jobs_first_model_is_the_first_the_payer_has_a_key_for(jobs, monkeypatch):
    from meta_harness.config import ai_models

    client, _, _ = jobs
    ana, root = _user("ana"), _user("root")
    client.put("/v1/me/keys/openai", json={"key": KEY}, headers=_as(ana))
    # monkeypatched call_models answers the same list; usable_models filters it for whoever pays.
    with work.current().paid_by(ana).run():
        assert ai_models.first_model("report") == "openai-responses:gpt-5.6-luna"
        assert ai_models.with_model("report", {"max_response_tokens": 5}) == {
            "max_response_tokens": 5,
            "engine": "openai-responses",
            "model": "gpt-5.6-luna",
        }
    # Nobody pays: the deployment's keys, and the first model as named.
    assert ai_models.first_model("report") == "claude:claude-haiku-5-5"
    assert ai_models.first_model("size", "claude:x") == "claude:x", "a job with no models keeps the caller's"
    assert root


def test_a_google_model_needs_a_google_key():
    from meta_harness.run_service import routing

    assert routing.provider_of("google-gemini") == "google"
    assert routing.provider_of("claude") == "anthropic" and routing.provider_of("openai-responses") == "openai"
    assert routing.provider_of("jev") == "typesafe", "Jev, the router's classifier, runs on a TypeSafe key"
