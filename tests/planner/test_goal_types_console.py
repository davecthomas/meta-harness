"""New goal's step 1 draws its cards from the planner's list of goal types (planner/goal_types.py `served`), and each
card's label and words are said once, in said.py (said.GOAL_TYPE_CARDS). The console keeps each start's icon, and a
label and a sysadmin flag for each until the list is read or when it cannot be
(console/src/features/goals/steps/sources.ts). These tests hold the console to the planner: the same five starts in
the same order, the same stops, the same labels and the same one card for a sysadmin, no exact copy of a card's words
in a console file, and Help naming each card by its label."""

import re
from pathlib import Path

import pytest

from meta_harness import said
from meta_harness.planner import goal_types

pytestmark = pytest.mark.console_source

CONSOLE = Path(__file__).resolve().parents[2] / "console" / "src"
SOURCES = CONSOLE / "features" / "goals" / "steps" / "sources.ts"
HELP = CONSOLE / "features" / "help" / "topics.ts"


def _kept() -> list[tuple[str, str, bool]]:
    """Each start the console keeps, in order: its name, the label it shows until the list is read, and whether it is
    a sysadmin's."""
    block = re.search(r"^const KEPT: [^=]+= \{\n(.*?)^\};", SOURCES.read_text(), re.M | re.S)
    assert block, "sources.ts keeps each start in KEPT"
    rows = re.findall(r'^  (\w+): \{ icon: \w+, label: "([^"]+)"(, sysadmin: true)? \},$', block.group(1), re.M)
    return [(name, label, bool(sysadmin)) for name, label, sysadmin in rows]


def test_the_console_knows_the_same_starts_as_the_goal_types_with_the_same_stops():
    text = SOURCES.read_text()
    declared = re.search(r"export type Source = ([^;]+);", text)
    assert declared, "sources.ts declares the Source type"
    cards = re.findall(r'"([a-z_]+)"', declared.group(1))
    offers = dict(re.findall(r"^  (\w+): \[([^\]]*)\],$", text, re.M))

    assert cards == [kind.name for kind in goal_types.TYPES]
    assert [name for name, _, _ in _kept()] == cards
    # A card offers a stop where its type may stop after its plan: the plan-only switch, or Stop after for a type
    # that may also stop after its review.
    assert {card: '"plan_only"' in offers[card] or '"stop_after"' in offers[card] for card in cards} == {
        kind.name: goal_types.PLAN in kind.may_stop_after for kind in goal_types.TYPES
    }
    assert {card: '"stop_after"' in offers[card] for card in cards} == {
        kind.name: goal_types.REVIEW in kind.may_stop_after for kind in goal_types.TYPES
    }


def test_the_labels_the_console_shows_until_the_list_is_read_are_the_planners():
    assert _kept() == [(kind.name, said.GOAL_TYPE_CARDS[kind.name][0], kind.sysadmin) for kind in goal_types.TYPES]


def test_no_card_says_its_words_in_the_console():
    """No console file holds an exact copy of a card's words: they come only from the list, so a change to them in
    said.py shows in step 1 with no console change. A copy with other words in it is the reader's to catch."""
    words = {name: says for name, (_, says) in said.GOAL_TYPE_CARDS.items()}
    found = [
        (path.relative_to(CONSOLE).as_posix(), name)
        for path in sorted(CONSOLE.rglob("*.ts*"))
        if ".test." not in path.name
        for name, says in words.items()
        if says in path.read_text()
    ]
    assert found == []


def test_help_names_each_card_by_its_label_in_the_order_step_1_shows_them():
    text = HELP.read_text()
    step = re.search(
        r'text: "Step 1: What does the goal start from\?" \},\s*\{\s*kind: "terms",\s*items: \[(.*?)\],\s*\}',
        text,
        re.S,
    )
    assert step, "Help's Create a goal topic lists step 1's cards"
    named = re.findall(r'^\s*\["([^"]+)",', step.group(1), re.M)

    assert named == [said.GOAL_TYPE_CARDS[kind.name][0] for kind in goal_types.TYPES]
