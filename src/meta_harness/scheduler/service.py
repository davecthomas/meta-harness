"""The meta-harness scheduler service: an admission pass every MH_ADMISSION_SECONDS, and its REST API part.

    GET  /v1/kill-switch     whether the kill switch is on, who changed it and why
    POST /v1/kill-switch     turn it on or off: {"engaged": true, "reason": "..."}, or set a mode:
                             {"mode": "drain"} starts no task, gives no slot and lets the sandboxes alive finish,
                             "stop" is engaged, "off" ends both
    POST /v1/slots           a run asks for its sandbox's slot: {"run_id", "task_id", "workflow_id",
                             "sandbox_limit_bytes", "may_wait"}, all but the first optional. Answers {"given": true},
                             or false to one that may wait: an admission pass then gives it its slot in turn, and
                             tells its workflow
    POST /v1/slots/{run_id}/release
                             the run's sandbox is removed, or the run no longer waits for one:
                             {"sandbox_peak_bytes", "database_peak_bytes"}, both optional. Answers
                             {"released": false} for a run that had no slot
    GET  /health

Operators call it with an operator key (MH_OPERATOR_KEYS); control-plane
services with a service key, naming the operator in X-MH-Actor.

How many sandboxes are alive at once is the task policy's max_parallel (config/task_policy.json,
or its active configuration version), and no more than MH_MAX_SANDBOXES. Each run holds one slot
while its sandbox is alive (slots.py). A sysadmin goal's runs take the same slots as every other.

Environment: MH_MAX_SANDBOXES, MH_ADMISSION_SECONDS (default 3),
MH_TASKS_URL with MH_SERVICE_KEY, MH_PLANNER_URL, MH_EVENTS_URL, and the
Temporal address the run service uses.
"""

from meta_harness import errors
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from typing import Literal

from pydantic import BaseModel, Field

from meta_harness import inbound
from meta_harness import passes
from meta_harness import said
from meta_harness import auth, fallback
from meta_harness.scheduler import admission as admission_module
from meta_harness.scheduler import slots
from meta_harness.scheduler.admission import Admission
from meta_harness import clients

log = logging.getLogger("meta_harness.scheduler")


class KillSwitchIn(BaseModel):
    engaged: bool | None = None
    reason: str | None = None
    # stop: the kill switch on. drain: no new task starts, running ones finish. off: neither.
    mode: Literal["stop", "drain", "off"] | None = None


# The largest number of bytes the slot table holds.
MOST_BYTES = 2**63 - 1


class SlotIn(BaseModel):
    """The run that asks for its sandbox's slot."""

    run_id: str = Field(min_length=1)
    # None for a sandbox of no task.
    task_id: str | None = None
    # The Temporal workflow the run is of.
    workflow_id: str | None = None
    # The memory limit the sandbox is started with.
    sandbox_limit_bytes: int | None = Field(default=None, ge=0, le=MOST_BYTES)
    # Whether the run waits when it is not given a slot. A Lease step does not: its sandbox starts now.
    may_wait: bool = False


class SlotReleaseIn(BaseModel):
    """The most memory the run's sandbox and its database used at once, each None when it could not be read."""

    sandbox_peak_bytes: int | None = Field(default=None, ge=0, le=MOST_BYTES)
    database_peak_bytes: int | None = Field(default=None, ge=0, le=MOST_BYTES)


