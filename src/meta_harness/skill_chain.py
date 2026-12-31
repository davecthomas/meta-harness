"""Several skills on one answer, in one model call (docs/technical-design.md, "Skills").

A caller names the skills in the order they run. One prompt holds them all, and tells the model to run each on what
the ones before it gave, so the last skill has the final word on the wording. The model runs the whole chain before
it answers, so a chain costs one call however many skills it has.

    chain = [skill_chain.Step("plain-finding", told=reader), "speak-simply"]
    answer = await skill_chain.ask(work, "clean_up", model, system, prompt, SCHEMA, chain=chain, max_tokens=400)

Each skill is a locked one, read from its shipped file, so a pull request decides what a chain says. A service whose
code runs a chain passes it to `check` at startup. The words around the skills are the skill-chain prompts in
config/prompts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from meta_harness import ai, prompts, retrying
from meta_harness.config import skills
from meta_harness.work import Work


@dataclass(frozen=True)
class Step:
    """One skill of a chain. told: what the request says to this skill, such as who reads its words: a prompt from
    config/prompts (prompts.render), so no code holds words a model is told."""

    skill: str
    told: prompts.Prompt | None = None


@dataclass(frozen=True)
class OneOf:
    """A step that holds several skills, of which an answer uses one. skills: each skill's name by the label the task
    knows it by."""

    skills: Mapping[str, str]


# What a chain is made of. A bare name is a Step with nothing more to say to the skill.
Link = str | Step | OneOf


def _named(link: Link) -> list[str]:
    """The skills one link names."""
    if isinstance(link, OneOf):
        return list(link.skills.values())
    return [link.skill if isinstance(link, Step) else link]


def names(chain: Sequence[Link]) -> list[str]:
    """Every skill the chain names, in order."""
    return [name for link in chain for name in _named(link)]


def check(chain: Sequence[Link]) -> None:
    """Raises RuntimeError at startup for a chain that cannot run: a step with no skill, or a skill that is not
    shipped and locked."""
    if not chain or not all(_named(link) for link in chain):
        raise RuntimeError("A skill chain or one of its steps names no skill. Name a locked skill in every step")
    skills.check_locked(names(chain))


def _step(number: int, link: Link) -> prompts.Prompt:
    """One link as the model reads it, under its place in the chain."""
    step = str(number)
    if isinstance(link, OneOf):
        choices = [
            prompts.render("skill-chain-choice", label=label, name=name, text=skills.shipped_text(name))
            for label, name in link.skills.items()
        ]
        return prompts.render("skill-chain-one-of", step=step, skills=prompts.joined("\n\n", choices))
    given = link if isinstance(link, Step) else Step(link)
    text = skills.shipped_text(given.skill)
    body = prompts.joined("\n\n", [given.told, text] if given.told else [text])
    return prompts.render("skill-chain-step", step=step, name=given.skill, body=body)


def text(chain: Sequence[Link]) -> prompts.Prompt:
    """What the model is told to run the chain: the order, how a later skill treats an earlier one's words, and each
    skill's own text."""
    steps = [_step(number, link) for number, link in enumerate(chain, 1)]
    return prompts.render("skill-chain", steps=prompts.joined("\n\n", steps))


def after(prompt: prompts.Prompt, chain: Sequence[Link]) -> prompts.Prompt:
    """A prompt with the chain after it. It goes last, after the charter and the writing rules, so the chain's last
    skill has the final word. The call's cost record names the chain's prompt beside the caller's. An answer that runs
    no skill, such as a list of names, has an empty chain, and its prompt stays as it is."""
    return prompts.joined("\n\n", [prompt, text(chain)]) if chain else prompt


async def ask(
    work: Work,
    job: str,
    model: str,
    system: prompts.Prompt,
    prompt: prompts.Prompt,
    schema: dict[str, Any],
    *,
    chain: Sequence[Link],
    max_tokens: int,
    max_input_tokens: int | None = None,
    timeout: float = ai.SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
    repeat: bool = False,
    policy: retrying.Policy | None = None,
    extra: dict[str, Any] | None = None,
    purpose: str | None = None,
    check: ai.Check | None = None,
    again_within: float | None = None,
) -> ai.Answer:
    """One structured answer whose words went through the chain's skills, from one `ai.ask` call. chain: the skills in
    the order they run. Every other argument, and what this raises, is as `ai.ask` says."""
    return await ai.ask(
        work,
        job,
        model,
        after(system, chain),
        prompt,
        schema,
        max_tokens=max_tokens,
        max_input_tokens=max_input_tokens,
        timeout=timeout,
        transport=transport,
        repeat=repeat,
        policy=policy,
        extra=extra,
        purpose=purpose,
        check=check,
        again_within=again_within,
    )
