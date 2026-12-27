"""Several skills run on one answer in one model call (meta_harness.skill_chain)."""

import inspect
import json
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from meta_harness import ai, prompts, skill_chain
from meta_harness.skill_chain import OneOf, Step
from meta_harness.work import Work

TEXTS = {"dry": "Be dry.", "warm": "Be warm.", "plain": "Use short words.", "loud": "Shout."}
VOICES = OneOf({"Skeptic": "dry", "Enthusiast": "warm"})
READER = prompts.render("hello-v1")
SYSTEM, PROMPT = prompts.render("chatroom-name"), prompts.render("chatroom-input", records="{}")


@pytest.fixture(autouse=True)
def shipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Four short skills, of which `loud` is not locked."""
    for name, text in TEXTS.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: A test skill.\n---\n\n{text}\n")
    (tmp_path / "locked.json").write_text(json.dumps({"locked": ["dry", "warm", "plain"]}))
    monkeypatch.setenv("MH_SKILLS_DIR", str(tmp_path))


def test_a_chain_holds_each_skill_once_in_order_and_each_is_told_its_own_words() -> None:
    chain = [VOICES, Step("plain", told=READER), "dry"]
    said = str(skill_chain.text(chain))
    voices = [
        f'<skill label="{label}" name="{name}">\n{TEXTS[name]}\n</skill>' for label, name in VOICES.skills.items()
    ]
    blocks = [
        '<one_of step="1">',
        *voices,
        "</one_of>",
        f'<skill step="2" name="plain">\n{READER}\n\n{TEXTS["plain"]}\n</skill>',
        f'<skill step="3" name="dry">\n{TEXTS["dry"]}\n</skill>',
    ]
    assert [said.count(block) for block in blocks] == [1] * len(blocks)
    assert sorted(blocks, key=said.index) == blocks and said.endswith(blocks[-1])
    assert said.count("<skill ") == 4 and said.count(str(READER)) == 1
    assert skill_chain.names(chain) == ["dry", "warm", "plain", "dry"]


def test_a_bare_name_is_a_step_and_a_change_to_what_a_skill_is_told_shows_in_the_digest() -> None:
    assert skill_chain.text(["plain"]) == skill_chain.text([Step("plain")])
    assert skill_chain.text(["plain"]).digest != skill_chain.text([Step("plain", told=READER)]).digest


@pytest.mark.parametrize(
    ("chain", "locked", "said"),
    [
        ([], [], "names no skill"),
        ([OneOf({}), "plain"], ["plain"], "names no skill"),
        (["plain", "loud"], ["plain"], "loud must be locked"),
        ([OneOf({"Loud": "loud"}), "plain"], ["plain"], "loud must be locked"),
        (["plain", "gone"], ["plain", "gone"], "gone, which config/skills/ does not hold"),
    ],
)
def test_a_chain_with_a_skill_that_is_not_locked_or_not_there_stops_startup(
    tmp_path: Path, chain: Sequence[skill_chain.Link], locked: list[str], said: str
) -> None:
    skill_chain.check([VOICES, "plain"])
    (tmp_path / "locked.json").write_text(json.dumps({"locked": locked}))
    with pytest.raises(RuntimeError, match=said):
        skill_chain.check(chain)


async def test_a_chain_is_one_call_with_the_skills_last_and_the_rest_as_the_caller_gave_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ways = {f: inspect.signature(f).parameters for f in (ai.ask, skill_chain.ask)}
    keywords = {name: p.default for name, p in ways[ai.ask].items() if p.kind is p.KEYWORD_ONLY}
    taken = {name: p.default for name, p in ways[skill_chain.ask].items() if p.kind is p.KEYWORD_ONLY}
    assert taken == {**keywords, "chain": inspect.Parameter.empty}, "a chain's call takes what any call takes"
    asked = AsyncMock()
    monkeypatch.setattr(ai, "ask", asked)
    given = {name: object() for name in keywords}
    work, schema, chain = Work.for_deployment("a test"), {"type": "object"}, [VOICES, "plain"]

    answer = await skill_chain.ask(work, "report", "openai:m", SYSTEM, PROMPT, schema, chain=chain, **given)

    assert answer is asked.return_value
    asked.assert_awaited_once()
    (*first, system, prompt, sent), named = asked.await_args.args, asked.await_args.kwargs
    assert (first, prompt, sent, named) == ([work, "report", "openai:m"], PROMPT, schema, given)
    assert str(system) == f"{SYSTEM}\n\n{skill_chain.text(chain)}"
    assert [use.partition("@")[0] for use in system.uses] == ["chatroom-name", "skill-chain"]


def test_an_empty_chain_leaves_the_prompt_as_it_is() -> None:
    assert skill_chain.after(SYSTEM, []) is SYSTEM
