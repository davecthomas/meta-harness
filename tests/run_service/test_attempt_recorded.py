"""A run's spend is stored before it is counted as spent, and a slow start keeps its activity alive."""

import ast
import asyncio
import dataclasses
import uuid
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import remote
from meta_harness.events import store, types
from meta_harness.events.client import new_event
from meta_harness.events.types import by_key
from meta_harness.run_service import activities, task_activities, workflows
from meta_harness.run_service.errors_interceptor import as_activity
from meta_harness.supervisor import failures
from meta_harness.run_service.shared import Attempt, AttemptRecord


def _record() -> AttemptRecord:
    attempt = Attempt(
        attempt=1, tier="standard", candidate="c", run_id="t-1:run-1", decision="finished", detail="", spent_usd="1.25"
    )
    return AttemptRecord(task_id="t-1", attempt=attempt, candidate=None)  # type: ignore[arg-type]


@pytest.fixture
def world(monkeypatch):
    done: list[str] = []
    stored: dict[str, dict] = {}
    failing = [True]

    def append(event_type, payload, **fields):
        if failing[0]:
            raise RuntimeError("the event service is down")
        stored[fields["event_id"]] = {"type": event_type, **payload, "task_id": fields["task_id"]}
        done.append("event")

    monkeypatch.setattr(task_activities, "_insert_run", lambda record: done.append("run"))
    grants = {"t-1": "g-1"}

    def release(task_id: str) -> str | None:
        done.append("release")
        return grants.pop(task_id, None)

    def emit(event_type: str, payload: dict, **fields: object) -> None:
        jsonschema.validate(payload, by_key()[(event_type, 1)].json_schema)
        done.append(f"{event_type} {payload['goal_id']}")

    monkeypatch.setattr(task_activities.goal_grants, "release", release)
    monkeypatch.setattr(task_activities.events, "append", append)
    monkeypatch.setattr(task_activities.events, "emit", emit)
    return done, stored, failing


async def test_a_spend_event_that_is_not_stored_fails_the_activity_and_keeps_the_grant(world):
    """A goal's spend is summed from attempt_finished. Queued in memory, one was lost with its worker, after the
    grant that held the money back was already released: spend that no limit counted."""
    done, stored, failing = world

    with pytest.raises(RuntimeError, match="event service is down"):
        await ActivityEnvironment().run(task_activities.record_attempt, _record())
    assert "release" not in done and stored == {}

    # Temporal runs the activity again; the same run stores one event, and only then is the grant released.
    failing[0] = False
    await ActivityEnvironment().run(task_activities.record_attempt, _record())
    await ActivityEnvironment().run(task_activities.record_attempt, _record())

    assert len(stored) == 1 and next(iter(stored.values()))["spent_usd"] == "1.25"
    assert done == ["run", "run", "event", "release", "goal_grant_returned g-1", "run", "event", "release"], (
        "the scheduler is told once the goal has its money back, and only then"
    )


@pytest.mark.parametrize(("status", "tried_again"), [(503, True), (500, True), (429, True), (422, False), (401, False)])
async def test_an_outage_of_the_event_service_is_tried_until_it_ends_and_a_refusal_is_not(
    world, monkeypatch, status: int, tried_again: bool
):
    """A 503 that outlasted the call's own tries was never tried again, so the run's spend was lost for good."""

    def refused(event_type: str, payload: dict, **fields: object) -> None:
        raise remote.Refused("events", "POST /v1/events", status, "not now")

    monkeypatch.setattr(task_activities.events, "append", refused)
    with pytest.raises((ApplicationError, remote.Refused)) as failure:
        await ActivityEnvironment().run(task_activities.record_attempt, _record())

    left = failure.value if isinstance(failure.value, ApplicationError) else as_activity(failure.value)
    assert left.non_retryable is not tried_again
    assert "release" not in world[0], "the goal holds the money back until the record is stored"


async def test_a_run_its_goals_pause_stopped_is_recorded_as_paused(monkeypatch):
    """A paused run's attempt was refused by the event service (attempt_finished v1 has no `paused`), so the
    record failed after its tries, the task failed with run_error, and the run's spend was never counted."""
    stored: list[dict] = []

    def append(event_type, payload, **fields):
        # What the event service does with it: the event as the client sends it, checked against its schema.
        event = new_event(event_type, "run", payload, **fields)
        store.validate(
            store.NewEvent(
                event_id=uuid.uuid4(),
                event_type=event["event_type"],
                schema_version=event["schema_version"],
                time_utc=datetime.now(UTC),
                source="run",
                payload=event["payload"],
            )
        )
        stored.append(event)

    monkeypatch.setattr(task_activities, "_insert_run", lambda record: None)
    monkeypatch.setattr(task_activities.goal_grants, "release", lambda task_id: None)
    monkeypatch.setattr(task_activities.events, "append", append)
    record = _record()
    record = dataclasses.replace(
        record, attempt=dataclasses.replace(record.attempt, decision="paused", detail="its goal was paused")
    )

    await ActivityEnvironment().run(task_activities.record_attempt, record)

    assert [(e["payload"]["decision"], e["payload"]["spent_usd"]) for e in stored] == [("paused", "1.25")]


def test_every_decision_the_run_workflow_records_is_one_its_event_allows():
    """The workflow gained `paused` while attempt_finished v1 kept three decisions, and nothing tied the two. A
    decision the schema lacks fails the record, and the task with it."""
    tree = ast.parse(Path(workflows.__file__).read_text())
    decided = {failures.NEXT_CANDIDATE, failures.FINAL}  # what _decide answers with, from failures.of_run
    for node in ast.walk(tree):
        # `return harness, "finished", detail, run_spent`: a run's answer, whose second value is its decision.
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 4:
            second = node.value.elts[1]
            if isinstance(second, ast.Constant) and isinstance(second.value, str):
                decided.add(second.value)
        if isinstance(node, ast.keyword) and node.arg == "decision" and isinstance(node.value, ast.Constant):
            decided.add(node.value.value)
    schema = types.by_key()[("attempt_finished", task_activities.ATTEMPT_FINISHED_VERSION)].json_schema
    allowed = set(schema["properties"]["decision"]["enum"])

    assert {"finished", "paused"} <= decided, "the scan finds the decisions the workflow names"
    assert decided <= allowed, f"{sorted(decided - allowed)}: a decision attempt_finished refuses; add a version"


async def test_a_slow_start_heartbeats_until_it_is_done(monkeypatch):
    """The clone and the sandbox start can outlast the activity's heartbeat timeout. Without a heartbeat the
    run was taken for dead and started again over the first."""
    monkeypatch.setattr(activities, "SETUP_HEARTBEAT_SECONDS", 0.01)
    beats: list = []
    env = ActivityEnvironment()
    env.on_heartbeat = lambda *details: beats.append(details)

    async def slow() -> str:
        await asyncio.sleep(0.08)
        return "cloned"

    async def run() -> str:
        return await activities._beating({"last_event_id": 0}, slow())

    assert await env.run(run) == "cloned"
    assert len(beats) >= 3, "it said it was alive while the work went on"
    count = len(beats)
    await asyncio.sleep(0.05)
    assert len(beats) == count, "and stopped when the work was done"
