"""How System health reads the event log, each event once and in order.

Positions come from a sequence, so an event can commit a moment after a later position was read. A reader that keeps
its place by position would then never see it. System health's readers (store.ingest, deploys.ingest) stop at the
first event too new to have settled, and read it at the next sweep.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from meta_harness.events import problem

# How old an event must be before it is read.
SETTLED = timedelta(minutes=1)


def at(event: dict[str, Any]) -> datetime | None:
    """When the event happened, or None when its time cannot be read."""
    text = str(event.get("time_utc") or event.get("created_at") or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def position(event: dict[str, Any]) -> int:
    return int(event["position"])


def settled(page: list[dict[str, Any]], now: datetime) -> list[tuple[dict[str, Any], datetime | None]]:
    """The events of a page that may be read now, in position order, each with when it happened: those before the
    first that has not settled. One whose time cannot be read counts as settled."""
    found: list[tuple[dict[str, Any], datetime | None]] = []
    for event in sorted(page, key=position):
        happened = at(event)
        if happened is not None and happened > now + problem.CLOCK_SKEW:
            # Older producers could write an impossible timestamp. It proves no occurrence.
            happened = None
        if happened is not None and now - happened < SETTLED:
            break
        found.append((event, happened))
    return found
