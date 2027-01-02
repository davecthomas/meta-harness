"""A run's grant names the model profile of the user whose keys pay for it (docs/technical-design.md, "Users")."""

import asyncio
import json

import httpx
import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import user_keys
from meta_harness.planner import client as planner_client
from meta_harness import remote
from meta_harness.run_service import activities, run_grants
from meta_harness.run_service.shared import RunTaskInput
from meta_harness.tasks.client import TaskApiError


def _planner(monkeypatch, answer):
    """The planner's answer to who pays for a task: a dict, or an error to raise."""

    def payer(self, task_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(planner_client.GoalsClient, "payer", payer)
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")


def test_with_users_keys_off_nobody_is_asked_and_the_deployments_keys_pay(monkeypatch):
    monkeypatch.delenv(user_keys.SETTING, raising=False)
    _planner(monkeypatch, RuntimeError("the planner must not be asked"))
    assert asyncio.run(activities._payer("t-1")) is None


def test_the_planner_says_whose_profile_pays_for_a_task(monkeypatch, tmp_path):
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    _planner(monkeypatch, {"owner": "ana@example.com", "profile_id": "u-abc"})
    assert asyncio.run(activities._payer("t-1")) == "u-abc"
    _planner(monkeypatch, {"owner": None, "profile_id": None})
    assert asyncio.run(activities._payer("t-1")) is None, "a task of no goal: the deployment's keys"


def test_an_owner_with_no_key_ends_the_run_with_what_to_do_and_is_not_tried_again(monkeypatch, tmp_path):
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    said = "the goal's owner, bo@example.com, has set no model key. Add a model key in Settings"
    _planner(monkeypatch, TaskApiError(409, said))
    with pytest.raises(ApplicationError) as refused:
        asyncio.run(activities._payer("t-1"))
    assert refused.value.non_retryable and refused.value.type == "NoModelKey" and refused.value.message == said

    _planner(monkeypatch, TaskApiError(502, "the task could not be read"))
    with pytest.raises(ApplicationError) as later:
        asyncio.run(activities._payer("t-1"))
    assert not later.value.non_retryable and later.value.type == "PlannerUnavailable", "another try may pass"


def test_a_grant_carries_the_profile_only_when_one_pays(monkeypatch):
    sent: list[dict] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"created": True})

    monkeypatch.setattr(
        run_grants, "_client", lambda: remote.connect("gateway", "http://gw", transport=httpx.MockTransport(gateway))
    )
    terms = dict(
        run_id="r", engine="claude", model="m", spend_limit_usd="1.00", ttl_seconds=60, workflow_id="w", tags={}
    )

    asyncio.run(run_grants.issue(**terms, profile_id="u-abc"))
    asyncio.run(run_grants.issue(**terms))

    assert sent[0]["profile_id"] == "u-abc" and "profile_id" not in sent[1]


def test_a_run_uses_only_models_of_a_provider_its_owner_has_a_key_for():
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    def one(engine: str) -> Candidate:
        return Candidate(label=f"harness:p/{engine}:m", profile_name="p", engine=engine, model="m", profile={})

    all_three = [one("claude"), one("openai-responses"), one("gemini")]

    assert routing.with_a_key(all_three, None, "standard") == all_three, "the deployment's keys pay: every one"
    assert [c.engine for c in routing.with_a_key(all_three, ["openai", "google"], "standard")] == [
        "openai-responses",
        "gemini",
    ]
    with pytest.raises(ValueError) as none:
        routing.with_a_key([one("claude")], ["openai"], "complex")
    assert "no model for a complex task can run with the goal's owner's keys" in str(none.value)
    assert "Add one in Settings, under Model keys" in str(none.value), "it says what to do"
    assert str(none.value).endswith("or pick a model for complex tasks under Models for your work"), (
        "where Settings has it"
    )


def test_a_pinned_pair_runs_only_with_a_key_for_its_own_provider(monkeypatch):
    from meta_harness.planner import user_keys_api
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    def pair(engine: str, model: str) -> Candidate:
        return Candidate(label=f"{engine}:{model}", profile_name="p", engine=engine, model=model, profile={})

    monkeypatch.setattr(routing, "candidate", pair)
    monkeypatch.setattr(user_keys_api, "standing", lambda email: "profile")
    monkeypatch.setattr(user_keys_api, "providers_of", lambda email: ["openai"])
    assert not routing.pin_runs_on("claude:m", "ana@example.com")
    assert routing.pin_runs_on("claude:m, openai-responses:m", "ana@example.com"), "one of the pairs is enough"
    monkeypatch.setattr(user_keys_api, "standing", lambda email: "none")
    assert not routing.pin_runs_on("openai-responses:m", "ana@example.com")


