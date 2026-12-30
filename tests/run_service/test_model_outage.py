"""A run's model calls happen in its sandbox, so its record is where the control plane learns the model gateway or the
model provider is down (run_service/task_activities.py, observe_models). On 2026-12-09 every run ended `model_error`
with the gateway's 500 for two hours; nothing marked either system down, so each task tried its next model and
failed. These run without Postgres and reach no network."""

import time
from datetime import UTC, datetime

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import outside
from meta_harness.run_service import task_activities
from meta_harness.run_service.shared import Attempt, AttemptRecord, HarnessResult

GATEWAY_500 = 'HTTP Gateway answered 500: "Streaming is required for operations that may take longer than 10 minutes"'
TOO_LONG = 'HTTP Gateway answered 400: {"type": "invalid_request_error", "message": "prompt is too long"}'


def _record(n: int, end_reason: str, error: str | None, tokens_out: int = 0) -> AttemptRecord:
    status = "FINISHED" if end_reason == "completed" else "ERROR"
    harness = HarnessResult(
        attempt=n,
        run_id=f"t-{n}:run-1",
        status=status,
        end_reason=end_reason,
        reattached=False,
        turns=1,
        failed_calls=0 if status == "FINISHED" else 1,
        tokens_in=100,
        tokens_out=tokens_out,
        usd=0.0,
        files_changed=[],
        answer=None,
        error=error,
    )
    decision = "finished" if status == "FINISHED" else "next_candidate"
    attempt = Attempt(n, "standard", "c", harness.run_id, decision, f"ended {status} ({end_reason}): {error}", "0")
    return AttemptRecord(task_id=f"t-{n}", attempt=attempt, candidate=None, harness=harness)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def recorded(monkeypatch):
    """record_attempt with its row, event and grant stood in for."""
    monkeypatch.setattr(task_activities, "_insert_run", lambda record: None)
    monkeypatch.setattr(task_activities.events, "append", lambda *args, **fields: None)
    monkeypatch.setattr(task_activities.goal_grants, "release", lambda task_id: None)


async def _run(record: AttemptRecord) -> None:
    await ActivityEnvironment().run(task_activities.record_attempt, record)


async def test_runs_that_end_on_the_gateways_500_put_it_down_and_admission_starts_no_run_into_it():
    for n in range(1, outside.GIVE_UPS):
        await _run(_record(n, "model_error", GATEWAY_500))
        assert not outside.observed().is_down("model_gateway"), "fewer give-ups than the rule asks put nothing down"
    await _run(_record(outside.GIVE_UPS, "model_error", GATEWAY_500))

    health = outside.observed()
    assert health.is_down("model_gateway")
    # What admission reads (scheduler/admission.py, _down): it holds every new run with the `outside` hold.
    assert health.first_down(outside.RUN_NEEDS) == outside.BY_ID["model_gateway"]


@pytest.mark.parametrize(
    ("error", "system"),
    [
        ("HTTP Gateway unavailable after 9 attempts (ECONNREFUSED)", "model_gateway"),
        # An answer with no code of the gateway's is read by its words, which name the gateway.
        ("HTTP Gateway answered 502: null", "model_gateway"),
        # The gateway's code says whose failure it was: a provider's after its fallbacks, or the gateway's own.
        ('HTTP Gateway answered 502 (provider_error): "every provider failed"', "model_provider"),
        ("HTTP Gateway answered 502 (provider_unavailable): null", "model_provider"),
        ('HTTP Gateway answered 503 (run_grant_store_unavailable): "Redis is down"', "model_gateway"),
        ("HTTP Gateway unavailable after 9 attempts (HTTP 503 run_grant_store_unavailable)", "model_gateway"),
        ("overloaded", "model_provider"),
        ("the provider answered 529", "model_provider"),
        (None, "model_provider"),
    ],
)
async def test_each_failure_on_the_models_side_counts_against_the_system_it_names(error, system):
    for n in range(outside.GIVE_UPS):
        await _run(_record(n, "model_error", error))
    assert outside.observed().is_down(system)


async def test_a_providers_failure_puts_the_provider_down_and_leaves_the_gateway_up():
    for n in range(outside.GIVE_UPS):
        await _run(_record(n, "model_error", 'HTTP Gateway answered 502 (provider_error): "every provider failed"'))
    health = outside.observed()
    assert health.is_down("model_provider")
    assert not health.is_down("model_gateway"), "System health names the provider, not the gateway"


async def test_a_request_the_gateway_refused_is_the_tasks_own_and_puts_nothing_down():
    # One task's every candidate refused for the same prompt, inside the window: no other task should wait for it.
    for n in range(outside.GIVE_UPS + 2):
        await _run(_record(n, "model_error", TOO_LONG))
    assert outside.observed().down() == []
    assert outside.classify(f"ended ERROR (model_error): {TOO_LONG}") is None
    # A rate limit or a timeout is the provider's, not the request's.
    assert outside.classify("ended ERROR (model_error): HTTP Gateway answered 429: null") is not None
    # A record that also holds a failed call names that call's system.
    both = f"every candidate failed: {TOO_LONG}; {GATEWAY_500}"
    assert outside.classify(both) == outside.BY_ID["model_gateway"]


async def test_a_run_whose_model_answered_brings_the_system_back_and_a_task_that_waited_runs_once_more():
    for n in range(outside.GIVE_UPS):
        await _run(_record(n, "model_error", GATEWAY_500))
    assert outside.observed().is_down("model_gateway")
    stopped = datetime.fromtimestamp(time.time() - 1, UTC)

    await _run(_record(9, "completed", None, tokens_out=40))

    health = outside.observed()
    assert not health.is_down("model_gateway") and not health.is_down("model_provider")
    # What the supervisor reads for a task the outage stopped (supervisor/loop.py, _outside): it runs once more.
    assert health.recovered_after("model_gateway", stopped) is not None


async def test_a_run_that_ended_another_way_says_nothing_of_a_model_it_never_heard_from():
    for n in range(outside.GIVE_UPS):
        await _run(_record(n, "model_error", GATEWAY_500))
    # The sandbox failed before the first answer: no word of the gateway either way.
    await _run(_record(9, "harness_error", "the harness server stopped", tokens_out=0))
    assert outside.observed().is_down("model_gateway")


async def test_a_worker_that_restarted_during_the_outage_still_records_the_run_whose_model_answered():
    """A worker knows the give-ups it saw. One that restarted during the outage saw none, so the run that proved
    the gateway was back did not count, and the tasks that waited came back one per window."""
    sent: list[dict] = []

    def emit(event_type: str, payload: dict | None = None, **fields: object) -> str:
        sent.append({"payload": payload, "time_utc": datetime.now(UTC).isoformat()})
        return "e"

    def read(from_position: int = 0, limit: int = 500, **filters: object) -> dict:
        return {"events": list(sent)}

    at = datetime.now(UTC).isoformat()
    sent.extend(
        {"payload": {"system": "model_gateway", "ok": False, "source": "observed", "id": f"b-{n}"}, "time_utc": at}
        for n in range(outside.GIVE_UPS)
    )
    # The worker after its restart: it has the shared record to read and nothing of its own.
    outside.install(emit, read)

    await _run(_record(9, "completed", None, tokens_out=40))

    assert [(s["payload"]["system"], s["payload"]["ok"]) for s in sent[outside.GIVE_UPS :]] == [("model_gateway", True)]
    assert not outside.observed().is_down("model_gateway")
