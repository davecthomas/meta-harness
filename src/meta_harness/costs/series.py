"""A time series of costs, as the Performance page draws it: buckets, one series per value, and the trend.

Nothing here reads anything: it picks the bucket a span is drawn in, turns each day's cost per value into buckets of
a day, a week or a month, or each hour's into hours, keeps the most expensive values as series and folds the rest
into "other", and fits a straight line through the buckets' totals, so every client draws the same trend. For the
Day view's line it also gives, at every hour, what the 24 hours up to its end cost (trailing): still a day's cost,
at 24 points a day. The Repos page's chart of merged pull requests and the sysadmin's chart of each user's activity
take their span and buckets from here too (span_of), so every chart of a figure per day follows one rule.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

BUCKETS = ("hour", "day", "week", "month")
HOUR = timedelta(hours=1)
# The most series a chart shows; the rest are one series, OTHER.
MAX_SERIES = 7
OTHER = "other"


def bucket_start(day: date, bucket: str) -> date:
    """The first day of the bucket a day falls in: itself, its Monday, or the first of its month. In hours, the
    start of the hour a time falls in."""
    if bucket == "hour" and isinstance(day, datetime):
        return day.replace(minute=0, second=0, microsecond=0)
    if bucket == "week":
        return day - timedelta(days=day.weekday())
    if bucket == "month":
        return day.replace(day=1)
    return day


# The longest span, in days, each bucket is picked for: a day up to 90 days and a week up to two years. A longer span
# is drawn a month at a time.
SPAN_BUCKETS = (("day", 90), ("week", 730))


def bucket_for(first: date, last: date) -> str:
    """The bucket a chart from first to last is drawn in: a day up to 90 days, a week up to two years and a month
    after that, so a long span still has few enough buckets to read."""
    days = (last - first).days + 1
    return next((bucket for bucket, most in SPAN_BUCKETS if days <= most), "month")


def buckets(first: date, last: date, bucket: str) -> list[date]:
    """Every bucket from first to last, with none left out: a bucket with no cost is a bar of zero."""
    found, day = [], bucket_start(first, bucket)
    while day <= last:
        found.append(day)
        if bucket == "month":
            day = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
        elif bucket == "hour":
            day += HOUR
        else:
            day += timedelta(days=7 if bucket == "week" else 1)
    return found


@dataclass(frozen=True)
class Span:
    """What a chart of a figure per day is drawn over: from its first day to its last, in buckets of one size."""

    first: date
    last: date
    bucket: str
    # The first day of every bucket, with none left out; none at all when there is nothing to draw.
    starts: list[date]

    def fold(self, by_day: Mapping[date, float]) -> list[float]:
        """Each bucket's sum of its days' values, from a value per day: a bucket with none is 0, and a day outside
        the span is left out. Whole numbers add up to whole numbers."""
        index = {start: n for n, start in enumerate(self.starts)}
        sums: list[float] = [0 for _ in self.starts]
        for day, value in by_day.items():
            n = index.get(bucket_start(day, self.bucket)) if self.first <= day <= self.last else None
            if n is not None:
                sums[n] += value
        return sums

    def served(self) -> dict[str, str | list[str]]:
        """The span as a chart's read serves it: the bucket, the first and last day, and each bucket's first day."""
        return {
            "bucket": self.bucket,
            "from": self.first.isoformat(),
            "to": self.last.isoformat(),
            "buckets": [start.isoformat() for start in self.starts],
        }


def span_of(days: Iterable[date], last: date) -> Span:
    """The span a chart of these days is drawn over: from the first of them to last, in the bucket that span is
    drawn in (bucket_for). A day after last is left out. With no day, the span is last alone, with no bucket to
    draw."""
    shown = [day for day in days if day <= last]
    first = min(shown, default=last)
    bucket = bucket_for(first, last)
    return Span(first, last, bucket, buckets(first, last, bucket) if shown else [])


def trend(totals: list[float]) -> dict | None:
    """The least-squares line through the buckets' totals: its slope per bucket and its two ends. None with
    fewer than two buckets, where a line says nothing."""
    n = len(totals)
    if n < 2:
        return None
    mean_x, mean_y = (n - 1) / 2, sum(totals) / n
    spread = sum((x - mean_x) ** 2 for x in range(n))
    slope = sum((x - mean_x) * (y - mean_y) for x, y in enumerate(totals)) / spread
    start = mean_y - slope * mean_x
    return {"slope": round(slope, 4), "start": round(start, 4), "end": round(start + slope * (n - 1), 4)}


def slope(points: list[tuple[int, float]]) -> float | None:
    """The least-squares slope through (bucket, amount) points, per bucket. None with fewer than two buckets."""
    if len({x for x, _ in points}) < 2:
        return None
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    spread = sum((x - mean_x) ** 2 for x, _ in points)
    return sum((x - mean_x) * (y - mean_y) for x, y in points) / spread


DAYS_IN = {"hour": 1 / 24, "day": 1, "week": 7, "month": 30}


def rates(
    totals: list[float], delivered: list[int], active: list[int], days: int, bucket: str
) -> dict[str, float | None]:
    """How fast each of the page's figures moves, per bucket, at the trend through the buckets' totals: a positive
    rate rises. As the range slides on by a bucket, its total moves by the trend's slope times its buckets, its
    daily average by that over its days, and the month at the trend by the slope times 30 over the bucket's days.
    The cost per delivered task moves at the slope through each bucket's cost per merged task, over the buckets
    with one. The cost per active user per day moves at the slope through each bucket's total over its user-days
    (active), over the buckets with any, and has no rate in hours. None where there is too little to fit a line."""
    found = trend(totals)
    per_task = slope([(n, total / count) for n, (total, count) in enumerate(zip(totals, delivered)) if count])
    per_user = (
        None
        if bucket == "hour"
        else slope([(n, total / users) for n, (total, users) in enumerate(zip(totals, active)) if users])
    )
    if found is None:
        return {
            "total": None,
            "daily_average": None,
            "projected_month": None,
            "per_delivered": None,
            "per_active_user": None,
        }
    moved = found["slope"] * len(totals)
    return {
        "total": round(moved, 4),
        "daily_average": round(moved / days, 4),
        "projected_month": round(found["slope"] * 30 / DAYS_IN[bucket], 4),
        "per_delivered": round(per_task, 4) if per_task is not None else None,
        "per_active_user": round(per_user, 4) if per_user is not None else None,
    }


def active_by_bucket(pairs: Iterable[tuple[date, str]], first: date, last: date, bucket: str) -> list[int]:
    """Each bucket's user-days, from (day, user) pairs: over the bucket's days, the users active each day added up.
    A user active on two days of a bucket counts twice."""
    index = {start: n for n, start in enumerate(buckets(first, last, bucket))}
    counts = [0] * len(index)
    for day, _ in set(pairs):
        found = index.get(bucket_start(day, bucket))
        if found is not None and first <= day <= last:
            counts[found] += 1
    return counts


def delivered_by_bucket(
    rows: list[tuple[date, str, Decimal]], merged: set[str], first: date, last: date, bucket: str
) -> list[int]:
    """Each bucket's tasks with costs in it whose pull request merged, from rows of (day, task, cost). A task whose
    work spans buckets counts in each, as the range counts every task with costs in it."""
    index = {start: n for n, start in enumerate(buckets(first, last, bucket))}
    seen: list[set[str]] = [set() for _ in index]
    for day, task_id, _ in rows:
        if task_id in merged:
            seen[index[bucket_start(day, bucket)]].add(task_id)
    return [len(tasks) for tasks in seen]


def build(rows: list[tuple[date, str, Decimal]], first: date, last: date, bucket: str) -> dict:
    """The series for the rows (day, value, cost): the buckets, a series per value most expensive first, each
    bucket's total, and the trend through the totals."""
    starts = buckets(first, last, bucket)
    index = {start: n for n, start in enumerate(starts)}
    by_key: dict[str, list[Decimal]] = {}
    for day, key, usd in rows:
        by_key.setdefault(key or "", [Decimal(0)] * len(starts))[index[bucket_start(day, bucket)]] += usd
    ranked = sorted(by_key.items(), key=lambda item: sum(item[1]), reverse=True)
    kept, rest = ranked[:MAX_SERIES], ranked[MAX_SERIES:]
    if rest:
        folded = [sum((values[n] for _, values in rest), Decimal(0)) for n in range(len(starts))]
        kept.append((OTHER, folded))
    totals = [float(sum((values[n] for _, values in ranked), Decimal(0))) for n in range(len(starts))]
    return {
        "buckets": [start.isoformat() for start in starts],
        "series": [
            {"key": key, "usd": [round(float(v), 4) for v in values], "total": round(float(sum(values)), 4)}
            for key, values in kept
        ],
        "totals": [round(t, 4) for t in totals],
        "trend": trend(totals),
    }


