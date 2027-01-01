"""The meta-harness scheduler service: an admission pass when something it reads changed (admission.py), a look at each
server that runs task sandboxes (servers.py), and its REST API part.

    GET  /v1/kill-switch     whether the kill switch is on, who changed it and why, and when a drain ends by itself
    POST /v1/kill-switch     turn it on or off: {"engaged": true, "reason": "..."}, or set a mode:
                             {"mode": "drain"} starts no task, gives no slot and lets the sandboxes alive finish,
                             "stop" is engaged, "off" ends both
    POST /v1/slots           a run asks for its sandbox's slot: {"run_id", "task_id", "workflow_id",
                             "sandbox_limit_bytes", "may_wait"}, all but the first optional. Answers {"given": true},
                             or false to one that may wait: an admission pass then gives it its slot in turn, and
                             tells its workflow. "server" is where its sandbox goes: {"name", "address"} of a server
                             that holds only task sandboxes, null for the main server
    POST /v1/slots/{run_id}/start-failed
                             the run's sandbox did not start on such a server: {"why", "servers_fault"}. The run waits
                             for a slot on another. When the cause is the server's own, it gets no new run for a few
                             minutes. Answers {"given_up": false} for a run that held none there
    POST /v1/slots/{run_id}/release
                             the run's sandbox is removed, or the run no longer waits for one:
                             {"sandbox_peak_bytes", "database_peak_bytes"}, both optional. Answers
                             {"released": false} for a run that had no slot
    GET  /health

Operators call it with an operator key (MH_OPERATOR_KEYS); control-plane
services with a service key, naming the operator in X-MH-Actor.

How many sandboxes are alive at once is the task policy's max_parallel (config/task_policy.json,
or its active configuration version), and no more than the servers hold: MH_MAX_SANDBOXES on the main
server, and the room of each server that holds only task sandboxes (servers.py). Each run holds one slot
while its sandbox is alive (slots.py). A sysadmin goal's runs take the same slots as every other.

It follows the event log (events/following.py), which wakes both passes. An ask, a slot given back or given up,
and room a look finds on a server are recorded here as events, so the pass that gives the free slots runs at once.

Environment: MH_MAX_SANDBOXES, MH_SERVERS_KEY, MH_TASKS_URL with MH_SERVICE_KEY, MH_PLANNER_URL, MH_EVENTS_URL, and the
Temporal address the run service uses.
"""

from meta_harness import errors
import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import Depends, FastAPI
from typing import Any, Literal

from pydantic import BaseModel, Field

from meta_harness import inbound
from meta_harness import passes
from meta_harness import said
from meta_harness import auth, outside
from meta_harness.events import following
from meta_harness.run_service.sandbox import CONTROL
from meta_harness.scheduler import admission as admission_module
from meta_harness.scheduler import drain, servers, slots
from meta_harness.scheduler.admission import Admission
from meta_harness.scheduler.client import WHY_CHARS
from meta_harness import clients, db, spoken

log = logging.getLogger("meta_harness.scheduler")


class KillSwitchIn(BaseModel):
    engaged: bool | None = None
    reason: str | None = None
    # stop: the kill switch on. drain: no new task starts, running ones finish. off: neither.
    mode: Literal["stop", "drain", "off"] | None = None


# The least time between two admission passes that events wake. A start, a run's end or a saved goal sends several events
# at once, and one pass answers them all.
PASSES_APART_SECONDS = 1.0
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


class StartFailedIn(BaseModel):
    """Why the run's sandbox did not start on its server, and whether the cause is the server's own."""

    why: str = Field(max_length=WHY_CHARS)
    servers_fault: bool


class SlotReleaseIn(BaseModel):
    """The most memory the run's sandbox and its database used at once, each None when it could not be read."""

    sandbox_peak_bytes: int | None = Field(default=None, ge=0, le=MOST_BYTES)
    database_peak_bytes: int | None = Field(default=None, ge=0, le=MOST_BYTES)


