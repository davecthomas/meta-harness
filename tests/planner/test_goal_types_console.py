"""New goal's step 1 cards (console/src/features/goals/steps/sources.ts) and the planner's goal types
(planner/goal_types.py) name the same five kinds of goal, in the same order, with the same stops and the same one
card for a sysadmin, until step 1 draws its cards from the served list."""

import re
from pathlib import Path

import pytest

from meta_harness.planner import goal_types

pytestmark = pytest.mark.console_source

SOURCES = Path(__file__).resolve().parents[2] / "console" / "src" / "features" / "goals" / "steps" / "sources.ts"


def test_the_cards_and_the_goal_types_name_the_same_kinds_with_the_same_stops():
    text = SOURCES.read_text()
    declared = re.search(r"export type Source = ([^;]+);", text)
    assert declared, "sources.ts declares the Source type"
    cards = re.findall(r'"([a-z_]+)"', declared.group(1))
    offers = dict(re.findall(r"^  (\w+): \[([^\]]*)\],$", text, re.M))
    sysadmin = re.findall(r'\{ value: "(\w+)",[^\n]*sysadmin: true', text)

    assert cards == [kind.name for kind in goal_types.TYPES]
    # A card offers a stop where its type may stop after its plan: the plan-only switch, or Stop after for a type
    # that may also stop after its review.
    assert {card: '"plan_only"' in offers[card] or '"stop_after"' in offers[card] for card in cards} == {
        kind.name: goal_types.PLAN in kind.may_stop_after for kind in goal_types.TYPES
    }
    assert {card: '"stop_after"' in offers[card] for card in cards} == {
        kind.name: goal_types.REVIEW in kind.may_stop_after for kind in goal_types.TYPES
    }
    assert sysadmin == [kind.name for kind in goal_types.TYPES if kind.sysadmin]
