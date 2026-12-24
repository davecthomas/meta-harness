"""The signed-in owner's notebook. No request body supplies an author, seat or repo identity."""

import asyncio
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import db, errors, inbound, outbound, owners, passes
from meta_harness.chatroom import changes, repos, store
from meta_harness.chatroom.categories import CATEGORIES

Key = Annotated[str, Field(min_length=1, max_length=128)]
Text = Annotated[str, Field(min_length=1, max_length=600)]
Detail = Annotated[str, Field(max_length=300)]
Number = Annotated[int, Field(ge=0, le=2**63 - 1)]
PERSON = outbound.Context(outbound.OWN, outbound.COMMENT, outbound.PERSON, redact=True)


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=600)


class Page(Fields):
    view: str = "discussions"
    repo_id: Key | None = None
    category: Key | None = None
    kind: Key | None = None
    through: Number | None = None
    before: Number | None = None
    thread_of: Key | None = None


class Search(Page):
    words: Text


class Post(Fields):
    request_id: Key
    repo: Detail
    kind: Key
    text: Text
    parent_id: Key | None = None
    subject: str = Field("", max_length=80)
    topic: str = Field("", max_length=60)
    category: Key | None = None
    evidence: Detail = ""
    why: Detail = ""
    alternative: Detail = ""
    replaces_id: Key | None = None
    ask: int | None = Field(None, strict=True, ge=1, le=4)


class Decision(Fields):
    request_id: Key
    verdict: Key
    text: Text
    why: Detail
    seen: Number


def owner() -> str:
    """Reject a deployment or an unnamed caller before opening any connection."""
    name = owners.asking()
    if not name or owners.is_system(name) or owners.is_service_actor(name):
        raise inbound.NotAllowed("Sign in to open your Chatroom.")
    return name


def room() -> dict:
    name = owner()
    with db.session() as conn:
        return {
            **store.overview(conn, name),
            "categories": CATEGORIES,
            "agents_available": False,
            "enabled": False,
            "generation": 0,
            "agents": [],
            "tasks": [],
        }


def _page(page: Page) -> dict:
    name = owner()
    with db.session() as conn:
        return store.entries(conn, name, **page.model_dump())


def entries(page: Annotated[Page, Query()]) -> dict:
    return _page(page)


def search(page: Search) -> dict:
    """Keep private search words out of URLs, including those in access logs."""
    return _page(page)


def _scope(name: str, entry_id: str) -> dict:
    with db.session() as conn:
        return store.scope(conn, name, entry_id)


async def post(body: Post) -> dict:
    name = owner()
    if body.parent_id:
        scope = await asyncio.to_thread(_scope, name, body.parent_id)
        if body.repo != scope["repo_name"]:
            raise errors.YoursToFix("Reply in the original repo.")
        await repos.check(scope)
    else:
        scope = await repos.resolve(body.repo)
    fields = body.model_dump(exclude={"repo"})
    for key in store.LIMITS:
        if fields[key]:
            fields[key] = await outbound.prepare(fields[key], PERSON)
    with db.session() as conn:
        entry = store.append(conn, name, {**fields, **scope})
    passes.once("announce Chatroom", changes.announce(name))
    return entry


async def settle(proposal_id: Key, body: Decision) -> dict:
    """Decide from the saved discussion, even after the repo or task has gone."""
    name = owner()
    text = await outbound.prepare(body.text, PERSON)
    why = await outbound.prepare(body.why, PERSON)
    with db.session() as conn:
        answer = store.decide(conn, name, proposal_id, body.verdict, text, why, body.seen, body.request_id)
    passes.once("announce Chatroom", changes.announce(name))
    return answer


def routes(caller: Callable) -> APIRouter:
    def signed_in(who: inbound.Caller = Depends(caller)) -> None:
        if not who.from_browser:
            raise inbound.NotAllowed("Sign in to open your Chatroom.")
        owner()

    router = APIRouter(prefix="/v1/chatroom", dependencies=[Depends(signed_in)])
    router.get("/room")(room)
    router.get("/entries")(entries)
    router.post("/search")(search)
    router.post("/entries")(post)
    router.post("/proposals/{proposal_id}/decision")(settle)
    return router
