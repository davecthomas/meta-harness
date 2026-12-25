"""Every model Muxxy uses, by job: the document the AI models page shows."""

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth
from meta_harness import said as plain_words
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
    "health_issue": {"engine": "claude", "model": "claude-haiku-4-5"},
}


def test_every_job_names_the_models_its_service_reads_in_order():
    jobs = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["jobs"]

    assert set(jobs) == set(ai_models.JOB_KEYS)
    assert jobs["plan"] == {
        "profile": "pi-plan",
        "models": ["claude:claude-opus-5-5"],
        "allowed": ["claude:claude-opus-5-5"],
    }
    both = ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"]
    assert jobs["pr_review"] == {"profile": "pi-review", "models": both, "allowed": both}
    # With no reviewers of its own, a plan is reviewed by the pull request reviewers.
    assert jobs["plan_review"] == jobs["pr_review"]
    assert jobs["size"]["models"] == ["openai-responses:gpt-6-luna"]
    assert jobs["clean_up"]["models"] == ["claude:claude-haiku-4-5"]
    assert jobs["similar_goals"]["models"] == ["openai:text-embedding-3-small"]


def test_the_first_version_gives_each_job_the_models_it_names():
    document = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)

    assert "allowed" not in document
    assert document["jobs"]["report"] == {
        "models": ["claude:claude-haiku-4-5"],
        "allowed": ["claude:claude-haiku-4-5"],
    }, "the status updates setting comes first"
    for job in document["jobs"].values():
        assert job["allowed"] == job["models"]
    assert document["router"]["allowed"] == ["openai-decisions", "jev:jev-latest"]
    assert document["router"]["tiers"][0]["allowed"] == ["claude:claude-sonnet-5-5"]