def test_a_tier_runs_for_a_person_whose_pick_is_the_one_model_their_keys_can_run(monkeypatch):
    from meta_harness import overrides
    from meta_harness.planner import user_keys_api
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    def pair(engine: str, model: str) -> Candidate:
        profile, _, inner = model.partition("/")
        inner_engine, _, name = inner.partition(":")
        return Candidate(label=f"{engine}:{model}", profile_name=profile, engine=inner_engine, model=name, profile={})

    tiers = {
        "tiers": [
            {"name": "standard", "models": ["harness:lean/openai-responses:luna"]},
            {"name": "complex", "models": ["harness:careful/claude:opus"]},
        ]
    }
    saved: dict = {}
    monkeypatch.setattr(routing, "_router_document", lambda: tiers)
    monkeypatch.setattr(routing, "candidate", pair)
    monkeypatch.setattr(overrides, "of", lambda email: saved)
    monkeypatch.setattr(user_keys_api, "standing", lambda email: "profile")
    monkeypatch.setattr(user_keys_api, "providers_of", lambda email: ["openai"])

    assert not routing.runs_on("complex", "ana@example.com"), "the sysadmin's list for it needs a key she lacks"
    saved["models"] = {"complex": ["openai-responses:luna"]}
    assert routing.runs_on("complex", "ana@example.com"), "her pick runs first, and her key can run it"


def test_the_route_asks_who_the_task_is_for_and_gets_their_models_and_providers(monkeypatch, tmp_path):
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    answer = {"owner": "ana@example.com", "profile_id": "u-abc", "models": {"standard": ["x"]}, "providers": ["openai"]}
    _planner(monkeypatch, answer)
    assert asyncio.run(activities._who_pays("t-1")) == answer
    assert asyncio.run(activities._payer("t-1")) == "u-abc"


def test_with_a_key_without_a_tier_points_to_model_keys_without_coding_tier_pickers():
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    def one(engine: str) -> Candidate:
        return Candidate(label=f"harness:p/{engine}:m", profile_name="p", engine=engine, model="m", profile={})

    candidates = [one("claude"), one("openai-responses")]

    assert routing.with_a_key(candidates, None) == candidates
    assert [c.engine for c in routing.with_a_key(candidates, ["openai"])] == ["openai-responses"]
    with pytest.raises(ValueError) as none:
        routing.with_a_key([one("claude")], ["openai"])
    said = str(none.value)
    assert "no model for this task can run with the goal's owner's keys" in said
    assert "anthropic" in said
    assert "Add one in Settings, under Model keys" in said
    assert "Planner, spend limits and models" not in said and "coding models" not in said


async def test_prepare_filters_pinned_candidates_to_the_owners_providers(monkeypatch, tmp_path):
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    monkeypatch.setenv("MH_CONFIG_SOURCE", "file")
    pin = "harness:pi-plan/claude:claude-opus-5-5,harness:pi-plan/openai-responses:gpt-6-sol"
    request = RunTaskInput(task="Plan this goal.", task_id="t-1", task_type="plan", pin=pin)

    _planner(monkeypatch, {"owner": "ana@example.com", "profile_id": "u-ana", "models": {}, "providers": ["openai"]})
    prepared = await ActivityEnvironment().run(activities.prepare, request)
    assert prepared.pinned is not None
    assert (prepared.pinned.engine, prepared.pinned.model) == ("openai-responses", "gpt-6-sol")
    assert prepared.pinned_more == []

    _planner(monkeypatch, {"owner": "ana@example.com", "profile_id": "u-ana", "models": {}, "providers": ["google"]})
    with pytest.raises(ApplicationError) as missing:
        await ActivityEnvironment().run(activities.prepare, request)
    assert missing.value.non_retryable and missing.value.type == "NoModelKey"
    assert "anthropic or openai" in missing.value.message
    assert "Add one in Settings, under Model keys" in missing.value.message

    _planner(monkeypatch, {"owner": None, "profile_id": None, "providers": None})
    deployment = await ActivityEnvironment().run(activities.prepare, request)
    assert deployment.pinned is not None and deployment.pinned.engine == "claude"
    assert [c.engine for c in deployment.pinned_more] == ["openai-responses"]

    with pytest.raises(ApplicationError) as empty_pin:
        await ActivityEnvironment().run(activities.prepare, RunTaskInput(task="Plan.", task_id="t-1", pin=" , "))
    assert empty_pin.value.non_retryable and empty_pin.value.type == "HarnessConfigError"
