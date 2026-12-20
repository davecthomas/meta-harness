"""How often a problem happened across its week, for the small graph on its Health card.

A card's counts said how often a problem happened, never whether it was getting worse or whether its fix worked.
So each card carries its week in six-hour steps, where its fix deployed in that week, and one word on its course
with the rates behind it: New, Rising, Steady, Falling, Quiet, Falling since the fix, or Back after the fix.
"""

from datetime import datetime, timedelta
from typing import Any

import psycopg

from meta_harness import display

# The graph's steps: six hours each, across the week.
STEP = timedelta(hours=6)
STEPS = 28
WEEK = STEP * STEPS
PER_DAY = 4
# How far the last day's rate must move from the first day's to be Rising or Falling: half again, and by at least
# more than this many per day, so none per day becoming 2 per day stays Steady.
CHANGE = 1.5
LEAST = 2.0
# Back after the fix: the last day runs at this share of the rate before the fix, or more.
BACK = 0.5


def read(conn: psycopg.Connection, now: datetime, only: str | None = None) -> dict[str, list[int]]:
    """Each problem's sightings in each step of the week ending now, oldest first. only: one signature."""
    start = now - WEEK
    rows = conn.execute(
        "SELECT signature, floor(extract(epoch FROM (at - %s)) / %s)::int, sum(count) "
        "FROM planner.health_sighting WHERE at >= %s AND at <= %s "
        "AND (%s::text IS NULL OR signature = %s) GROUP BY 1, 2",
        (start, STEP.total_seconds(), start, now, only, only),
    ).fetchall()
    points: dict[str, list[int]] = {}
    for signature, step, count in rows:
        line = points.setdefault(signature, [0] * STEPS)
        line[min(max(int(step), 0), STEPS - 1)] += int(count or 0)
    return points


def _rate(steps: list[int]) -> float:
    """A stretch of steps as sightings per day."""
    return sum(steps) * PER_DAY / len(steps) if steps else 0.0


def _day(rate: float) -> str:
    """A rate as the card says it, in words a person says: none, under 1 per day, 3 per day."""
    if rate == 0:
        return "none"
    if rate < 1:
        return "under 1 per day"
    return f"{display.number(rate, 0)} per day"


def of(points: list[int] | None, now: datetime, fixed_at: datetime | None) -> dict[str, Any]:
    """The card's graph and its one word: the steps, the step its fix deployed in (None when not this week), the
    word, its tone (attention, good or plain) and the rates it came from."""
    line = list(points or [0] * STEPS)
    at = None
    if fixed_at is not None and now - WEEK < fixed_at <= now:
        at = min(int((fixed_at - (now - WEEK)) / STEP), STEPS - 1)
    last = _rate(line[-PER_DAY:])
    if at:
        before, since = _rate(line[:at]), _rate(line[at:])
        if before > 0:
            if last > 0 and last >= before * BACK:
                return _said(line, at, "Back after the fix", "attention", f"{_day(before)} before, {_day(last)} now")
            return _said(line, at, "Falling since the fix", "good", f"{_day(before)} before, {_day(since)} since")
    # A problem first seen in the last day is new, whatever its rate: Steady read as if it had run all week.
    if last > 0 and not any(line[:-PER_DAY]):
        return _said(line, at, "New", "attention", "none before the last day")
    first = _rate(line[:PER_DAY])
    if last >= first * CHANGE and last - first > LEAST:
        return _said(line, at, "Rising", "attention", f"{_day(first)} a week ago, {_day(last)} now")
    if first >= last * CHANGE and first - last > LEAST:
        return _said(line, at, "Falling", "good", f"{_day(first)} a week ago, {_day(last)} now")
    if not any(line):
        return _said(line, at, "Quiet", "good", "none this week")
    if last == 0:
        return _said(line, at, "Quiet", "good", "none in the last day")
    week = _rate(line)
    return _said(line, at, "Steady", "plain", f"{'about ' if week >= 1 else ''}{_day(week)} all week")


def _said(line: list[int], at: int | None, word: str, tone: str, rates: str) -> dict[str, Any]:
    return {"points": line, "fix_at": at, "word": word, "tone": tone, "rates": rates}
