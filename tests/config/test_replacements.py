"""What can be replaced among the models in use, and the one swap: the page's rows and the save must agree, even when
other edits land between the two."""

import json
from copy import deepcopy
from dataclasses import replace as changed_model
from pathlib import Path

import pytest

from meta_harness import inbound
from meta_harness.config import ai_models
from meta_harness.config.catalog import Catalog
from meta_harness.config.replacements import Draft, offers, preview, replace, replace_all, swapped, to_replace, usage

OLD = "claude:claude-opus-4-5"
NEW = "claude:claude-opus-5-5"
NEWEST = "claude:claude-opus-5-6"
RETIRED = "claude:claude-opus-4-1"
GEMINI = "google-gemini:gemini-2.5-pro"
FLASH = "google-gemini:gemini-3.8-flash"
VOICE = "openai-realtime:gpt-realtime-2"
EMBED = "openai:text-embedding-3-small"
SOL = "openai-responses:gpt-6-sol"
LUNA = "openai-responses:gpt-6-luna"

# The offer each model the gateway's list names gets while it is in use: the newer model, or none. The provider's own
# recommendation comes first when the list has it. Otherwise it is the newest active model of the same provider whose
# name is the same once the version is taken out.
OFFERED: dict[str, str | None] = {
    "claude-haiku-4-5": "claude-haiku-5-5",
    "claude-haiku-5-5": None,
    # Its recommendation, claude-opus-5, is not in the list, so the newest of its family is offered.
    "claude-opus-4-1": "claude-opus-5-6",
    # The provider recommends 5-5, though 5-6 is newer.
    "claude-opus-4-5": "claude-opus-5-5",
    # A date in the name: no offer, and no other model is offered it.
    "claude-opus-4-5-20251101": None,
    "claude-opus-5-5": "claude-opus-5-6",
    "claude-opus-5-6": None,
    "claude-sonnet-4-5": "claude-sonnet-5-5",
    "claude-sonnet-5-5": "claude-sonnet-5-6",
    "claude-sonnet-5-6": None,
    "deepseek.v3.2": None,
    # Muxxy has no work for an image model.
    "gemini-2.5-flash-image": None,
    "gemini-2.5-pro": "gemini-3.8-flash",
    "gemini-3.8-flash": None,
    "gemini-decision-1": None,
    # An embedding model gets no newer version offered.
    "gemini-embedding-2": None,
    # Its recommendation is not in the list and no other model shares its name.
    "gpt-5.1": None,
    "gpt-5.6-luna": "gpt-6-luna",
    "gpt-6-luna": None,
    # A dotted version is newer, and another model of the same number is another model.
    "gpt-6-sol": "gpt-6.1-sol",
    "gpt-6.1-sol": None,
    "gpt-realtime-2": "gpt-realtime-2.1",
    "gpt-realtime-2.1": None,
    "text-embedding-3-large": None,
    "text-embedding-3-small": None,
    # No number in the name.
    "jev-latest": None,
    "voyage-4": None,
}
JOB_OF = {"completions": "report", "embedding": "similar_goals", "speech": "talk"}


def _in_use(names: list[str], current: Catalog) -> dict:
    """A document that uses each name in a place that needs one of its kinds of work."""
    document: dict = {"jobs": {}, "router": {"tiers": []}}
    classify = []
    for name in names:
        kind = next((kind for kind in JOB_OF if kind in current.models[name].kinds), "classification")
        if kind == "classification":
            engine, _, model = name.partition(":")
            classify.append({"engine": engine, "model": model})
        else:
            document["jobs"].setdefault(JOB_OF[kind], {"models": []})["models"].append(name)
    if classify:
        document["router"]["classifier"] = {**classify[0], "fallbacks": classify[1:]}
    return document


@pytest.mark.usefixtures("extra_model_providers")
def test_every_model_the_gateway_lists_gets_the_offer_the_table_names_or_none(model_catalog: Catalog) -> None:
    listed = json.loads(Path(__file__).with_name("gateway_catalog.json").read_text())["models"]
    assert {entry["model"] for entry in listed} == set(OFFERED), "each name in the fixture has its row in the table"
    for model, expected in OFFERED.items():
        names = [name for name, found in model_catalog.models.items() if found.model == model and not found.hidden]
        rows = [offer.served() for offer in offers(_in_use(names, model_catalog), model_catalog)] if names else []
        assert {row["to"] for row in rows if row["model"] == model} <= {expected}, model
        assert bool(expected) == any(row["to"] for row in rows), model


