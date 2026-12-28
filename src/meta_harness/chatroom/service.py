"""Serve private rooms independently of the planner and task workers."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from meta_harness import auth, clients, db, inbound, passes, prompts, said, skill_chain, spoken
from meta_harness.chatroom import adr, api, intake, jobs, model, voices
from meta_harness.events import following
from meta_harness.work import Work


def create_app(service_keys: dict[str, str] | None = None, lead: bool = False, follow: bool = False) -> FastAPI:
    services = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")
    skill_chain.check(model.chain())
    skill_chain.check(adr.chain())
    voices.check_settings()
    model.check_settings()
    prompts.check_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if lead:
            passes.lead("chatroom")
        events = clients.events("chatroom") if follow else None
        started = []
        if events is not None:
            started.extend(following.start("chatroom", events, events))
            started.append(
                passes.every(
                    "Chatroom recovery",
                    jobs.INTERVAL,
                    jobs.follow,
                    on=(
                        "plan_updated",
                        "issue_planned",
                        "guidance_write_asked",
                        "file_changed",
                        "review_submitted",
                        "pull_request_summary",
                        "plan_summarized",
                        "attempt_finished",
                    ),
                    # A turn reads only Muxxy's own records, and a person watches the room as it goes.
                    apart=jobs.APART,
                    per_goal=True,
                )
            )
        try:
            yield
        finally:
            await passes.ended(*started)
            if events is not None:
                events.close()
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

    @app.get(
        "/health",
        openapi_extra=spoken.route(
            spoken.Unspoken("Only probes call it, to see that the chatroom and its database answer.")
        ),
    )
    def health() -> dict:
        with db.session(Work.for_deployment("Chatroom health")) as conn:
            conn.execute("SELECT 1 FROM chatroom.chat_room LIMIT 0")
        return {"status": "ok", "leads": passes.leads()}

    caller = inbound.identify(services)
    app.include_router(api.routes(caller))
    app.include_router(intake.routes(caller))
    return app
