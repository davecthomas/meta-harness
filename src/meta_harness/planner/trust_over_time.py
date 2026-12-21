"""Each Muxxy dev's trust score over time, for the sysadmin's User activity tab (user_activity.py).

Worked out from the trust record alone (trust.py), with no storage of its own: the share after the last entry of each
bucket, by the trust numbers in effect now. A dev has a value from the day they have a score, and one with no score
has none at all. GET /v1/sysadmin/users/activity serves it, which only a sysadmin reaches.
"""

from datetime import date, timedelta, tzinfo
from typing import Any

import psycopg

from meta_harness import db
from meta_harness.config import trust as settings
from meta_harness.planner import trust


def _ends(starts: list[date], last: date) -> list[date]:
    """The last day of each bucket, from every bucket's first day and the span's last."""
    return [*(start - timedelta(days=1) for start in starts[1:]), last] if starts else []


def for_activity(conn: psycopg.Connection, answer: dict[str, Any], zone: tzinfo) -> dict[str, Any]:
    """`served`, over the span another User activity figure is served over (costs/series.py Span.served)."""
    starts = [date.fromisoformat(day) for day in answer["buckets"]]
    return served(conn, starts, date.fromisoformat(answer["to"]), zone)


def served(conn: psycopg.Connection, starts: list[date], last: date, zone: tzinfo) -> dict[str, Any]:
    """The trust scores over the buckets of a span: the bar, how many Muxxy devs are trusted now, and for each dev with
    a score their share per bucket in whole percent, None in a bucket before they had one.

    starts: every bucket's first day; last: the span's last day; zone: the viewer's, whose days the buckets are.

    Raises:
        settings.BadNumbers: The trust numbers cannot be used.
    """
    numbers = settings.numbers()
    with db.step_as(conn, trust.READS):
        devs = [
            str(row[0]).lower()
            for row in conn.execute(
                "SELECT email FROM planner.console_user WHERE muxxy_dev AND role = 'user' AND status <> 'deprovisioned' "
                "ORDER BY email"
            ).fetchall()
        ]
    lines, trusted = [], 0
    for dev in devs:
        steps = [
            (at.astimezone(zone).date(), score) for at, score in trust.over_time(trust.entries(conn, dev), numbers)
        ]
        now = steps[-1][1] if steps else trust.Score(trust.NEW)
        trusted += now.level == trust.TRUSTED
        shares = []
        for end in _ends(starts, last):
            so_far = [score.share for day, score in steps if day <= end]
            shares.append(so_far[-1] if so_far else None)
        if any(share is not None for share in shares):
            lines.append({"user": dev, "level": now.level, "shares": shares})
    return {"bar": numbers.trusted_percent, "trusted": trusted, "devs": lines}
