"""The panel and the save must agree, even when other edits land between the two."""

from copy import deepcopy
from dataclasses import replace

import pytest

from meta_harness import inbound
from meta_harness.config import ai_models
from meta_harness.config.catalog import Catalog
from meta_harness.config.replacements import Draft, preview, replaced, to_replace, usage

OLD = "claude:claude-opus-4-5"
NEW = "claude:claude-opus-5-5"
RETIRED = "claude:claude-opus-4-1"
GEMINI = "google-gemini:gemini-2.5-pro"
FLASH = "google-gemini:gemini-3.8-flash"
VOICE = "openai-realtime:gpt-realtime-2"
EMBED = "openai:text-embedding-3-small"


def test_rows_show_only_allowed_models_in_need_order_then_by_date(model_catalog: Catalog) -> None:
    models = model_catalog.models
    models[GEMINI] = replace(models[GEMINI], sunset_date="2000-01-01")
    models[OLD] = replace(models[OLD], sunset_date="2999-01-01")
    models[VOICE] = replace(models[VOICE], sunset_date=None)
    document = {"allowed": [VOICE, OLD, GEMINI, NEW, RETIRED, "missing:model"]}

    rows = to_replace(document, model_catalog)

    assert [row["model"]["name"] for row in rows] == [RETIRED, GEMINI, OLD, VOICE]
    assert [row["model"]["standing"] for row in rows] == ["retired", "overdue", "deprecated", "deprecated"]
    assert rows[1]["model"]["status"] == "deprecated", "a passed date does not change the provider's status"
    assert rows[0]["used_by"] == []
    assert rows[2]["choices"][0] == models[NEW].served()
    assert rows[3]["choices"] == [models["openai-realtime:gpt-realtime-2.1"].served()]


def test_a_model_must_work_for_every_use_and_its_provider_must_be_on(model_catalog: Catalog) -> None:
    document = {
        "allowed": [OLD, "openai-decisions"],
        "jobs": {"plan": {"models": [OLD]}, "report": {"models": [OLD]}},
        "router": {
            "tiers": [{"name": "complex", "models": [f"harness:p/{OLD}", f"harness:q/{OLD}"]}],
            "classifier": {
                "engine": "openai-decisions",
                "fallbacks": [{"engine": "claude", "model": "claude-opus-4-5"}],
            },
        },
    }
    models = model_catalog.models
    models[OLD] = replace(models[OLD], replacement=FLASH)
    models[NEW] = replace(models[NEW], kinds=("completions",))
    models["claude:claude-haiku-4-5"] = replace(models["claude:claude-haiku-4-5"], selectable=False)

    (row,) = to_replace(document, model_catalog)

    assert (
        row["used_by"]
        == usage(document)[OLD]
        == ["Plan a goal", "Report on work", "the complex tier", "the classifier"]
    )
    assert usage(document)["openai-decisions"] == ["the classifier"]
    choices = {m["name"] for m in row["choices"]}
    assert "openai-responses:gpt-6-sol" in choices, "a default classifier turns on its provider"
    assert choices.isdisjoint({OLD, RETIRED, NEW, FLASH, "openai-decisions", "claude:claude-haiku-4-5", EMBED})


def test_a_swap_keeps_the_first_occurrence_in_each_list_and_each_distinct_profile(model_catalog: Catalog) -> None:
    other = "claude:claude-haiku-5-5"
    document = {
        "allowed": [OLD, other, NEW, GEMINI, RETIRED],
        "jobs": {"plan": {"models": [OLD, other, NEW], "profile": "pi-plan"}, "report": {"models": [NEW, other, OLD]}},
        "router": {
            "tiers": [{"name": "complex", "models": [f"harness:p/{OLD}", f"harness:q/{NEW}", f"harness:p/{NEW}"]}],
            "classifier": {
                "engine": "claude",
                "model": "claude-opus-4-5",
                "timeout_seconds": 12,
                "fallbacks": [
                    {"engine": "claude", "model": "claude-opus-5-5", "timeout_seconds": 7},
                    {"engine": "google-gemini", "model": "gemini-2.5-pro", "timeout_seconds": 3},
                ],
            },
        },
    }
    before = deepcopy(document)

    changed, note = replaced(document, {OLD: NEW, GEMINI: FLASH, RETIRED: None}, model_catalog)

    assert document == before
    assert changed["allowed"] == [NEW, other, FLASH]
    assert changed["jobs"] == {
        "plan": {"models": [NEW, other], "profile": "pi-plan"},
        "report": {"models": [NEW, other]},
    }
    assert changed["router"]["tiers"][0]["models"] == [f"harness:p/{NEW}", f"harness:q/{NEW}"]
    assert changed["router"]["classifier"] == {
        "engine": "claude",
        "model": "claude-opus-5-5",
        "timeout_seconds": 12,
        "fallbacks": [{"engine": "google-gemini", "model": "gemini-3.8-flash", "timeout_seconds": 3}],
    }
    assert note == f"Replaced {OLD} with {NEW}. Replaced {GEMINI} with {FLASH}. Removed {RETIRED} from allowed models."


