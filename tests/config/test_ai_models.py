"""Every model Muxxy uses, by job: the document the AI models page shows."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth
from meta_harness import said as plain_words
from meta_harness.config import ai_models, catalog, store
from meta_harness.config import api as config_api

pytestmark = pytest.mark.usefixtures("model_catalog")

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
    "health_issue": {"engine": "claude", "model": "claude-haiku-4-5"},
}


def test_every_job_names_the_models_its_service_reads_in_order():
    jobs = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["jobs"]

    assert set(jobs) == set(ai_models.JOB_KEYS)
    assert jobs["plan"] == {
        "profile": "pi-plan",
        "models": ["claude:claude-opus-5-5"],
    }
    both = ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"]
    assert jobs["pr_review"] == {"profile": "pi-review", "models": both}
    # With no reviewers of its own, a plan is reviewed by the pull request reviewers.
    assert jobs["plan_review"] == jobs["pr_review"]
    assert jobs["size"]["models"] == ["openai-responses:gpt-6-luna"]
    assert jobs["clean_up"]["models"] == ["claude:claude-haiku-4-5"]
    assert jobs["similar_goals"]["models"] == ["openai:text-embedding-3-small"]


def test_the_first_version_allows_every_model_in_use_once() -> None:
    document = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)

    assert document["jobs"]["report"] == {"models": ["claude:claude-haiku-4-5"]}, "status updates come first"
    assert document["allowed"] == [
        "openai-decisions",
        "jev:jev-latest",
        "claude:claude-sonnet-5-5",
        "claude:claude-opus-5-5",
        "openai-responses:gpt-6-sol",
        "openai-responses:gpt-6-luna",
        "claude:claude-haiku-4-5",
        "openai:text-embedding-3-small",
    ]
    assert not any("allowed" in job for job in document["jobs"].values())


def test_a_sizing_engine_of_none_is_a_size_job_with_no_model():
    planner = {**PLANNER, "issue_sizing": {"engine": "none"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["size"] == {"models": []}


def test_the_router_is_the_tiers_document_as_it_is():
    router = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["router"]
    assert router == TIERS


def test_plan_reviewers_of_their_own_come_before_the_pull_request_reviewers():
    planning = {**PLANNING, "adversarial_review": {"reviewers": ["harness:pi-review/openai-responses:gpt-6-sol"]}}
    jobs = ai_models.derive(TIERS, planning, POLICY, PLANNER)["jobs"]
    assert jobs["plan_review"]["models"] == ["openai-responses:gpt-6-sol"]


def test_only_the_embedding_jobs_have_no_fallback():
    assert [j.key for j in ai_models.JOBS if not j.fallback] == ["similar_goals", "talk_find"]


def test_the_shipped_files_make_a_document_the_check_accepts(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import KINDS

    document = ai_models.seed()

    assert [key for key in ai_models.JOB_KEYS if not document["jobs"][key]["models"]] == []
    assert ai_models.check(document, {"profiles": KINDS["profiles"].seed()}) == []


def test_services_that_read_files_keep_their_files_model(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    settings = {"engine": "claude", "model": "claude-haiku-4-5", "max_response_tokens": 5}
    assert ai_models.call_models("write") is None
    assert ai_models.with_model("write", settings) is settings


def test_the_page_lists_each_job_once_and_every_model_the_gateway_knows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "active_document", lambda kind: (1, ai_models.seed()))
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    plain_words.install_scrubber(app)  # as every service does, so an error is text a person reads
    app.include_router(config_api.router(lambda: None, lambda: "op@example.com", events=None))
    client = TestClient(app)

    assert client.get("/v1/config/ai-models", headers={"X-MH-Role": "muxxy_dev"}).status_code == 200
    assert client.get("/v1/config/ai-models", headers={"X-MH-Role": "user"}).status_code == 403, "it names profiles"
    body = client.get("/v1/config/ai-models").json()
    jobs = {p["at"].removeprefix("job:"): p for p in body["state"]["places"] if p["at"].startswith("job:")}
    assert list(jobs) == list(ai_models.JOB_KEYS)
    assert {key: place["kind"] for key, place in jobs.items()} == {j.key: j.catalog for j in ai_models.JOBS}
    # The key is the one a saved document holds. The page shows the name.
    assert ai_models.seed()["jobs"]["similar_goals"]["models"]
    assert jobs["similar_goals"]["name"] == "Search goals"
    assert jobs["health_issue"]["many"] and jobs["health_issue"]["optional"]
    offered = {choice["name"] for place in body["state"]["places"] for choice in place["choices"]}
    assert {"claude:claude-opus-5-5", "openai-decisions", "jev:jev-latest", "openai:text-embedding-3-small"} <= offered


def test_a_model_that_makes_video_is_never_offered_for_a_cost_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_api_unified.pricing.pricing_registry import DICT_MODEL_INFO
    from ai_api_unified.videos.ai_google_gemini_videos import AIGoogleGeminiVideos
    from ai_api_unified.videos.ai_openai_videos import AIOpenAIVideos

    from meta_harness.config import models

    google = sorted(AIGoogleGeminiVideos.SUPPORTED_VIDEO_MODELS)[0]
    openai = sorted(AIOpenAIVideos.SUPPORTED_VIDEO_MODELS)[0]
    offered = {m["name"] for m in models.catalog()}
    text = next(m for m in models.catalog() if m["engine"] == "google-gemini")
    # The registry prices some video models by the token, the way it prices this completions model.
    priced = DICT_MODEL_INFO[("google", text["model"])]
    monkeypatch.setitem(DICT_MODEL_INFO, ("google", google), priced)
    monkeypatch.setitem(DICT_MODEL_INFO, ("openai", openai), priced)

    now = {m["name"] for m in models.catalog()}

    assert f"google-gemini:{google}" not in now and f"openai-responses:{openai}" not in now
    assert now == offered - {f"google-gemini:{google}", f"openai-responses:{openai}"}, "every other model stays"
    assert text["name"] in now


@pytest.mark.usefixtures("extra_model_providers")
def test_the_embedding_models_are_listed_for_the_setting_and_are_only_embedding_models() -> None:
    from meta_harness.config.models import catalog, embedding_catalog

    found = [m["name"] for m in embedding_catalog()]

    assert "openai:text-embedding-3-small" in found and "voyage:voyage-4" in found
    assert all(":" in name for name in found) and found == sorted(found, key=lambda n: tuple(n.split(":", 1)))
    assert not set(found) & {m["name"] for m in catalog()}, "a completions model is not an embedding model"


def test_a_job_with_no_model_leaves_the_services_own_setting_alone():
    planning = {
        "candidate": "harness:pi-plan/claude:x",
        "similar_goals": {"cutoff": 0.5},
        "updates": {"model": "claude:y"},
    }
    models = {"jobs": {"similar_goals": {"models": []}, "report": {"models": []}, "plan": {"models": []}}}

    now = ai_models.overlay("planning", planning, models)

    assert now == planning, "an empty job never blanks a model a service would otherwise use"
    assert ai_models.overlay("task_policy", POLICY, {"jobs": {}}) == POLICY


def test_the_embedding_model_comes_from_the_file_when_the_saved_planning_names_none():
    planning = {**PLANNING, "similar_goals": {"enabled": True}}
    planner = {**PLANNER, "planning": {"similar_goals": {"model": "openai:text-embedding-3-small"}}}
    assert ai_models.derive(TIERS, planning, POLICY, planner)["jobs"]["similar_goals"] == {
        "models": ["openai:text-embedding-3-small"],
    }


def test_the_files_second_models_follow_each_single_call_jobs_first():
    planner = {**PLANNER, "job_fallbacks": {"report": ["openai-responses:gpt-6-luna"], "similar_goals": ["openai:x"]}}
    document = ai_models.derive(TIERS, PLANNING, POLICY, planner)
    assert document["jobs"]["report"]["models"] == ["claude:claude-haiku-4-5", "openai-responses:gpt-6-luna"]
    assert "openai-responses:gpt-6-luna" in document["allowed"]
    assert document["jobs"]["similar_goals"]["models"] == ["openai:text-embedding-3-small"], "never a second embedding"


def test_writing_a_system_health_issue_is_a_job_of_single_calls_from_its_own_section():
    job = ai_models.BY_KEY["health_issue"]
    assert (job.tool, job.optional, job.many) == ("", True, True)
    planner = {**PLANNER, "health_issue": {"engine": "openai-responses", "model": "gpt-6-luna"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["health_issue"] == {
        "models": ["openai-responses:gpt-6-luna"],
    }
    assert ai_models.planner_file()["health_issue"]["model"], "config/planner.json names its model"


def test_a_document_saved_before_the_job_was_added_is_still_accepted(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import KINDS

    document = ai_models.seed()
    for added in ai_models.ADDED_LATER:
        del document["jobs"][added]
    assert ai_models.check(document, {"profiles": KINDS["profiles"].seed()}) == []


def test_an_added_job_uses_the_same_order_for_file_settings_and_older_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = ["claude:claude-haiku-4-5", "openai-responses:gpt-6-luna"]
    planner = {**ai_models.planner_file(), "job_fallbacks": {"health_issue": order[1:]}}
    monkeypatch.setattr(ai_models, "planner_file", lambda: planner)
    assert "health_issue" in ai_models.ADDED_LATER
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["health_issue"] == {"models": order}
    upgraded = ai_models.upgraded({"jobs": {}})
    assert upgraded["jobs"]["health_issue"] == {"models": order}
    assert set(order) <= set(upgraded["allowed"])
    saved = {"jobs": {"health_issue": {"models": order[:1], "allowed": order}}}
    assert ai_models.upgraded(saved)["jobs"]["health_issue"]["models"] == order[:1]


def test_a_saved_document_that_lists_a_job_of_an_earlier_release_loads_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every version saved while Agent Chat was there lists its two jobs, and `check` refuses a job it does not know."""
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import KINDS

    others = {"profiles": KINDS["profiles"].seed()}
    seed = ai_models.seed()
    gone = {"chatroom": {"models": ["claude:claude-haiku-4-5"]}, "decision": {"models": ["claude:claude-opus-5-5"]}}
    saved = {**seed, "jobs": {**seed["jobs"], **gone}}
    assert len(ai_models.check(saved, others)) == 2

    loaded = ai_models.upgraded(saved)

    assert loaded == seed and ai_models.check(loaded, others) == []


