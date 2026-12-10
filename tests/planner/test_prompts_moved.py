"""Each planner prompt that moved to config/prompts renders the text the code built before the move
(docs/technical-design.md, "Prompts in one folder"). prompts_before/ holds that text, written from the old code with the
inputs in prompt_cases.py."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from meta_harness import prompts
from meta_harness.health import filing, summary
from meta_harness.outbound import rules as writing_rules
from meta_harness.run_service import writing
from meta_harness.planner import (
    actions,
    drafting,
    enrich,
    fix_issue,
    lessons,
    narratives,
    next_steps,
    overview,
    plan_review,
    planning,
    sizing,
    spec_draft,
    specs,
    split_rule,
    splits,
    voice,
)
from meta_harness.supervisor import diagnose
from meta_harness.tasks import store as task_store

from . import prompt_cases as c

BEFORE = Path(__file__).with_name("prompts_before")
EARLIER = [{"id": "f1", "says": "Too big.", "change": ""}, {"id": "f2", "says": "Vague.", "change": "Say more."}]


def _for_reader(name: str) -> prompts.Prompt:
    """A narrative's system prompt as its model call sends it: the task, the writing rules, then the reader."""
    reader = prompts.render("narrative-reader", reader=c.READER).text
    return writing_rules.after(prompts.render(name, voice=narratives.voiced()), reader)


def _since(name: str, last: dict | None) -> prompts.Prompt:
    """An update's or a report's input, as write_update and write_report fill it."""
    return prompts.render(
        name,
        facts=json.dumps(c.FACTS, indent=1, default=str),
        last=json.dumps(last, indent=1) if last else prompts.render("no-last-update").text,
    )


# A prompt a model call sends, or text a task's description or the planner's note carries.
CASES: dict[str, Callable[[], prompts.Prompt | str]] = {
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
    "goal-update": lambda: prompts.render(
        "goal-update",
        accept_fix="accept_fix",
        approve_plan="approve_plan",
        voice=voice.instructions(planning.settings(), "update"),
    ),
    "goal-update-input": lambda: _since("goal-update-input", c.LAST),
    "goal-update-input-first": lambda: _since("goal-update-input", None),
    "overview-report": lambda: prompts.render("overview-report", voice=overview.voiced("report")),
    "overview-report-input": lambda: _since("overview-report-input", c.LAST),
    "overview-report-input-first": lambda: _since("overview-report-input", None),
    "overview-answer": lambda: prompts.render(
        "overview-answer", open_plan="open_plan", approve_plan="approve_plan", voice=overview.voiced("answer")
    ),
    "overview-answer-input": lambda: prompts.render(
        "overview-answer-input", facts=json.dumps(c.FACTS, indent=1, default=str), question=json.dumps(c.QUESTION)
    ),
    "narrative-goal": lambda: _for_reader("narrative-goal"),
    "narrative-overview": lambda: _for_reader("narrative-overview"),
    "narrative-goal-input": lambda: prompts.render("goal-facts", facts=json.dumps(c.FACTS, indent=1, default=str)),
    "narrative-overview-input": lambda: prompts.render(
        "narrative-overview-input", narratives=json.dumps(c.TOLD, indent=1)
    ),
    "next-steps-with-voice": next_steps.system,
    "learn-rules": lambda: prompts.render("learn-rules"),
    "learn-rules-input": lambda: lessons._learn_prompt(c.GUIDANCE, c.RULES, c.ITEMS, 12),
    "learn-rules-input-empty": lambda: lessons._learn_prompt("  ", [], [], 100),
    "keep-rules": lambda: prompts.render("keep-rules"),
    "keep-rules-input": lambda: lessons._keep_prompt(c.GUIDANCE, c.RULES[:1]),
    "keep-rules-input-empty": lambda: lessons._keep_prompt("", []),
    "review-plan": lambda: plan_review.prompt(c.REVIEW_GOAL, c.REVIEW_PLAN, c.REVIEW_SPEC, EARLIER),
    "review-plan-first": lambda: plan_review.prompt(
        {"statement": "Fix it.", "repos": ["o/web"]}, {"version": 1, "drafts": []}, None, []
    ),
    "revise-plan": lambda: plan_review.revision_note(c.FINDINGS),
    "revise-plan-blocking-only": lambda: plan_review.revision_note(c.FINDINGS[:1]),
    "health-issue": lambda: prompts.render("health-issue"),
    "health-issue-input": lambda: filing.prompt(c.PROBLEM, c.CODE, 100_000, {"g-1": "goal"}),
    "health-issue-input-no-code": lambda: filing.prompt(c.PROBLEM, "", 100_000),
    "health-issue-no-exception": lambda: prompts.render("health-issue-no-exception"),
    "health-issue-exception-input": lambda: filing.prompt(c.RAISED, c.CODE, 100_000, {"g-1": "goal"}, c.CODE),
    "health-issue-exception-input-no-code": lambda: filing.prompt(c.RAISED, "", 100_000),
    "health-summary": summary.system_prompt,
    "health-summary-input": lambda: summary.prompt(c.PROBLEM, {}, 100_000),
    "clean-up-engineer": lambda: writing.system_prompt(writing.ENGINEER, False),
    "clean-up-engineer-short": lambda: writing.system_prompt(writing.ENGINEER, True),
    "clean-up-operator": lambda: writing.system_prompt(writing.OPERATOR, False),
    "clean-up-operator-short": lambda: writing.system_prompt(writing.OPERATOR, True),
    "clean-up-input": lambda: writing._prompt(c.WRITTEN, c.WRITING_HITS, c.WRITING_MAYBE),
    "clean-up-input-plain": lambda: writing._prompt(c.WRITTEN, []),
    "diagnose-failure": diagnose.system,
    "split-rule-8": lambda: prompts.joined("\n", split_rule.prompt_lines(8)).text,
    **{
        f"voice-{tone}-{detail}-{writing}": (
            lambda t=tone, d=detail, w=writing: voice.instructions({"voice": {"tone": t, "detail": d}}, w)
        )
        for tone in voice.TONES
        for detail in voice.DETAILS
        for writing in voice.WRITINGS
    },
    "diagnose-failure-input": lambda: diagnose.prompt("connection reset by peer while the gateway answered"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_moved_prompt_says_what_the_code_said_before(case, monkeypatch):
    if case.endswith("-cut"):
        # A short limit, so the baseline stays small.
        monkeypatch.setattr(specs, "PROMPT_CHARS", 20)

    made = CASES[case]()
    assert (made.text if isinstance(made, prompts.Prompt) else made) == (BEFORE / f"{case}.txt").read_text(
        encoding="utf-8"
    )


def test_every_baseline_has_its_case():
    assert {p.stem for p in BEFORE.glob("*.txt")} == set(CASES)


def test_a_prompt_names_only_actions_the_code_reads():
    assert prompts.one_of("accept_fix", actions.ACTIONS) == "accept_fix"
    with pytest.raises(prompts.PromptError, match="does not know"):
        prompts.one_of("approve_everything", actions.ACTIONS)