def create_app(
    admission: Admission,
    interval: float | None = None,
    operator_keys: dict[str, str] | None = None,
    service_keys: dict[str, str] | None = None,
    # Bid to lead the admission (passes.lead), as a served scheduler does: a deploy starts its next copy beside it,
    # and two copies admitting at once could start one task twice.
    lead: bool = False,
) -> FastAPI:
    every = interval if interval is not None else fallback.seconds("MH_ADMISSION_SECONDS", 3.0)
    operators = operator_keys if operator_keys is not None else auth.keys_from_env("MH_OPERATOR_KEYS")
    services = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")
    state = {"passes": 0, "last_error": None}

    async def admit_turn() -> None:
        try:
            result = await admission.pass_once()
        except Exception as err:
            state["last_error"] = str(err)
            raise
        state["passes"] += 1
        state["last_error"] = None
        if result.started:
            log.info("admitted %s", ", ".join(result.started))
        if result.canceled:
            log.info("canceled %s", ", ".join(result.canceled))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if lead:
            passes.lead("scheduler")
        # Each turn waits for this copy to lead (passes.every).
        loop = None
        if every > 0:
            loop = passes.every(
                "admission",
                every,
                admit_turn,
                why="It ranks the whole queue at each turn, and 3 seconds is quick enough.",
            )
        try:
            yield
        finally:
            await passes.ended(loop)
            # Last: the lead goes once nothing this copy started still runs, so the next copy never admits beside it.
            await passes.resign()

    app = FastAPI(
        title="meta-harness scheduler",
        lifespan=lifespan,
        dependencies=[Depends(auth.held_to_table), Depends(inbound.changes_wait_for_the_lead)],
    )
    said.install_scrubber(app)

    async def operator(who: inbound.Caller = Depends(inbound.identify(services, operators))) -> str:
        return who.actor

    @app.get("/health")
    def health() -> dict:
        # Whether this copy leads: a deploy waits for the new copy to lead once the old one stops (services.sh).
        return {"status": "ok", "leads": passes.leads(), **state}

    @app.get("/v1/kill-switch")
    def read_kill_switch(who: str = Depends(operator)) -> dict:
        return admission_module.kill_switch()

    @app.post("/v1/kill-switch")
    def change_kill_switch(body: KillSwitchIn, who: str = Depends(operator)) -> dict:
        if body.mode is None and body.engaged is None:
            raise errors.YoursToFix("give engaged, or a mode: stop, drain or off")
        if body.mode == "drain":
            switch = admission_module.set_draining(True, who, body.reason)
        else:
            engaged = body.mode == "stop" if body.mode else bool(body.engaged)
            if body.mode == "off":
                admission_module.set_draining(False, who, body.reason)
            switch = admission_module.set_kill_switch(engaged, who, body.reason)
        admission.events.emit(
            "kill_switch_changed",
            {"engaged": switch["engaged"], "reason": body.reason, "mode": mode_of(switch)},
            actor=who,
        )
        return switch

    @app.post("/v1/slots")
    def ask_for_a_slot(body: SlotIn, who: str = Depends(operator)) -> dict:
        slot = slots.ask(body.run_id, body.task_id, body.workflow_id, body.sandbox_limit_bytes, body.may_wait)
        return {"given": slot["given_at"] is not None}

    @app.post("/v1/slots/{run_id}/release")
    def give_a_slot_back(run_id: str, body: SlotReleaseIn, who: str = Depends(operator)) -> dict:
        return {"released": slots.release(run_id, body.sandbox_peak_bytes, body.database_peak_bytes)}

    return app


def mode_of(switch: dict) -> str:
    """The kill switch's mode: stop when it is on, drain while draining, otherwise off."""
    return "stop" if switch["engaged"] else "drain" if switch.get("draining") else "off"


async def start_run_task(task_id: str) -> None:
    """Starts the task's RunTask workflow. One that already exists counts as started. A task an operator sent
    back to the queue (retries above 0) may start another after its earlier one ended."""
    from meta_harness.run_service import start

    task = await asyncio.to_thread(lambda: clients.tasks().get(task_id))
    try:
        await start.start(task_id, again=int(task.get("retries") or 0) > 0)
    except start.AlreadyStarted:
        pass


async def cancel_run_task(task_id: str) -> None:
    """Asks the task's RunTask workflow to stop. Its run activity stops pi, and the workflow marks the task canceled."""
    from meta_harness.run_service import start

    await (await start.client()).get_workflow_handle(task_id).cancel()


async def signal_run_task(task_id: str, message: dict) -> None:
    """Hands an operator message to the task's RunTask workflow."""
    from meta_harness.run_service import start
    from meta_harness.run_service.shared import OperatorMessage

    handle = (await start.client()).get_workflow_handle(task_id)
    await handle.signal("operator_message", OperatorMessage(**message))


async def signal_slot_given(workflow_id: str, run_id: str) -> None:
    """Tells the workflow whose run waits for its sandbox's slot that the slot is given."""
    from meta_harness.run_service import start

    await (await start.client()).get_workflow_handle(workflow_id).signal("slot_given", run_id)
