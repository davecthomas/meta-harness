"""Each planner prompt that moved to config/prompts renders the text the code built before the move
(docs/specs/prompts-in-one-folder.md, Checks). prompts_before/ holds that text, written from the old code with the
inputs in prompt_cases.py."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from meta_harness import prompts
from meta_harness.planner import drafting, enrich, fix_issue, planning, sizing, spec_draft, specs, splits, voice
from meta_harness.tasks import store as task_store

from . import prompt_cases as c

BEFORE = Path(__file__).with_name("prompts_before")
CASES: dict[str, Callable[[], prompts.Prompt]] = {
    "name-tasks": lambda: prompts.render("name-tasks", name_chars=str(task_store.NAME_CHARS)),
    "name-tasks-list": lambda: prompts.render("name-tasks-list", tasks=json.dumps(c.SHOWN, indent=1)),
    "size-issue": sizing.system_prompt,
    "size-issue-input": lambda: sizing.size_prompt(c.ISSUE, 4000),
    "size-issue-input-empty": lambda: sizing.size_prompt(c.EMPTY, 4000),
    "size-issue-input-cut": lambda: sizing.size_prompt(c.LONG, 10),
    "draft-goal": lambda: prompts.render("draft-goal"),
    "draft-goal-issues": lambda: drafting.draft_prompt("bug", [c.ISSUE, c.EMPTY, c.LONG], 10),
    "draft-goal-issues-labels": lambda: drafting.draft_prompt("bug,ui", [c.ISSUE], 4000),
    "draft-goal-issues-none": lambda: drafting.draft_prompt("bug", [], 4000),
    "name-goal": lambda: prompts.render("name-goal"),
    "name-goal-description": lambda: prompts.render("name-goal-description", description=c.DESCRIPTION),
    "draft-goal-from-spec": lambda: prompts.render("draft-goal-from-spec"),
    "draft-goal-from-spec-input": lambda: spec_draft.prompt("exports.md", c.SPEC_TEXT),
    "draft-goal-from-spec-input-cut": lambda: spec_draft.prompt("big.md", "y" * 200),
    "split-issue": splits.draft_prompt,
    "split-issue-input": lambda: prompts.render("split-issue-input", issue=json.dumps(c.SPLIT_SHOWN, indent=1)),
    "fix-plan-gaps": lambda: prompts.render("fix-plan-gaps", voice=voice.instructions(planning.settings(), "update")),
    "fix-plan-gaps-input": lambda: prompts.render("fix-plan-gaps-input", plan=json.dumps(c.PLAN, indent=1)),
    "improve-goal": lambda: prompts.render("improve-goal"),
    "improve-goal-input": lambda: enrich.prompt(c.KNOWN, 1),
    "improve-goal-input-empty": lambda: enrich.prompt(enrich.Known(statement=""), 5),
    "fix-issue": lambda: prompts.render("fix-issue"),
    "fix-issue-input": lambda: fix_issue.fix_prompt(c.ISSUE, c.PARTS, c.PATHS, c.CHECKS, 10),
    "fix-issue-input-empty": lambda: fix_issue.fix_prompt(c.EMPTY, {}, [], [], 4000),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_moved_prompt_says_what_the_code_said_before(case, monkeypatch):
    if case.endswith("-cut"):
        # A short limit, so the baseline stays small.
        monkeypatch.setattr(specs, "PROMPT_CHARS", 20)

    assert CASES[case]().text == (BEFORE / f"{case}.txt").read_text(encoding="utf-8")


def test_every_baseline_has_its_case():
    assert {p.stem for p in BEFORE.glob("*.txt")} == set(CASES)
