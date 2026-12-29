# Created by the meta-harness in run t-f3ebf636cff3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every job, tier and classifier picks from the same allowed models."""

import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from meta_harness.config import ai_models, catalog

from .test_ai_models import PLANNER, PLANNING, POLICY, TIERS

pytestmark = [pytest.mark.console_source, pytest.mark.usefixtures("model_catalog")]

# The console places a refused save's reason by the service's words (reasonTarget).
STAGING = Path(__file__).parents[2] / "console/src/features/config/staging.ts"

TOOLS = ["create_issue", "submit_review"]
OTHERS = {"profiles": {"profiles": {name: {"tools": TOOLS} for name in ("pi-plan", "pi-review", "pi-lean")}}}


def made() -> dict:
    tiers = {**TIERS, "tiers": [{**t, "description": "Everyday work"} for t in TIERS["tiers"]]}
    planner = {**PLANNER, "talk": {"engine": "openai-realtime", "model": "gpt-realtime-2.1"}}
    return ai_models.derive(tiers, PLANNING, POLICY, planner)


def test_the_first_version_passes_the_check():
    assert ai_models.check(made(), OTHERS) == []


def test_a_model_shared_by_text_and_classification_keeps_both_kinds_available() -> None:
    document = made()
    document["router"]["classifier"] = {"engine": "none"}
    document["allowed"] = ai_models.named(document)
    assert "none" not in document["allowed"]
    assert ai_models.check(document, OTHERS) == []


@pytest.mark.parametrize(
    ("engine", "model"),
    [("openai-compatible", "local/name"), ("openai", "gpt-6-sol"), ("anthropic", "deepseek.v3.2")],
)
@pytest.mark.usefixtures("extra_model_providers")
def test_a_typed_classifier_or_hidden_alias_can_classify_but_cannot_plan(engine: str, model: str) -> None:
    document = made()
    name = f"{engine}:{model}"
    document["allowed"].append(name)
    document["router"]["classifier"] = {"engine": engine, "model": model}
    assert ai_models.check(document, OTHERS) == []
    document["jobs"]["plan"]["models"] = [name]
    [reason] = ai_models.check(document, OTHERS)
    assert reason.startswith("Plan a goal") and "text model" in reason


@pytest.mark.parametrize(
    ("engine", "model", "provider"),
    [
        ("bedrock", "deepseek.v3.2", "bedrock"),
        ("anthropic", "deepseek.v3.2", "bedrock"),
        ("openai-compatible", "local/name", "openai-compatible"),
    ],
)
def test_a_classifier_needs_its_gateways_provider_even_for_an_alias_or_typed_name(
    engine: str, model: str, provider: str
) -> None:
    document = made()
    name = f"{engine}:{model}"
    document["allowed"].append(name)
    document["router"]["classifier"] = {"engine": engine, "model": model}

    allowed, assigned = ai_models.check(document, OTHERS)
    assert allowed.startswith("Allowed models:") and f"no key for {provider}" in allowed
    assert assigned.startswith(f"the classifiers use {name}") and f"no key for {provider}" in assigned


