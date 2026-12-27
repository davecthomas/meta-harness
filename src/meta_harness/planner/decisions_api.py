"""The routes that keep a repo's decisions and show them (planner/decisions.py, docs/specs/repo-decisions.md).

    POST /v1/repo-decisions   Agent Chat saves a decision for the person whose room it was made in
    GET  /v1/repo-decisions   the decisions of each repo the person may read, for the ADR tab of the Repos page

A person may add a decision to a repo they may start a goal in, by the check a goal gets (repo_access.goal_repos).
They read the decisions of a repo they can read, by the check the Health tab makes (reach.readable).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import inbound, owners, spoken, work
from meta_harness.planner import decisions, reach

log = logging.getLogger("meta_harness.planner")

ONLY_AGENT_CHAT = "Make a decision in Agent Chat. Its ADR agent writes what goes into the repo's rules."
Line = Annotated[str, Field(min_length=1, max_length=2000)]


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    key: str = Field(min_length=1, max_length=128)
    repo: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=80)
    stands: str = Field(min_length=1, max_length=600)
    why: str = Field(min_length=1, max_length=300)
    rule: str = Field(min_length=1, max_length=300)
    heading: str = Field(default="", max_length=200)
    said_by: str = Field(default="", max_length=2000)
    replaces: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=20)
    lines: list[Line] = Field(default_factory=list, max_length=20)
    post: str = Field(default="", max_length=128)
    made_by: dict[str, Any] = Field(default_factory=dict)


def register(
    app: FastAPI,
    caller: Callable[..., Any],
    tasks: Any,
    events: Any,
    goal_repos: Callable[..., Awaitable[list[str]]],
) -> None:
    """caller: who is calling (inbound.identify). goal_repos: the repos a person may start a goal in, spelled as Muxxy
    spells them (repo_access.goal_repos)."""

    async def pull_requests(found: list[dict[str, Any]]) -> None:
        """Gives each decision whose rule is in a pull request its address. The task may be another person's, so it is
        read as the deployment, and a task that cannot be read leaves the address out."""
        waiting = {d["task_id"] for repo in found for d in repo["decisions"] if d["task_id"]}
        urls: dict[str, str] = {}
        with work.Work.for_deployment("the pull requests that add decided rules").run():
            for task_id in waiting:
                try:
                    urls[task_id] = str((await asyncio.to_thread(tasks.get, task_id)).get("pr_url") or "")
                except Exception as err:  # noqa: BLE001 - the decision still shows where its rule is
                    log.warning("decisions: task %s could not be read: %s", task_id, err, extra={"problem": "outside"})
        for repo in found:
            for decision in repo["decisions"]:
                decision["pr_url"] = urls.get(decision.pop("task_id") or "", "")

    @app.post(
        "/v1/repo-decisions",
        openapi_extra=spoken.route(
            spoken.Unspoken("Agent Chat saves a decision once a person has read what its ADR agent wrote.")
        ),
    )
    async def save(body: DecisionIn, who: inbound.Caller = Depends(caller)) -> dict:
        """Keeps the decision and its rule: `{id}`. The same save sent again answers with the decision it made."""
        person = owners.asking()
        if not who.service or who.from_browser or not person:
            raise inbound.NotAllowed(ONLY_AGENT_CHAT)
        [repo] = await goal_repos([body.repo], person)
        new = decisions.New(**{**body.model_dump(), "repo": repo}, decided_by=person)
        made = await asyncio.to_thread(decisions.save, new)
        decisions.changed(events, repo)
        return {"id": made}

    @app.get(
        "/v1/repo-decisions",
        openapi_extra=spoken.route(
            spoken.Spoken(
                says="Lists what people decided about each repo, and whether each decision's rule is in the repo's "
                "rules file.",
                phrases=(
                    "what have we decided about our repos",
                    "list the decisions for our repos",
                    "which decisions are still waiting to go into the rules file",
                ),
                takes={"replaced": spoken.Input.switch()},
            )
        ),
    )
    async def listed(replaced: bool = False, who: inbound.Caller = Depends(caller)) -> dict:
        """`{repos: [{repo, file, decisions}]}`: each decision with its rule and its `place`, which is waiting,
        pull_request (with `pr_url`), in_file or taken_out. replaced: the replaced ones too, whose place is
        replaced. `post` is given only to the person who made the decision."""
        found = await asyncio.to_thread(
            decisions.listed, await reach.readable(who.actor), owners.asking() or "", replaced
        )
        await pull_requests(found)
        return {"repos": found}
