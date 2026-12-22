"""What fills the VM, for the Scale and cost page (docs/technical-design.md, Scale and cost): the sandboxes alive now
and the work waiting for one (`now`), and how much of the memory kept for a run its runs used (`memory`). Both are
read from the scheduler's tables, for every user's work."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time
from typing import Any

import psycopg

from meta_harness import capacity
from meta_harness.config import store
from meta_harness.costs import scale
from meta_harness.scheduler import admission, slots

log = logging.getLogger("meta_harness.costs")

GIB = 1024**3


def now(conn: psycopg.Connection) -> dict[str, Any]:
    """The sandboxes in use, the most that may be, the work waiting for one with when the longest wait began, the tasks
    in flight, and the drain while one is on. The page counts the wait up from there itself."""
    # What waits for a sandbox and nothing else: a run that asked for its slot and has none, and a queued task held
    # for the limit alone (scheduler/holds.py, system_parallel).
    waiting, longest_since = conn.execute(
        "SELECT count(*), min(since) FROM ("
        "SELECT asked_at AS since FROM scheduler.sandbox_slot WHERE given_at IS NULL AND released_at IS NULL "
        "UNION ALL SELECT since FROM scheduler.task_hold WHERE kind = 'system_parallel') AS waits"
    ).fetchone() or (0, None)
    switch = admission.kill_switch()
    return {
        "sandboxes": slots.held(conn),
        "limit": _limit(),
        "waiting": waiting,
        "longest_wait_since": longest_since.astimezone(UTC).isoformat() if longest_since else None,
        "tasks_in_flight": switch["running"],
        "drain": _drain(switch),
    }


def _limit() -> int | None:
    """The most sandboxes that may be alive at once. None when the setting cannot be read: the scheduler reports it."""
    try:
        return store.max_parallel()
    except Exception as err:  # noqa: BLE001 - the figures beside it are still the answer
        log.info("the most sandboxes at once could not be read: %s", err)
        return None


def _drain(switch: dict[str, Any]) -> dict[str, Any] | None:
    """The drain, while one is on: who set it, why, since when, and when it ends by itself."""
    if not switch["draining"]:
        return None
    return {
        "by": switch["changed_by"],
        "why": switch["reason"] or "",
        "since": switch["changed_at"],
        # Null until the scheduler's switch has an end time: the pull request that adds `kill_switch.drain_until`
        # serves it as admission.kill_switch()["drain_until"], in ISO text, and it shows here.
        "until": switch.get("drain_until"),
    }


def memory(conn: psycopg.Connection, first: date) -> dict[str, Any]:
    """The memory the runs used from a day on: how many have a record, the most one used (its sandbox's peak and its
    database's), what is kept for a run (capacity.slots), and how many sandboxes' peak reached their own limit."""
    runs, most, at_limit = conn.execute(
        "SELECT count(*), max(sandbox_peak_bytes + coalesce(database_peak_bytes, 0)), "
        "count(*) FILTER (WHERE sandbox_peak_bytes >= sandbox_limit_bytes) "
        "FROM scheduler.sandbox_slot WHERE sandbox_peak_bytes IS NOT NULL AND asked_at >= %s",
        (datetime.combine(first, time(), UTC),),
    ).fetchone() or (0, None, 0)
    return {
        "runs": runs,
        "most_bytes": most,
        "kept_bytes": int((scale.sandbox_gb() + capacity.DATABASE_GB) * GIB),
        "at_limit": at_limit,
    }