def test_an_allowed_model_without_a_key_cannot_take_new_work(
    model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = made()
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    name = "claude:claude-haiku-4-5"
    document["jobs"]["plan"]["models"] = [name]
    document["router"]["classifier"] = {"engine": "claude", "model": "claude-haiku-4-5"}
    document["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{name}")

    reasons = ai_models.check(document, OTHERS, before)
    assert len(reasons) == 3
    assert all(f"{name}, but this deployment has no key for anthropic" in reason for reason in reasons)


def test_a_classifier_fallback_without_a_key_cannot_become_the_first_try(
    model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = made()
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    monkeypatch.setenv("TYPESAFE_API_KEY", " ")
    document["router"]["classifier"] = {
        "engine": "jev",
        "model": "jev-latest",
        "fallbacks": [{"engine": "openai-decisions"}],
    }

    [reason] = ai_models.check(document, OTHERS, before)
    assert reason.startswith("the classifiers use jev:jev-latest") and "no key for typesafe" in reason


@pytest.mark.parametrize("name", ["claude:claude-opus-4-1", "claude:unlisted"])
def test_the_key_check_leaves_an_existing_use_on_a_configured_provider_alone(
    name: str, model_catalog: catalog.Catalog
) -> None:
    document = made()
    document["allowed"].append(name)
    document["jobs"]["report"]["models"].append(name)
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["report"]["models"].reverse()
    assert ai_models.check(document, OTHERS, before) == []


def test_unconfigured_providers_do_not_count_toward_the_last_usable_model(
    model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    left = {"openai:text-embedding-3-small", "openai-compatible:local/name", "anthropic:deepseek.v3.2"}
    before = left | {"google-gemini:gemini-embedding-2", "jev"}
    assert ai_models.check_list(model_catalog, left, before) == [
        "Muxxy needs at least one embedding model. Leave one on.",
        "Muxxy needs at least one classifier. Leave one on.",
    ]


def test_a_classifier_engine_without_a_default_needs_a_model() -> None:
    document = made()
    document["router"]["classifier"] = {"engine": "openai-compatible"}
    document["allowed"].append("openai-compatible")
    assert any("the gateway does not list openai-compatible" in r for r in ai_models.check(document, OTHERS))


def test_an_unpriced_text_model_cannot_be_allowed_or_assigned(model_catalog: catalog.Catalog) -> None:
    document = made()
    name = "claude:claude-opus-5-6"
    model_catalog.models[name] = replace(model_catalog.models[name], input_per_1m=None, selectable=False)
    document["allowed"].append(name)
    document["jobs"]["plan"]["models"] = [name]
    reasons = ai_models.check(document, OTHERS)
    assert any(r.startswith("Plan a goal") and "no price" in r for r in reasons)
    assert any(r.startswith("Allowed models:") and "no price" in r for r in reasons)
    assert name not in ai_models.known_for_tiers()


def test_an_engine_only_the_gateway_knows_is_refused_by_the_worker(model_catalog: catalog.Catalog) -> None:
    document = made()
    document["router"]["classifier"] = {"engine": "future"}
    document["allowed"].append("future")
    model_catalog.models["future"] = catalog.Model("future", "openai", "future", "", ("classification",))
    [reason] = ai_models.check(document, OTHERS)
    assert "Unsupported classification engine: 'future'" in reason


def test_a_retirement_blocks_new_uses_including_a_tier_and_classifier_but_keeps_an_existing_use(
    model_catalog: catalog.Catalog,
) -> None:
    retired = "claude:claude-opus-4-1"
    document = made()
    document["allowed"].append(retired)
    document["jobs"]["report"]["models"] = [retired]
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["size"]["models"] = []
    assert ai_models.check(document, OTHERS, before) == []
    document["jobs"]["write"]["models"].append(retired)
    document["router"]["classifier"] = {"engine": "claude", "model": "claude-opus-4-1"}
    document["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{retired}")
    reasons = ai_models.check(document, OTHERS, before)
    assert len(reasons) == 4
    assert sum("no longer runs" in r and "gateway suggests claude:claude-opus-5" in r for r in reasons) == 3
    assert any(r.startswith("tier standard") and "no coding output limit" in r for r in reasons)
    assert any(r.startswith("Write goals and issues") for r in reasons)
    assert any(r.startswith("the classifiers") for r in reasons)
    assert any(r.startswith("tier standard") for r in reasons)


def test_a_missing_name_in_use_does_not_block_a_save_but_a_new_missing_name_does(
    model_catalog: catalog.Catalog,
) -> None:
    document = made()
    del model_catalog.models["claude:claude-opus-5-5"]
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["size"]["models"] = []
    assert ai_models.check(document, OTHERS, before) == []
    document["allowed"].append("claude:missing")
    [reason] = ai_models.check(document, OTHERS, before)
    assert "the gateway does not list claude:missing" in reason


def test_an_admin_can_repair_one_retired_kind_at_a_time(model_catalog: catalog.Catalog) -> None:
    document = made()
    models = model_catalog.models
    voice = document["jobs"]["talk"]["models"][0]
    embedding = document["jobs"]["similar_goals"]["models"][0]
    models[voice] = replace(models[voice], status="retired", selectable=False)
    models[embedding] = replace(models[embedding], status="retired", selectable=False)
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["similar_goals"]["models"] = ["openai:text-embedding-3-large"]
    document["allowed"].remove(embedding)
    document["allowed"].append("openai:text-embedding-3-large")
    assert ai_models.check(document, OTHERS, before, replace_embedding=True) == []


def test_a_voice_swap_can_keep_a_deprecated_model_but_a_retired_one_no_longer_counts(
    model_catalog: catalog.Catalog,
) -> None:
    document = made()
    other = "openai-realtime:gpt-realtime-2"
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["talk"]["models"] = []
    document["allowed"].remove("openai-realtime:gpt-realtime-2.1")
    document["allowed"].append(other)
    assert ai_models.check(document, OTHERS, before) == []
    model_catalog.models[other] = replace(model_catalog.models[other], status="retired", selectable=False)
    reasons = ai_models.check(document, OTHERS, before)
    assert "Muxxy needs at least one voice model. Leave one on." in reasons
    assert any("no longer runs" in r for r in reasons)


def test_a_document_with_the_old_top_level_allowed_is_converted() -> None:
    document = made()
    old = {**document, "allowed": ["claude:claude-opus-5-5", "claude:claude-opus-5-6"]}

    now = ai_models.upgraded(old)

    assert set(now["allowed"]) == set(document["allowed"]) | {"claude:claude-opus-5-6"}
    assert old["allowed"] == ["claude:claude-opus-5-5", "claude:claude-opus-5-6"]
    assert ai_models.check(now, OTHERS) == []


def _previous_release(document: dict) -> dict:
    """The previous release's upgraded() for a document with every job and one allowed list."""
    changed = deepcopy(document)
    del changed["allowed"]
    router = changed["router"]
    router.setdefault("allowed", ai_models.classifiers(router))
    for tier in router["tiers"]:
        tier.setdefault("allowed", list(dict.fromkeys(m.partition("/")[2] for m in tier["models"])))
    for job in changed["jobs"].values():
        job.setdefault("allowed", list(job["models"]))
    return changed


def test_the_previous_release_can_read_a_new_version_and_its_lists_upgrade_without_loss() -> None:
    document = made()
    old = _previous_release(document)
    assert old["router"]["allowed"] == ["openai-decisions", "jev:jev-latest"]
    assert old["router"]["tiers"][0]["allowed"] == ["claude:claude-sonnet-5-5"]
    assert all(job["models"] == job["allowed"] for job in old["jobs"].values())
    old["router"]["allowed"].append("jev")
    old["router"]["tiers"][0]["allowed"].append("claude:claude-opus-5-6")
    old["jobs"]["plan"]["allowed"] = ["claude:claude-sonnet-5-6"]
    now = ai_models.upgraded(old)
    assert now["jobs"] == document["jobs"] and now["router"] == document["router"]
    assert set(now["allowed"]) == set(document["allowed"]) | {
        "jev",
        "claude:claude-opus-5-6",
        "claude:claude-sonnet-5-6",
    }
    assert ai_models.upgraded(now) == now
    assert ai_models.check(now, OTHERS) == []


def test_a_save_with_a_model_outside_the_allowed_list_is_refused_naming_the_job_and_model() -> None:
    document = made()
    document["jobs"]["size"]["models"] = ["claude:claude-opus-5-6"]

    reasons = ai_models.check(document, OTHERS)

    assert any("Size an issue" in r and "claude:claude-opus-5-6" in r and "not an allowed model" in r for r in reasons)


def test_an_embedding_model_in_a_coding_tiers_list_is_refused():
    document = made()
    document["router"]["tiers"][0]["models"].append("harness:pi-lean/openai:text-embedding-3-small")

    reasons = ai_models.check(document, OTHERS)

    assert any("tier standard" in r and "openai:text-embedding-3-small" in r for r in reasons)


def test_a_new_text_model_needs_its_own_limit_only_for_coding(model_catalog: catalog.Catalog) -> None:
    source = model_catalog.models["claude:claude-opus-5-6"]
    assert source.coding_output_limit == 64000
    name = "claude:future"
    model_catalog.models[name] = replace(source, name=name, model="future", coding_output_limit=None)
    document = made()
    document["allowed"].append(name)
    document["jobs"]["report"]["models"] = [name]
    assert ai_models.check(document, OTHERS) == []
    assert name in ai_models.known_for(ai_models.BY_KEY["report"])
    assert name not in ai_models.known_for_tiers()
    assert name not in ai_models.page(model_catalog)["router_known"]["tiers"]

    document["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{name}")
    assert ai_models.check(document, OTHERS) == [
        "tier standard uses claude:future, which has no coding output limit. Pick another model."
    ]


@pytest.mark.parametrize("blank", ["", "  "])
def test_an_unfinished_fallback_names_the_job_and_position_once(blank: str) -> None:
    document = made()
    document["jobs"]["plan"]["models"] = ["claude:claude-opus-5-5", "openai-responses:gpt-6-luna", blank]
    assert ai_models.check(document, OTHERS) == ["Plan a goal: model 3 is blank. Pick a model or remove that entry."]


def test_an_optional_job_accepts_ordered_fallbacks_or_none_but_not_duplicates_or_unlisted_models() -> None:
    document = made()
    allowed = ["claude:claude-haiku-4-5", "openai-responses:gpt-6-luna"]
    job, name = {"models": []}, "Summarize System health problems"
    document["jobs"]["health_issue"] = job
    assert ai_models.check(document, OTHERS) == []
    job["models"] = allowed
    assert ai_models.check(document, OTHERS) == []
    job["models"] = [allowed[0], allowed[0]]
    assert any(r.startswith(f"{name} names a model twice") for r in ai_models.check(document, OTHERS))
    job["models"] = [allowed[0], "claude:claude-opus-5-6"]
    assert any(f"{name} uses" in r and "not an allowed model" in r for r in ai_models.check(document, OTHERS))


@pytest.mark.parametrize("job", [None, {}, {"allowed": []}])
def test_an_incomplete_added_job_cannot_stand_in_for_an_older_document(job: dict | None) -> None:
    document = made()
    document["jobs"]["health_issue"] = job
    assert any(
        r.startswith("Summarize System health problems has no models list") for r in ai_models.check(document, OTHERS)
    )


def test_a_completion_model_in_the_embedding_jobs_list_is_refused():
    document = made()
    document["jobs"]["similar_goals"]["models"] = ["claude:claude-haiku-4-5"]

    assert any("Find similar goals" in r for r in ai_models.check(document, OTHERS))


def test_talking_takes_one_speech_model_and_no_other_kind():
    spoken = sorted(ai_models.known_for(ai_models.BY_KEY["talk"]))
    document = made()
    document["allowed"] = list(dict.fromkeys([*document["allowed"], *spoken]))
    document["jobs"]["talk"] = {"models": spoken[:1]}
    assert ai_models.check(document, OTHERS) == []

    document["jobs"]["talk"] = {"models": spoken[:2]}
    assert any(
        r.startswith("Talk with Muxxy takes one model: it has no second model to try")
        for r in ai_models.check(document, OTHERS)
    )

    document["jobs"]["talk"] = {"models": ["claude:claude-haiku-4-5"]}
    assert any("Talk with Muxxy" in r and "Pick a voice model" in r for r in ai_models.check(document, OTHERS))

    document["jobs"]["plan"]["models"].append(spoken[0])
    assert any("Plan a goal" in r and spoken[0] in r for r in ai_models.check(document, OTHERS))


def test_the_page_tells_which_models_fit_each_job(model_catalog: catalog.Catalog) -> None:
    jobs = {j["key"]: set(j["known"]) for j in ai_models.page(model_catalog)["jobs"]}

    assert "openai:text-embedding-3-small" in jobs["similar_goals"]
    assert "openai:text-embedding-3-small" not in jobs["plan"]
    assert "claude:claude-opus-5-5" in jobs["plan"]
    assert jobs["health_issue"] == jobs["plan"]
    assert jobs["talk"] and not jobs["talk"] & (jobs["plan"] | jobs["similar_goals"])


def _console(name: str) -> str:
    """The value of a constant in the console's staging.ts, as written there."""
    found = re.search(rf"^const {name}\b[^=]*= (.*?);$", STAGING.read_text(encoding="utf-8"), re.M | re.S)
    assert found, f"staging.ts has no {name}"
    return found.group(1)


@pytest.mark.parametrize("added", [None, "claude:no-such-model", "claude:claude-opus-4-1", ""])
def test_the_console_knows_each_way_the_service_refuses_an_allowed_list(added: str | None) -> None:
    document = made()
    if added == "":
        document["jobs"]["talk"]["models"] = []
        document["allowed"].remove("openai-realtime:gpt-realtime-2.1")
    else:
        document["allowed"] = None if added is None else [*document["allowed"], added]
    [reason] = ai_models.check(document, OTHERS)
    matches = re.search(r'/(.+?)/i\.test\(reason\)\) return "allowed";', STAGING.read_text())
    assert matches and re.match(matches[1], reason, re.IGNORECASE), reason


def test_the_console_names_the_classifiers_and_every_job_as_the_service_does():
    assert _console("CLASSIFIERS") == '"the classifiers"'
    jobs = re.findall(r'\["(\w+)", "([^"]+)"\]', _console("JOBS"))
    assert jobs == [(job.key, job.name) for job in ai_models.JOBS]


def test_a_tier_model_with_no_second_reviewer_of_its_provider_is_refused_on_review_a_pull_request():
    document = made()
    document["jobs"]["pr_review"]["models"] = ["openai-responses:gpt-6-sol"]

    assert ai_models.check(document, OTHERS) == [
        "Review a pull request has no other Anthropic model to review claude:claude-sonnet-5-5. A user with only "
        "Anthropic's key gets no review of tier standard's work. Add a second Anthropic model to it"
    ]


def _deep_tier(document: dict) -> None:
    """A second tier of OpenAI's model alone: one Anthropic and one OpenAI user would each lack something."""
    model = "openai-responses:gpt-6-sol"
    document["router"]["tiers"].append(
        {"name": "deep", "description": "Hard work", "models": [f"harness:pi-lean/{model}"]}
    )


def _set(path: str, value: object) -> Callable[[dict], None]:
    """A change to the first version: the value at a dotted path set, or removed when the value is None."""

    def change(document: dict) -> None:
        *parents, last = path.split(".")
        at = document
        for key in parents:
            at = at[int(key)] if isinstance(at, list) else at[key]
        if value is None:
            at.pop(last)
        else:
            at[last] = value

    return change


# Each way a models document can be wrong in one value, as a change to the first version. A reason about the whole
# document (no router or jobs section, a router the library cannot read) shows above the page, and none is here.
# Nor is a key that is not a job: it has no row to show beside.
BROKEN = {
    "a job with no models list": _set("jobs.plan.models", "claude:claude-opus-5-5"),
    "a job with no model": _set("jobs.write.models", []),
    "a job naming a model twice": _set("jobs.write.models", ["claude:claude-haiku-4-5"] * 2),
    "two embedding models": _set("jobs.similar_goals.models", ["openai:text-embedding-3-small"] * 2),
    "a job's profile that does not exist": _set("jobs.plan.profile", "pi-gone"),
    "a job's model outside the allowed list": _set("jobs.size.models", ["claude:claude-opus-5-6"]),
    "a model the gateway does not know": _set("allowed", ["claude:gone"]),
    "a tier's model that is not a harness pair": _set("router.tiers.0.models", ["claude:claude-sonnet-5-5"]),
    "a tier's model whose profile does not exist": _set(
        "router.tiers.0.models", ["harness:pi-gone/claude:claude-sonnet-5-5"]
    ),
    "a tier's model on a replaced engine": _set("router.tiers.0.models", ["harness:pi-lean/openai:gpt-6-sol"]),
    "the allowed list missing": _set("allowed", None),
    "no default tier": _set("router.default_tier", None),
    "one reviewer of a tier's provider": _set("jobs.pr_review.models", ["openai-responses:gpt-6-sol"]),
    "a tier with no model of a provider": _deep_tier,
}


@pytest.mark.parametrize("change", BROKEN.values(), ids=BROKEN.keys())
def test_every_reason_the_check_gives_starts_with_a_label_the_console_places(change):
    """The console shows a refused save's reason beside what it is about, found by its first words
    (reasonTarget in staging.ts). A reason that starts with none of them shows above the page, far from the
    value it asks the admin to change."""
    document = made()
    change(document)
    names = [job.name for job in ai_models.JOBS] + [f"tier {t['name']}" for t in document["router"]["tiers"]]
    # The labels as reasonTarget reads them: a job's name, a tier or the classifiers then a space or ":", a job's
    # key as "jobs.<key>" then a space or ".", and the router's own fields.
    labels = (
        [f"{name}{after}" for name in [*names, "the classifiers"] for after in " :"]
        + [f"jobs.{key}{after}" for key in ai_models.JOB_KEYS for after in " ."]
        + ["default_tier", "classifier", "on_exhausted", "Allowed models:", "Muxxy needs at least one "]
    )

    reasons = ai_models.check(document, OTHERS)

    assert reasons, "the change breaks the document"
    for reason in reasons:
        assert reason.startswith(tuple(labels)), f"the console places this reason above the page: {reason}"


# The console's word for what follows a tier's model in a reason about one part of it, with a model that breaks
# that part.
PARTS = {
    "NAMES_PROFILE": "harness:pi-gone/claude:claude-sonnet-5-5",
    "NAMES_ENGINE": "harness:pi-lean/openai:gpt-6-sol",
}


@pytest.mark.parametrize("constant", PARTS)
def test_the_console_reads_a_tier_models_profile_and_engine_reasons_as_the_service_words_them(constant):
    """A reason about one model of a tier goes beside that model's profile or engine, found by the words after the
    model (reasonTarget in staging.ts)."""
    model = PARTS[constant]
    document = made()
    document["router"]["tiers"][0]["models"] = [model]
    about = f"tier standard: {model} "

    reasons = [r.removeprefix(about) for r in ai_models.check(document, OTHERS) if r.startswith(about)]

    assert reasons, f"no reason about {model}"
    for reason in reasons:
        assert reason.startswith(json.loads(_console(constant))), reason