def test_a_classifier_can_switch_engines_but_needs_an_active_named_model(model_catalog: Catalog) -> None:
    document = {
        "allowed": [OLD, EMBED],
        "router": {"classifier": {"engine": "claude", "model": "claude-opus-4-5", "timeout_seconds": 3}},
    }
    (row,) = to_replace(document, model_catalog)
    choices = {m["name"] for m in row["choices"]}
    assert "openai-decisions:gpt-6-luna" in choices
    assert choices.isdisjoint({"openai-decisions", "openai:gpt-6-sol"})

    changed, _ = replaced(document, {OLD: "openai-decisions:gpt-6-luna"}, model_catalog)

    assert changed["allowed"] == ["openai-decisions:gpt-6-luna", EMBED]
    assert changed["router"]["classifier"] == {
        "engine": "openai-decisions",
        "model": "gpt-6-luna",
        "timeout_seconds": 3,
    }


@pytest.mark.parametrize("choice", ["openai-decisions", "openai:gpt-6-sol"])
def test_a_classifier_swap_refuses_defaults_and_hidden_aliases(model_catalog: Catalog, choice: str) -> None:
    document = {
        "allowed": [OLD, EMBED],
        "router": {"classifier": {"engine": "claude", "model": "claude-opus-4-5"}},
    }
    with pytest.raises(inbound.Refused) as err:
        replaced(document, {OLD: choice}, model_catalog)
    assert err.value.reasons[0].startswith(f"{OLD}:")


def test_the_inherited_embedding_model_is_in_use_and_the_swap_becomes_the_jobs_only_model(
    model_catalog: Catalog,
) -> None:
    model_catalog.models[EMBED] = replace(model_catalog.models[EMBED], status="deprecated")
    document = ai_models.upgraded(
        {"jobs": {"similar_goals": {"models": []}}}, planning={"similar_goals": {"model": EMBED}}
    )
    row = next(row for row in to_replace(document, model_catalog) if row["model"]["name"] == EMBED)
    assert row["used_by"] == ["Find similar goals", "Match what a person asks for"]

    changed, _ = replaced(document, {EMBED: "openai:text-embedding-3-large"}, model_catalog)

    assert changed["jobs"]["similar_goals"]["models"] == ["openai:text-embedding-3-large"]
    assert EMBED not in changed["allowed"] and "openai:text-embedding-3-large" in changed["allowed"]


@pytest.mark.parametrize("choice", [OLD, RETIRED, "missing:model", EMBED, "openai-decisions:gpt-6-luna", ""])
def test_a_choice_missing_from_the_row_cannot_be_saved(model_catalog: Catalog, choice: str) -> None:
    document = {"allowed": [OLD, EMBED], "jobs": {"report": {"models": [OLD]}}}
    (row,) = to_replace(document, model_catalog)
    assert choice not in {m["name"] for m in row["choices"]}

    with pytest.raises(inbound.Refused) as err:
        replaced(document, {OLD: choice}, model_catalog)

    assert err.value.reasons[0].startswith(f"{OLD}:")


