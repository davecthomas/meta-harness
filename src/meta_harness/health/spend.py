"""Each summary call System health makes (health/summary.py), counted so no more than its day's limit go out.

Each call sent has a row, at its cost: what the gateway answered, or 0 for a call that failed once sent, since the
gateway gives no cost for one. A call refused before it left is not counted. What every model call costs is
recorded where every cost is (ai.ask): this record is only the count.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from meta_harness import db

log = logging.getLogger("meta_harness.health")

SUMMARY, SUMMARY_FAILED = "summary", "summary_failed"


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


def record(signature: str, what: str, usd: Any, now: datetime | None = None) -> None:
    """Records one call. One that cannot be recorded is logged: the call it was for already happened."""
    try:
        cost = max(amount(usd), Decimal(0))
        with db.session(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO planner.health_spend (at, signature, what, usd) VALUES (%s, %s, %s, %s)",
                (now or datetime.now(UTC), signature, what, cost),
            )
    except Exception as err:  # noqa: BLE001 - the model call stands; it is missed from the day's count
        log.error(
            "system health could not record the $%s %s of problem %s: %s: %s", usd, what, signature,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip


def tries_since(conn: psycopg.Connection, whats: tuple[str, ...], at: datetime) -> int:
    """How many calls of these kinds were recorded since a time."""
    row = conn.execute(
        "SELECT count(*) FROM planner.health_spend WHERE what = ANY(%s) AND at >= %s", (list(whats), at)
    ).fetchone()
    return int(row[0]) if row else 0
