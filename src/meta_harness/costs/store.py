"""The cost service's Postgres store: daily costs, and how far each source has been harvested."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import LiteralString, cast

import psycopg
from psycopg.rows import dict_row

# The dimensions a cost row has, as the API names them, and the column (or expression over it) each is.
DIMENSIONS = {
    "source": "source",
    "kind": "item",
    "goal": "goal_id",
    "task": "task_id",
    # A repo named by a path on the deployment's own machine, such as the deploy's smoke task's bare repo, is no
    # repo a person works in: it counts as none, so it is never a filter's choice or a series of its own.
    "repo": "(CASE WHEN left(repo, 1) = '/' THEN '' ELSE repo END)",
    "model": "model",
    "engine": "engine",
    "operator": "operator",
}
KEY = "day, source, item, goal_id, task_id, repo, model, engine, operator"


@dataclass(frozen=True)
class Cost:
    day: date
    source: str
    item: str
    usd: Decimal
    goal_id: str = ""
    task_id: str = ""
    repo: str = ""
    model: str = ""
    engine: str = ""
    operator: str = ""

    def values(self) -> tuple:
        return (
            self.day,
            self.source,
            self.item,
            self.goal_id,
            self.task_id,
            self.repo,
            self.model,
            self.engine,
            self.operator,
            self.usd,
        )


# How far below its position a harvest reads again, to count an event that committed after a later one.
MARGIN = 5000


def lock(conn: psycopg.Connection, source: str) -> None:
    """Hold a source's harvest lock until the open transaction ends: one harvest of a source at a time."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"costs.harvest:{source}",))


def claim(conn: psycopg.Connection, source: str, events: list[tuple[str, int]]) -> set[str]:
    """Mark events, as (event id, position), counted. Returns the ids not counted before. One statement for the
    page: a page of runs' model calls is thousands of events."""
    if not events:
        return set()
    rows = conn.execute(
        "INSERT INTO costs.counted_event (source, event_id, position) "
        "SELECT %s, event_id, position FROM unnest(%s::text[], %s::bigint[]) AS page (event_id, position) "
        "ON CONFLICT DO NOTHING RETURNING event_id",
        (source, [event_id for event_id, _ in events], [at for _, at in events]),
    ).fetchall()
    return {row[0] for row in rows}


def has_counted(conn: psycopg.Connection, source: str) -> bool:
    """Whether any event of the source is marked counted."""
    row = conn.execute("SELECT 1 FROM costs.counted_event WHERE source = %s LIMIT 1", (source,)).fetchone()
    return row is not None


def position(conn: psycopg.Connection, source: str) -> int:
    row = conn.execute("SELECT position FROM costs.harvest WHERE source = %s", (source,)).fetchone()
    return row[0] if row else 0


def add(conn: psycopg.Connection, source: str, costs: list[Cost], upto: int) -> None:
    """Add costs harvested from events up to a position, and move the source's position there, in one
    transaction: an event's cost is counted once, however a harvest ends."""
    with conn.transaction():
        for cost in costs:
            conn.execute(
                f"INSERT INTO costs.daily_cost ({KEY}, usd) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                f"ON CONFLICT ({KEY}) DO UPDATE SET usd = costs.daily_cost.usd + EXCLUDED.usd",
                cost.values(),
            )
        _harvested(conn, source, upto, None)
        conn.execute(
            "DELETE FROM costs.counted_event WHERE source = %s AND position < "
            "(SELECT position FROM costs.harvest WHERE source = %s) - %s",
            (source, source, MARGIN),
        )


def record(conn: psycopg.Connection, costs: list[Cost]) -> None:
    """Add costs a service knows at the moment it spends them, such as a model call no event records. No
    harvest position moves: these costs come from no harvested source, so nothing counts them again."""
    with conn.transaction():
        for cost in costs:
            conn.execute(
                f"INSERT INTO costs.daily_cost ({KEY}, usd) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                f"ON CONFLICT ({KEY}) DO UPDATE SET usd = costs.daily_cost.usd + EXCLUDED.usd",
                cost.values(),
            )


def replace(conn: psycopg.Connection, source: str, first: date, last: date, costs: list[Cost]) -> None:
    """Put a source's costs for a span of days in place of what was there: a bill is restated for days."""
    with conn.transaction():
        conn.execute("DELETE FROM costs.daily_cost WHERE source = %s AND day BETWEEN %s AND %s", (source, first, last))
        for cost in costs:
            conn.execute(
                f"INSERT INTO costs.daily_cost ({KEY}, usd) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                f"ON CONFLICT ({KEY}) DO UPDATE SET usd = costs.daily_cost.usd + EXCLUDED.usd",
                cost.values(),
            )
        _harvested(conn, source, 0, None)


def failed(conn: psycopg.Connection, source: str, error: str) -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO costs.harvest (source, error) VALUES (%s, %s) "
            "ON CONFLICT (source) DO UPDATE SET error = EXCLUDED.error",
            (source, error),
        )


