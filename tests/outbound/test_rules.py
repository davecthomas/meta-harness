"""The writing rules: one block, from the writing skill, in every prompt whose answer a person reads."""

import asyncio
import ast
import re
from pathlib import Path

import pytest

from meta_harness.config import skills
from meta_harness.config import store as config_store
from meta_harness.outbound import rules
from meta_harness.run_service import activities, writing
from meta_harness.run_service.prompt_activities import LOOP_TEMPLATES
from meta_harness.run_service.shared import LoopPromptRequest
from meta_harness import prompts

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
SHIPPED = (skills.skills_dir() / "no-ai-slop2" / "WRITING-RULES.md").read_text(encoding="utf-8").strip()
# The run prompts that end in text for people: a pull request's summary, a review, a plan's issues.
RUN_PROMPTS = (
    activities.REPO_TEMPLATE,
    *LOOP_TEMPLATES.values(),
    activities.PLAN_TEMPLATE,
    activities.PLAN_REVIEW_TEMPLATE,
)


def _skills(monkeypatch, files: dict[str, str] | Exception) -> None:
    def current_document(kind: str) -> dict:
        if isinstance(files, Exception):
            raise files
        return {"skills": {"no-ai-slop2": {"files": files}}}

    monkeypatch.setattr(config_store, "current_document", current_document)


def test_the_rules_come_from_the_shipped_file_whatever_the_stored_skill_holds(monkeypatch):
    # The rules go in every prompt, so a stored copy never decides them: not a changed one, not an unreadable one.
    for held in ({"WRITING-RULES.md": "An admin's rules.\n"}, {"SKILL.md": "..."}, RuntimeError("no database")):
        _skills(monkeypatch, held)
        assert rules.block() == SHIPPED
    assert rules.after("You write an update.") == f"You write an update.\n\n{SHIPPED}"
    assert SHIPPED.startswith("Writing rules") and "under 25 words" in SHIPPED


def test_a_service_does_not_start_with_the_writing_skill_unlocked(monkeypatch):
    rules.check_settings()

    def refuse(needed: list[str]) -> None:
        raise RuntimeError(f"{needed[0]} must be locked")

    monkeypatch.setattr(skills, "check_locked", refuse)
    with pytest.raises(RuntimeError, match="no-ai-slop2 must be locked"):
        rules.check_settings()


def test_the_rules_setting_is_checked_at_startup_and_a_bad_one_is_named(monkeypatch):
    rules.check_settings()
    good = dict(writing.settings())
    for bad in ("", None, "NO-SUCH-FILE.md"):
        monkeypatch.setattr(writing, "settings", lambda bad=bad: {**good, "rules": bad})
        with pytest.raises(RuntimeError, match="writing_pass.rules"):
            rules.check_settings()


# The model calls whose system prompt is one locked skill's own file in place of the rules, by file.
RUNS_ONE_SKILL = {"writing.py": "system_prompt(reader, short)"}
# The ways to ask a model. skill_chain.ask puts its skills after the system prompt it is given, which carries the rules
# as any other does, so its own call to ai.ask is checked where each caller of it is.
ASKS = ("ai.ask", "skill_chain.ask")
ASKS_FOR_A_CALLER = {"skill_chain.py": "after(system, chain)"}


def test_every_model_call_made_here_ends_its_system_prompt_with_the_rules():
    """A control-plane model call goes through ai.ask or skill_chain.ask, and a person reads what each one writes: an
    update, a goal, a split's parts, a name, a reason. A new one that leaves the rules out fails here."""
    calls = 0
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)) if any(f"{ask}(" in text for ask in ASKS) else ():
            if not (isinstance(node, ast.Call) and ast.unparse(node.func) in ASKS):
                continue
            calls += 1
            system = ast.unparse(node.args[3])
            if ASKS_FOR_A_CALLER.get(path.name) == system:
                continue
            if path.name in RUNS_ONE_SKILL and system == RUNS_ONE_SKILL[path.name]:
                # The writing pass runs one skill's own file on a text: the skill is the rules for that call.
                continue
            # A caller that passes a request it built says its system prompt where it builds it.
            built = re.findall(r'"system_prompt": (.*),\n', text)
            for value in built if not system.startswith("writing_rules.after(") else [system]:
                assert value.startswith("writing_rules.after("), (
                    f"{path.name} asks a model with the system prompt {value}, without the writing rules: wrap "
                    "it in `writing_rules.after(...)` (meta_harness.outbound.rules)"
                )
            assert system.startswith("writing_rules.after(") or built, (
                f"{path.name}:{node.lineno} names no system prompt"
            )
    assert calls >= 12


def test_each_run_prompt_that_writes_for_people_carries_the_rules(monkeypatch):
    _skills(monkeypatch, {"WRITING-RULES.md": SHIPPED})
    for name in RUN_PROMPTS:
        template = prompts.source(name)
        assert template.rstrip().endswith("$writing_rules"), f"prompts/{name}.txt does not end with $writing_rules"

    request = LoopPromptRequest(
        kind="fix", repo="o/r", title="A fix", description="Fix it.", checks=[], base="main", branch="mh/t-1"
    )
    prompt = asyncio.run(activities.loop_prompt(request))
    assert prompt.endswith(SHIPPED) and "$writing_rules" not in prompt
