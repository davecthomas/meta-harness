"""Every model Muxxy uses, by job: the document the AI models page shows."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness.config import ai_models
from meta_harness.config import api as config_api

TIERS = {
    "default_tier": "standard",
    "classifier": {"engine": "openai-decisions", "fallbacks": [{"engine": "jev", "model": "jev-latest"}]},
    "tiers": [{"name": "standard", "models": ["harness:pi-lean/claude:claude-sonnet-5-5"]}],
}
PLANNING = {
    "candidate": "harness:pi-plan/claude:claude-opus-5-5",
    "updates": {"model": "claude:claude-haiku-4-5"},
    "overview": {"model": "claude:claude-haiku-5-5"},
    "narratives": {},
    "similar_goals": {"model": "openai:text-embedding-3-small"},
}
POLICY = {
    "review": {
        "reviewers": ["harness:pi-review/claude:claude-opus-5-5", "harness:pi-review/openai-responses:gpt-6-sol"]
    }
}
PLANNER = {
    "goal_drafting": {"engine": "claude", "model": "claude-haiku-4-5"},
    "goal_enrich": {"engine": "claude", "model": "claude-haiku-4-5"},
    "issue_fixing": {"engine": "claude", "model": "claude-haiku-4-5"},
    "issue_sizing": {"engine": "openai-responses", "model": "gpt-6-luna"},
    "writing_pass": {"engine": "claude", "model": "claude-haiku-4-5"},
}


def test_every_job_names_the_models_its_service_reads_in_order():
    jobs = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["jobs"]

    assert set(jobs) == set(ai_models.JOB_KEYS)
    assert jobs["plan"] == {"profile": "pi-plan", "models": ["claude:claude-opus-5-5"]}
    assert jobs["pr_review"] == {
        "profile": "pi-review",
        "models": ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"],
    }
    # With no reviewers of its own, a plan is reviewed by the pull request reviewers.
    assert jobs["plan_review"] == jobs["pr_review"]
    assert jobs["size"]["models"] == ["openai-responses:gpt-6-luna"]
    assert jobs["clean_up"]["models"] == ["claude:claude-haiku-4-5"]
    assert jobs["similar_goals"]["models"] == ["openai:text-embedding-3-small"]


def test_a_job_whose_settings_disagree_lists_each_with_its_model():
    report = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["jobs"]["report"]

    assert report["models"] == ["claude:claude-haiku-4-5"], "the status updates setting comes first"
    said = {s["setting"]: s["model"] for s in report["set_by"]}
    assert said["Planning, Overview report"] == "claude:claude-haiku-5-5"
    # Narratives with no model of their own use the status updates model, as the service does.
    assert said["Planning, narratives"] == "claude:claude-haiku-4-5"


def test_the_router_is_the_tiers_document_as_it_is():
    assert ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["router"] == TIERS


def test_plan_reviewers_of_their_own_come_before_the_pull_request_reviewers():
    planning = {**PLANNING, "adversarial_review": {"reviewers": ["harness:pi-review/openai-responses:gpt-6-sol"]}}
    jobs = ai_models.derive(TIERS, planning, POLICY, PLANNER)["jobs"]
    assert jobs["plan_review"]["models"] == ["openai-responses:gpt-6-sol"]


def test_only_finding_similar_goals_has_no_fallback():
    assert [j.key for j in ai_models.JOBS if not j.fallback] == ["similar_goals"]


def test_the_shipped_files_name_a_model_for_every_job():
    document = ai_models.derive(
        ai_models.store_seed("tiers"),
        ai_models.store_seed("planning"),
        ai_models.store_seed("task_policy"),
        ai_models.planner_file(),
    )
    assert all(document["jobs"][key]["models"] for key in ai_models.JOB_KEYS)


def test_the_page_is_for_admins_and_lists_each_job_once(monkeypatch):
    monkeypatch.setattr(ai_models, "live", lambda: ai_models.derive(TIERS, PLANNING, POLICY, PLANNER))
    app = FastAPI()
    app.include_router(config_api.router(lambda: None, lambda: "op@example.com", events=None))
    client = TestClient(app)

    assert client.get("/v1/config/ai-models", headers={"X-MH-Role": "user"}).status_code == 403
    body = client.get("/v1/config/ai-models").json()
    assert [j["key"] for j in body["jobs"]] == list(ai_models.JOB_KEYS)
    assert body["document"]["jobs"]["plan"]["profile"] == "pi-plan"