def create_app(
    admission: Admission,
    operator_keys: dict[str, str] | None = None,
    service_keys: dict[str, str] | None = None,
    # Bid to lead the admission (passes.lead), as a served scheduler does: a deploy starts its next copy beside it,
    # and two copies admitting at once could start one task twice.
    lead: bool = False,
    # Hear the event log (events/following.py), as a served scheduler does. Without it no pass runs, since nothing would
    # wake one: a test runs its own (admission.pass_once).
    follow: bool = False,
) -> FastAPI:
    operators = operator_keys if operator_keys is not None else auth.keys_from_env("MH_OPERATOR_KEYS")
    services = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")
    state = {"passes": 0, "last_error": None}

    async def admit_turn(woken: passes.Woken) -> None:
        if outside.EVENT in woken.types:
            outside.read_again()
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

    async def look_turn(woken: passes.Woken) -> None:
        if outside.EVENT in woken.types:
            outside.read_again()
        # An agent removes the runs this list lacks. So when it cannot be read, no server is asked.
        roomier = await servers.look(await asyncio.to_thread(slots.placed))
        await asyncio.to_thread(servers.tell_changes, admission.events)
        for name in roomier:
            tell_freed(name)

    def tell_freed(server: str | None) -> None:
        """Says that a run may take a place it could not before, or that one fewer waits for a place (server None)."""
        admission.events.emit("sandbox_slot_freed", {"server": server}, actor="scheduler")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if lead:
            passes.lead("scheduler")
        # Each turn waits for this copy to lead (passes.on).
        started: list[asyncio.Task[Any]] = []
        if follow:
            started += following.start("scheduler", admission.events, admission.events)
            started.append(
                passes.on(
                    "server look",
                    look_turn,
                    on=(
                        # A deploy's command added a server.
                        passes.On("server_state_changed", servers.was_added),
                        # A run began or ended, so a server's disk and what it holds changed.
                        "sandboxes_changed",
                        # The planner recorded the main server's machine type.
                        "machine_size_changed",
                        # Task sandboxes start on the main server again, or do not.
                        passes.On("outside_observed", outside.changed),
                    ),
                    # A server that stops tells nobody, so each added server is asked on a pace.
                    wait=servers.until_look,
                )
            )
            started.append(
                passes.on(
                    "admission",
                    admit_turn,
                    on=(
                        # The queue, and where each task in flight stands.
                        "task_created",
                        "task_status_changed",
                        "task_recovered",
                        "task_cancel_requested",
                        "pull_request_opened",
                        # A person's word to a task in flight, which a pass hands to its workflow.
                        "operator_message",
                        "attempt_chosen",
                        "budget_decision",
                        "finding_dismissed",
                        "review_proceeded",
                        "operator_review_claimed",
                        "operator_review_released",
                        "operator_review_submitted",
                        "workflow_change_approved",
                        # What holds a queued task.
                        "goal_changed",
                        "goal_met",
                        "goal_grant_returned",
                        "config_changed",
                        "kill_switch_changed",
                        "health_problem_changed",
                        passes.On("outside_observed", outside.changed),
                        # The places to run.
                        "sandbox_slot_asked",
                        "sandbox_slot_freed",
                        "server_state_changed",
                    ),
                    wait=admission.until_due,
                    apart=PASSES_APART_SECONDS,
                )
            )
        try:
            yield
        finally:
            await passes.ended(*started)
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

    @app.get(
        "/health",
        openapi_extra=spoken.route(
            spoken.Unspoken("Only probes call it, to see that this copy of the scheduler answers and whether it leads.")
        ),
    )
    def health() -> dict:
        # Whether this copy leads: a deploy waits for the new copy to lead once the old one stops (services.sh).
        return {"status": "ok", "leads": passes.leads(), **state}

    @app.get(
        "/v1/kill-switch",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says whether the kill switch is on, and whether Muxxy is draining.",
                ("is the kill switch on", "check the kill switch", "is Muxxy stopped"),
                admin=True,
            )
        ),
    )
    def read_kill_switch(who: str = Depends(operator)) -> dict:
        return admission_module.kill_switch()

    @app.post(
        "/v1/kill-switch",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Turns the kill switch on or off, or drains: no new task starts and running ones finish.",
                ("Turn on the kill switch", "Turn off the kill switch", "Drain Muxxy"),
                takes={
                    "mode": spoken.Input.choice(
                        spoken.Choice(("on", "stop", "turn on"), "stop"),
                        spoken.Choice(("drain", "let running tasks finish"), "drain"),
                        spoken.Choice(("off", "turn off"), "off"),
                    ),
                    "reason": spoken.Input.words(),
                },
                admin=True,
            )
        ),
    )
    def change_kill_switch(body: KillSwitchIn, who: str = Depends(operator)) -> dict:
        if body.mode is None and body.engaged is None:
            raise errors.YoursToFix("give engaged, or a mode: stop, drain or off")
        if body.mode == "drain":
            admission_module.set_draining(True, who, body.reason)
        else:
            engaged = body.mode == "stop" if body.mode else bool(body.engaged)
            if body.mode == "off":
                admission_module.set_draining(False, who, body.reason)
            admission_module.set_kill_switch(engaged, who, body.reason)
        return drain.tell(admission.events, body.reason, who)

    @app.post(
        "/v1/slots",
        openapi_extra=spoken.route(spoken.Unspoken("Only Muxxy's services call it, to get a place to run.")),
    )
    def ask_for_a_slot(body: SlotIn, who: str = Depends(operator)) -> dict:
        slot = slots.ask(body.run_id, body.task_id, body.workflow_id, body.sandbox_limit_bytes, body.may_wait)
        if slot["changed"]:
            asked = {"run_id": body.run_id, "waits": slot["given_at"] is None}
            admission.events.emit("sandbox_slot_asked", asked, actor="scheduler")
        if slot["given_at"] is None:
            return {"given": False, "server": None}
        if slot["moved_from"]:
            now_on = slot["server"] or CONTROL
            servers.tell_moved(admission.events, body.run_id, body.task_id, slot["moved_from"], now_on)
        with db.session(autocommit=True) as conn:
            server = servers.named(conn, slot["server"])
        return {"given": True, "server": asdict(server) if server else None}

    @app.post(
        "/v1/slots/{run_id}/start-failed",
        openapi_extra=spoken.route(spoken.Unspoken("Only Muxxy's services call it, to report a failed start.")),
    )
    def start_failed(run_id: str, body: StartFailedIn, who: str = Depends(operator)) -> dict:
        server = slots.give_up(run_id, body.why, body.servers_fault)
        if server:
            tell_freed(server)
        return {"given_up": server is not None}

    @app.post(
        "/v1/slots/{run_id}/release",
        openapi_extra=spoken.route(spoken.Unspoken("Only Muxxy's services call it, to give a place to run back.")),
    )
    def give_a_slot_back(run_id: str, body: SlotReleaseIn, who: str = Depends(operator)) -> dict:
        released = slots.release(run_id, body.sandbox_peak_bytes, body.database_peak_bytes)
        if released.ended:
            tell_freed(released.server)
        return {"released": released.had_slot}

    spoken.register(app, "scheduler")

    return app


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