def trailing(rows: list[tuple[datetime, str, Decimal]], first: datetime, last: datetime, kept: list[str]) -> dict:
    """At every hour from first to last, what each series cost in the 24 hours up to the hour's end, and their
    total, from rows of (hour, value, cost) that start 23 hours before first. kept: the series' keys, as build gave
    them; a value it folded counts under "other"."""
    hours = [first + HOUR * n for n in range(int((last - first) / HOUR) + 1)]
    shown = set(kept)
    by_hour: dict[str, dict[datetime, Decimal]] = {key: {} for key in kept}
    for hour, key, usd in rows:
        key = key or ""
        key = key if key in shown else OTHER
        if key in by_hour:
            by_hour[key][hour] = by_hour[key].get(hour, Decimal(0)) + usd
    series = []
    for key in kept:
        spent = by_hour[key]
        # The 24 hours before first; each step adds its hour and drops the one a day before it.
        window = sum((spent.get(first - HOUR * back, Decimal(0)) for back in range(1, 25)), Decimal(0))
        found = []
        for hour in hours:
            window += spent.get(hour, Decimal(0)) - spent.get(hour - HOUR * 24, Decimal(0))
            found.append(round(float(window), 4))
        series.append({"key": key, "usd": found})
    totals = [round(sum(s["usd"][n] for s in series), 4) for n in range(len(hours))]
    return {"hours": [hour.isoformat() for hour in hours], "series": series, "totals": totals}
