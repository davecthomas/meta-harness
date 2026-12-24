"""Serve private rooms independently of the planner and task workers."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from meta_harness import auth, db, inbound, owners, passes, said
from meta_harness.chatroom import api, changes
from meta_harness.planner import users
from meta_harness.work import Work


def _due() -> list[tuple[str, str]]:
    """Find owners only. Every read of room content runs under that owner's current role."""
    with db.session() as conn:
        rows = conn.execute("SELECT owner FROM chatroom.chat_room WHERE revision > announced_revision").fetchall()
        if not rows:
            return []
        active = conn.execute(
            "SELECT email FROM planner.console_user WHERE status = 'active' AND email = ANY(%s)",
            ([name for (name,) in rows],),
        ).fetchall()
        return [(name, users.role_of(conn, name)) for (name,) in active]


async def _retry() -> None:
    for owner, role in await asyncio.to_thread(_due):
        if owner and not owners.is_system(owner) and not owners.is_service_actor(owner):
            with Work.as_user(owner, role).run():
                await passes.part("announce Chatroom", partial(changes.announce, owner))


def create_app(service_keys: dict[str, str] | None = None, lead: bool = False, follow: bool = False) -> FastAPI:
    services = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if lead:
            passes.lead("chatroom")
        retry = None
        if follow:
            retry = passes.every(
                "Chatroom announcements", 60, _retry, why="A missed announcement leaves no event to wake this pass."
            )
        try:
            yield
        finally:
            await passes.ended(retry)
            if lead:
                await passes.resign()

    app = FastAPI(
        title="Muxxy Chatroom",
        lifespan=lifespan,
        dependencies=[Depends(auth.held_to_table), Depends(inbound.changes_wait_for_the_lead)],
    )
    said.install_scrubber(app)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, err: RequestValidationError) -> JSONResponse:
        # FastAPI normally includes the input value. A malformed note may still contain private text.
        return JSONResponse({"detail": "Check the fields and try again."}, status_code=422)

    @app.get("/health")
    def health() -> dict:
        with db.session(Work.for_deployment("Chatroom health")) as conn:
            conn.execute("SELECT 1 FROM chatroom.chat_room LIMIT 0")
        return {"status": "ok", "leads": passes.leads()}

    app.include_router(api.routes(inbound.identify(services)))
    return app
