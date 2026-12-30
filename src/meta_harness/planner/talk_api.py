"""Whether a person can talk with Muxxy (docs/technical-design.md, "Talk with Muxxy").

A conversation runs on one model, the Talk with Muxxy job's (config/ai_models.py), under the person's own model
profile, so their key pays for it, as it does for every model call of theirs (meta_harness.ai.converse).
`GET /v1/me/talk` says whether the caller can talk now and which provider's key turns it on when they cannot,
as `GET /v1/me/speech` does for the field microphones. No model and no provider is named here: the job names
the model, and the model's engine says whose key it runs on.

`WS /v1/me/talk` is the conversation itself (planner/talk.py), under the caller's own `Work`. `GET /v1/me/talk/log`
is what Muxxy understood in the caller's conversations (planner/talk_lines.py), and nobody else's.
"""

import asyncio
from collections.abc import Callable
from functools import cache
from typing import Any

import httpx
from fastapi import Depends, FastAPI, WebSocket

from meta_harness import ai, inbound, spoken, user_keys
from meta_harness.spoken import Unspoken
from meta_harness import work as works
from meta_harness.config import ai_models
from meta_harness.planner import talk, talk_catalog, talk_lines, talk_tools
from meta_harness.run_service import routing


_IN_TALK = "A conversation cannot be held by voice from inside one."


@cache
def _filed() -> dict[str, Any]:
    return ai_models.planner_file().get(ai.TALK) or {}


def model() -> str:
    """The model a conversation runs on, <engine>:<model>: the job's where services read configuration from
    the database, else config/planner.json's. "" when none is chosen, which turns talking off."""
    chosen = ai_models.with_model(ai.TALK, _filed())
    engine, name = str(chosen.get("engine") or ""), str(chosen.get("model") or "")
    return f"{engine}:{name}" if name and engine != "none" else ""


def standing() -> dict[str, Any]:
    """Whether the caller can talk with Muxxy: {enabled, chosen, providers}. chosen: the job has a model.
    providers: the provider whose key that model runs on, and whether the caller's work has a key for it."""
    chosen = model()
    if not chosen:
        return {"enabled": False, "chosen": False, "providers": []}
    provider = routing.provider_of(chosen.partition(":")[0])
    can = user_keys.can_pay(provider)
    named = [{"provider": provider, "name": user_keys.NAMES.get(provider, provider), "set": can}] if provider else []
    return {"enabled": can, "chosen": True, "providers": named}


def _own(app: FastAPI) -> dict[str, Any]:
    """The planner's own spoken entries, read from its app."""
    found = spoken.entries(app, "planner")
    return {"hash": spoken.hash_of(found), "entries": found}


def register(
    app: FastAPI,
    operator: Callable[..., str],
    tasks: Any,
    events: Any = None,
    transport: httpx.AsyncBaseTransport | None = None,
    reads: talk_tools.Reads | None = None,
    scheduler: Any = None,
) -> None:
    """Adds the route that says whether the caller can talk with Muxxy, and the conversation's socket. tasks,
    events: the clients the conversation's tools read through. reads: the planner's own reads of goals and
    plans, for the tools that answer about them. scheduler: the scheduler's client, whose routes `find` searches too. transport: a test's stand-in for the gateway."""

    sources: dict[str, Callable[[], dict[str, Any]]] = {"planner": lambda: _own(app)}
    for name, client in (("tasks", tasks), ("scheduler", scheduler), ("events", events)):
        if client is not None:
            # Read when a conversation opens, so a client that cannot is a service that cannot be read.
            sources[name] = lambda client=client: client.spoken()
    catalog = talk_catalog.Catalog(sources)

    @app.get("/v1/me/talk", openapi_extra=spoken.route(Unspoken(_IN_TALK)))
    async def my_talk(who: str = Depends(operator)) -> dict:
        """Whether the caller can talk with Muxxy, and the provider whose key turns that on."""
        return standing()

    @app.get("/v1/me/talk/log", openapi_extra=spoken.route(Unspoken(_IN_TALK)))
    async def my_talk_log(who: str = Depends(operator)) -> dict:
        """What Muxxy understood in the caller's own conversations: their newest 50, newest first, each with its
        lines in order."""
        return {"conversations": await asyncio.to_thread(talk_lines.conversations, works.current())}

    @app.websocket("/v1/me/talk")
    async def our_talk(websocket: WebSocket, who: str = Depends(operator)) -> None:
        """One spoken conversation with the caller. It is always accepted, and its last frame says why it ended:
        a caller who cannot talk reads the reason there."""
        person = await inbound.accept(websocket)
        await talk.hold(
            person,
            talk_tools.Session(tasks, events, reads, catalog=catalog),
            model(),
            standing(),
            transport,
            pool=getattr(app.state, "pool", None),
        )
