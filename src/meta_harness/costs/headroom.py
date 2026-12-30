"""How much room for task sandboxes was left when work wanted the most, and which way that is heading
(docs/technical-design.md, Scale and cost).

It reads the last `DAYS` of the days the Scale and cost page draws (`sizing.read_days`), so the figure and the demand
chart under it count the same demand:

- The busiest is the highest demand of the days with a record. A day's demand is the most task sandboxes wanted for the
  rule's minutes in a row (sizing.py), so a burst shorter than that leaves the headroom as it was.
- Headroom is the share of the room the servers have now that the busiest left free. Work that wanted more than fits
  left none.
- It is low once the room no longer holds the busiest and the spare Muxxy keeps (`sizing.with_spare`, the count the
  servers are sized by), or once none is free.
- Its trend is the slope of the line that best fits each day's free share of that day's own room, in percent per day
  (`series.slope`, as the cost figures' trends are). A day's own room counts there, so an added server shows as
  headroom that rises. One day alone has no trend.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from meta_harness.costs import series
from meta_harness.costs.sizing import Day, with_spare

# The days the figure looks back over, today included.
DAYS = 7


def of(days: Sequence[Day], room: int | None, spare_percent: int) -> dict[str, Any] | None:
    """Headroom as the Scale and cost page shows it: the free share in percent, the busiest demand and the room it is
    counted against, the days read, whether it is low, and its trend in percent per day (None with one day alone).

    None when the room cannot be read or none of the last days has a record, so the page shows no figure in place of a
    guess. days: oldest first, as `sizing.read_days` gives them. room: the most task sandboxes at once now."""
    last = days[-DAYS:]
    recorded = [day for day in last if day.recorded]
    if not room or not recorded:
        return None
    busiest = max(day.demand for day in recorded)
    per_day = series.slope([(at, _free(day.demand, day.slots or room)) for at, day in enumerate(last) if day.recorded])
    return {
        "percent": round(_free(busiest, room), 2),
        "busiest": busiest,
        "room": room,
        "days": len(last),
        "low": busiest >= room or with_spare(busiest, spare_percent) > room,
        "per_day": None if per_day is None else round(per_day, 2),
    }


def _free(wanted: int, room: int) -> float:
    """The share of the room, in percent, that this many wanted task sandboxes leave free: none when they do not fit."""
    return 100 * max(0, room - wanted) / room
