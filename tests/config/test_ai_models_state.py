"""What the AI models page shows for a version: what may go in each place, the warnings with their fixes, and the
place each problem and warning is about (config/ai_models.py `choices`, `warnings`, `state`). The rows of what can be
replaced are in tests/config/test_replacements.py, and the routes in tests/config/test_config.py."""

from copy import deepcopy
from dataclasses import replace

import pytest

from meta_harness.config import ai_models, catalog

from .test_ai_models import OTHERS, made

pytestmark = pytest.mark.usefixtures("model_catalog")

OPUS, SONNET = "claude:claude-opus-5-5", "claude:claude-sonnet-5-5"
SOL, OLD_LUNA = "openai-responses:gpt-6-sol", "openai-responses:gpt-5.6-luna"
FLASH = "google-gemini:gemini-3.8-flash"
REVIEW = "job:pr_review"


def _one(*providers: str, people: int = 1) -> dict[frozenset[str], int]:
    """People who hold exactly these providers' keys."""
    return {frozenset(providers): people}


def _with_tiers(**models: list[str]) -> dict:
    """The first version with these tiers, each on the one profile, and its models in order."""
    document = made()
    (tier,) = document["router"]["tiers"]
    document["router"]["tiers"] = [{**deepcopy(tier), "name": name, "models": found} for name, found in models.items()]
    document["router"]["tiers"][0]["profile"] = "pi-lean"
    return ai_models.normalized(document)


def _warned(document: dict, holders: dict[frozenset[str], int]) -> list[tuple[str, str]]:
    return [(w["at"], w["says"]) for w in ai_models.warnings(document, catalog.current(), holders)]