def test_one_row_covers_a_model_under_every_engine_and_a_place_whose_engine_lacks_the_newer_one_keeps_it(
    model_catalog: Catalog,
) -> None:
    models = model_catalog.models
    models["openai-responses:gpt-6.1-luna"] = changed_model(
        models[LUNA], name="openai-responses:gpt-6.1-luna", model="gpt-6.1-luna"
    )
    classifier = "openai-decisions:gpt-6-luna"
    document = {
        "jobs": {"size": {"models": [LUNA]}},
        "router": {"tiers": [], "classifier": {"engine": "openai-decisions", "model": "gpt-6-luna"}},
    }

    (row,) = [offer.served() for offer in offers(document, model_catalog)]

    assert (row["model"], row["to"], row["names"]) == ("gpt-6-luna", "gpt-6.1-luna", [LUNA, classifier])
    assert row["swap"] == {LUNA: "openai-responses:gpt-6.1-luna"}
    assert row["used_by"] == [{"at": "job:size", "name": "Size an issue"}, {"at": "classifier", "name": "Classifiers"}]
    assert row["keeps"] == [{"at": "classifier", "name": "Classifiers"}]
    # With the newer model on the classifier's engine too, the one row swaps both.
    models["openai-decisions:gpt-6.1-luna"] = changed_model(
        models[classifier], name="openai-decisions:gpt-6.1-luna", model="gpt-6.1-luna"
    )
    (row,) = [offer.served() for offer in offers(document, model_catalog)]
    assert row["swap"] == {LUNA: "openai-responses:gpt-6.1-luna", classifier: "openai-decisions:gpt-6.1-luna"}
    assert row["keeps"] == []


def test_a_row_says_both_prices_and_whether_it_costs_less_the_same_or_more_and_replace_all_leaves_out_more(
    model_catalog: Catalog,
) -> None:
    haiku, sonnet = "claude:claude-haiku-4-5", "claude:claude-sonnet-5-5"
    document = {"jobs": {"report": {"models": [haiku, sonnet, SOL, "claude:claude-opus-5-6"]}}}

    found = offers(document, model_catalog)
    rows = {row["model"]: row for row in (offer.served() for offer in found)}

    assert {model: (row["to"], row["costs"]) for model, row in rows.items()} == {
        "claude-haiku-4-5": ("claude-haiku-5-5", "less"),
        "claude-sonnet-5-5": ("claude-sonnet-5-6", "same"),
        "gpt-6-sol": ("gpt-6.1-sol", "more"),
    }
    assert list(rows) == ["claude-haiku-4-5", "claude-sonnet-5-5", "gpt-6-sol"], "the cheapest swap first"
    assert rows["gpt-6-sol"]["price"] == {"input_per_1m": "2.00", "output_per_1m": "10.00"}
    assert rows["gpt-6-sol"]["to_price"] == {"input_per_1m": "2.50", "output_per_1m": "12.00"}
    assert replace_all(found) == {haiku: "claude:claude-haiku-5-5", sonnet: "claude:claude-sonnet-5-6"}
    # A model with an unknown price is replaced only by its own button.
    model_catalog.models["claude:claude-haiku-5-5"] = changed_model(
        model_catalog.models["claude:claude-haiku-5-5"], input_per_1m=None
    )
    assert haiku not in replace_all(offers(document, model_catalog))


def test_models_going_away_come_first_by_need_then_date_each_with_its_standing(model_catalog: Catalog) -> None:
    models = model_catalog.models
    models[GEMINI] = changed_model(models[GEMINI], sunset_date="2000-01-01")
    models[OLD] = changed_model(models[OLD], sunset_date="2999-01-01")
    models[VOICE] = changed_model(models[VOICE], sunset_date=None)
    document = {
        "allowed": ["missing:model"],
        "jobs": {"report": {"models": [OLD, GEMINI, NEW, RETIRED, "missing:model"]}, "talk": {"models": [VOICE]}},
    }

    rows = [offer.served() for offer in offers(document, model_catalog)]

    assert [(row["model"], row["standing"]) for row in rows] == [
        ("claude-opus-4-1", "retired"),
        ("gemini-2.5-pro", "overdue"),
        ("claude-opus-4-5", "deprecated"),
        ("gpt-realtime-2", "deprecated"),
        ("claude-opus-5-5", None),
    ]
    assert rows[1]["sunset_date"] == "2000-01-01"
    # The earlier page's rows are the same ones, by each engine's name.
    old_rows = to_replace(document, model_catalog)
    assert [row["model"]["name"] for row in old_rows] == [RETIRED, GEMINI, OLD, VOICE]
    assert old_rows[1]["model"]["status"] == "deprecated", "a passed date does not change the provider's status"
    assert old_rows[2]["choices"][0] == models[NEW].served()
    assert old_rows[3]["choices"] == [models["openai-realtime:gpt-realtime-2.1"].served()]


