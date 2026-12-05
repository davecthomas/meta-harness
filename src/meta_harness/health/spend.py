"""What System health's own model calls cost, outside any goal (docs/specs/system-health.md, Automatic start).

Each issue draft is recorded when it is paid for, whether or not its issue is ever filed; a draft that failed is
recorded as FAILED_DRAFT_USD, since the gateway gives no cost for it; and the writing pass over a drafted title and
body is recorded once it ran. So is each summary (health/summary.py) whose model call answered, and the writing pass over it;
a call sent that failed is recorded as FAILED_SUMMARY_USD. Each summary call has a row, even at no cost, so the
day's tries are counted here. The month's sum counts against `monthly_budget` (health/starting.py).
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from meta_harness import db

log = logging.getLogger("meta_harness.health")

# What a failed draft is counted as: more than a health_issue draft costs, so the cap errs toward holding a start.
FAILED_DRAFT_USD = Decimal("0.50")
# What a failed summary is counted as: more than a summary costs.
FAILED_SUMMARY_USD = Decimal("0.05")
DRAFT, FAILED, WRITING = "draft", "draft_failed", "writing"
SUMMARY, SUMMARY_FAILED, SUMMARY_WRITING = "summary", "summary_failed", "summary_writing"


def amount(value: Any) -> Decimal:
    """A cost as a Decimal, 0 for none.

    Raises:
        ValueError: The cost is not an amount.
    """
    try:
        found = Decimal(str(value or "0"))
    except InvalidOperation as err:
        raise ValueError(f"{value!r} is not an amount") from err
    if not found.is_finite():
        raise ValueError(f"{value!r} is not an amount")
    return found


def record(signature: str, what: str, usd: Any, now: datetime | None = None, keep_zero: bool = False) -> None:
    """Records one cost. One that cannot be recorded is logged: the call it was for already happened. keep_zero:
    a call that cost nothing is recorded too, for a count of the calls."""
    try:
        cost = amount(usd)
        if cost < 0 or (cost == 0 and not keep_zero):
            return
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO planner.health_spend (at, signature, what, usd) VALUES (%s, %s, %s, %s)",
                (now or datetime.now(UTC), signature, what, cost),
            )
    except Exception as err:  # noqa: BLE001 - the model call stands; its cost is missed from the month's sum
        log.error(
            "system health could not record the $%s %s of problem %s: %s: %s", usd, what, signature,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip


def writing(texts: list[Any]) -> Decimal:
    """What the writing pass cost over prepared texts (outbound.Checked)."""
    from meta_harness import outbound

    total = Decimal(0)
    for outcome in outbound.writing_outcomes(texts):
        if outcome is not None:
            try:
                total += amount(outcome.usd_cost)
            except ValueError:
                continue
    return total


def since(conn: psycopg.Connection, at: datetime) -> Decimal:
    """What System health's own calls cost since a time."""
    row = conn.execute("SELECT COALESCE(sum(usd), 0) FROM planner.health_spend WHERE at >= %s", (at,)).fetchone()
    return Decimal(str(row[0] if row else 0))


def tries_since(conn: psycopg.Connection, whats: tuple[str, ...], at: datetime) -> int:
    """How many calls of these kinds were recorded since a time."""
    row = conn.execute(
        "SELECT count(*) FROM planner.health_spend WHERE what = ANY(%s) AND at >= %s", (list(whats), at)
    ).fetchone()
    return int(row[0]) if row else 0


def average(conn: psycopg.Connection, what: str, since: datetime) -> Decimal:
    """The average cost of the calls of one kind recorded since a time; 0 when there are none."""
    row = conn.execute(
        "SELECT COALESCE(avg(usd), 0) FROM planner.health_spend WHERE what = %s AND at >= %s", (what, since)
    ).fetchone()
    return Decimal(str(row[0] if row else 0))


def recorded_from(conn: psycopg.Connection) -> datetime | None:
    """When this record began: the migration that made it. Drafts filed before it are counted from their events."""
    row = conn.execute("SELECT applied_at FROM planner.schema_migrations WHERE version = 78").fetchone()
    return row[0] if row else None
