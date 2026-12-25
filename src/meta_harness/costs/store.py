"""The cost service's Postgres store: daily costs, model costs by the hour, and how far each source has been
harvested."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, LiteralString, cast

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
    "activity": "activity",
}
KEY = "day, source, item, goal_id, task_id, repo, model, engine, operator, activity"
HOUR_KEY = "hour, source, item, goal_id, task_id, repo, model, engine, operator, activity"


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
    # The job the money did (costs/activity.py); empty for a cost with none, which counts as Other.
    activity: str = ""
    # When it was spent, for the hourly table: the start of its hour is the row's. None for a cost known only by
    # its day, such as the cloud bill's.
    at: datetime | None = None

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
            self.activity,
            self.usd,
        )

    def hour_values(self) -> tuple:
        """The row of the hourly table: the start of the hour it was spent in, in place of its day. A cost with no
        time is now's when its day is today, else its day's first hour, so it stays in its day."""
        now = datetime.now(UTC)
        at = self.at or (now if self.day == now.date() else datetime.combine(self.day, datetime.min.time()))
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
        return (at.replace(minute=0, second=0, microsecond=0), *self.values()[1:])


def _insert(conn: psycopg.Connection, cost: Cost, hourly: bool = False) -> None:
    """Add a cost to its day's row, or to its hour's in the hourly table: a row of the same values sums."""
    table, key = ("costs.hourly_cost", HOUR_KEY) if hourly else ("costs.daily_cost", KEY)
    conn.execute(
        f"INSERT INTO {table} ({key}, usd) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        f"ON CONFLICT ({key}) DO UPDATE SET usd = {table}.usd + EXCLUDED.usd",
        cost.hour_values() if hourly else cost.values(),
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


def add(conn: psycopg.Connection, source: str, costs: list[Cost], upto: int, hourly: bool = False) -> None:
    """Add costs harvested from events up to a position, and move the source's position there, in one
    transaction: an event's cost is counted once, however a harvest ends. hourly: into the hourly table, for a
    source that fills it."""
    with conn.transaction():
        for cost in costs:
            _insert(conn, cost, hourly)
        _harvested(conn, source, upto, None)
        conn.execute(
            "DELETE FROM costs.counted_event WHERE source = %s AND position < "
            "(SELECT position FROM costs.harvest WHERE source = %s) - %s",
            (source, source, MARGIN),
        )


def record(conn: psycopg.Connection, costs: list[Cost]) -> None:
    """Add costs a service knows at the moment it spends them, such as a model call no event records. No
    harvest position moves: these costs come from no harvested source, so nothing counts them again. Each goes to
    its hour too, the hour it was spent in, or now's."""
    with conn.transaction():
        for cost in costs:
            _insert(conn, cost)
            _insert(conn, cost, hourly=True)


def replace(conn: psycopg.Connection, source: str, first: date, last: date, costs: list[Cost]) -> None:
    """Put a source's costs for a span of days in place of what was there: a bill is restated for days."""
    with conn.transaction():
        conn.execute("DELETE FROM costs.daily_cost WHERE source = %s AND day BETWEEN %s AND %s", (source, first, last))
        for cost in costs:
            _insert(conn, cost)
        _harvested(conn, source, 0, None)


def failed(conn: psycopg.Connection, source: str, error: str, repeat_seconds: float = 0.0) -> bool:
    """Record why a source's harvest failed, and return whether to warn of it.

    A failure is warned of when its error differs from the last one recorded, or when the last warning is
    repeat_seconds old or more. After a harvest that worked, the error recorded is none, so the next failure is
    warned of at once. The time of the warning is kept with the error (`warned_at`), so a restart keeps the
    pace, and of two planners side by side in a deploy only one warns.
    """
    with conn.transaction():
        row = conn.execute(
            "INSERT INTO costs.harvest AS h (source, error, warned_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (source) DO UPDATE SET error = EXCLUDED.error, warned_at = CASE "
            "WHEN h.error = EXCLUDED.error AND h.warned_at > now() - make_interval(secs => %s) THEN h.warned_at "
            "ELSE now() END RETURNING warned_at = now()",
            (source, error, float(repeat_seconds)),
        ).fetchone()
    return bool(row and row[0])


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


def by_hour(
    conn: psycopg.Connection, first: datetime, last: datetime, group_by: str, filters: dict[str, list[str]]
) -> list[tuple[datetime, str, Decimal]]:
    """Each hour's model cost for each value of a dimension, within the filters, from the hour first starts to
    the hour last starts."""
    clauses: list[str] = ["hour BETWEEN %s AND %s"]
    params: list[Any] = [first, last]
    for name, values in filters.items():
        clauses.append(f"{DIMENSIONS[name]} = ANY(%s)")
        params.append(values)
    column = DIMENSIONS[group_by]
    # Built from DIMENSIONS' column names alone; every value is a parameter.
    query = cast(
        LiteralString,
        f"SELECT hour, {column}, sum(usd) FROM costs.hourly_cost WHERE {' AND '.join(clauses)} "
        f"GROUP BY hour, {column} ORDER BY hour",
    )
    return conn.execute(query, params).fetchall()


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


def active_users(
    conn: psycopg.Connection, first: date, last: date, filters: dict[str, list[str]]
) -> list[tuple[date, str]]:
    """The (day, user) pairs on which one of the user's goals spent on AI, within the operator filter alone. Only an
    email is a user: the system's own work names no one."""
    where, params = _where(first, last, {k: v for k, v in filters.items() if k == "operator"})
    query = cast(
        LiteralString,
        f"SELECT DISTINCT day, operator FROM costs.daily_cost WHERE {where} AND source = 'model' "
        "AND goal_id <> '' AND usd > 0 AND operator LIKE '%%@%%'",
    )
    return conn.execute(query, params).fetchall()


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


# The columns of a day's cost that another package's query joins: the query puts this where the table's name would be,
# and each name in it stays when the table changes.
DAILY_COSTS_TO_JOIN: LiteralString = "SELECT day, operator, usd FROM costs.daily_cost"
