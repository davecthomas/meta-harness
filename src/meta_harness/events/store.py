"""The event service's Postgres store: append, read, and the rows `tail` sends.

Producers and consumers use the event service's HTTP interface, through
`meta_harness.events.client`. Beside the event service, only code that asks one
thing of the table on a connection of its own imports this module.
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, LiteralString, cast

import jsonschema
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import call_provenance, owners
from meta_harness.events import problem, types
from meta_harness.tasks import rows as task_rows
from meta_harness import errors

NOTIFY_CHANNEL = "mh_event_committed"
COLUMNS = (
    "position, event_id, event_type, schema_version, time_utc, source, actor, run_id, task_id, "
    "session_id, request_id, seq, trace_id, config_id, config_version, tags, payload"
)
# Filters `tail` and `read` accept, each a column.
FILTER_COLUMNS = ("run_id", "task_id", "event_type", "source")
# The goal an event is about, or null when it names none. A run's event names its task and not the goal, so the goal
# is read from the task.
GOAL_ID = (
    "COALESCE(NULLIF(tags->>'goal_id', ''), NULLIF(payload->>'goal_id', ''), "
    f"(SELECT goal_id FROM ({task_rows.TASKS_TO_JOIN}) t WHERE id = events.event.task_id)) AS goal_id"
)
# What a reader of what changed is sent of an event: where it is in the stream, its type and time, and the task
# and the goal it is about. No payload, tags or actor: the reader acts on the kinds alone, so it may be told of
# events it could not read.
CHANGED_COLUMNS = f"position, event_id, event_type, time_utc, task_id, {GOAL_ID}"
# Whether an event is a win (types.WINS), which for some is a field of the payload the reader is not sent.
_WON = " OR ".join(
    f"(event_type = '{name}'{f" AND payload->>'{field}' = 'true'" if field else ''})"
    for name, field in types.WINS.items()
)
WIN = f"COALESCE({_WON}, false) AS win"


class RejectedEvent(errors.YoursToFix, ValueError):
    """An event the schema registry does not accept. The producer has a bug; retrying cannot help."""


@dataclass
class NewEvent:
    event_id: uuid.UUID
    event_type: str
    schema_version: int
    time_utc: datetime
    source: str
    actor: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    seq: int | None = None
    trace_id: str | None = None
    config_id: str | None = None
    config_version: str | None = None
    tags: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)


def sync_registry(conn: psycopg.Connection) -> None:
    """Write the code's registry to `event_type`. A changed schema under an existing version is refused."""
    with conn.transaction():
        for event_type in types.REGISTRY:
            row = conn.execute(
                "SELECT json_schema FROM events.event_type WHERE name = %s AND schema_version = %s",
                (event_type.name, event_type.schema_version),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO events.event_type (name, schema_version, json_schema, retention_class) "
                    "VALUES (%s, %s, %s, %s)",
                    (
                        event_type.name,
                        event_type.schema_version,
                        Jsonb(event_type.json_schema),
                        event_type.retention_class,
                    ),
                )
            elif row[0] != event_type.json_schema:
                raise RuntimeError(
                    f"event type {event_type.name} v{event_type.schema_version} changed its schema; give it a new version"
                )


def validate(event: NewEvent) -> None:
    event_type = types.by_key().get((event.event_type, event.schema_version))
    if event_type is None:
        raise RejectedEvent(f"unknown event type `{event.event_type}` v{event.schema_version}")
    if (event.event_type, event.schema_version) == (problem.INTERVAL, 1):
        if not problem.valid_interval(event.payload, event.time_utc, event.source):
            raise RejectedEvent("Check the source, times and report IDs for this reporting interval.")
        return
    if (event.event_type, event.schema_version) == (problem.EVENT, problem.VERSION):
        if problem.interval(event.payload, event.time_utc, event.source) is None:
            raise RejectedEvent("Invalid service_problem observation. Check the source, times, count and IDs.")
        return
    try:
        jsonschema.validate(event.payload, event_type.json_schema)
    except jsonschema.ValidationError as err:
        raise RejectedEvent(f"{event.event_type} v{event.schema_version}: {err.message}") from err


def append(conn: psycopg.Connection, events: list[NewEvent]) -> list[int]:
    """Validate and insert a batch in one transaction, then notify. Idempotent on event_id.

    Returns each event's position, the stored one for an event_id seen before.
    The whole batch is refused when any event is invalid.
    """
    latest = datetime.now(UTC) + problem.CLOCK_SKEW
    for event in events:
        if event.event_type in (problem.EVENT, problem.INTERVAL) and (
            event.time_utc.utcoffset() is None or event.time_utc > latest
        ):
            raise RejectedEvent("Check the reporting service's clock and send the time in UTC.")
        validate(event)
    positions: list[int] = []
    with conn.transaction():
        for event in events:
            row = conn.execute(
                "INSERT INTO events.event (event_id, event_type, schema_version, time_utc, source, actor, run_id, "
                "task_id, session_id, request_id, seq, trace_id, config_id, config_version, tags, payload) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (event_id) DO NOTHING RETURNING position",
                (
                    event.event_id,
                    event.event_type,
                    event.schema_version,
                    event.time_utc,
                    event.source,
                    event.actor,
                    event.run_id,
                    event.task_id,
                    event.session_id,
                    event.request_id,
                    event.seq,
                    event.trace_id,
                    event.config_id,
                    event.config_version,
                    Jsonb(event.tags),
                    Jsonb(event.payload),
                ),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT position FROM events.event WHERE event_id = %s", (event.event_id,)
                ).fetchone()
            positions.append(row[0])
        if positions:
            # Delivered when the transaction commits, so a listener never sees an uncommitted position.
            conn.execute(
                "SELECT pg_notify(%s, %s)",
                (NOTIFY_CHANNEL, json.dumps({"position": max(positions)})),
            )
    return positions