def test_stale_choices_refuse_the_whole_edit_and_name_each_bad_row(model_catalog: Catalog) -> None:
    opened = {"allowed": [OLD, FLASH, RETIRED, VOICE]}
    changes = {OLD: FLASH, RETIRED: None, VOICE: "openai-realtime:gpt-realtime-2.1"}
    replaced(opened, changes, model_catalog)
    active = {"allowed": [OLD, RETIRED, VOICE], "jobs": {"report": {"models": [RETIRED]}}}
    before = deepcopy(active)

    with pytest.raises(inbound.Refused) as err:
        replaced(active, changes, model_catalog)

    assert active == before
    disabled, in_use = err.value.reasons
    assert disabled.startswith(f"{OLD}:") and "Allowed models" in disabled
    assert in_use.startswith(f"{RETIRED}:") and "Report on work" in in_use


def test_a_suggested_model_that_loses_active_status_cannot_be_saved(model_catalog: Catalog) -> None:
    document = {"allowed": [OLD]}
    (row,) = to_replace(document, model_catalog)
    assert row["choices"][0]["name"] == NEW
    model_catalog.models[NEW] = replace(model_catalog.models[NEW], status="deprecated")

    with pytest.raises(inbound.Refused) as err:
        replaced(document, {OLD: NEW}, model_catalog)
    assert err.value.reasons[0].startswith(f"{OLD}:") and "active" in err.value.reasons[0]


