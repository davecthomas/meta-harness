"""Muxxy's own model calls that no event records, from before their rows counted (call_source.py), harvested from the
HTTP Gateway's own record of each call.

It counts no request that began at `call_source.counted_from` or later. So this module and the setting
MH_GATEWAY_COST_LOG can go once a harvest has read the file past that moment.

The gateway writes one JSON object a line to its cost file (its HTTP_COST_LOG_PATH): what each request cost, the
user it was for (X-Caller-Id), its repo (X-Project-Id) and what it was for (X-Workflow-Id, spend.workflow). A run's
calls are counted by its `attempt_finished`, and a call made inside spend.recorded_on by that event, which its record
names as "recorded:<event type>" (model_source.py). This source counts the rest, by the user and the repo the gateway
recorded: a call that names no event, such as Talk with Muxxy, transcription and the similar-goals check, and a call
that failed. A provider can charge for a failed call, and no event holds that cost, so it counts here as its event's
kind and activity.

The planner reads the file on the VM, where the gateway writes it, from the byte the last harvest reached. A
record from before Muxxy named what each call was for has no workflow, and is left out: it cannot be told apart
from a call an event counted. Each request is counted once, by its id.
"""

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg

from meta_harness import spend, user_keys
from meta_harness.costs import activity, call_source, model_source, store
from meta_harness.costs.store import Cost

log = logging.getLogger(__name__)

# The harvest of the gateway's records into the daily table, and its own harvest into the hourly one.
SOURCE = "gateway"
HOURS = "gateway_hours"
# The most of the file one harvest reads. A file that has grown more is read over the next harvests.
READ_BYTES = 4 * 1024 * 1024


def counted(record: Mapping[str, Any]) -> bool:
    """Whether this source counts the request: a model call of Muxxy's own that no event records."""
    if record.get("event") != user_keys.REQUEST_COST or record.get("tag_run_id"):
        # Not a request's record, or a run's call, which the run's attempt_finished counts.
        return False
    workflow = str(record.get("workflow_id") or "")
    if spend.event_of(workflow):
        # The event holds the cost of a call that answered, and never of one that failed.
        return str(record.get("status") or "ok") != "ok"
    return bool(workflow)


def _at(record: Mapping[str, Any]) -> datetime:
    """When the request started, as the gateway recorded it."""
    for name in ("started_at_utc", "event_time_utc"):
        try:
            return datetime.fromisoformat(str(record[name])).astimezone(UTC)
        except (KeyError, TypeError, ValueError):
            continue
    return datetime.fromtimestamp(float(record.get("timestamp") or 0), UTC)


def _usd(record: Mapping[str, Any]) -> Decimal:
    try:
        return Decimal(str(record.get("total_usd") or 0))
    except InvalidOperation:
        return Decimal(0)


def cost_of(record: Mapping[str, Any], people: Mapping[str, str]) -> Cost:
    """The request as a cost. people: each user's email by their id (user_keys.user_id); a call for Muxxy's own
    work, or for an id no user has, is the deployment's."""
    user = user_keys.recorded_user(record.get("caller_id"))
    engine, model = model_source.model_of(str(record.get("served_by") or ""))
    workflow = str(record.get("workflow_id") or "")
    event = spend.event_of(workflow)
    at = _at(record)
    return Cost(
        day=at.date(),
        at=at,
        source=model_source.SOURCE,
        item=model_source.kind_of_event(event) if event else call_source.KINDS.get(workflow, workflow),
        activity=activity.OF_EVENT.get(event, "") if event else activity.of_workflow(workflow),
        usd=_usd(record),
        repo=model_source.code_host_repo(record.get("tag_project")),
        model=model,
        engine=engine,
        operator=people.get(user, "") if user else "",
    )


def _before_the_rows(conn: psycopg.Connection, records: list[dict[str, Any]], since: datetime) -> list[dict[str, Any]]:
    """The requests that began before the rows count (`since`), each with the part of its cost that no row saved since
    then holds: a request can begin before that moment and be saved after it, and a conversation is saved as it goes."""
    begun = [record for record in records if _at(record) < since]
    held = spend.saved_usd(conn, [str(record.get("request_id")) for record in begun], since)
    return [
        {**record, "total_usd": max(_usd(record) - held.get(str(record.get("request_id")), Decimal(0)), Decimal(0))}
        for record in begun
    ]


def harvest(
    conn: psycopg.Connection, path: str, people: Mapping[str, str], hourly: bool = False, since: datetime | None = None
) -> int:
    """Harvest the requests the gateway recorded in its cost file at `path` since the last harvest. people:
    each user's email by their id. hourly: into the hourly table, as the HOURS harvest. since: when Muxxy's own calls
    began to count from their rows (call_source.counted_from), None before they have. Returns how many
    requests were counted. A file that is not there has nothing to harvest: the gateway runs elsewhere."""
    name = HOURS if hourly else SOURCE
    file = Path(path) if path else None
    if file is None or not file.is_file():
        return 0
    with conn.transaction():
        store.lock(conn, name)
        start = store.position(conn, name)
        if file.stat().st_size < start:
            # The file was replaced, as by a new disk: read it again from its start. A request already counted
            # is claimed, so it is not counted twice.
            start = 0
        with file.open("rb") as read:
            read.seek(start)
            chunk = read.read(READ_BYTES)
        # Only whole lines: the gateway may be writing the last one.
        end = chunk.rfind(b"\n") + 1
        if not end:
            return 0
        found: list[tuple[str, int, dict]] = []
        offset = start
        for line in chunk[:end].splitlines(keepends=True):
            at, offset = offset, offset + len(line)
            try:
                record = json.loads(line)
            except ValueError:
                log.warning(
                    "skipped a line of the gateway's cost file at byte %d: not JSON", at, extra={"problem": "outside"}
                )
                continue
            if isinstance(record, dict) and counted(record):
                found.append((f"request:{record.get('request_id') or at}", at, record))
        fresh = store.claim(conn, name, [(key, at) for key, at, _ in found])
        new = [record for key, _, record in found if key in fresh]
        costs = [cost_of(record, people) for record in (new if since is None else _before_the_rows(conn, new, since))]
        store.add(conn, name, [c for c in costs if c.usd], start + end, hourly=hourly)
        return len(costs)
