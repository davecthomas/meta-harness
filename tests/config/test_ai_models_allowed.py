# Created by the meta-harness in run t-f3ebf636cff3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Each job keeps its own allowed models: the conversion of the old list, and what the check refuses."""

import re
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


def test_a_completion_model_in_the_embedding_jobs_list_is_refused():
    document = made()
    document["jobs"]["similar_goals"]["allowed"].append("claude:claude-haiku-4-5")

    assert any("Find similar goals" in r for r in ai_models.check(document, OTHERS))


def test_the_page_tells_which_models_fit_each_job():
    jobs = {j["key"]: set(j["known"]) for j in ai_models.page()["jobs"]}

    assert "openai:text-embedding-3-small" in jobs["similar_goals"]
    assert "openai:text-embedding-3-small" not in jobs["plan"]
    assert "claude:claude-opus-5-5" in jobs["plan"]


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
