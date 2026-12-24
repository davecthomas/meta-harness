# Created by the meta-harness in run t-f3ebf636cff3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Each job keeps its own allowed models: the conversion of the old list, and what the check refuses."""

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from meta_harness.config import ai_models

from .test_ai_models import PLANNER, PLANNING, POLICY, TIERS

pytestmark = pytest.mark.console_source

# The console places a refused save's reason by the service's words (reasonTarget).
STAGING = Path(__file__).parents[2] / "console/src/features/config/staging.ts"

TOOLS = ["create_issue", "submit_review"]
OTHERS = {"profiles": {"profiles": {name: {"tools": TOOLS} for name in ("pi-plan", "pi-review", "pi-lean")}}}


def made() -> dict:
    tiers = {**TIERS, "tiers": [{**t, "description": "Everyday work"} for t in TIERS["tiers"]]}
    return ai_models.derive(tiers, PLANNING, POLICY, PLANNER)


def test_the_first_version_passes_the_check():
    assert ai_models.check(made(), OTHERS) == []


def test_a_document_with_the_old_top_level_allowed_is_converted():
    document = made()
    old = {**document, "allowed": ["claude:claude-opus-5-5", "claude:unused"]}
    old["router"] = {k: v for k, v in document["router"].items() if k != "allowed"}
    old["router"]["tiers"] = [{k: v for k, v in t.items() if k != "allowed"} for t in document["router"]["tiers"]]
    old["jobs"] = {key: {k: v for k, v in job.items() if k != "allowed"} for key, job in document["jobs"].items()}

    now = ai_models.upgraded(old)

    assert now == document
    assert "allowed" in old, "the saved document is not changed in place"
    assert ai_models.check(old, OTHERS) == []


def test_a_save_with_a_model_outside_its_jobs_list_is_refused_naming_the_job_and_model():
    document = made()
    document["jobs"]["size"]["models"] = ["claude:claude-haiku-4-5"]

    reasons = ai_models.check(document, OTHERS)

    assert any("Size an issue" in r and "claude:claude-haiku-4-5" in r and "not in its allowed" in r for r in reasons)


def test_an_embedding_model_in_a_coding_tiers_list_is_refused():
    document = made()
    document["router"]["tiers"][0]["allowed"].append("openai:text-embedding-3-small")

    reasons = ai_models.check(document, OTHERS)

    assert any("tier standard" in r and "openai:text-embedding-3-small" in r for r in reasons)


def test_chatroom_accepts_ordered_fallbacks_or_none_but_not_duplicates_or_unlisted_models() -> None:
    document = made()
    allowed = ["claude:claude-haiku-4-5", "openai-responses:gpt-6-luna"]
    job = document["jobs"]["chatroom"] = {"allowed": allowed, "models": []}
    assert ai_models.check(document, OTHERS) == []
    job["models"] = allowed
    assert ai_models.check(document, OTHERS) == []
    job["models"] = [allowed[0], allowed[0]]
    assert any(r.startswith("Agent Chat names a model twice") for r in ai_models.check(document, OTHERS))
    job["models"] = [allowed[0], "claude:claude-opus-5-5"]
    assert any("Agent Chat uses" in r and "not in its allowed" in r for r in ai_models.check(document, OTHERS))


@pytest.mark.parametrize("job", [None, {}, {"allowed": []}])
def test_an_incomplete_chatroom_job_cannot_stand_in_for_an_older_document(job: dict | None) -> None:
    document = made()
    document["jobs"]["chatroom"] = job
    assert any(r.startswith("Agent Chat has no models list") for r in ai_models.check(document, OTHERS))


def test_a_completion_model_in_the_embedding_jobs_list_is_refused():
    document = made()
    document["jobs"]["similar_goals"]["allowed"].append("claude:claude-haiku-4-5")

    assert any("Find similar goals" in r for r in ai_models.check(document, OTHERS))


