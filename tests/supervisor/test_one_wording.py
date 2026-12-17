"""One sentence per fact (docs/specs/needs-one-place.md, "One cause, one sentence").

A Task Manager decision whose kind has a sentence in said.KINDS asks for that sentence's step (Decision fills it),
so the needs list asks what the task's page says. A rule that writes its own ask beside such a kind is a second
wording of the same step, and drifts from it.
"""

import ast
from pathlib import Path

from meta_harness import said
from meta_harness.supervisor import failures, moves, rules

RULES_PY = Path(rules.__file__)


def test_no_rule_writes_an_ask_for_a_kind_whose_sentence_names_the_step():
    written = []
    for node in ast.walk(ast.parse(RULES_PY.read_text())):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Decision"):
            continue
        given = {k.arg: k.value for k in node.keywords}
        ask, kind = given.get("ask"), given.get("kind")
        # An ask built from the task's facts (an f-string naming its pull request) is a follow-up: the kind's step
        # names no pull request yet. A plain written ask is always a second wording of the step.
        if not (isinstance(kind, ast.Constant) and kind.value in said.KINDS and isinstance(ask, ast.Constant)):
            continue
        step = said.KINDS[kind.value].next
        # A kind whose step is a stop's own (failed, set_aside) is worded from the stop: its rule says the ask.
        if "{stopped}" in step or "{goes_on}" in step:
            continue
        written.append(f"rules.py:{node.lineno} {kind.value}")
    assert written == [], "leave the ask out: Decision takes it from said.KINDS"


def test_each_permission_has_one_situation_one_sentence_and_one_first_move():
    for permission in failures.PERMISSIONS:
        situation = failures.PERMISSION_SITUATIONS[permission]
        assert rules.PERMISSIONS[permission] == situation and situation in said.KINDS, permission
        assert moves.PERMISSION_MOVES[situation] == failures.PERMISSION_LIFTS[permission], permission


def test_every_diagnosis_a_card_writes_is_worded_once_in_said():
    from meta_harness.supervisor import explain

    for kind, _ in explain.RULES:
        assert kind == "clean_conflict" or kind in said.STOPS, f"{kind}: its words belong in said.STOPS"
