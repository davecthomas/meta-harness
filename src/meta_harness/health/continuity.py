"""Keep each trial source's proof across passes, even when there are no open problems."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

import psycopg
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from meta_harness.health import store

if TYPE_CHECKING:
    from meta_harness.health.report_feed import Coverage

_BOUNDS = TypeAdapter(dict[str, tuple[datetime, datetime]])


@dataclass(frozen=True)
class Sources:
    bounds: dict[str, tuple[datetime, datetime]] = field(default_factory=dict)
    continuous: bool = True


def check(conn: psycopg.Connection, spans: dict[str, "Coverage"], now: datetime) -> Sources:
    """A fresh suffix must still cover the retained part of the last pass's proof.

    Checking the previous end alone misses a late hole inside an already credited interval.
    A backfill can lengthen the suffix but cannot restore time lost on a previous pass.
    """
    bounds = {source: (span.since, span.quiet_through or span.end) for source, span in spans.items()}
    row = conn.execute(
        "SELECT trial_sources FROM planner.health_generation WHERE live='legacy' AND complete_since IS NOT NULL"
    ).fetchone()
    if not row:
        return Sources(bounds)
    previous = _BOUNDS.validate_python(row[0] or {})
    floor = now - store.WEEK
    continuous = bounds.keys() == previous.keys() and all(
        start <= max(previous[source][0], floor) <= previous[source][1] <= end
        for source, (start, end) in bounds.items()
    )
    return Sources(bounds, continuous)


def save(conn: psycopg.Connection, sources: Sources) -> None:
    """Advance only on the committing pass, under the same lock as the trial clock."""
    conn.execute(
        "UPDATE planner.health_generation SET trial_sources=%s WHERE singleton",
        (Jsonb(_BOUNDS.dump_python(sources.bounds, mode="json")),),
    )
