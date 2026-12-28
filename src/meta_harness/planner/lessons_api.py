"""The routes the run service calls to give a coding run the rules waiting to go into its repo's AGENTS.md
(planner/lessons.py, docs/technical-design.md, "Repository guidance").

    POST /v1/repo-guidance/seen   keep the repo's AGENTS.md as a coding run read it; returns the waiting rules
    POST /v1/repo-guidance/take   propose waiting rules with the task whose run adds them
    GET  /v1/repo-guidance/decided   the rules people decided that the file does not say yet, for every run

Only a control-plane service may call them: a person's token is refused.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field

from meta_harness import inbound, owners, spoken
from meta_harness.planner import decisions, lessons, repo_rules


class SeenIn(BaseModel):
    repo: str = Field(min_length=1, max_length=300)
    blob: str = Field(default="", max_length=64)
    text: str = Field(default="", max_length=40_000)
    task_id: str = Field(default="", max_length=200)
    path: str = Field(default="", max_length=200)


class TakeIn(BaseModel):
    repo: str = Field(min_length=1, max_length=300)
    task_id: str = Field(min_length=1, max_length=200)
    ids: list[int] = Field(max_length=100)


def _service_only() -> None:
    if owners.asking() is not None:
        raise inbound.NotAllowed("only a control-plane service may ask this")


def register(app: FastAPI, operator: Callable[..., str], events: Any) -> None:
    @app.post(
        "/v1/repo-guidance/seen",
        openapi_extra=spoken.route(spoken.Unspoken("A coding run calls this for itself, never a person.")),
    )
    async def seen(body: SeenIn, who: str = Depends(operator)) -> dict:
        """Keeps the repo's root AGENTS.md as a coding run read it at its base commit, and returns the rules
        waiting to go into it, with the ones already proposed with the run's task: `{rules: [{id, text}]}`."""
        _service_only()
        if await asyncio.to_thread(decisions.note_file, body.repo, body.text):
            decisions.changed(events, body.repo)
        rules = await asyncio.to_thread(lessons.seen, body.repo, body.blob, body.text, body.task_id, body.path)
        return {"rules": rules}

    @app.post(
        "/v1/repo-guidance/take",
        openapi_extra=spoken.route(spoken.Unspoken("A coding run calls this for itself, never a person.")),
    )
    async def take(body: TakeIn, who: str = Depends(operator)) -> dict:
        """Proposes these waiting rules with the task whose run adds them to AGENTS.md:
        `{rules: [{id, text, tasks, origin}]}`, the ones no other task took first. origin is `learned`, `standard` or
        `decision`, and a decided rule also has its `decision`, `title`, `heading` and the `lines` it takes the
        place of."""
        _service_only()
        rules = await asyncio.to_thread(lessons.take, body.repo, body.task_id, body.ids)
        if any(rule["origin"] == repo_rules.DECIDED for rule in rules):
            decisions.changed(events, body.repo)
        return {"rules": rules}

    @app.get(
        "/v1/repo-guidance/decided",
        openapi_extra=spoken.route(spoken.Unspoken("A run asks this for itself as it starts, never a person.")),
    )
    async def decided(repo: str = Query(min_length=1, max_length=300), who: str = Depends(operator)) -> dict:
        """The rules people decided for the repo that its file is not known to say yet, each with its decision:
        `{rules: [{id, text, origin, decision, title, heading, lines}]}`. Every run in the repo is given them."""
        _service_only()
        return {"rules": await asyncio.to_thread(decisions.in_force, repo)}
