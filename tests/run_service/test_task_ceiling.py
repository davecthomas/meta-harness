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


def test_the_shipped_router_names_its_default_tier_and_no_confidence_floor(monkeypatch):
    monkeypatch.undo()
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    from meta_harness.config.kinds import seed_tiers

    assert routing.default_tier() == "standard"
    assert "min_confidence" not in seed_tiers()["classifier"], "an unsure pick stands; it is not sent up a tier"


def test_a_medium_issue_is_floored_at_the_default_tier():
    assert task_activities._floor({"max_tier": None, "complexity": "medium"}) == "standard"


@pytest.mark.parametrize("complexity", ["low", None, ""])
def test_a_small_or_unsized_issue_has_no_floor(complexity):
    assert task_activities._floor({"max_tier": None, "complexity": complexity}) == ""


def test_a_high_issue_keeps_the_complex_floor():
    assert task_activities._floor({"max_tier": None, "complexity": "high"}) == "complex"


def test_a_medium_issue_with_its_own_max_tier_has_no_floor():
    assert task_activities._floor({"max_tier": "complex", "complexity": "medium"}) == ""


def test_a_router_that_cannot_be_read_floors_nothing(monkeypatch):
    def broken() -> str:
        raise RuntimeError("no router")

    monkeypatch.setattr(routing, "default_tier", broken)
    monkeypatch.setattr(task_activities.activity, "logger", __import__("logging").getLogger("test"))
    assert task_activities._floor({"max_tier": None, "complexity": "medium"}) == ""