def test_a_model_going_away_with_no_newer_version_is_picked_from_what_fits_every_use(model_catalog: Catalog) -> None:
    document = {
        "jobs": {"plan": {"models": [OLD]}, "report": {"models": [OLD]}},
        "router": {
            "tiers": [{"name": "complex", "models": [f"harness:p/{OLD}"]}],
            "classifier": {
                "engine": "openai-decisions",
                "fallbacks": [{"engine": "claude", "model": "claude-opus-4-5"}],
            },
        },
    }
    models = model_catalog.models
    models[OLD] = changed_model(models[OLD], replacement=FLASH)
    for name in (NEW, NEWEST):
        models[name] = changed_model(models[name], kinds=("completions",))
    models["claude:claude-haiku-4-5"] = changed_model(models["claude:claude-haiku-4-5"], selectable=False)

    (row,) = [offer.served() for offer in offers(document, model_catalog)]

    assert (row["to"], row["swap"], row["standing"]) == ("gemini-3.8-flash", {OLD: FLASH}, "deprecated")
    assert usage(document)[OLD] == ["Plan a goal", "Report on work", "the complex tier", "the classifier"]
    assert usage(document)["openai-decisions"] == ["the classifier"]
    # With no recommendation that fits, the row lists what does.
    models[OLD] = changed_model(models[OLD], replacement=None)
    (row,) = [offer.served() for offer in offers(document, model_catalog)]
    assert row["to"] is None and row["swap"] == {} and SOL in row["choices"]
    assert set(row["choices"]).isdisjoint({OLD, RETIRED, NEW, "openai-decisions", "claude:claude-haiku-4-5", EMBED})