def test_talking_takes_one_speech_model_and_no_other_kind():
    spoken = sorted(ai_models.known_for(ai_models.BY_KEY["talk"]))
    document = made()
    document["jobs"]["talk"] = {"allowed": spoken[:1], "models": spoken[:1]}
    assert ai_models.check(document, OTHERS) == []

    document["jobs"]["talk"] = {"allowed": spoken[:2], "models": spoken[:2]}
    assert any(
        r.startswith("Talk with Muxxy takes one model: it has no second model to try")
        for r in ai_models.check(document, OTHERS)
    )

    document["jobs"]["talk"] = {"allowed": ["claude:claude-haiku-4-5"], "models": ["claude:claude-haiku-4-5"]}
    assert any(
        "Talk with Muxxy" in r and "does not know claude:claude-haiku-4-5 for this job" in r
        for r in ai_models.check(document, OTHERS)
    )

    document = made()
    document["jobs"]["plan"]["allowed"].append(spoken[0])
    assert any("Plan a goal" in r and spoken[0] in r for r in ai_models.check(document, OTHERS))


def test_the_page_tells_which_models_fit_each_job():
    jobs = {j["key"]: set(j["known"]) for j in ai_models.page()["jobs"]}

    assert "openai:text-embedding-3-small" in jobs["similar_goals"]
    assert "openai:text-embedding-3-small" not in jobs["plan"]
    assert "claude:claude-opus-5-5" in jobs["plan"]
    assert jobs["chatroom"] == jobs["plan"]
    assert jobs["talk"] and not jobs["talk"] & (jobs["plan"] | jobs["similar_goals"])


def _console(name: str) -> str:
    """The value of a constant in the console's staging.ts, as written there."""
    found = re.search(rf"^const {name}\b[^=]*= (.*?);$", STAGING.read_text(encoding="utf-8"), re.M | re.S)
    assert found, f"staging.ts has no {name}"
    return found.group(1)


def _pattern(wording: str) -> re.Pattern[str]:
    """A console wording as the console reads it: at the start, with <model> standing for one model."""
    return re.compile("^" + re.escape(wording).replace(re.escape("<model>"), r"\S+"))


LABELS = ("the classifiers", "tier standard", "Plan a goal")


def _refused_lists() -> dict[str, list[str]]:
    """Each allowed list's label, with the reasons the service gives when that list is wrong each way."""
    by_label: dict[str, list[str]] = {}
    for allowed in (None, ["claude:no-such-model"]):
        document = made()
        document["router"]["allowed"] = allowed
        document["router"]["tiers"][0]["allowed"] = allowed
        document["jobs"]["plan"]["allowed"] = allowed
        for reason in ai_models.check(document, OTHERS):
            label = next((each for each in LABELS if reason.startswith(each)), None)
            assert label, f"a reason the test did not cause: {reason}"
            by_label.setdefault(label, []).append(reason)
    return by_label


def test_the_console_knows_each_way_the_service_refuses_an_allowed_list():
    wordings = re.findall(r'"([^"]+)"', _console("ALLOWED_WORDINGS"))
    patterns = [_pattern(w) for w in wordings]
    refused = _refused_lists()
    assert set(refused) == set(LABELS)
    for label, reasons in refused.items():
        matched = set()
        for reason in reasons:
            rest = re.sub(r"^:?\s*", "", reason[len(label) :])
            hits = [w for w, p in zip(wordings, patterns, strict=True) if p.match(rest)]
            assert len(hits) == 1, f"the console places this by none or several of its wordings: {reason}"
            matched |= set(hits)
        assert matched == set(wordings), f"{label}: the service no longer says {set(wordings) - matched}"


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
        {"name": "deep", "description": "Hard work", "models": [f"harness:pi-lean/{model}"], "allowed": [model]}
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
    "a job's model outside its allowed list": _set("jobs.size.models", ["claude:claude-haiku-4-5"]),
    "a job's allowed list the library does not know": _set("jobs.plan.allowed", ["claude:gone"]),
    "a tier's model that is not a harness pair": _set("router.tiers.0.models", ["claude:claude-sonnet-5-5"]),
    "a tier's model whose profile does not exist": _set(
        "router.tiers.0.models", ["harness:pi-gone/claude:claude-sonnet-5-5"]
    ),
    "a tier's model on a replaced engine": _set("router.tiers.0.models", ["harness:pi-lean/openai:gpt-6-sol"]),
    "a tier's allowed list missing": _set("router.tiers.0.allowed", None),
    "the classifiers' allowed list missing": _set("router.allowed", None),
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
        + ["default_tier", "classifier", "on_exhausted"]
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
