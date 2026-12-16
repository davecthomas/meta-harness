# Created by the meta-harness in run t-3062b9d0255c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The most one goal may spend is readable with no goal, so a form can hold a budget to it before Save."""

from decimal import Decimal

from meta_harness.config import store as config_store

from .test_goal_budget import OPERATOR, migrated, registry, world  # noqa: F401


def test_the_ceiling_is_read_with_no_goal(world, monkeypatch):  # noqa: F811
    client, *_ = world
    monkeypatch.setattr(config_store, "goal_spend_ceiling", lambda: Decimal("42.5"))
    read = client.get("/v1/goals/budget-ceiling", headers=OPERATOR)
    assert read.status_code == 200 and read.json() == {"ceiling_usd": "42.50"}


def test_the_ceiling_read_needs_an_operator(world):  # noqa: F811
    client, *_ = world
    assert client.get("/v1/goals/budget-ceiling").status_code in (401, 403)