def test_a_sizing_engine_of_none_is_a_size_job_with_no_model():
    planner = {**PLANNER, "issue_sizing": {"engine": "none"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["size"] == {
        "models": [],
        "allowed": [],
    }


def test_the_router_is_the_tiers_document_as_it_is():
    router = ai_models.derive(TIERS, PLANNING, POLICY, PLANNER)["router"]
    assert {k: v for k, v in router.items() if k != "allowed"}["classifier"] == TIERS["classifier"]
    assert router["default_tier"] == TIERS["default_tier"]


def test_plan_reviewers_of_their_own_come_before_the_pull_request_reviewers():
    planning = {**PLANNING, "adversarial_review": {"reviewers": ["harness:pi-review/openai-responses:gpt-6-sol"]}}
    jobs = ai_models.derive(TIERS, planning, POLICY, PLANNER)["jobs"]
    assert jobs["plan_review"]["models"] == ["openai-responses:gpt-6-sol"]


def test_only_finding_similar_goals_has_no_fallback():
    assert [j.key for j in ai_models.JOBS if not j.fallback] == ["similar_goals"]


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


def test_the_page_lists_each_job_once_and_every_model_the_library_knows():
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    plain_words.install_scrubber(app)  # as every service does, so an error is text a person reads
    app.include_router(config_api.router(lambda: None, lambda: "op@example.com", events=None))
    client = TestClient(app)

    assert client.get("/v1/config/ai-models", headers={"X-MH-Role": "user"}).status_code == 200, "every user reads it"
    body = client.get("/v1/config/ai-models").json()
    assert [j["key"] for j in body["jobs"]] == list(ai_models.JOB_KEYS)
    chat = next(j for j in body["jobs"] if j["key"] == "chatroom")
    assert chat["many"] and chat["fallback"] and chat["optional"]
    assert {"claude:claude-opus-5-5", "openai-decisions", "jev:jev-latest", "openai:text-embedding-3-small"} <= set(
        body["known"]
    )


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
        "allowed": ["openai:text-embedding-3-small"],
    }


def test_the_files_second_models_follow_each_single_call_jobs_first():
    planner = {**PLANNER, "job_fallbacks": {"report": ["openai-responses:gpt-6-luna"], "similar_goals": ["openai:x"]}}
    document = ai_models.derive(TIERS, PLANNING, POLICY, planner)
    assert document["jobs"]["report"]["models"] == ["claude:claude-haiku-4-5", "openai-responses:gpt-6-luna"]
    assert "openai-responses:gpt-6-luna" in document["jobs"]["report"]["allowed"]
    assert document["jobs"]["similar_goals"]["models"] == ["openai:text-embedding-3-small"], "never a second embedding"


def test_writing_a_system_health_issue_is_a_job_of_single_calls_from_its_own_section():
    job = ai_models.BY_KEY["health_issue"]
    assert (job.tool, job.optional, job.many) == ("", True, True)
    planner = {**PLANNER, "health_issue": {"engine": "openai-responses", "model": "gpt-6-luna"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["health_issue"] == {
        "models": ["openai-responses:gpt-6-luna"],
        "allowed": ["openai-responses:gpt-6-luna"],
    }
    assert ai_models.planner_file()["health_issue"]["model"], "config/planner.json names its model"


def test_a_document_saved_before_the_job_was_added_is_still_accepted(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import KINDS

    document = ai_models.seed()
    for added in ai_models.ADDED_LATER:
        del document["jobs"][added]
    assert ai_models.check(document, {"profiles": KINDS["profiles"].seed()}) == []


def test_chatroom_uses_the_same_order_for_file_settings_and_older_documents() -> None:
    job = ai_models.BY_KEY["chatroom"]
    assert (job.name, job.optional, job.many, job.tool) == ("Agent Chat", True, True, "")
    assert job.key in ai_models.ADDED_LATER
    planner = ai_models.planner_file()
    order = ["claude:claude-haiku-4-5", "claude:claude-haiku-5-5"]
    jobs = ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]
    assert jobs[job.key] == {"models": order, "allowed": order}
    assert ai_models.upgraded({"jobs": {}})["jobs"][job.key] == jobs[job.key]
    saved = {"jobs": {job.key: {"models": order[:1], "allowed": order}}}
    assert ai_models.upgraded(saved)["jobs"][job.key]["models"] == order[:1]


def test_talking_with_muxxy_is_a_job_of_one_speech_model_from_its_own_section():
    job = ai_models.BY_KEY["talk"]
    assert (job.name, job.tool, job.optional, job.many, job.catalog) == ("Talk with Muxxy", "", True, False, "speech")
    planner = {**PLANNER, "talk": {"engine": "openai-realtime", "model": "gpt-realtime-2.1"}}
    assert ai_models.derive(TIERS, PLANNING, POLICY, planner)["jobs"]["talk"] == {
        "models": ["openai-realtime:gpt-realtime-2.1"],
        "allowed": ["openai-realtime:gpt-realtime-2.1"],
    }
    # A file from before the job has none, and the engine `none` turns it off.
    off = {**PLANNER, "talk": {"engine": "none", "model": ""}}
    for file in (PLANNER, off):
        assert ai_models.derive(TIERS, PLANNING, POLICY, file)["jobs"]["talk"] == {"models": [], "allowed": []}
    # The one that ships is a speech model the library lists and prices.
    assert ai_models.seed()["jobs"]["talk"]["models"][0] in ai_models.known_for(job)


def test_a_model_that_takes_and_gives_speech_is_offered_to_talking_and_to_no_run():
    from meta_harness.config import models

    speech = {m["name"] for m in models.speech_catalog()}
    assert speech and all(name.startswith("openai-realtime:") for name in speech)
    assert all(m["input_per_1m"] and m["output_per_1m"] for m in models.speech_catalog()), "each is priced"
    # The registry prices one as it prices a completions model: no coding tier and no other job is offered it.
    for listed in (models.catalog(), models.embedding_catalog()):
        assert not {m["model"] for m in listed} & {name.partition(":")[2] for name in speech}
    assert speech <= ai_models.known() and ai_models.known_for(ai_models.BY_KEY["talk"]) == speech
    assert not speech & ai_models.known_for_tiers()


def test_opus_and_sonnet_are_offered_at_5_5_and_5_6_and_a_video_model_is_not():
    known = ai_models.known_for_tiers()
    assert {f"claude:claude-{name}" for name in ("opus-5-5", "opus-5-6", "sonnet-5-5", "sonnet-5-6")} <= known
    # The registry prices a video model by the token too, but it answers no completions call.
    assert "google-gemini:gemini-omni-1.2-flash" not in known
