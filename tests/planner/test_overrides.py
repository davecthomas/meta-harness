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


TIERS = {
    "tiers": [
        {"name": "standard", "models": ["harness:lean/claude:sonnet", "harness:lean/openai-responses:luna"]},
        {"name": "complex", "models": ["harness:careful/claude:opus"]},
    ],
    "default_tier": "standard",
}


def test_a_user_picks_their_own_models_for_a_kind_of_task_from_those_the_sysadmin_offers():
    assert overrides.allowed_models(TIERS) == [
        "harness:lean/claude:sonnet",
        "harness:lean/openai-responses:luna",
        "harness:careful/claude:opus",
    ]
    mine = {"models": {"standard": ["harness:careful/claude:opus", "harness:gone/claude:retired"]}}

    found = overrides.tiers(TIERS, mine)

    assert overrides.tier_models(found) == {
        "standard": ["harness:careful/claude:opus"],
        "complex": ["harness:careful/claude:opus"],
    }, "her pick for standard, less a model no longer offered; complex keeps the sysadmin's"
    assert found["default_tier"] == "standard" and overrides.tiers(TIERS, {}) is TIERS
    only_gone = overrides.tiers(TIERS, {"models": {"complex": ["harness:gone/claude:retired"]}})
    assert overrides.tier_models(only_gone)["complex"] == ["harness:careful/claude:opus"], "none left: the sysadmin's"


def test_a_model_or_a_kind_of_task_the_deployment_does_not_have_is_refused_when_saved():
    reasons = overrides.check(
        {"models": {"standard": ["harness:lean/claude:mystery"], "huge": ["harness:lean/claude:sonnet"]}},
        SYSADMINS,
        "100.00",
        TIERS,
    )
    assert reasons == [
        "harness:lean/claude:mystery is not a model this deployment offers for a standard task. Pick from the list",
        "huge is not a kind of task here. Pick one of standard, complex",
    ]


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
        {"repos": {"not a repo": {}, "o/r": {"default_checks": ["make test", "  "]}}}, SYSADMINS, "100.00", TIERS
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
