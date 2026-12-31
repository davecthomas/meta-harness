"""Identity shared by a failed activity, the workflow that stopped and the task service."""

from dataclasses import asdict, dataclass
from typing import Any

from temporalio.exceptions import ActivityError, TimeoutError

from meta_harness.events.client import stable_event_id

UNKNOWN = "ActivityError"


@dataclass(frozen=True)
class Failure:
    """A retry keeps its operation ID. A new workflow execution starts a different operation."""

    failure_id: str
    scoped_key: str
    cause: str

    @classmethod
    def of(cls, run_id: str, step: str, operation: str, cause: str) -> "Failure":
        """Group the same operation and error across executions without using the error message."""
        return cls(
            stable_event_id("worker", run_id, step),
            "worker:" + stable_event_id("operation", operation, cause),
            cause[:200],
        )


def from_activity(run_id: str, err: ActivityError) -> dict[str, Any]:
    """Use Temporal's operation IDs even for a timeout or an older worker without structured details."""
    cause = "TimeoutError" if isinstance(err.cause, TimeoutError) else getattr(err.cause, "type", None) or UNKNOWN
    expected = asdict(Failure.of(run_id, err.activity_id, err.activity_type, cause))
    details = next(iter(getattr(err.cause, "details", ()) or ()), None)
    link = details.get("health_failure") if isinstance(details, dict) else None
    if isinstance(link, dict) and all(link.get(k) == v for k, v in expected.items()):
        attempt = link.get("final_attempt")
        if type(attempt) is int and 1 <= attempt <= 2147483647:
            expected["final_attempt"] = attempt
    return expected