def test_a_missing_key_blocks_an_allowed_replacement_but_not_a_swap_away_from_that_provider(
    model_catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = {"allowed": [OLD, NEW, FLASH], "jobs": {"report": {"models": [OLD]}}, "router": {"tiers": []}}
    draft = Draft.model_validate(document)
    assert NEW in preview(draft, OLD, None, model_catalog)["choices"]
    monkeypatch.delenv("ANTHROPIC_API_KEY")

    (row,) = to_replace(document, model_catalog)
    assert {m["name"] for m in row["choices"]} == {FLASH}
    assert preview(draft, OLD, None, model_catalog)["choices"] == [FLASH]
    with pytest.raises(inbound.Refused):
        preview(draft, OLD, NEW, model_catalog)
    with pytest.raises(inbound.Refused):
        replaced(document, {OLD: NEW}, model_catalog)
    assert replaced(document, {OLD: FLASH}, model_catalog)[0]["jobs"]["report"]["models"] == [FLASH]


def test_a_suggestion_without_a_limit_stops_qualifying_when_a_tier_uses_the_old_model(model_catalog: Catalog) -> None:
    model_catalog.models[FLASH] = replace(model_catalog.models[FLASH], coding_output_limit=None)
    document = {"allowed": [GEMINI, NEW], "jobs": {"report": {"models": [GEMINI]}}}
    (row,) = to_replace(document, model_catalog)
    assert row["choices"][0]["name"] == FLASH
    assert replaced(document, {GEMINI: FLASH}, model_catalog)[0]["jobs"]["report"]["models"] == [FLASH]

    active = {**document, "router": {"tiers": [{"name": "easy", "models": [f"harness:p/{GEMINI}"]}]}}
    (row,) = to_replace(active, model_catalog)
    choices = {choice["name"] for choice in row["choices"]}
    assert FLASH not in choices and NEW in choices
    with pytest.raises(inbound.Refused) as err:
        replaced(active, {GEMINI: FLASH}, model_catalog)
    assert err.value.reasons == [f"{GEMINI}: {FLASH} has no coding output limit. Pick another model."]


def test_rows_left_blank_stay_as_they_were(model_catalog: Catalog) -> None:
    document = {"allowed": [OLD, VOICE], "jobs": {"talk": {"models": [VOICE]}}}

    changed, _ = replaced(document, {OLD: NEW}, model_catalog)

    assert changed == {**document, "allowed": [NEW, VOICE]}
    (remaining,) = to_replace(changed, model_catalog)
    assert remaining["model"]["name"] == VOICE


def test_an_empty_selection_cannot_make_a_new_version(model_catalog: Catalog) -> None:
    with pytest.raises(inbound.Refused, match="Pick at least one"):
        replaced({"allowed": [OLD]}, {}, model_catalog)


@pytest.mark.parametrize("old", [NEW, RETIRED, "unlisted:model"])
def test_a_source_that_no_longer_has_a_row_cannot_be_removed(model_catalog: Catalog, old: str) -> None:
    with pytest.raises(inbound.Refused) as err:
        replaced({"allowed": [NEW, "unlisted:model"]}, {old: None}, model_catalog)
    assert err.value.reasons[0].startswith(f"{old}:")


def test_no_catalog_means_no_rows_or_edits() -> None:
    document = {"allowed": [OLD]}
    assert to_replace(document, None) == []
    with pytest.raises(inbound.Refused) as err:
        replaced(document, {OLD: NEW}, None)
    assert err.value.reasons[0].startswith(f"{OLD}:")


def test_preview_uses_the_draft_for_every_assignment_and_keeps_the_first_profile_and_timeout(
    model_catalog: Catalog,
) -> None:
    next_model = "claude:claude-opus-5-6"
    draft = Draft.model_validate(
        {
            "allowed": [NEW, next_model, "claude:claude-sonnet-5-5"],
            "jobs": {
                "plan": {"models": [NEW, next_model], "profile": "pi-plan"},
                "pr_review": {"models": ["claude:claude-sonnet-5-5"]},
            },
            "router": {
                "tiers": [
                    {
                        "name": "easy",
                        "models": [f"harness:p/{NEW}", f"harness:q/{next_model}", f"harness:p/{next_model}"],
                    }
                ],
                "classifier": {
                    "engine": "claude",
                    "model": "claude-opus-5-5",
                    "timeout_seconds": 3,
                    "fallbacks": [{"engine": "claude", "model": "claude-opus-5-6"}],
                },
            },
        }
    )
    assert next_model in preview(draft, NEW, None, model_catalog)["choices"]
    changed = preview(draft, NEW, next_model, model_catalog)["document"]
    assert changed["allowed"] == [next_model, "claude:claude-sonnet-5-5"]
    assert changed["jobs"]["plan"] == {"models": [next_model], "profile": "pi-plan"}
    assert changed["router"]["tiers"][0]["models"] == [f"harness:p/{next_model}", f"harness:q/{next_model}"]
    assert changed["router"]["classifier"] == {
        "engine": "claude",
        "model": "claude-opus-5-6",
        "timeout_seconds": 3,
        "fallbacks": [],
    }


def test_preview_protects_the_only_usable_classifier_even_when_no_classifier_runs(model_catalog: Catalog) -> None:
    other = "claude:claude-opus-5-6"
    model_catalog.models[other] = replace(model_catalog.models[other], kinds=("completions",))
    draft = Draft.model_validate({"allowed": [NEW], "jobs": {"plan": {"models": [NEW]}}, "router": {"tiers": []}})
    assert other not in preview(draft, NEW, None, model_catalog)["choices"]
    with pytest.raises(inbound.Refused):
        preview(draft, NEW, other, model_catalog)
    draft.allowed.append("claude")
    assert other in preview(draft, NEW, None, model_catalog)["choices"]


def test_preview_checks_the_latest_coding_limit_only_for_a_tier(model_catalog: Catalog) -> None:
    draft = Draft.model_validate(ai_models.seed())
    other = "claude:claude-opus-5-6"
    assert other in preview(draft, NEW, None, model_catalog)["choices"]
    model_catalog.models[other] = replace(model_catalog.models[other], coding_output_limit=None)
    assert other not in preview(draft, NEW, None, model_catalog)["choices"]
    with pytest.raises(inbound.Refused):
        preview(draft, NEW, other, model_catalog)
    assert other in preview(draft, "claude:claude-haiku-4-5", None, model_catalog)["choices"]


def test_preview_follows_the_providers_in_the_draft_and_preserves_unfinished_edits(model_catalog: Catalog) -> None:
    draft = Draft.model_validate(
        {
            "allowed": [OLD],
            "jobs": {"plan": {"models": [OLD]}, "report": {"models": [NEW, NEW]}},
            "router": {"tiers": [], "classifier": {"instructions": OLD}},
        }
    )
    assert FLASH not in preview(draft, OLD, None, model_catalog)["choices"]
    draft.allowed.append("google-gemini-decisions")
    assert FLASH in preview(draft, OLD, None, model_catalog)["choices"]
    changed = preview(draft, OLD, FLASH, model_catalog)["document"]
    assert changed["jobs"]["report"]["models"] == [NEW, NEW]
    assert changed["router"]["classifier"] == {"instructions": OLD}
