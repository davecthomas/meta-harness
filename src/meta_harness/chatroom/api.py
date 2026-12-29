"""The signed-in owner's notebook. No request body supplies an author, seat or repo identity."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import db, errors, inbound, outbound, owners, spoken
from meta_harness.chatroom import agents, cleanup, decisions, jobs, model, notes, repos, store, voices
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
    # An answer from any agent. Clients that leave it out invite nobody with a plain message.
    ask_any: bool = Field(False, strict=True)


class Ruling(Fields):
    """A decision in the owner's own words."""

    request_id: Key
    verdict: Key
    text: Text
    why: Detail
    seen: Number


class Decision(Fields):
    """A decision as the form saves it: the ADR agent's draft by its id, or the owner's own words."""

    request_id: Key
    verdict: Key = "accept"
    text: Annotated[str, Field(max_length=600)] = ""
    why: Detail = ""
    seen: Number
    draft: Annotated[str, Field(max_length=128)] = ""
    add: bool = Field(False, strict=True)
    replaces: list[Key] = Field(default_factory=list, max_length=40)
    lines: list[Number] = Field(default_factory=list, max_length=40)


class Ask(Fields):
    request_id: Key
    note: Annotated[str, Field(max_length=600)] = ""
    # The whole ordered list the form named, checked against the current settings.
    model: str = Field("", max_length=4096)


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
        # What turning agents on also spends on, so the page can say so.
        "decision_model": model.status(name, model.DECISION)["model"] or None,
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


def preview(repo_id: Key | None = None) -> dict:
    name = owner()
    with db.session() as conn:
        threads = cleanup.candidates(conn, name, repo_id)
    return {"threads": [{**t, "at": t["at"].isoformat()} for t in threads]}


async def remove(body: cleanup.Selection) -> dict:
    name = owner()
    deleted = await asyncio.to_thread(cleanup.delete, name, body)
    jobs.wake(name)
    return {"deleted": deleted}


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


async def _own(words: str) -> outbound.Checked | None:
    """The owner's own words as they will be kept."""
    return await outbound.prepare(words, PERSON) if words else None


async def draft(entry_id: Key) -> dict:
    """The decision form of a post."""
    return await decisions.form(owner(), entry_id)


async def ask(entry_id: Key, body: Ask) -> dict:
    """Ask the ADR agent to write the decision. It answers while the ADR agent writes."""
    name = owner()
    note = await _own(body.note)
    answer = await decisions.ask(name, owners.asking_role(), entry_id, note, body.model, body.request_id)
    jobs.wake(name)
    return answer


async def offers(repo_id: Key | None = None) -> dict:
    """The decisions the ADR agent has ready for the owner to approve, and the ones it is writing."""
    return await decisions.offers(owner(), repo_id)


async def decide(entry_id: Key, body: Decision) -> dict:
    """Decide from the saved discussion, even after the repo or task has gone. Only the repo's ADR needs the repo."""
    name = owner()
    fields = body.model_dump()
    # A draft's words are the ones the owner read, so any sent beside it are left out.
    own = {key: None if body.draft else await _own(fields[key]) for key in ("text", "why")}
    answer = await decisions.save(name, entry_id, decisions.Save(**{**fields, **own}))
    jobs.wake(name)
    return answer


async def settle(proposal_id: Key, body: Ruling) -> dict:
    """The way a console from before the ADR agent settles a proposal."""
    return await decide(proposal_id, Decision(**body.model_dump()))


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


# Every route here serves the signed-in room in the browser.
UNSPOKEN = spoken.route(spoken.Unspoken("The chatroom serves no spoken answers, and the planner has no client for it."))


def routes(caller: Callable) -> APIRouter:
    def signed_in(who: inbound.Caller = Depends(caller)) -> None:
        if not who.from_browser:
            raise inbound.NotAllowed("Sign in to open Agent Chat.")
        owner()

    router = APIRouter(prefix="/v1/chatroom", dependencies=[Depends(signed_in)])
    router.get("/room", openapi_extra=UNSPOKEN)(room)
    router.get("/cleanup", openapi_extra=UNSPOKEN)(preview)
    router.post("/cleanup", openapi_extra=UNSPOKEN)(remove)
    router.get("/entries", openapi_extra=UNSPOKEN)(entries)
    router.get("/offers", openapi_extra=UNSPOKEN)(offers)
    router.post("/search", openapi_extra=UNSPOKEN)(search)
    router.post("/entries", openapi_extra=UNSPOKEN)(post)
    router.get("/entries/{entry_id}/draft", openapi_extra=UNSPOKEN)(draft)
    router.post("/entries/{entry_id}/draft", openapi_extra=UNSPOKEN)(ask)
    router.post("/entries/{entry_id}/decision", openapi_extra=UNSPOKEN)(decide)
    router.post("/proposals/{proposal_id}/decision", openapi_extra=UNSPOKEN)(settle)
    router.put("/agents", openapi_extra=UNSPOKEN)(set_agents)
    router.post("/agents/retry", openapi_extra=UNSPOKEN)(retry_setup)
    router.post("/comparisons", openapi_extra=UNSPOKEN)(compare)
    router.post("/comparisons/{root_id}/stop", openapi_extra=UNSPOKEN)(stop)
    return router
