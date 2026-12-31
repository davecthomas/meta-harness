"""A sysadmin reviews the cleanup or rollback separately from putting it into effect."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import db, inbound, kept, owners, spoken
from meta_harness.health import comparison, preview, switch
from meta_harness.work import Work

PATH = "/v1/sysadmin/health-switch"
REVIEW = spoken.route(spoken.Unspoken("A sysadmin must read the full cleanup before approving it."))
DEPLOYMENT = Work.for_deployment("Review System health for all users")


class Reviewed(BaseModel, extra="forbid"):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class Resolution(Reviewed):
    identity: str = Field(min_length=1)
    # Explicit null means unrelated. Omitting the field cannot exempt work.
    key: str | None = Field(min_length=1)


class Approval(Reviewed):
    run_id: UUID


class Prepared(BaseModel, extra="forbid"):
    run_id: UUID


def register(app: FastAPI, calling: Callable[..., Awaitable[inbound.Caller]], events: Any) -> None:
    def admin(who: inbound.Caller = Depends(calling)) -> str:
        # The access table holds the route to sysadmins. A service alone has no operator to record.
        if not who.from_browser or not owners.asking():
            raise inbound.NotAllowed("Sign in as a sysadmin to review the cleanup.")
        return who.actor

    @app.get(PATH, openapi_extra=REVIEW)
    def inspect(actor: str = Depends(admin)) -> dict:
        with db.session(DEPLOYMENT, autocommit=True) as conn:
            plan = switch.inspect(conn)
        return {
            "digest": plan.digest(),
            "rollback": plan.rollback,
            "policy": plan.policy,
            "cutoffs": plan.cutoffs,
            "counts": plan.counts(),
            "sources": plan.sources,
            "refusal": plan.refusal,
        }

    @app.get(PATH + "/report", openapi_extra=REVIEW)
    def report(actor: str = Depends(admin)) -> dict:
        with db.session(DEPLOYMENT, autocommit=True) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return comparison.report(conn)

    @app.post(PATH + "/resolve", openapi_extra=REVIEW)
    def resolve(body: Resolution, actor: str = Depends(admin)) -> dict:
        with db.session(DEPLOYMENT, autocommit=True) as conn:
            switch.resolve(conn, body.digest, body.identity, body.key, actor)
        return {"resolved": body.identity}

    @app.post(PATH + "/approve", openapi_extra=REVIEW)
    def approve(body: Approval, actor: str = Depends(admin)) -> dict:
        with db.session(DEPLOYMENT, autocommit=True) as conn:
            plan = switch.inspect(conn)
            preview.prepare(conn, plan, body.run_id, body.digest, actor, datetime.now(UTC))
        return {"prepared": body.run_id, "rollback": plan.rollback}

    @app.post(PATH + "/apply", openapi_extra=REVIEW)
    def apply(body: Prepared, actor: str = Depends(admin)) -> dict:
        with db.session(DEPLOYMENT, autocommit=True) as conn:
            switch.apply(conn, body.run_id, actor)
        kept.recorded("health_problem_changed")
        events.emit(
            "health_problem_changed",
            {"signature": str(body.run_id), "from": "", "state": "changed", "reason": "System health switched rules."},
            actor=actor,
        )
        return {"applied": body.run_id}
