"""A goal's title and description drafted from its specification, for the New goal form to fill in.

    POST /v1/goals/draft-from-spec  {spec: {name, text} | {ref} | {source: file, repo, path}, repos, tracker?, tracker_settings?}
                                    a title and a statement for the goal, saved nowhere

An operator who loads a specification has already said what the goal is, so the form does not ask them to
write it again: one model call reads the specification and writes the goal's name and what it achieves. A
specification given as an issue's ref (a Jira epic) is read from the goal's tracker, as it is when the goal is
created. One given as a file's repo and path is read from the repo's default branch with the asker's access
(spec_files.read_file), so its text never passes through the caller. The model and its limits are config/planner.json's goal_drafting, and the specification is cut to
what a planning prompt carries (specs.PROMPT_CHARS). The call goes through `retrying.async_transport`, and it
saves nothing, so it is safe to send again. What the model wrote goes through the outbound pipeline, so the
writing pass runs on it before the operator reads it. Its cost is a planning cost of no goal.

A model that fails after its retries answers 502 with what to do; the form keeps what was typed.
"""

from meta_harness import errors, prompts
import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, Callable

import httpx
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import ai, goal_repos, outbound, spoken, work
from meta_harness.planner import drafting, enrich, spec_files, specs

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": (
                f"The goal's name: at most {drafting.TITLE_WORDS} words and {drafting.TITLE_CHARS} characters, "
                "no full stop."
            ),
        },
        "statement": {
            "type": "string",
            "description": (
                "What the goal achieves, in three to six plain sentences an engineer can act on: the outcome, "
                "the main parts of the work, and what the specification leaves out of scope. Only facts the "
                "specification gives."
            ),
        },
    },
    "required": ["title", "statement"],
    "additionalProperties": False,
}
REMEDY = "Try again, or write the title and description yourself: the goal is still planned from the specification"


@dataclass
class SpecDraft:
    title: str
    statement: str
    model: str
    usd_cost: str


def prompt(name: str, text: str) -> prompts.Prompt:
    """The model's input: the specification's name, then its text between markers
    (config/prompts/draft-goal-from-spec-input.txt)."""
    body = text.strip()
    if len(body) > specs.PROMPT_CHARS:
        body = body[: specs.PROMPT_CHARS] + "\n[cut]"
    return prompts.render("draft-goal-from-spec-input", name=name, specification=body)


def _unusable(data: dict[str, Any]) -> str | None:
    """What is wrong with a draft (ai.Check): the form takes a title and a description."""
    return ai.empty({**data, "title": drafting.title_of(data)}, "title", "statement")


async def draft(name: str, text: str, transport: httpx.AsyncBaseTransport | None = None) -> SpecDraft:
    """One model call that names and describes the goal a specification asks for, then the writing pass.

    Raises:
        drafting.DraftError: The gateway is not set, cannot be reached, refused, or the model gave no usable
            answer. The message says why.
    """
    config = drafting.settings()
    answer = await drafting._structured(
        prompts.render("draft-goal-from-spec"), prompt(name, text), SCHEMA, transport, _unusable
    )
    title, statement = drafting.title_of(answer.data), str(answer.data["statement"]).strip()
    # Shown on the console and posted nowhere, and still model-written text for a person to read.
    try:
        checked = await asyncio.gather(
            outbound.prepare(title, outbound.for_console(outbound.TITLE)),
            outbound.prepare(statement, outbound.for_console(outbound.BODY, reader=drafting.STATEMENT_READER)),
        )
    except outbound.Blocked as err:
        raise drafting.DraftError(f"what the model wrote could not be shown: {err}") from err
    return SpecDraft(
        title=" ".join(str(checked[0]).split())[: drafting.TITLE_CHARS],
        statement=enrich.fitted(str(checked[1])),
        model=f"{config['engine']}:{config['model']}",
        usd_cost=answer.usd,
    )


class DraftFromSpecIn(BaseModel):
    spec: specs.SpecIn
    repos: list[str] = Field(default_factory=list, max_length=50)
    tracker: str | None = Field(default=None, min_length=1, max_length=40)
    tracker_settings: dict[str, str] = Field(default_factory=dict)


async def _unread(names: list[str], who: str) -> list[str]:
    """The stand-in when no reader of repos was given: no repo may be read."""
    raise errors.NotThere(f"{', '.join(names)} cannot be read here")


def register(
    app: FastAPI,
    operator: Callable[..., str],
    read_issue: Callable[[str, str | None, list[str], dict[str, str], str], Awaitable[Any]],
    drafter: Callable[[str, str], Awaitable[SpecDraft]] | None = None,
    readable: Callable[[list[str], str], Awaitable[list[str]]] | None = None,
) -> None:
    """Adds the route. read_issue reads an issue of a goal's tracker by ref, for a specification that is one:
    it answers the issue, or raises the error saying why it could not. readable(names, who) gives each repo's name
    if the caller may read it, for a specification given as a file's repo and path."""
    write = drafter or draft

    @app.post(
        "/v1/goals/draft-from-spec",
        openapi_extra=spoken.route(
            spoken.Spoken(
                says="Draft a title and a statement for a goal from a specification file in a repo, and save nothing.",
                phrases=(
                    "draft a goal from a spec",
                    "read the spec and suggest a goal",
                    "what would a goal from this spec say",
                ),
                takes={
                    "spec.repo": spoken.Input.repo(),
                    "spec.path": spoken.Input.spec(),
                    "spec.ref": spoken.Input.issues(),
                    "repos": spoken.Input.repos(),
                },
                question=True,
            )
        ),
    )
    async def draft_from_spec(body: DraftFromSpecIn, who: str = Depends(operator)) -> dict:
        """A title and a statement for the goal the specification asks for. Saves nothing. 422 for a
        specification that cannot be read, 502 when the model fails; both say what to do."""
        spec = body.spec
        specs.check(spec)
        if specs.by_path(spec):
            [repo] = await (readable or _unread)([str(spec.repo)], who)
            file = await spec_files.read_file(repo, str(spec.path))
            name, text = (spec.name or file.name).strip(), file.text
        elif spec.text is not None:
            name, text = (spec.name or "the specification").strip(), spec.text
        else:
            issue = await read_issue(spec.ref, body.tracker, body.repos, body.tracker_settings, who)
            name, text = f"{spec.ref}: {issue.title}", issue.body or ""
        if not text.strip():
            raise errors.YoursToFix(
                f"{name} has nothing to draft from: write the specification there, or write the title and description yourself"
            )
        try:
            with work.current().about(goal_repos.item_repo(body.repos)).run():
                made = await write(name, text)
        except drafting.DraftError as err:
            raise errors.OutsideError(
                f"could not draft the goal from {name}: {err.what.rstrip('.')}. {REMEDY}"
            ) from err
        return {
            "title": made.title,
            "statement": made.statement,
            "spec": name,
            "model": made.model,
            "usd_cost": made.usd_cost,
        }
