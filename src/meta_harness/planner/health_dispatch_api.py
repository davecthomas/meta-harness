"""Service-only checks and receipts for System health starts."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import db, inbound, owners, spoken
from meta_harness.health import dispatch


class Start(BaseModel, extra="forbid"):
    task_id: str = Field(min_length=1, max_length=200)
    attempt: int = Field(ge=0)
    revision: int = Field(ge=0)
    operation: dispatch.Operation
    claim: UUID | None = None


class Outcome(BaseModel, extra="forbid"):
    claim: UUID
    accepted: bool = Field(strict=True)


def register(app: FastAPI, calling: Callable[..., Awaitable[inbound.Caller]]) -> None:
    def service(who: inbound.Caller = Depends(calling)) -> None:
        if not who.service or who.from_browser or owners.asking() is not None:
            raise inbound.NotAllowed("Only Muxxy's services can check or start a repair.")

    internal = spoken.route(spoken.Unspoken("The scheduler and task service check repairs before they start."))

    @app.post("/v1/health-start", dependencies=[Depends(service)], openapi_extra=internal)
    def check(body: Start) -> dict:
        with db.session() as conn, conn.transaction():
            return dispatch.check(conn, **body.model_dump())

    @app.get("/v1/health-start", dependencies=[Depends(service)], openapi_extra=internal)
    def pending() -> dict:
        with db.session() as conn:
            return {"starts": dispatch.pending(conn)}

    @app.post("/v1/health-start/outcome", dependencies=[Depends(service)], openapi_extra=internal)
    def settle(body: Outcome) -> dict:
        with db.session() as conn, conn.transaction():
            dispatch.settle(conn, body.claim, body.accepted)
        return {"accepted": body.accepted}