def _harvested(conn: psycopg.Connection, source: str, upto: int, error: str | None) -> None:
    conn.execute(
        "INSERT INTO costs.harvest (source, position, error) VALUES (%s, %s, %s) ON CONFLICT (source) DO UPDATE "
        "SET position = GREATEST(costs.harvest.position, EXCLUDED.position), harvested_at = now(), error = NULL",
        (source, upto, error),
    )


def last_success(conn: psycopg.Connection, source: str) -> datetime | None:
    """When the source was last harvested, or None when it never was or its last harvest failed (a failed
    read keeps the time of the last success, and is tried again at once)."""
    with conn.cursor() as cur:
        cur.execute("SELECT harvested_at FROM costs.harvest WHERE source = %s AND error IS NULL", (source,))
        row = cur.fetchone()
        return row[0] if row else None


def harvests(conn: psycopg.Connection) -> dict[str, dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT source, harvested_at, error FROM costs.harvest")
        return {
            row["source"]: {"harvested_at": row["harvested_at"].isoformat(), "error": row["error"]}
            for row in cur.fetchall()
        }


def _where(first: date, last: date, filters: dict[str, list[str]]) -> tuple[str, list]:
    clauses, params = ["day BETWEEN %s AND %s"], [first, last]
    for name, values in filters.items():
        clauses.append(f"{DIMENSIONS[name]} = ANY(%s)")
        params.append(values)
    return " AND ".join(clauses), params


def by_day(
    conn: psycopg.Connection, first: date, last: date, group_by: str, filters: dict[str, list[str]]
) -> list[tuple[date, str, Decimal]]:
    """Each day's cost for each value of a dimension, within the filters."""
    where, params = _where(first, last, filters)
    column = DIMENSIONS[group_by]
    return conn.execute(
        f"SELECT day, {column}, sum(usd) FROM costs.daily_cost WHERE {where} GROUP BY day, {column} ORDER BY day",
        params,
    ).fetchall()


def total(conn: psycopg.Connection, first: date, last: date, filters: dict[str, list[str]]) -> Decimal:
    where, params = _where(first, last, filters)
    return conn.execute(f"SELECT coalesce(sum(usd), 0) FROM costs.daily_cost WHERE {where}", params).fetchone()[0]


def top(
    conn: psycopg.Connection, first: date, last: date, dimension: str, filters: dict[str, list[str]], limit: int
) -> list[tuple[str, Decimal]]:
    """The values of a dimension that cost the most, most expensive first. A row with no value for it is left out."""
    where, params = _where(first, last, filters)
    column = DIMENSIONS[dimension]
    return conn.execute(
        f"SELECT {column}, sum(usd) AS usd FROM costs.daily_cost WHERE {where} AND {column} <> '' "
        f"GROUP BY {column} ORDER BY usd DESC LIMIT %s",
        [*params, limit],
    ).fetchall()


def by_goal(conn: psycopg.Connection, first: date, last: date, operator: str | None = None) -> list[tuple]:
    """What each goal's model cost is made of: (goal id, item, dollars) over the days, for every goal with a
    cost. operator: only the goals that operator's work was for."""
    where, params = "source = 'model' AND goal_id <> '' AND day BETWEEN %s AND %s", [first, last]
    if operator:
        where, params = f"{where} AND operator = %s", [*params, operator]
    return conn.execute(
        f"SELECT goal_id, item, sum(usd) FROM costs.daily_cost WHERE {where} GROUP BY goal_id, item", params
    ).fetchall()


def tasks(conn: psycopg.Connection, first: date, last: date, filters: dict[str, list[str]]) -> list[str]:
    """The tasks whose work cost something from first to last, within the filters."""
    where, params = _where(first, last, filters)
    query = cast(LiteralString, f"SELECT DISTINCT task_id FROM costs.daily_cost WHERE {where} AND task_id <> ''")
    return sorted(row[0] for row in conn.execute(query, params).fetchall())


def values(conn: psycopg.Connection, dimension: str, filters: dict[str, list[str]]) -> list[str]:
    """Every value a dimension takes, for a filter's choices: within the cost source and operator the filters
    give, but never narrowed by the dimension's own filter, so a value chosen can always be chosen away."""
    column = DIMENSIONS[dimension]
    scope = {k: v for k, v in filters.items() if k in ("source", "operator") and k != dimension}
    clauses, params = ["true"], []
    for name, wanted in scope.items():
        clauses.append(f"{DIMENSIONS[name]} = ANY(%s)")
        params.append(wanted)
    rows = conn.execute(
        f"SELECT DISTINCT {column} FROM costs.daily_cost WHERE {' AND '.join(clauses)} AND {column} <> '' "
        f"ORDER BY {column}",
        params,
    ).fetchall()
    return [row[0] for row in rows]
