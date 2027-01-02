"""A user who has set one provider's key gets every task run and reviewed on that provider's models: the
reviewers are picked from what their keys can run, each tier has a second model of each provider, and a
configuration that would leave such a user without a model or a review warns the sysadmin with its fix."""

import asyncio
import copy
import json

from temporalio.testing import ActivityEnvironment

from meta_harness.config import ai_models
from meta_harness.run_service import activities, routing
from meta_harness.run_service.paths import REPO_ROOT

POLICY = json.loads((REPO_ROOT / "config" / "task_policy.json").read_text())
MODELS = json.loads((REPO_ROOT / "config" / "models.json").read_text())


def _reviewers(monkeypatch, author: str, providers: list[str] | None, **told: str | None) -> list[str]:
    """The models that review the author's pull request. told: what else the planner answers of the goal's owner."""

    async def who_pays(task_id):
        return {"owner": "ana@example.com", "providers": providers, **told} if providers is not None or told else None

    monkeypatch.setattr(activities, "_who_pays", who_pays)
    monkeypatch.setattr(routing, "task_policy", lambda: copy.deepcopy(POLICY))
    found = ActivityEnvironment().run(activities.review_policy, author)
    policy = asyncio.run(found) if asyncio.iscoroutine(found) else found
    return [reviewer.model for reviewer in policy.reviewers]


def test_a_claude_only_owners_opus_work_is_reviewed_by_sonnet_and_never_by_a_model_they_have_no_key_for(
    monkeypatch,
):
    assert _reviewers(monkeypatch, "claude:claude-opus-5-5", ["anthropic"]) == ["claude-sonnet-5-5"]
    assert _reviewers(monkeypatch, "claude:claude-sonnet-5-5", ["anthropic"]) == ["claude-opus-5-5"]


def test_an_openai_only_owners_work_is_reviewed_by_another_openai_model(monkeypatch):
    assert _reviewers(monkeypatch, "openai-responses:gpt-6-sol", ["openai"]) == ["gpt-5.6-luna"]


def test_with_the_deployments_keys_every_reviewer_but_the_author_stays_in_order(monkeypatch):
    assert _reviewers(monkeypatch, "claude:claude-opus-5-5", None) == ["gpt-6-sol", "claude-sonnet-5-5", "gpt-5.6-luna"]


def test_the_model_the_owner_picked_for_reviews_goes_first_then_the_policys_order(monkeypatch):
    opus, sonnet = "claude:claude-opus-5-5", "claude:claude-sonnet-5-5"

    assert _reviewers(monkeypatch, opus, None, reviews_pick=sonnet) == [
        "claude-sonnet-5-5",
        "gpt-6-sol",
        "gpt-5.6-luna",
    ]
    assert _reviewers(monkeypatch, sonnet, None, reviews_pick=sonnet) == [
        "claude-opus-5-5",
        "gpt-6-sol",
        "gpt-5.6-luna",
    ], "the model that wrote the change reviews none of it, picked or not"
    assert _reviewers(monkeypatch, opus, ["openai"], reviews_pick=sonnet) == ["gpt-6-sol", "gpt-5.6-luna"], (
        "the owner's keys cannot run the pick"
    )
    assert _reviewers(monkeypatch, opus, None, reviews_pick=None) == ["gpt-6-sol", "claude-sonnet-5-5", "gpt-5.6-luna"]


def test_each_tier_has_a_second_model_of_each_provider_so_a_failed_run_has_a_next_one():
    for tier in MODELS["router"]["tiers"]:
        claude = [m for m in tier["models"] if "/claude:" in m]
        openai = [m for m in tier["models"] if "/openai-responses:" in m]
        assert len(claude) >= 2, f"tier {tier['name']} has one Claude model"
        assert claude[0] == tier["models"][0], "the tier's first choice is unchanged"
        assert openai, f"tier {tier['name']} has no OpenAI model"


def _document() -> dict:
    return copy.deepcopy(ai_models.seed())


def _only(*providers: str, people: int = 1) -> dict[frozenset[str], int]:
    return {frozenset(providers): people}


def test_the_shipped_models_leave_no_one_provider_user_without_a_model_or_a_review(model_catalog):
    holders = {**_only("anthropic"), **_only("openai")}
    assert ai_models.warnings(_document(), model_catalog, holders) == []


def test_a_review_list_with_one_model_of_a_provider_warns_for_the_people_it_leaves_without_reviews(model_catalog):
    document = _document()
    document["jobs"]["pr_review"]["models"] = ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"]

    found = ai_models.warnings(document, model_catalog, {**_only("anthropic"), **_only("openai", people=2)})

    assert [(warning["at"], warning["says"]) for warning in found] == [
        ("job:pr_review", "1 person has only an Anthropic key. Their pull requests would get no reviews."),
        ("job:pr_review", "2 people have only an OpenAI key. Their pull requests would get no reviews."),
    ]
    assert found[0]["fix"]["label"] == "Add claude-sonnet-5-5 to Review a pull request"
    assert ai_models.warnings(document, model_catalog, {}) == [], "with nobody affected it says nothing"


def test_a_tier_with_no_model_of_a_provider_warns_for_the_people_who_hold_only_its_key(model_catalog):
    document = _document()
    tier = document["router"]["tiers"][0]
    tier["models"] = [m for m in tier["models"] if "/claude:" in m]

    (warning,) = ai_models.warnings(document, model_catalog, _only("openai"))

    assert warning["at"] == f"tier:{tier['name']}"
    assert warning["says"] == f"1 person has only an OpenAI key. Muxxy can't run their {tier['name']} tasks."
    # The newest OpenAI model another tier uses goes in, on the tier's own profile.
    fixed = warning["fix"]["document"]["router"]["tiers"][0]["models"]
    assert fixed[-1] == "harness:pi-lean/openai-responses:gpt-6-sol" and fixed[:-1] == tier["models"]
    assert ai_models.warnings(warning["fix"]["document"], model_catalog, _only("openai")) == []
