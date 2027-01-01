"""A user's own values for settings the sysadmin gives a default for (meta_harness/overrides.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import overrides
from meta_harness.config import store as config_store
from meta_harness.planner import planning, voice
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from meta_harness import work

SYSADMINS = {"voice": {"tone": "casual", "detail": "low"}, "max_usd": "4.00", "max_unasked_usd": "12.00"}


def test_a_users_voice_and_planning_limits_replace_the_sysadmins_and_a_limit_never_passes_it():
    mine = {"voice": {"tone": "formal", "detail": None}, "planning": {"max_usd": "2", "max_unasked_usd": "50"}}

    found = overrides.planning(SYSADMINS, mine)

    assert voice.of(found) == {"tone": "formal", "detail": "low"}, "what they did not set stays the sysadmin's"
    assert found["max_usd"] == "2.00", "lower than the sysadmin's: theirs"
    assert found["max_unasked_usd"] == "12.00", "above the sysadmin's: held to it"
    assert overrides.planning(SYSADMINS, {}) is SYSADMINS, "no overrides: the sysadmin's own document"


def test_a_users_budget_for_a_task_size_replaces_the_default_under_the_most_one_task_may_spend():
    mine = {"budgets": {"small": "1.5", "large": "500"}}
    assert overrides.size_limit("small", "3.00", "100.00", mine) == "1.50"
    assert overrides.size_limit("medium", "8.00", "100.00", mine) == "8.00", "none set: the default"
    assert overrides.size_limit("large", "20.00", "100.00", mine) == "100.00", "held to the ceiling"


def test_a_limit_above_the_sysadmins_is_refused_when_saved_with_what_to_set():
    reasons = overrides.check(
        {"budgets": {"small": "200"}, "planning": {"max_usd": "9", "max_unasked_usd": "5"}}, SYSADMINS, "100.00"
    )
    assert reasons == [
        "the spend limit for a small task is $200.00, above $100.00, the most one task may spend here. Set $100.00 or less",
        "the spend limit for one planning run is $9.00, above the deployment's $4.00. Set $4.00 or less",
    ]
    assert overrides.check({"budgets": {"small": "2"}, "planning": {}}, SYSADMINS, "100.00") == []


def test_a_limit_the_user_left_alone_stops_no_save_and_one_they_change_is_still_held_to_the_ceiling():
    """The sysadmin lowered both ceilings below what this user had saved. Every save of their Settings failed."""
    saved = {"budgets": {"small": "200.00"}, "planning": {"max_usd": "9"}}
    untouched = {"voice": {"tone": "formal"}, "budgets": {"small": "200"}, "planning": {"max_usd": "9.00"}}

    assert overrides.check(untouched, SYSADMINS, "100.00", saved) == [], "the same amounts, however they are written"
    assert overrides.check({**untouched, "budgets": {"small": "150"}}, SYSADMINS, "100.00", saved) == [
        "the spend limit for a small task is $150.00, above $100.00, the most one task may spend here. Set $100.00 or less"
    ], "a limit they changed is judged, and the one they left alone is not"
    assert overrides.check(untouched, SYSADMINS, "100.00") == [
        "the spend limit for a small task is $200.00, above $100.00, the most one task may spend here. Set $100.00 or less",
        "the spend limit for one planning run is $9.00, above the deployment's $4.00. Set $4.00 or less",
    ], "with nothing saved before, both are new"


TIERS = {
    "tiers": [
        {
            "name": "standard",
            "description": "Most work.",
            "models": ["harness:lean/claude:sonnet", "harness:lean/openai-responses:luna"],
        },
        {"name": "complex", "models": ["harness:careful/claude:opus"]},
    ],
    "default_tier": "standard",
}


@pytest.mark.parametrize(
    ("saved", "pick", "why"),
    [
        (["claude:opus"], "claude:opus", "one model, as the menus save it"),
        (["harness:careful/claude:opus"], "claude:opus", "one pair, as the checkboxes saved it: its model"),
        (["harness:gone/claude:opus"], "claude:opus", "a pair on a profile that is gone: a tier still names its model"),
        (
            ["harness:lean/claude:sonnet", "harness:careful/claude:opus"],
            None,
            "a longer list: the checkboxes started with the sysadmin's ticked, so the first may not be theirs",
        ),
        ([], None, "none saved"),
        (["claude:retired"], None, "a model no tier names any more"),
        (["harness:lean/claude:retired"], None, "a pair whose model no tier names any more"),
    ],
)
def test_a_saved_list_of_one_model_is_the_pick_and_any_other_reads_as_muxxys_choice(saved, pick, why):
    found = overrides.picks(TIERS, {"models": {"standard": saved}})

    assert found == ({"standard": pick} if pick else {}), why
    assert overrides.as_saved(TIERS, {"models": {"standard": saved}}) == ({"standard": [pick]} if pick else {})


def test_a_pick_runs_first_on_its_tiers_profile_and_the_sysadmins_list_follows_with_no_model_twice():
    mine = {"models": {"standard": ["claude:opus"], "complex": ["harness:lean/openai-responses:luna"]}}

    found = overrides.tiers(TIERS, mine)

    assert overrides.tier_models(found) == {
        "standard": ["harness:lean/claude:opus", "harness:lean/claude:sonnet", "harness:lean/openai-responses:luna"],
        "complex": ["harness:careful/openai-responses:luna", "harness:careful/claude:opus"],
    }, "each pick first, on the profile of the tier it runs in, then that tier's own list"
    moved = overrides.tiers(TIERS, {"models": {"standard": ["openai-responses:luna"]}})
    assert overrides.tier_models(moved) == {
        "standard": ["harness:lean/openai-responses:luna", "harness:lean/claude:sonnet"],
        "complex": ["harness:careful/claude:opus"],
    }, "a pick the tier already lists moves to the front and is tried once; complex keeps the sysadmin's"
    assert found["default_tier"] == "standard" and overrides.tiers(TIERS, {}) is TIERS
    # What a user may pick from on a page opened before the menus: the pairs, as that page reads them.
    assert overrides.allowed_models(TIERS) == [
        "harness:lean/claude:sonnet",
        "harness:lean/openai-responses:luna",
        "harness:careful/claude:opus",
    ]


def test_a_pick_no_tier_names_and_a_pick_for_a_tier_that_is_gone_change_nothing_and_stop_no_save():
    mine = {"models": {"standard": ["claude:retired"], "huge": ["claude:sonnet"]}}

    assert overrides.tiers(TIERS, mine) is TIERS, "Muxxy's choice runs: the sysadmin's own document"
    assert overrides.check(mine, SYSADMINS, "100.00") == []


def test_a_tier_saved_with_two_profiles_keeps_its_own_pairs_as_saved_after_the_pick():
    mixed = {
        "tiers": [
            {"name": "standard", "models": ["harness:lean/claude:sonnet", "harness:careful/claude:opus"]},
            {"name": "complex", "models": ["harness:careful/openai-responses:sol"]},
        ]
    }

    found = overrides.tiers(mixed, {"models": {"standard": ["openai-responses:sol"]}})

    assert overrides.tier_models(found)["standard"] == [
        "harness:lean/openai-responses:sol",
        "harness:lean/claude:sonnet",
        "harness:careful/claude:opus",
    ], "the pick on the first pair's profile; the sysadmin's pairs run as saved"


def test_muxxys_choice_is_the_first_model_of_the_tier_that_the_persons_keys_can_run():
    assert overrides.coding(TIERS, None) == {
        "tiers": [
            {"name": "standard", "description": "Most work.", "choice": "claude:sonnet"},
            {"name": "complex", "description": "", "choice": "claude:opus"},
        ],
        "models": ["claude:sonnet", "openai-responses:luna", "claude:opus"],
    }, "the deployment's keys pay: the first model of each tier, and every model the tiers name, each once"

    only_openai = overrides.coding(TIERS, ["openai"])

    assert [tier["choice"] for tier in only_openai["tiers"]] == ["openai-responses:luna", None], (
        "an OpenAI model where the tier has one, and none where it has not"
    )
    assert only_openai["models"] == ["openai-responses:luna"], "only what their keys can run is offered"


pytestmark_db = pytest.mark.db


@pytest.fixture
def console():
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client
    work.Work.from_request(None).begin()
    overrides.forget()


def _as(user: str) -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user}


@pytestmark_db
def test_a_user_saves_their_overrides_and_work_for_them_reads_their_values(console):
    ana, bo = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"bo-{uuid.uuid4().hex[:6]}@example.com"
    defaults = console.get("/v1/me/defaults", headers=_as(ana)).json()
    assert defaults["voice"] == {"tone": "casual", "detail": "low"} and set(defaults["budgets"]) == {
        "small",
        "medium",
        "large",
    }
    assert float(defaults["planning"]["max_unasked_usd"]) > 0, "the limit in force, though the document names none"
    mine = console.get("/v1/me/settings", headers=_as(ana)).json()
    mine["overrides"] = {
        "voice": {"tone": "formal", "detail": "high"},
        "budgets": {"small": "1.25", "medium": None, "large": None},
        "planning": {"max_usd": "1.00", "max_unasked_usd": None},
    }

    saved = console.put("/v1/me/settings", json=mine, headers=_as(ana))

    assert saved.status_code == 200, saved.text
    assert saved.json()["overrides"]["voice"] == {"tone": "formal", "detail": "high"}
    # Work done for her reads her values: her own request, and a sweep of a goal she owns.
    with work.current().paid_by(ana).run():
        assert voice.of(planning.settings()) == {"tone": "formal", "detail": "high"}
        assert planning.settings()["max_usd"] == "1.00"
        assert config_store.max_usd_for_size("small") == "1.25"
        assert config_store.max_usd_for_size("medium") == defaults["budgets"]["medium"]
    with work.current().paid_by(bo).run():
        assert voice.of(planning.settings()) == {"tone": "casual", "detail": "low"}, "another user: the defaults"
        assert config_store.max_usd_for_size("small") == defaults["budgets"]["small"]
    assert voice.of(planning.settings()) == {"tone": "casual", "detail": "low"}, "the deployment's own work"


@pytestmark_db
def test_saving_a_limit_above_the_sysadmins_is_refused_and_nothing_is_saved(console):
    ana = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    mine = console.get("/v1/me/settings", headers=_as(ana)).json()
    mine["overrides"]["budgets"]["large"] = "100000"

    refused = console.put("/v1/me/settings", json=mine, headers=_as(ana))

    assert refused.status_code == 422 and "the most one task may spend here" in refused.json()["detail"]
    assert console.get("/v1/me/settings", headers=_as(ana)).json()["overrides"]["budgets"]["large"] is None


@pytestmark_db
def test_a_save_of_something_else_works_with_a_saved_limit_above_a_lowered_ceiling(console, monkeypatch):
    from decimal import Decimal

    ana = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    mine = console.get("/v1/me/settings", headers=_as(ana)).json()
    mine["overrides"]["budgets"]["large"] = "50"
    assert console.put("/v1/me/settings", json=mine, headers=_as(ana)).status_code == 200
    # The sysadmin lowers the most one task may spend below what she saved.
    monkeypatch.setattr(config_store, "task_spend_ceiling", lambda: Decimal("10"))

    mine["notifications"] = True
    other = console.put("/v1/me/settings", json=mine, headers=_as(ana))
    mine["overrides"]["budgets"]["large"] = "40"
    raised = console.put("/v1/me/settings", json=mine, headers=_as(ana))

    assert other.status_code == 200, other.text
    assert other.json()["notifications"] is True and other.json()["overrides"]["budgets"]["large"] == "50"
    assert raised.status_code == 422 and "Set $10.00 or less" in raised.json()["detail"], "a limit she changes is held"
    assert console.get("/v1/me/settings", headers=_as(ana)).json()["overrides"]["budgets"]["large"] == "50"


def _with_tiers(monkeypatch) -> None:
    """The routes read these tiers, so the test names its own models."""
    real = config_store.current_document
    monkeypatch.setattr(config_store, "current_document", lambda kind: TIERS if kind == "tiers" else real(kind))


@pytestmark_db
def test_settings_saves_one_model_for_a_kind_of_task_and_a_pick_that_no_longer_fits_stops_no_save(console, monkeypatch):
    _with_tiers(monkeypatch)
    ana = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    mine = console.get("/v1/me/settings", headers=_as(ana)).json()
    mine["overrides"]["models"] = {
        "standard": ["claude:opus"],
        "complex": ["claude:retired"],
        "huge": ["claude:sonnet"],
    }

    saved = console.put("/v1/me/settings", json=mine, headers=_as(ana))

    assert saved.status_code == 200, saved.text
    assert saved.json()["overrides"]["models"] == {"standard": ["claude:opus"]}, (
        "her pick; a model no tier names and a tier that is gone are left out"
    )
    assert overrides.tier_models(overrides.tiers(TIERS, overrides.of(ana)))["standard"][0] == "harness:lean/claude:opus"


@pytestmark_db
def test_settings_serves_a_pick_the_checkboxes_saved_as_the_model_the_menus_show(console, monkeypatch):
    from meta_harness import db
    from meta_harness.planner import settings

    _with_tiers(monkeypatch)
    ana, bo = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"bo-{uuid.uuid4().hex[:6]}@example.com"
    one = settings.UserSettings(overrides=settings.Overrides(models={"complex": ["harness:careful/claude:opus"]}))
    several = settings.UserSettings(
        overrides=settings.Overrides(models={"standard": ["harness:lean/claude:sonnet", "harness:careful/claude:opus"]})
    )
    with db.session(work.Work.for_deployment("a test's rows, as the checkboxes saved them"), autocommit=True) as conn:
        settings.write(conn, ana, one)
        settings.write(conn, bo, several)

    assert console.get("/v1/me/settings", headers=_as(ana)).json()["overrides"]["models"] == {
        "complex": ["claude:opus"]
    }, "one pair: her pick, as the model alone"
    assert console.get("/v1/me/settings", headers=_as(bo)).json()["overrides"]["models"] == {}, (
        "several pairs: Muxxy's choice"
    )


@pytestmark_db
def test_a_person_with_only_an_openai_key_sees_an_openai_model_as_muxxys_choice(console, monkeypatch):
    from meta_harness.planner import user_keys_api

    _with_tiers(monkeypatch)
    ana = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    asked: list[str] = []
    monkeypatch.setattr(user_keys_api, "providers_of", lambda email: asked.append(email) or ["openai"])

    defaults = console.get("/v1/me/defaults", headers=_as(ana)).json()

    assert asked == [ana], "her own keys decide"
    assert defaults["coding"] == {
        "tiers": [
            {"name": "standard", "description": "Most work.", "choice": "openai-responses:luna"},
            {"name": "complex", "description": "", "choice": None},
        ],
        "models": ["openai-responses:luna"],
    }
    # A page opened before the menus still reads the pairs.
    assert defaults["tiers"][0] == {"name": "standard", "models": TIERS["tiers"][0]["models"]}
    assert defaults["models"] == overrides.allowed_models(TIERS)


def test_a_repos_settings_are_the_owners_own_where_set_and_the_registrys_otherwise(monkeypatch):
    from meta_harness.planner import repos

    listed = repos.Repo("o/listed", "github", ["make test"], "deploy")
    monkeypatch.setattr(repos, "registry", lambda: {"o/listed": listed})
    mine = {
        "repos": {
            "o/listed": {"default_checks": ["npm test"], "deploy_check": None},
            "me/own": {"deploy_check": "ship"},
        }
    }
    monkeypatch.setattr(overrides, "current", lambda: mine)

    assert repos.settings("O/Listed") == repos.Repo("o/listed", "github", ["npm test"], "deploy"), (
        "her checks, and the registry's deploy check, which she left alone"
    )
    assert repos.settings("me/own") == repos.Repo("me/own", "github", [], "ship"), "a repo the registry lacks"
    monkeypatch.setattr(overrides, "current", lambda: {})
    assert repos.settings("o/listed") == listed and repos.settings("me/other").default_checks == []
    assert repos.get("me/own") is None, "the registry itself is as it was"


def test_a_repo_override_with_a_bad_name_or_an_empty_check_is_refused():
    reasons = overrides.check(
        {"repos": {"not a repo": {}, "o/r": {"default_checks": ["make test", "  "]}}}, SYSADMINS, "100.00"
    )
    assert reasons == [
        "not a repo is not a repo's name. Write it as owner/name, as GitHub does",
        "a check for o/r is empty or over 300 characters. Write each check as one command",
    ]


@pytestmark_db
def test_the_settings_page_shows_the_sysadmins_size_limits_from_the_advanced_settings(console, monkeypatch):
    """Task spend limit by size lives on the Advanced settings, so a user's Settings page shows the sysadmin's
    value from there beside their own."""
    from decimal import Decimal

    from meta_harness.config import advanced

    real = advanced.value
    monkeypatch.setattr(
        advanced, "value", lambda key: {"small": Decimal("4.00")} if key == "max_usd_by_size" else real(key)
    )
    ana = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    assert console.get("/v1/me/defaults", headers=_as(ana)).json()["budgets"] == {"small": "4.00"}
