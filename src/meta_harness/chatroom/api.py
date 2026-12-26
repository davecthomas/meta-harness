"""The signed-in owner's notebook. No request body supplies an author, seat or repo identity."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import db, errors, inbound, outbound, owners
from meta_harness.chatroom import agents, jobs, notes, repos, store, voices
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
    # One reply from any agent. Clients that leave it out invite nobody with a plain message.
    ask_any: bool = Field(False, strict=True)


class Decision(Fields):
    request_id: Key
    verdict: Key
    text: Text
    why: Detail
    seen: Number


class Consent(Fields):
    generation: Number = Field(strict=True)
    enabled: bool = Field(strict=True)
    # The whole ordered list shown in the dialog, checked against the current settings.
    model: str = Field("", max_length=4096)
    request_id: Key | None = None


class Retry(Fields):
    generation: Number = Field(strict=True)
    request_id: Key


class Comparison(Fields):
    first_id: Key
    second_id: Key
    request_id: Key


def owner() -> str:
    """Reject a deployment or an unnamed caller before opening any connection."""
    name = owners.asking()
    if not name or owners.is_system(name) or owners.is_service_actor(name):
        raise inbound.NotAllowed("Sign in to open Agent Chat.")
    return name


def _room(name: str, status: dict) -> dict:
    with db.session() as conn:
        overview = store.overview(conn, name)
    return {
        **status,
        **overview,
        "agents": [{**a, "skill": voices.instructions(a["voice"])} for a in status["agents"]],
        "categories": CATEGORIES,
        "tasks": notes.active(name) if status["enabled"] else [],
        "next_check": (datetime.now(UTC) + timedelta(seconds=jobs.INTERVAL)).isoformat(),
    }


def room() -> dict:
    name = owner()
    return _room(name, agents.status(name))


async def _configure(body: Consent, *, retry: bool = False) -> dict:
    name = owner()
    status = await agents.configure(
        name,
        owners.asking_role(),
        body.enabled,
        body.generation,
        body.model,
        body.request_id or "",
        retry=retry,
    )
    result = await asyncio.to_thread(_room, name, status)
    jobs.wake(name, replies=status["enabled"] and len(status["agents"]) < len(voices.SEATS))
    return result


async def set_agents(body: Consent) -> dict:
    return await _configure(body)


async def retry_setup(body: Retry) -> dict:
    return await _configure(Consent(enabled=True, **body.model_dump()), retry=True)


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
        room = store.lock(conn, name)
        entry = store.append(conn, name, {**fields, **scope})
        asked = body.ask is not None or body.ask_any
        invite = room["enabled"] and entry["seq"] > room["revision"] and (asked or body.kind != "message")
        if invite:
            agents.invite(conn, name, entry, ask_any=body.ask_any)
            if asked:
                entry = store.get(conn, name, entry["id"])
    jobs.wake(name, replies=invite)
    return entry


async def settle(proposal_id: Key, body: Decision) -> dict:
    """Decide from the saved discussion, even after the repo or task has gone."""
    name = owner()
    text = await outbound.prepare(body.text, PERSON)
    why = await outbound.prepare(body.why, PERSON)
    with db.session() as conn:
        answer = store.decide(conn, name, proposal_id, body.verdict, text, why, body.seen, body.request_id)
    jobs.wake(name)
    return answer


async def compare(body: Comparison) -> dict:
    name = owner()
    for entry_id in (body.first_id, body.second_id):
        await repos.check(await asyncio.to_thread(_scope, name, entry_id))
    with db.session() as conn:
        room = store.lock(conn, name)
        entry = store.compare(conn, name, body.first_id, body.second_id, body.request_id)
        invited = entry["seq"] > room["revision"]
        if invited:
            if not room["enabled"] or len(voices.seats(conn, name)) != len(voices.SEATS):
                raise errors.NotNow("Turn on agents before comparing insights.")
            agents.invite(conn, name, entry)
    jobs.wake(name, replies=invited)
    return entry


async def stop(root_id: Key) -> dict:
    name = owner()
    with db.session() as conn:
        entry = store.stop(conn, name, root_id)
    jobs.wake(name)
    return entry


def routes(caller: Callable) -> APIRouter:
    def signed_in(who: inbound.Caller = Depends(caller)) -> None:
        if not who.from_browser:
            raise inbound.NotAllowed("Sign in to open Agent Chat.")
        owner()

    router = APIRouter(prefix="/v1/chatroom", dependencies=[Depends(signed_in)])
    router.get("/room")(room)
    router.get("/entries")(entries)
    router.post("/search")(search)
    router.post("/entries")(post)
    router.post("/proposals/{proposal_id}/decision")(settle)
    router.put("/agents")(set_agents)
    router.post("/agents/retry")(retry_setup)
    router.post("/comparisons")(compare)
    router.post("/comparisons/{root_id}/stop")(stop)
    return router
