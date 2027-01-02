"""Only a full answer from the running gateway can change what a sysadmin may select."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, call

import httpx
import pytest

from meta_harness import migrations, passes
from meta_harness.config import catalog, replacements
from meta_harness.run_service.paths import REPO_ROOT


@pytest.fixture
def answer() -> dict:
    return json.loads(Path(__file__).with_name("gateway_catalog.json").read_text())


def test_engine_prices_and_uses_are_kept_together(model_catalog):
    rows = model_catalog.models
    text = rows["openai-responses:gpt-6-luna"]
    assert set(text.kinds) == {"completions", "classification"}
    assert text.output_per_1m == "0.50"
    decisions = rows["openai-decisions:gpt-6-luna"]
    assert decisions.kinds == ("classification",)
    assert decisions.output_per_1m == "0"
    assert rows["openai-decisions"].model == ""
    assert rows["openai-decisions"].served()["default_model"] == "gpt-6-luna"
    assert rows["openai-decisions"].input_per_1m == decisions.input_per_1m
    assert rows["openai-decisions"].output_per_1m == "0"
    assert rows["claude"].default_model == "claude-opus-5"
    assert rows["openai:gpt-6-luna"].hidden
    assert rows["anthropic:deepseek.v3.2"].hidden
    assert not rows["bedrock:deepseek.v3.2"].hidden
    assert not rows["openai:text-embedding-3-small"].hidden
    assert not rows["openai-responses:gpt-5.1"].selectable
    assert not rows["claude:claude-opus-4-1"].selectable
    assert "google-gemini:gemini-2.5-flash-image" not in rows
    assert "openai-compatible" not in rows
    assert catalog.Engine("openai-compatible", "openai-compatible", False) in model_catalog.engines


def test_older_catalogs_serve_empty_description_fields(model_catalog: catalog.Catalog) -> None:
    row = model_catalog.models["openai-responses:gpt-6-luna"].served()
    assert row["description"] is None
    assert row["description_url"] is None


@pytest.mark.db
def test_catalog_shows_the_description_for_each_use_and_matching_classifier_default(
    empty_catalog: None, answer: dict
) -> None:
    entry = next(m for m in answer["models"] if m["model"] == "gpt-6-luna")
    entry.update(
        description="  For short tasks.\n", description_url=" https://example.org/luna ", description_source="published"
    )
    catalog.keep({**answer, "service_version": "3.4.0"}, Mock())

    rows = {m["name"]: m for m in catalog.served()["models"]}
    text = rows["openai-responses:gpt-6-luna"]
    named = rows["openai-decisions:gpt-6-luna"]
    default = rows["openai-decisions"]
    assert text["description"] == named["description"] == default["description"] == "For short tasks."
    assert (
        text["description_url"] == named["description_url"] == default["description_url"] == "https://example.org/luna"
    )
    assert rows["openai"]["description"] is None  # This engine defaults to a different model.


def test_replacements_show_each_models_own_description_and_optional_page(
    answer: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-provider-key")
    entries = {m["model"]: m for m in answer["models"]}
    entries["gpt-realtime-2"].update(description="Voice chat.", description_url=None, description_source="library")
    entries["gpt-realtime-2.1"].update(
        description="Voice chat with tools.",
        description_url="https://example.org/voice",
        description_source="published",
    )

    document = {"jobs": {"talk": {"models": ["openai-realtime:gpt-realtime-2"]}}}
    current = catalog.parse(answer)
    (offer,) = replacements.offers(document, current)
    model = offer.uses[0].model
    assert model.description == "Voice chat."
    assert model.description_url is None
    newer = current.models[offer.swap[model.name]]
    assert newer.description == "Voice chat with tools."
    assert newer.description_url == "https://example.org/voice"


@pytest.mark.parametrize("description", [None, "  \n", {"text": "unexpected"}])
def test_bad_description_does_not_hide_a_valid_provider_page(answer: dict, description: object) -> None:
    entry = next(m for m in answer["models"] if m["model"] == "gpt-6-luna")
    entry.update(description=description, description_url="https://example.org/luna")
    row = catalog.parse(answer).models["openai-decisions"]
    assert row.description is None
    assert row.description_url == "https://example.org/luna"


@pytest.mark.parametrize(
    "page",
    [
        " ",
        42,
        "/models/luna",
        "http://example.org",
        "javascript:alert(1)",
        "https:///missing-host",
        "https://[invalid",
        "https://example.org:bad",
        "https://user@example.org",
        "https://:password@example.org",
    ],
)
def test_bad_provider_page_does_not_hide_the_description(answer: dict, page: object) -> None:
    entry = next(m for m in answer["models"] if m["model"] == "gpt-6-luna")
    entry.update(description="For short tasks.", description_url=page)
    row = catalog.parse(answer).models["openai-decisions"]
    assert row.description == "For short tasks."
    assert row.description_url is None


@pytest.mark.parametrize("kind", list(catalog.ENGINES))
def test_each_kind_must_have_models_even_if_engines_are_listed(answer, kind):
    for model in answer["models"]:
        model["uses"] = [use for use in model["uses"] if use["capability"] != kind]
    with pytest.raises(catalog.BadCatalog, match="lacks models"):
        catalog.parse(answer)


def test_withdrawal_of_all_voice_models_is_still_a_complete_answer(answer):
    for entry in answer["models"]:
        if entry["model"].startswith("gpt-realtime"):
            entry["status"] = "retired"
    kept = catalog.parse(answer)
    speech = {name: model for name, model in kept.models.items() if "speech" in model.kinds}
    assert set(speech) == {"openai-realtime:gpt-realtime-2", "openai-realtime:gpt-realtime-2.1"}
    assert not any(model.selectable for model in speech.values())


@pytest.mark.parametrize(("day", "expected"), [(21, "deprecated"), (22, "deprecated"), (23, "overdue")])
def test_sunset_is_not_retirement_and_starts_after_the_last_utc_day(model_catalog, monkeypatch, day, expected):
    clock = Mock()
    clock.now.return_value = datetime(2027, 1, day, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(catalog, "datetime", clock)
    assert catalog.standing("claude:claude-opus-4-5") == expected
    clock.now.assert_called_with(UTC)
    assert catalog.standing("openai-responses:gpt-6-sol") == "active"
    assert catalog.standing("claude:claude-opus-4-1") == "retired"
    assert catalog.standing("another:model") == "unlisted"


def test_only_the_gateway_catalog_supplies_runnable_models():
    root = REPO_ROOT / "src/meta_harness"
    readers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "/v1/catalog" in path.read_text() or "ai_api_unified.pricing" in path.read_text()
    }
    assert readers == {
        "config/catalog.py",
        "run_service/fake_gateway.py",  # Serves the same route in the zero-cost check.
        "config/models.py",  # Other harnesses compares costs without running models.
        "costs/compare.py",
    }


@pytest.fixture
def empty_catalog(conn, monkeypatch):
    migrations.apply(conn)
    conn.execute("TRUNCATE config.model_catalog")
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gateway-test-key")
    yield
    conn.execute("TRUNCATE config.model_catalog")


@pytest.mark.db
def test_only_a_different_complete_answer_wakes_the_page(empty_catalog, answer):
    events = Mock()
    catalog.keep(answer, events)
    first = catalog.current()
    assert catalog.current() is first
    catalog.keep(answer, events)
    assert catalog.current().read_at > first.read_at
    changed = {**answer, "service_version": "3.3.1"}
    catalog.keep(changed, events)
    assert catalog.current().service_version == "3.3.1"
    assert events.emit.call_args_list == [
        call(
            "model_catalog_changed",
            {"service_version": "3.3.0", "library_version": "4.23.1", "from_service_version": None},
        ),
        call(
            "model_catalog_changed",
            {"service_version": "3.3.1", "library_version": "4.23.1", "from_service_version": "3.3.0"},
        ),
    ]
    catalog.keep({**changed, "models": changed["models"][1:]}, events)
    assert events.emit.call_count == 3


@pytest.mark.db
async def test_leader_retries_until_it_has_a_catalog_then_keeps_checking_sunsets(empty_catalog, answer, monkeypatch):
    from meta_harness.config import model_alerts

    alerts = Mock()
    events = Mock()
    monkeypatch.setattr(model_alerts, "check", alerts)
    assert catalog.standing("old:model") is None
    assert catalog.served()["models"] == []
    refused = httpx.MockTransport(lambda request: httpx.Response(403))
    partial = httpx.MockTransport(lambda request: httpx.Response(200, json={**answer, "models": []}))
    good = Mock(return_value=httpx.Response(200, json=answer))
    await catalog.turn(events, refused)
    assert catalog.pace() == 60
    await catalog.turn(events, partial)
    assert catalog.pace() == 60
    assert passes.status("read model catalog").failures >= 2
    events.emit.assert_not_called()
    await catalog.turn(events, httpx.MockTransport(good))
    assert catalog.pace() == 3600
    request = good.call_args.args[0]
    assert str(request.url) == "http://gateway.test/v1/catalog"
    assert request.headers["authorization"] == "Bearer gateway-test-key"
    kept = catalog.current()
    await catalog.turn(events, partial)
    await catalog.turn(events, refused)
    await catalog.turn(events, httpx.MockTransport(Mock(side_effect=httpx.ConnectError("offline"))))
    assert catalog.pace() == 3600
    assert catalog.current() is kept
    events.emit.assert_called_once()
    assert alerts.call_count == 6
