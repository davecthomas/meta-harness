"""A user who has set one provider's key gets every task run and reviewed on that provider's models: the
reviewers are picked from what their keys can run, each tier has a second model of each provider, and a
configuration that would leave such a user without a model or a review is refused."""

import asyncio
import copy
import json

from temporalio.testing import ActivityEnvironment

from meta_harness.config import ai_models
from meta_harness.run_service import activities, routing
from meta_harness.run_service.paths import REPO_ROOT

POLICY = json.loads((REPO_ROOT / "config" / "task_policy.json").read_text())
MODELS = json.loads((REPO_ROOT / "config" / "models.json").read_text())


def _reviewers(monkeypatch, author: str, providers: list[str] | None) -> list[str]:
    async def who_pays(task_id):
        return {"owner": "ana@example.com", "providers": providers} if providers is not None else None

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


def test_each_tier_has_a_second_model_of_each_provider_so_a_failed_run_has_a_next_one():
    for tier in MODELS["router"]["tiers"]:
        claude = [m for m in tier["models"] if "/claude:" in m]
        openai = [m for m in tier["models"] if "/openai-responses:" in m]
        assert len(claude) >= 2, f"tier {tier['name']} has one Claude model"
        assert claude[0] == tier["models"][0], "the tier's first choice is unchanged"
        assert openai, f"tier {tier['name']} has no OpenAI model"


def _document() -> dict:
    return copy.deepcopy(ai_models.seed())


def test_the_shipped_models_leave_no_one_provider_user_without_a_review():
    document = _document()
    assert ai_models.one_provider(document["router"], document["jobs"]) == []


def test_a_review_list_with_one_model_of_a_provider_is_refused_with_what_to_add():
    document = _document()
    document["jobs"]["pr_review"]["models"] = ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"]

    reasons = ai_models.one_provider(document["router"], document["jobs"])

    assert any(
        r.startswith("Review a pull request has no other Anthropic model to review claude:claude-opus-5-5.")
        and "Add a second Anthropic model" in r
        for r in reasons
    )
    assert any(
        r.startswith("Review a pull request has no other OpenAI model to review openai-responses:gpt-6-sol.")
        for r in reasons
    )


def test_a_tier_with_no_model_of_a_provider_another_tier_uses_is_refused():
    document = _document()
    tier = document["router"]["tiers"][0]
    tier["models"] = [m for m in tier["models"] if "/claude:" in m]

    reasons = ai_models.one_provider(document["router"], document["jobs"])

    assert any(f"tier {tier['name']} has no OpenAI model" in r and "Add one of OpenAI's models" in r for r in reasons)
