"""A task's routing ceiling: an issue sized small or medium runs no higher than the router's default tier.

On 2026-11-29 the classifier had sent 59 of the last 97 tasks to the top tier, a change to one default setting
among them, sized medium. The size is a second reading of the same issue.
"""

import pytest

from meta_harness.run_service import routing, task_activities


@pytest.fixture(autouse=True)
def default_tier(monkeypatch):
    monkeypatch.setattr(routing, "default_tier", lambda: "standard")


@pytest.mark.parametrize("complexity", ["low", "medium"])
def test_a_small_or_medium_issue_is_held_to_the_default_tier(complexity):
    assert task_activities._ceiling({"max_tier": None, "complexity": complexity}) == "standard"


@pytest.mark.parametrize("complexity", ["high", None, ""])
def test_a_large_or_unsized_issue_has_no_ceiling(complexity):
    assert task_activities._ceiling({"max_tier": None, "complexity": complexity}) == ""


def test_a_tasks_own_max_tier_comes_first():
    assert task_activities._ceiling({"max_tier": "complex", "complexity": "low"}) == "complex"


def test_a_router_that_cannot_be_read_caps_nothing(monkeypatch):
    def broken() -> str:
        raise RuntimeError("no router")

    monkeypatch.setattr(routing, "default_tier", broken)
    monkeypatch.setattr(task_activities.activity, "logger", __import__("logging").getLogger("test"))
    assert task_activities._ceiling({"max_tier": None, "complexity": "low"}) == ""


def test_a_medium_issue_never_runs_below_the_default_tier_and_a_small_one_may():
    assert task_activities._floor({"complexity": "medium"}) == "standard"
    assert task_activities._floor({"complexity": "low"}) == "", "the classifier may place a small issue on easy"
    assert task_activities._floor({"complexity": "high"}) == "complex"
    assert task_activities._floor({"complexity": None}) == ""


def test_the_shipped_tiers_run_from_easy_to_complex_and_only_easy_starts_on_the_lighter_model(monkeypatch):
    monkeypatch.undo()
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import seed_tiers

    tiers = seed_tiers()["tiers"]
    assert [t["name"] for t in tiers] == ["easy", "standard", "complex"]
    first = {t["name"]: t["models"][0] for t in tiers}
    assert first["standard"] != first["easy"], "ordinary work starts on the stronger model"
    assert first["standard"].split("/", 1)[1] == first["complex"].split("/", 1)[1]


def test_the_shipped_router_names_its_default_tier_and_no_confidence_floor(monkeypatch):
    monkeypatch.undo()
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import seed_tiers

    assert routing.default_tier() == "standard"
    assert "min_confidence" not in seed_tiers()["classifier"], "an unsure pick stands; it is not sent up a tier"