def test_a_place_is_offered_each_active_model_with_a_key_the_newest_first_and_older_versions_marked(
    model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = ai_models.choices("completions", model_catalog)
    older = {row["name"] for row in rows if row["older"]}

    assert older == {"claude:claude-haiku-4-5", OPUS, SONNET, OLD_LUNA, SOL}
    assert [row["older"] for row in rows] == sorted(row["older"] for row in rows), "the newest of each comes first"
    names = {row["name"] for row in rows}
    assert {"claude:claude-opus-5-6", "openai-responses:gpt-6.1-sol", FLASH} <= names - older
    # A model going away, one the deployment has no key for and a name kept for a saved classifier are not offered.
    assert names.isdisjoint({"claude:claude-opus-4-5", "google-gemini:gemini-2.5-pro", "openai:gpt-6-sol"})
    assert "openai-decisions" in {row["name"] for row in ai_models.choices("classification", model_catalog)}
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert not any(row["name"].startswith("claude:") for row in ai_models.choices("completions", model_catalog))
    assert ai_models.choices("completions", None) == []


def test_the_first_version_warns_nobody_while_nobody_holds_only_one_providers_key() -> None:
    assert ai_models.warnings(made(), catalog.current(), {}) == []
    # A person with a key for a model of each tier, and another of that provider to review it, lacks nothing.
    assert ai_models.warnings(made(), catalog.current(), _one("anthropic")) == []


@pytest.mark.parametrize(
    ("holders", "who"),
    [
        (_one("google"), "1 person has only a Google key."),
        (_one("openai", people=3), "3 people have only an OpenAI key."),
        # Keys for two providers, neither of them in the tier: they are affected all the same.
        (_one("google", "openai"), "1 person has only Google and OpenAI keys."),
        (_one("google", "openai", people=2), "2 people have only Google and OpenAI keys."),
    ],
)
def test_a_tier_with_no_model_a_person_can_run_warns_with_who_and_how_many(
    holders: dict[frozenset[str], int], who: str
) -> None:
    assert _warned(made(), holders) == [("tier:standard", f"{who} Muxxy can't run their standard tasks.")]


def test_a_missing_reviewer_warns_only_when_a_person_is_left_without_reviews() -> None:
    document = made()
    document["jobs"]["pr_review"]["models"] = [SOL]
    says = "1 person has only an Anthropic key. Their pull requests would get no reviews."

    assert ai_models.check(document, OTHERS) == [], "it stops no save"
    assert _warned(document, {}) == []
    assert _warned(document, _one("anthropic")) == [(REVIEW, says)]
    # With a key of the reviewer's provider too, their work is reviewed.
    assert _warned(document, _one("anthropic", "openai")) == []


def test_the_review_fix_adds_one_coding_model_when_that_is_enough_and_otherwise_all_of_them() -> None:
    document = _with_tiers(easy=[SONNET], standard=[OPUS])
    document["jobs"]["pr_review"]["models"] = [OPUS, SOL]

    (warning,) = ai_models.warnings(document, catalog.current(), _one("anthropic"))

    assert warning["at"] == REVIEW
    assert warning["fix"]["label"] == "Add claude-sonnet-5-5 to Review a pull request"
    assert warning["fix"]["document"]["jobs"]["pr_review"]["models"] == [OPUS, SOL, SONNET]
    assert _warned(warning["fix"]["document"], _one("anthropic")) == [], "the fix ends the warning"
    # A model never reviews its own work, so with no reviewer of theirs it takes both.
    document["jobs"]["pr_review"]["models"] = [SOL]
    (warning,) = ai_models.warnings(document, catalog.current(), _one("anthropic"))
    assert warning["fix"]["label"] == "Add claude-sonnet-5-5 and claude-opus-5-5 to Review a pull request"
    assert warning["fix"]["document"]["jobs"]["pr_review"]["models"] == [SOL, SONNET, OPUS]
    assert _warned(warning["fix"]["document"], _one("anthropic")) == []
    # One coding model cannot review itself: the page opens the picker.
    alone = _with_tiers(standard=[SONNET])
    alone["jobs"]["pr_review"]["models"] = [SOL]
    (warning,) = ai_models.warnings(alone, catalog.current(), _one("anthropic"))
    assert warning["fix"] == {"label": "Add a model to Review a pull request", "document": None}


def test_the_tier_fix_adds_the_newest_model_another_tier_uses_and_with_none_opens_the_picker(
    model_catalog: catalog.Catalog,
) -> None:
    document = _with_tiers(easy=[SONNET], standard=[SONNET, OLD_LUNA, SOL])
    document["jobs"]["pr_review"]["models"] = [OPUS, SOL, OLD_LUNA]

    (warning,) = ai_models.warnings(document, model_catalog, _one("openai"))

    assert (warning["at"], warning["fix"]["label"]) == ("tier:easy", "Add gpt-6-sol to Easy tasks")
    easy = warning["fix"]["document"]["router"]["tiers"][0]
    assert easy["models"] == [f"harness:pi-lean/{SONNET}", f"harness:pi-lean/{SOL}"] and "profile" not in easy
    assert _warned(warning["fix"]["document"], _one("openai")) == []
    # A model going away is not added: the next newest that another tier uses is.
    model_catalog.models[SOL] = replace(model_catalog.models[SOL], status="deprecated")
    (warning,) = ai_models.warnings(document, model_catalog, _one("openai"))
    assert warning["fix"]["label"] == "Add gpt-5.6-luna to Easy tasks"
    # No tier uses a model of theirs.
    (warning,) = ai_models.warnings(document, model_catalog, _one("google"))[:1]
    assert warning["fix"] == {"label": "Add a model to Easy tasks", "document": None}


def test_every_problem_and_warning_names_a_place_the_state_lists() -> None:
    document = made()
    document["jobs"]["plan"]["models"] = []
    document["jobs"]["pr_review"]["models"] = [SOL]
    document["router"]["tiers"][0]["models"] = ["harness:pi-lean/claude:not-a-model", f"harness:pi-lean/{SONNET}"]

    state = ai_models.state(document, OTHERS, catalog.current(), _one("anthropic"))

    places = {place["at"]: place for place in state["places"]}
    assert list(places)[:2] == ["tier:standard", "job:plan"] and list(places)[-1] == "classifier"
    assert {problem["at"] for problem in state["problems"]} == {"tier:standard", "job:plan"}
    assert [warning["at"] for warning in state["warnings"]] == [REVIEW]
    assert all(problem["says"] for problem in state["problems"])
    # The page speaks bare names: a tier's models carry no profile, which it has once.
    assert places["tier:standard"]["models"] == ["claude:not-a-model", SONNET]
    assert places["tier:standard"]["profile"] == "pi-lean" and places["job:size"]["profile"] is None
    assert (places["job:talk"]["many"], places["job:talk"]["optional"]) == (False, True)
    assert {row["name"] for row in places["job:talk"]["choices"]} == {"openai-realtime:gpt-realtime-2.1"}


def test_search_goals_alone_is_marked_as_changed_by_a_replacement_and_a_draft_that_changes_it_has_a_problem(
    model_catalog: catalog.Catalog,
) -> None:
    active = made()
    draft = deepcopy(active)
    for key in ("similar_goals", "talk_find"):
        draft["jobs"][key]["models"] = ["openai:text-embedding-3-large"]

    state = ai_models.state(draft, OTHERS, model_catalog, {}, ai_models.Snapshot(active, model_catalog))

    assert [place["at"] for place in state["places"] if place["replace_only"]] == ["job:similar_goals"]
    # The job the page gives no menu is the one a save refuses. The other embedding job takes its new model.
    assert state["problems"] == [{"at": "job:similar_goals", "says": ai_models.EMBEDDING_CHANGE}]


def test_a_draft_too_broken_to_read_says_why_and_shows_no_places() -> None:
    state = ai_models.state({"jobs": []}, OTHERS, catalog.current(), _one("anthropic"))

    assert state["places"] == [] and state["warnings"] == [] and state["offers"] == []
    assert [problem["at"] for problem in state["problems"]] == [""]