def test_the_swap_changes_every_job_tier_and_classifier_and_keeps_the_first_of_a_repeat(model_catalog: Catalog) -> None:
    other = "claude:claude-haiku-5-5"
    document = {
        "allowed": [OLD, "anything:else"],
        "jobs": {"plan": {"models": [OLD, other, NEW], "profile": "pi-plan"}, "report": {"models": [NEW, other, OLD]}},
        "router": {
            "tiers": [
                {"name": "complex", "models": [f"harness:p/{OLD}", f"harness:q/{NEW}", f"harness:p/{NEW}"]},
                {"name": "easy", "models": [f"harness:p/{other}", f"harness:q/{other}"]},
            ],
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

    changed, note = replace(document, {OLD: NEW, GEMINI: FLASH}, model_catalog)

    assert document == before
    assert changed == swapped(document, {OLD: NEW, GEMINI: FLASH})
    assert changed["jobs"] == {
        "plan": {"models": [NEW, other], "profile": "pi-plan"},
        "report": {"models": [NEW, other]},
    }
    # A changed tier is saved on its one profile. A tier the swap leaves alone stays as saved.
    assert changed["router"]["tiers"][0]["models"] == [f"harness:p/{NEW}"]
    assert changed["router"]["tiers"][1]["models"] == [f"harness:p/{other}"]
    assert changed["router"]["classifier"] == {
        "engine": "claude",
        "model": "claude-opus-5-5",
        "timeout_seconds": 12,
        "fallbacks": [{"engine": "google-gemini", "model": "gemini-3.8-flash", "timeout_seconds": 3}],
    }
    assert changed["allowed"] == ai_models.named(changed), "the stored list is what the version uses"
    assert note == f"Replaced {OLD} with {NEW}. Replaced {GEMINI} with {FLASH}."


def test_a_classifier_can_switch_engines_but_needs_an_active_named_model(model_catalog: Catalog) -> None:
    document = {
        "jobs": {},
        "router": {"tiers": [], "classifier": {"engine": "claude", "model": "claude-opus-4-5", "timeout_seconds": 3}},
    }
    (row,) = to_replace(document, model_catalog)
    choices = {m["name"] for m in row["choices"]}
    assert "openai-decisions:gpt-6-luna" in choices
    assert choices.isdisjoint({"openai-decisions", "openai:gpt-6-sol"})

    changed, _ = replace(document, {OLD: "openai-decisions:gpt-6-luna"}, model_catalog)

    assert changed["router"]["classifier"] == {
        "engine": "openai-decisions",
        "model": "gpt-6-luna",
        "timeout_seconds": 3,
    }
    for choice in ("openai-decisions", "openai:gpt-6-sol"):
        with pytest.raises(inbound.Refused) as err:
            replace(document, {OLD: choice}, model_catalog)
        assert err.value.reasons[0].startswith(f"{OLD}:")


def test_the_inherited_embedding_model_is_in_use_and_the_swap_becomes_the_jobs_only_model(
    model_catalog: Catalog,
) -> None:
    model_catalog.models[EMBED] = changed_model(model_catalog.models[EMBED], status="deprecated")
    document = ai_models.upgraded(
        {"jobs": {"similar_goals": {"models": []}}}, planning={"similar_goals": {"model": EMBED}}
    )
    row = next(row for row in to_replace(document, model_catalog) if row["model"]["name"] == EMBED)
    assert row["used_by"] == ["Search goals", "Match what a person asks for"]
    (served,) = [offer.served() for offer in offers(document, model_catalog) if offer.uses[0].model.name == EMBED]
    assert served["to"] is None and "openai:text-embedding-3-large" in served["choices"]

    changed, _ = replace(document, {EMBED: "openai:text-embedding-3-large"}, model_catalog)

    assert changed["jobs"]["similar_goals"]["models"] == ["openai:text-embedding-3-large"]


@pytest.mark.parametrize(
    ("old", "jobs", "alone"),
    [
        (EMBED, ["similar_goals"], True),
        (EMBED, ["similar_goals", "talk_find"], True),
        # An embedding model that Search goals does not use is a model like any other.
        (EMBED, ["talk_find"], False),
        (OLD, ["report", "plan"], False),
    ],
)
def test_an_offer_says_its_replacement_saves_alone_only_when_search_goals_uses_the_model(
    model_catalog: Catalog, old: str, jobs: list[str], alone: bool
) -> None:
    model_catalog.models[old] = changed_model(model_catalog.models[old], status="deprecated")
    document = {"jobs": {key: {"models": [old]} for key in jobs}}

    (row,) = [offer.served() for offer in offers(document, model_catalog)]

    assert row["saves_alone"] is alone


@pytest.mark.parametrize("choice", [OLD, RETIRED, "missing:model", EMBED, "openai-decisions:gpt-6-luna", ""])
def test_a_choice_that_cannot_do_the_work_cannot_be_saved(model_catalog: Catalog, choice: str) -> None:
    document = {"jobs": {"report": {"models": [OLD]}}}
    (row,) = to_replace(document, model_catalog)
    assert choice not in {m["name"] for m in row["choices"]}

    with pytest.raises(inbound.Refused) as err:
        replace(document, {OLD: choice}, model_catalog)

    assert err.value.reasons[0].startswith(f"{OLD}:")


def test_stale_choices_refuse_the_whole_edit_and_name_each_bad_row(model_catalog: Catalog) -> None:
    opened = {"jobs": {"report": {"models": [OLD, RETIRED]}, "talk": {"models": [VOICE]}}}
    changes = {OLD: FLASH, RETIRED: None, VOICE: "openai-realtime:gpt-realtime-2.1"}
    active = {"jobs": {"report": {"models": [RETIRED]}, "talk": {"models": [VOICE]}}}
    before = deepcopy(active)
    assert OLD in {use.model.name for offer in offers(opened, model_catalog) for use in offer.uses}

    with pytest.raises(inbound.Refused) as err:
        replace(active, changes, model_catalog)

    assert active == before
    gone, in_use = err.value.reasons
    assert gone.startswith(f"{OLD}:") and "no longer appears" in gone
    assert in_use.startswith(f"{RETIRED}:") and "Report on work" in in_use


def test_a_suggested_model_that_loses_active_status_cannot_be_saved(model_catalog: Catalog) -> None:
    document = {"jobs": {"report": {"models": [OLD]}}}
    (row,) = [offer.served() for offer in offers(document, model_catalog)]
    assert row["swap"] == {OLD: NEW}
    model_catalog.models[NEW] = changed_model(model_catalog.models[NEW], status="deprecated")

    with pytest.raises(inbound.Refused) as err:
        replace(document, {OLD: NEW}, model_catalog)
    assert err.value.reasons[0].startswith(f"{OLD}:") and "active" in err.value.reasons[0]


def test_a_missing_key_blocks_a_replacement_but_not_a_swap_away_from_that_provider(
    model_catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = {"jobs": {"report": {"models": [OLD]}}, "router": {"tiers": []}}
    draft = Draft.model_validate(document)
    assert NEW in preview(draft, OLD, None, model_catalog)["choices"]
    monkeypatch.delenv("ANTHROPIC_API_KEY")

    (row,) = to_replace(document, model_catalog)
    assert NEW not in {m["name"] for m in row["choices"]} and FLASH in {m["name"] for m in row["choices"]}
    assert NEW not in preview(draft, OLD, None, model_catalog)["choices"]
    with pytest.raises(inbound.Refused):
        preview(draft, OLD, NEW, model_catalog)
    with pytest.raises(inbound.Refused):
        replace(document, {OLD: NEW}, model_catalog)
    assert replace(document, {OLD: FLASH}, model_catalog)[0]["jobs"]["report"]["models"] == [FLASH]


def test_rows_left_out_stay_as_they_were(model_catalog: Catalog) -> None:
    document = {"jobs": {"report": {"models": [OLD]}, "talk": {"models": [VOICE]}}}

    changed, _ = replace(document, {OLD: NEWEST}, model_catalog)

    assert changed["jobs"] == {"report": {"models": [NEWEST]}, "talk": {"models": [VOICE]}}
    (remaining,) = to_replace(changed, model_catalog)
    assert remaining["model"]["name"] == VOICE


def test_an_empty_selection_cannot_make_a_new_version(model_catalog: Catalog) -> None:
    with pytest.raises(inbound.Refused, match="Pick at least one"):
        replace({"jobs": {"report": {"models": [OLD]}}}, {}, model_catalog)


@pytest.mark.parametrize("old", [NEWEST, RETIRED, "unlisted:model"])
def test_a_model_with_no_row_cannot_be_replaced(model_catalog: Catalog, old: str) -> None:
    document = {"jobs": {"report": {"models": [NEWEST, "unlisted:model"]}}}
    with pytest.raises(inbound.Refused) as err:
        replace(document, {old: NEW}, model_catalog)
    assert err.value.reasons[0].startswith(f"{old}:")


def test_no_catalog_means_no_rows_or_edits() -> None:
    document = {"jobs": {"report": {"models": [OLD]}}}
    assert offers(document, None) == [] and to_replace(document, None) == []
    with pytest.raises(inbound.Refused) as err:
        replace(document, {OLD: NEW}, None)
    assert err.value.reasons[0].startswith(f"{OLD}:")


def test_preview_uses_the_draft_for_every_assignment_and_keeps_the_first_timeout(model_catalog: Catalog) -> None:
    draft = Draft.model_validate(
        {
            "allowed": [NEW, NEWEST, "claude:claude-sonnet-5-5"],
            "jobs": {
                "plan": {"models": [NEW, NEWEST], "profile": "pi-plan"},
                "pr_review": {"models": ["claude:claude-sonnet-5-5"]},
            },
            "router": {
                "tiers": [{"name": "easy", "models": [f"harness:p/{NEW}", f"harness:p/{NEWEST}"]}],
                "classifier": {
                    "engine": "claude",
                    "model": "claude-opus-5-5",
                    "timeout_seconds": 3,
                    "fallbacks": [{"engine": "claude", "model": "claude-opus-5-6"}],
                },
            },
        }
    )
    assert NEWEST in preview(draft, NEW, None, model_catalog)["choices"]
    changed = preview(draft, NEW, NEWEST, model_catalog)["document"]
    # The earlier page draws Allowed models from the draft, so its list follows the swap.
    assert changed["allowed"] == [NEWEST, "claude:claude-sonnet-5-5"]
    assert changed["jobs"]["plan"] == {"models": [NEWEST], "profile": "pi-plan"}
    assert changed["router"]["tiers"][0]["models"] == [f"harness:p/{NEWEST}"]
    assert changed["router"]["classifier"] == {
        "engine": "claude",
        "model": "claude-opus-5-6",
        "timeout_seconds": 3,
        "fallbacks": [],
    }


def test_preview_preserves_unfinished_edits(model_catalog: Catalog) -> None:
    draft = Draft.model_validate(
        {
            "jobs": {"plan": {"models": [OLD]}, "report": {"models": [NEW, NEW]}},
            "router": {"tiers": [], "classifier": {"instructions": OLD}},
        }
    )
    assert FLASH in preview(draft, OLD, None, model_catalog)["choices"]
    changed = preview(draft, OLD, FLASH, model_catalog)["document"]
    assert changed["jobs"]["report"]["models"] == [NEW, NEW]
    assert changed["router"]["classifier"] == {"instructions": OLD}