def _where(filters: dict[str, str], changed: bool = False) -> tuple[str, list[Any]]:
    """A filter value with commas matches any of its parts, so one tail can follow many tasks. changed: only the
    events that change something a page shows, for a reader that is sent no payload."""
    clauses: list[str] = []
    params: list[Any] = []
    # A console user reads the events of their own goals only (owners.py). One that is sent no payload is also
    # told of a change to their own account, and of a change every console shows.
    told = (types.naming(*types.OWN), types.naming(*types.EVERYONES)) if changed else ((), ())
    if mine := owners.event_clause(*told):
        clauses.append(mine[0])
        params += mine[1]
    if changed:
        clauses.append("event_type = ANY(%s)")
        params.append(types.naming())
    for column, value in filters.items():
        if column == "goal_id":
            # An event is a goal's when its tags or its payload name the goal, or it is about one of the goal's
            # tasks: a run's events name their task and not its goal.
            goals = [v for v in value.split(",") if v]
            clauses.append(
                "(tags->>'goal_id' = ANY(%s) OR payload->>'goal_id' = ANY(%s) "
                f"OR task_id IN (SELECT id FROM ({task_rows.TASKS_TO_JOIN}) t WHERE goal_id = ANY(%s)))"
            )
            params += [goals, goals, goals]
            continue
        if column == "since":
            # Events at or after a time, which the (event_type, time_utc) index serves with an event_type filter.
            clauses.append("time_utc >= %s")
            params.append(value)
            continue
        if column not in FILTER_COLUMNS:
            raise ValueError(f"unknown filter {column}")
        values = [v for v in value.split(",") if v]
        if len(values) > 1:
            clauses.append(f"{column} = ANY(%s)")
            params.append(values)
        else:
            clauses.append(f"{column} = %s")
            params.append(value)
    return ("".join(f" AND {c}" for c in clauses), params)


def changed(conn: psycopg.Connection, filters: dict[str, str], from_position: int, limit: int) -> list[dict[str, Any]]:
    """What changed after from_position, in position order: each event that changes something a page shows, as
    its position, type, time, task and goal, with `changes`, the kinds its type names (types.CHANGES), and `win`,
    whether it is a win (types.WINS). It carries nothing else of the event, so a console user is told of every change
    their pages show, whoever made it."""
    where, params = _where(filters, changed=True)
    # Fixed text: _where builds its clauses from fixed text and the columns FILTER_COLUMNS allows.
    query = cast(
        LiteralString,
        f"SELECT {CHANGED_COLUMNS}, {WIN} FROM events.event WHERE position > %s{where} ORDER BY position LIMIT %s",
    )
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, [from_position, *params, limit])
        return [{**_jsonable(row), "changes": list(types.CHANGES[row["event_type"]])} for row in cur.fetchall()]


def read(
    conn: psycopg.Connection,
    filters: dict[str, str],
    from_position: int,
    limit: int,
    before_position: int | None = None,
    goals: bool = False,
) -> list[dict[str, Any]]:
    """Events that match the filters, in position order: the first `limit` after from_position, or with
    before_position the last `limit` before it, for paging back through a run's history. goals: each also carries
    `goal_id`, the goal it is about."""
    where, params = _where(filters)
    columns = f"{COLUMNS}, {GOAL_ID}" if goals else COLUMNS
    with conn.cursor(row_factory=dict_row) as cur:
        if before_position is not None:
            cur.execute(
                f"SELECT {columns} FROM events.event WHERE position < %s AND position > %s{where} "
                f"ORDER BY position DESC LIMIT %s",
                [before_position, from_position, *params, limit],
            )
            return [_jsonable(row) for row in reversed(cur.fetchall())]
        cur.execute(
            f"SELECT {columns} FROM events.event WHERE position > %s{where} ORDER BY position LIMIT %s",
            [from_position, *params, limit],
        )
        return [_jsonable(row) for row in cur.fetchall()]


def started_on(conn: psycopg.Connection, goal_ids: list[str], since: datetime) -> list[tuple[str, str]]:
    """Each of these goals with each candidate a run of it has started on, each pair once: the goal and the harness
    pair that the run's `run_provenance` names. That event is recorded before a run starts, so a run still going
    counts, and so does every run that has ended.

    since: when the oldest of these goals was made. No run of theirs is older, so the (event_type, time_utc) index
    reads the runs from then on and no others. An event's time is its producer's clock, which may be behind the
    clock that timed the goal (problem.CLOCK_SKEW)."""
    earliest = since - problem.CLOCK_SKEW
    where, params = _where({"event_type": "run_provenance", "since": earliest.isoformat()})
    # Fixed text, as in `changed`.
    query = cast(
        LiteralString,
        "SELECT DISTINCT payload->>'goal_id', payload->>'candidate' FROM events.event "
        f"WHERE payload->>'goal_id' = ANY(%s){where}",
    )
    return [(str(goal), str(candidate)) for goal, candidate in conn.execute(query, [goal_ids, *params]).fetchall()]


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    row["event_id"] = str(row["event_id"])
    row["time_utc"] = row["time_utc"].isoformat()
    # A row of `changed` holds no payload.
    if "payload" in row:
        row["payload"] = call_provenance.served(row["event_type"], row["payload"])
    return row
