"""The event service accepts both writers before the first service starts sending version 7."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from meta_harness.events import problem, store

SENT = datetime(2026, 12, 30, 10, tzinfo=UTC)
LAST = SENT - timedelta(days=3)
FIRST = LAST - timedelta(seconds=30)
ID = UUID("0ead53ff-8302-42db-8b58-d692cca41e94")
OLD = store.NewEvent(
    ID,
    "service_problem",
    6,
    SENT,
    "worker",
    payload={
        "service": "run service",
        "level": "ERROR",
        "signature": "a" * 24,
        "template_signature": "b" * 16,
        "message": "The update failed.",
        "logger": "worker",
        "path": "updates.py",
        "line": 7,
        "count": 2,
        "held_since": FIRST.isoformat(),
        "named": ["t-111111111111", "t-222222222222"],
    },
)
REPORT = replace(
    OLD,
    schema_version=7,
    payload={
        **OLD.payload,
        "source_id": "worker",
        "observation_id": str(ID),
        "first_at": FIRST.isoformat(),
        "last_at": LAST.isoformat(),
        "earlier_named": ["t-111111111111"],
        "last_named": ["t-222222222222"],
    },
)


def test_each_version_proves_occurrence_times_independently_of_delivery() -> None:
    store.validate(OLD)
    store.validate(REPORT)
    assert problem.observed(vars(OLD), SENT) == (FIRST, FIRST)
    assert problem.observed(vars(REPORT), SENT) == (FIRST, LAST)
    assert problem.observed({**vars(REPORT), "schema_version": 8}, SENT) is None


@pytest.mark.parametrize(
    "change",
    [
        {"count": 0},
        {"count": True},
        {"count": 1},
        {"count": problem.BATCH_RECORDS + 1},
        {"source_id": "scheduler"},
        {"service": "planner"},
        {"observation_id": "unknown"},
        {"observation_id": f"{ID}\n"},
        {"signature": ""},
        {"first_at": LAST.isoformat()},
        {"last_at": (SENT + timedelta(seconds=1)).isoformat()},
        {"last_at": (FIRST - timedelta(seconds=1)).isoformat()},
        {"last_at": LAST.replace(tzinfo=None).isoformat()},
        {"last_at": "2026-02-31T12:00:00Z"},
        {"last_named": []},
        {"earlier_named": ["t-111111111111", "t-111111111111"]},
    ],
)
def test_invalid_observations_fail_at_intake_and_on_replay(change: dict[str, object]) -> None:
    invalid = replace(REPORT, payload={**REPORT.payload, **change})
    with pytest.raises(store.RejectedEvent):
        store.validate(invalid)
    assert problem.observed(vars(invalid), SENT) is None


def test_the_envelope_must_name_the_reporting_service() -> None:
    with pytest.raises(store.RejectedEvent):
        store.validate(replace(REPORT, source="planner"))


@pytest.mark.parametrize(
    "change",
    [
        {"since": (SENT + timedelta(minutes=1)).isoformat()},
        {"through": (SENT + timedelta(minutes=1)).isoformat()},
        {"source_id": "planner"},
        {"observations": [str(ID), str(ID)]},
        {"observations": ["invalid"]},
        {"incomplete": 0},
    ],
)
def test_reporting_intervals_cannot_vouch_for_another_source_or_future_reports(change: dict[str, object]) -> None:
    payload = {
        "source_id": "worker",
        "process_id": str(ID),
        "since": FIRST.isoformat(),
        "through": LAST.isoformat(),
        "observations": [],
        "incomplete": False,
        "stopped": False,
    }
    interval = replace(REPORT, event_type=problem.INTERVAL, schema_version=1, payload=payload)
    store.validate(interval)
    with pytest.raises(store.RejectedEvent):
        store.validate(replace(interval, payload={**payload, **change}))


@pytest.mark.parametrize(
    "change",
    [
        {"failure_id": "123"},
        {"failure_id": "0ead53ff-8302-42db-8b58-d692cca41e95"},
        {"final_attempt": 0},
        {"scoped_key": ""},
    ],
)
def test_one_final_operation_must_match_the_observation_id(change: dict[str, object]) -> None:
    failure = {"failure_id": str(ID), "scoped_key": f"worker:{ID}", "cause": "Fault", "final_attempt": 1}
    payload = {
        **REPORT.payload,
        "count": 1,
        "earlier_named": [],
        "named": REPORT.payload["last_named"],
        "last_at": FIRST.isoformat(),
        "failure": failure,
    }
    store.validate(replace(REPORT, payload=payload))
    with pytest.raises(store.RejectedEvent):
        store.validate(replace(REPORT, payload={**payload, "failure": {**failure, **change}}))
