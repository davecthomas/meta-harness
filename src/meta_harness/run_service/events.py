"""The meta-harness run service's events, sent through the event service client library.

One client per worker process. Activities call `emit`, which queues the event
and returns; the client's outbox sends it. An activity whose event must be
stored before the workflow goes on calls `append`, which sends it at once and
raises on any failure, so Temporal retries the activity. Event ids come from `stable_id`
where a Temporal retry would otherwise append the same fact twice: the event
service ignores an event_id it has stored.
"""

from collections.abc import Collection
from functools import cache
from typing import Any

from meta_harness import clients
from meta_harness.events.client import EventClient, new_event, stable_event_id


@cache
def client() -> EventClient:
    return clients.events("run")


def emit(event_type: str, payload: dict[str, Any], **fields: Any) -> None:
    client().emit(event_type, payload, **fields)


def append(event_type: str, payload: dict[str, Any], **fields: Any) -> None:
    """Append one event now, not through the outbox. Raises when the event service does not store it."""
    events_client = client()
    events_client.append([new_event(event_type, fields.pop("source", events_client.source), payload, **fields)])


def stable_id(*parts: object, since: object = None) -> str:
    """An event id by the one rule every service uses (events.client.stable_event_id). A fact that can happen
    again passes since, so each time is its own event. With no since, the id is the one the run service always made."""
    return stable_event_id(*parts, since=since)


def checks_id(task_id: str, head_sha: str, state: str, failed: Collection[str]) -> str:
    """The id of a pull_request_checks event. The run's wait for checks and the planner's sweep both record the
    outcome at a head, and both make its id here, so the event service keeps one whoever saw it first. The outcome
    is the since: a check re-run at the same head that ends another way is a new fact, and its event is kept."""
    return stable_id(task_id, "pull_request_checks", head_sha, since=f"{state}:{','.join(sorted(set(failed)))}")


def close() -> None:
    if client.cache_info().currsize:
        client().close()