TOOLS = ["create_issue", "submit_review"]
# The other kinds a version of the AI models is checked against: the profiles its tiers and jobs name.
OTHERS = {"profiles": {"profiles": {name: {"tools": TOOLS} for name in ("pi-plan", "pi-review", "pi-lean")}}}


def made() -> dict:
    """The first version of the AI models, as the files of this module give it."""
    tiers = {**TIERS, "tiers": [{**t, "description": "Everyday work"} for t in TIERS["tiers"]]}
    planner = {**PLANNER, "talk": {"engine": "openai-realtime", "model": "gpt-realtime-2.1"}}
    return ai_models.derive(tiers, PLANNING, POLICY, planner)


def _choices(kind: str) -> set[str]:
    """What the page offers a place that needs this kind of work."""
    return {row["name"] for row in ai_models.choices(kind, catalog.current())}


def test_talking_with_muxxy_is_a_job_of_one_speech_model_from_its_own_section():
    job = ai_models.BY_KEY["talk"]
    assert (job.name, job.tool, job.optional, job.many, job.catalog) == ("Talk with Muxxy", "", True, False, "speech")
    planner = {**PLANNER, "talk": {"engine": "openai-realtime", "model": "gpt-realtime-2.1"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["talk"] == {
        "models": ["openai-realtime:gpt-realtime-2.1"],
    }
    # A file from before the job has none, and the engine `none` turns it off.
    off = {**PLANNER, "talk": {"engine": "none", "model": ""}}
    for file in (PLANNER, off):
        assert ai_models.derive(TIERS, PLANNING, POLICY, file)["jobs"]["talk"] == {"models": []}
    # The one that ships is a speech model the gateway lists.
    assert ai_models.seed()["jobs"]["talk"]["models"][0] in _choices(job.catalog)


def test_a_model_that_takes_and_gives_speech_is_offered_to_talking_and_to_no_run(
    model_catalog: catalog.Catalog,
) -> None:
    speech = {name for name, model in model_catalog.models.items() if "speech" in model.kinds}
    assert speech and all(name.startswith("openai-realtime:") for name in speech)
    assert all(model_catalog.models[name].input_per_1m and model_catalog.models[name].output_per_1m for name in speech)
    active = {name for name in speech if model_catalog.models[name].standing == "active"}
    assert active and _choices("speech") == active
    assert not speech & (_choices("embedding") | _choices("completions") | _choices("classification"))


def test_matching_what_a_person_asks_for_is_one_optional_embedding_job_filled_into_older_documents():
    job = ai_models.BY_KEY["talk_find"]
    assert (job.fallback, job.optional, job.many, job.catalog) == (False, True, False, "embedding")
    planner = {**PLANNER, "talk_find": {"engine": "openai", "model": "text-embedding-3-small"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["talk_find"] == {
        "models": ["openai:text-embedding-3-small"]
    }
    assert ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["jobs"]["talk_find"] == {"models": []}
    # A saved document with no such key is filled in, and passes the check.
    saved = ai_models.seed()
    del saved["jobs"]["talk_find"]
    assert ai_models.upgraded(saved)["jobs"]["talk_find"]["models"] == ["openai:text-embedding-3-small"]
