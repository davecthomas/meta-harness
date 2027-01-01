# Created by the meta-harness in run t-f3ebf636cff3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What stops a save of the AI models: each model is checked in the place that uses it, and the stored `allowed`
list decides nothing. The words of each reason are the ones the console shown before this release places."""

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


def said(document: dict, before: ai_models.Snapshot | None = None, **how: bool) -> list[str]:
    """The sentences of what stops a save, as a refused save lists them."""
    return [problem.says for problem in ai_models.check(document, OTHERS, before, **how)]


def test_the_first_version_passes_the_check():
    assert ai_models.check(made(), OTHERS) == []


def test_the_classifiers_can_be_turned_off() -> None:
    document = made()
    document["router"]["classifier"] = {"engine": "none"}
    assert "none" not in ai_models.named(document)
    assert ai_models.check(document, OTHERS) == []


@pytest.mark.parametrize(
    ("engine", "model"),
    [("openai-compatible", "local/name"), ("openai", "gpt-6-sol"), ("anthropic", "deepseek.v3.2")],
)
@pytest.mark.usefixtures("extra_model_providers")
def test_a_typed_classifier_or_hidden_alias_can_classify_but_cannot_plan(engine: str, model: str) -> None:
    document = made()
    name = f"{engine}:{model}"
    document["router"]["classifier"] = {"engine": engine, "model": model}
    assert ai_models.check(document, OTHERS) == []
    document["jobs"]["plan"]["models"] = [name]
    [reason] = said(document)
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
    document["router"]["classifier"] = {"engine": engine, "model": model}

    [assigned] = said(document)
    assert assigned.startswith(f"the classifiers use {name}") and f"no key for {provider}" in assigned


def test_a_model_without_a_key_cannot_take_new_work(
    model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = made()
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    name = "claude:claude-haiku-4-5"
    document["jobs"]["plan"]["models"] = [name]
    document["router"]["classifier"] = {"engine": "claude", "model": "claude-haiku-4-5"}
    document["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{name}")

    reasons = said(document, before)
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

    [reason] = said(document, before)
    assert reason.startswith("the classifiers use jev:jev-latest") and "no key for typesafe" in reason


@pytest.mark.parametrize("name", ["claude:claude-opus-4-1", "claude:unlisted"])
def test_the_key_check_leaves_an_existing_use_on_a_configured_provider_alone(
    name: str, model_catalog: catalog.Catalog
) -> None:
    document = made()
    document["jobs"]["report"]["models"].append(name)
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["report"]["models"].reverse()
    assert ai_models.check(document, OTHERS, before) == []


def test_a_classifier_engine_without_a_default_needs_a_model() -> None:
    document = made()
    document["router"]["classifier"] = {"engine": "openai-compatible"}
    assert said(document) == ["the classifiers use openai-compatible. Pick a classifier for this job."]


def test_an_unpriced_text_model_cannot_be_assigned(model_catalog: catalog.Catalog) -> None:
    document = made()
    name = "claude:claude-opus-5-6"
    model_catalog.models[name] = replace(model_catalog.models[name], input_per_1m=None, selectable=False)
    document["jobs"]["plan"]["models"] = [name]
    [reason] = said(document)
    assert reason.startswith("Plan a goal") and "no price" in reason


def test_an_engine_only_the_gateway_knows_is_refused_by_the_worker(model_catalog: catalog.Catalog) -> None:
    document = made()
    document["router"]["classifier"] = {"engine": "future"}
    model_catalog.models["future"] = catalog.Model("future", "openai", "future", "", ("classification",))
    [reason] = said(document)
    assert "Unsupported classification engine: 'future'" in reason


def test_a_retirement_blocks_new_uses_including_a_tier_and_classifier_but_keeps_an_existing_use(
    model_catalog: catalog.Catalog,
) -> None:
    retired = "claude:claude-opus-4-1"
    document = made()
    document["jobs"]["report"]["models"] = [retired]
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["size"]["models"] = []
    assert ai_models.check(document, OTHERS, before) == []
    document["jobs"]["write"]["models"].append(retired)
    document["router"]["classifier"] = {"engine": "claude", "model": "claude-opus-4-1"}
    document["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{retired}")
    reasons = said(document, before)
    assert len(reasons) == 3
    assert sum("no longer runs" in r and "gateway suggests claude:claude-opus-5" in r for r in reasons) == 3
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
    document["jobs"]["size"]["models"] = ["claude:missing"]
    assert said(document, before) == ["Size an issue uses claude:missing. Pick a text model for this job."]


def test_an_admin_can_repair_one_retired_kind_at_a_time(model_catalog: catalog.Catalog) -> None:
    document = made()
    models = model_catalog.models
    voice = document["jobs"]["talk"]["models"][0]
    embedding = document["jobs"]["similar_goals"]["models"][0]
    models[voice] = replace(models[voice], status="retired", selectable=False)
    models[embedding] = replace(models[embedding], status="retired", selectable=False)
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    document["jobs"]["similar_goals"]["models"] = ["openai:text-embedding-3-large"]
    assert ai_models.check(document, OTHERS, before, replace_embedding=True) == []


def test_talk_with_muxxy_can_be_off_whatever_voice_models_are_left(model_catalog: catalog.Catalog) -> None:
    """A job that may have no model can be saved with none. No rule asks a version to keep a voice model on."""
    document = made()
    before = ai_models.Snapshot(deepcopy(document), model_catalog)
    for name, model in list(model_catalog.models.items()):
        if "speech" in model.kinds:
            model_catalog.models[name] = replace(model, status="retired", selectable=False)
    document["jobs"]["talk"]["models"] = []

    assert ai_models.check(document, OTHERS, before) == []


def test_a_version_may_list_a_retired_model_it_does_not_use(model_catalog: catalog.Catalog) -> None:
    """Going back to an older version never fails over a model its `allowed` list names and no place uses."""
    older = made()
    older["allowed"] += ["claude:claude-opus-4-1", "claude:no-such-model"]

    assert ai_models.check(older, OTHERS, ai_models.Snapshot(made(), model_catalog)) == []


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


def test_a_job_takes_a_model_the_allowed_list_does_not_name() -> None:
    document = made()
    assert "claude:claude-opus-5-6" not in document["allowed"]
    document["jobs"]["size"]["models"] = ["claude:claude-opus-5-6"]

    assert ai_models.check(document, OTHERS) == []


def test_an_embedding_model_in_a_coding_tiers_list_is_refused():
    document = made()
    document["router"]["tiers"][0]["models"].append("harness:pi-lean/openai:text-embedding-3-small")

    reasons = said(document)

    assert any("tier standard" in r and "openai:text-embedding-3-small" in r for r in reasons)


def test_a_new_text_model_with_no_limit_of_its_own_can_code(model_catalog: catalog.Catalog) -> None:
    """A model config/output_limits.json does not name runs on the default, so a tier takes it like any job."""
    source = model_catalog.models["claude:claude-opus-5-6"]
    assert source.coding_output_limit == 64000
    name = "claude:future"
    model_catalog.models[name] = replace(source, name=name, model="future")
    document = made()
    document["allowed"].append(name)
    document["jobs"]["report"]["models"] = [name]
    document["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{name}")

    assert ai_models.check(document, OTHERS) == []
    assert name in ai_models.page(model_catalog)["router_known"]["tiers"]


@pytest.mark.parametrize("blank", ["", "  "])
def test_an_unfinished_fallback_names_the_job_and_position_once(blank: str) -> None:
    document = made()
    document["jobs"]["plan"]["models"] = ["claude:claude-opus-5-5", "openai-responses:gpt-6-luna", blank]
    assert said(document) == ["Plan a goal: model 3 is blank. Pick a model or remove that entry."]


def test_an_optional_job_accepts_ordered_fallbacks_or_none_but_not_duplicates_or_unlisted_models() -> None:
    document = made()
    models = ["claude:claude-haiku-4-5", "openai-responses:gpt-6-luna"]
    job, name = {"models": []}, "Summarize System health problems"
    document["jobs"]["health_issue"] = job
    assert ai_models.check(document, OTHERS) == []
    job["models"] = models
    assert ai_models.check(document, OTHERS) == []
    job["models"] = [models[0], models[0]]
    assert any(r.startswith(f"{name} names a model twice") for r in said(document))
    job["models"] = [models[0], "claude:no-such-model"]
    assert said(document) == [f"{name} uses claude:no-such-model. Pick a text model for this job."]


@pytest.mark.parametrize("job", [None, {}, {"allowed": []}])
def test_an_incomplete_added_job_cannot_stand_in_for_an_older_document(job: dict | None) -> None:
    document = made()
    document["jobs"]["health_issue"] = job
    assert any(r.startswith("Summarize System health problems has no models list") for r in said(document))


def test_a_completion_model_in_the_embedding_jobs_list_is_refused():
    document = made()
    document["jobs"]["similar_goals"]["models"] = ["claude:claude-haiku-4-5"]

    assert any("Search goals" in r for r in said(document))


def test_talking_takes_one_speech_model_and_no_other_kind():
    spoken = sorted(ai_models.known_for(ai_models.BY_KEY["talk"]))
    document = made()
    document["jobs"]["talk"] = {"models": spoken[:1]}
    assert ai_models.check(document, OTHERS) == []

    document["jobs"]["talk"] = {"models": spoken[:2]}
    assert any(r.startswith("Talk with Muxxy takes one model: it has no second model to try") for r in said(document))

    document["jobs"]["talk"] = {"models": ["claude:claude-haiku-4-5"]}
    assert any("Talk with Muxxy" in r and "Pick a voice model" in r for r in said(document))

    document["jobs"]["plan"]["models"].append(spoken[0])
    assert any("Plan a goal" in r and spoken[0] in r for r in said(document))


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


def test_the_console_names_the_classifiers_and_every_job_as_the_service_does():
    assert _console("CLASSIFIERS") == '"the classifiers"'
    jobs = re.findall(r'\["(\w+)", "([^"]+)"\]', _console("JOBS"))
    assert jobs == [(job.key, job.name) for job in ai_models.JOBS]


def test_a_version_whose_only_fault_is_a_missing_reviewer_saves():
    """A tier's model that no other model of its provider reviews stops no save. `warnings` says it when a person
    is left without reviews (tests/config/test_ai_models_state.py)."""
    document = made()
    document["jobs"]["pr_review"]["models"] = ["openai-responses:gpt-6-sol"]

    assert ai_models.check(document, OTHERS) == []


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


# Each way a models document can be wrong in one value, as a change to the first version, with the place the check
# says it is about. A reason about the whole document (no router or jobs section, a router the library cannot read)
# has no place, and none is here. Nor is a key that is not a job: it has no row to show beside.
BROKEN = {
    "a job with no models list": (_set("jobs.plan.models", "claude:claude-opus-5-5"), "job:plan"),
    "a job with no model": (_set("jobs.write.models", []), "job:write"),
    "a job naming a model twice": (_set("jobs.write.models", ["claude:claude-haiku-4-5"] * 2), "job:write"),
    "two embedding models": (
        _set("jobs.similar_goals.models", ["openai:text-embedding-3-small"] * 2),
        "job:similar_goals",
    ),
    "a job's profile that does not exist": (_set("jobs.plan.profile", "pi-gone"), "job:plan"),
    "a job's model the gateway does not know": (_set("jobs.size.models", ["claude:gone"]), "job:size"),
    "a job's model of another kind": (_set("jobs.size.models", ["openai:text-embedding-3-small"]), "job:size"),
    "a classifier the gateway does not know": (_set("router.classifier", {"engine": "gone"}), "classifier"),
    "a tier's model that is not a harness pair": (
        _set("router.tiers.0.models", ["claude:claude-sonnet-5-5"]),
        "tier:standard",
    ),
    "a tier's model whose profile does not exist": (
        _set("router.tiers.0.models", ["harness:pi-gone/claude:claude-sonnet-5-5"]),
        "tier:standard",
    ),
    "a tier's model on a replaced engine": (
        _set("router.tiers.0.models", ["harness:pi-lean/openai:gpt-6-sol"]),
        "tier:standard",
    ),
    "a tier's model the gateway does not know": (
        _set("router.tiers.0.models", ["harness:pi-lean/claude:gone"]),
        "tier:standard",
    ),
    "no default tier": (_set("router.default_tier", None), ""),
}


@pytest.mark.parametrize(("change", "at"), BROKEN.values(), ids=BROKEN.keys())
def test_every_reason_the_check_gives_names_its_place_and_starts_with_a_label_the_console_places(change, at):
    """The check gives each reason with the place it is about, which the page shows it at. The console shown before
    this release finds the place by the reason's first words (reasonTarget in staging.ts), so each reason still
    starts with them: one that starts with none shows above the page, far from the value to change."""
    document = made()
    change(document)
    names = [job.name for job in ai_models.JOBS] + [f"tier {t['name']}" for t in document["router"]["tiers"]]
    # The labels as reasonTarget reads them: a job's name, a tier or the classifiers then a space or ":", a job's
    # key as "jobs.<key>" then a space or ".", and the router's own fields.
    labels = (
        [f"{name}{after}" for name in [*names, "the classifiers"] for after in " :"]
        + [f"jobs.{key}{after}" for key in ai_models.JOB_KEYS for after in " ."]
        + ["default_tier", "classifier", "on_exhausted"]
    )

    problems = ai_models.check(document, OTHERS)

    assert problems, "the change breaks the document"
    assert {problem.at for problem in problems} == {at}
    for problem in problems:
        assert problem.says.startswith(tuple(labels)), f"the console places this reason above the page: {problem.says}"


def test_a_reason_about_the_whole_version_has_no_place():
    document = made()
    del document["jobs"]
    [problem] = ai_models.check(document, OTHERS)
    assert problem.at == "" and problem.says.startswith("the document needs a router section")

    document = made()
    document["jobs"]["walk_the_dog"] = {"models": []}
    [problem] = ai_models.check(document, OTHERS)
    assert problem.at == "" and problem.says.startswith("jobs.walk_the_dog is not a job")


def test_a_changed_use_waits_for_the_gateways_first_list():
    document = made()
    before = ai_models.Snapshot(deepcopy(document), None)
    assert ai_models.check(document, OTHERS, before) == []

    document["jobs"]["size"]["models"] = []

    assert ai_models.check(document, OTHERS, before) == [ai_models.Problem("", ai_models.NO_LIST)]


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

    reasons = [r.removeprefix(about) for r in said(document) if r.startswith(about)]

    assert reasons, f"no reason about {model}"
    for reason in reasons:
        assert reason.startswith(json.loads(_console(constant))), reason
