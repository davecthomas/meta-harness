"""Automatic start: a sysadmin goal started on each filed high defect with no one pressing Fix it
(docs/specs/system-health.md, Automatic start).

With `auto_start` set to `high`, each pass of the sweep starts a goal for each filed high defect whose row offers
Fix it, the one filed longest ago first, while every limit holds:

- the open sysadmin goals, a goal waiting on its plan among them, number fewer than the task policy's
  `system_parallel`;
- fewer than `starts_per_day` goals started on their own in the last 24 hours;
- the month's System health spend leaves room under `monthly_budget` for one more goal's whole budget. The spend is
  the sysadmin goals' costs this calendar month (UTC), what their open goals may still spend, and the issue drafts'
  costs on `health_issue_filed`. A goal may run past its budget by its overage, so its whole budget counts that too.
  `monthly_budget` is a hard cap: a start that could pass it waits;
- the kill switch is off, and the scheduler is not draining.

A problem that came back after a fix, or that a sysadmin dismissed once, never starts on its own, and nor does one
the health code itself logged (its row offers no Fix it). A start a limit holds leaves the problem filed, with the
limit and what to do on its row (`auto_held`), which the Health page shows and Needs you asks about as
`start_health_goal` (actions.for_health). Turning `auto_start` off starts nothing new and stops nothing running.

Each start runs fixing.start with the limits as its guard: read in the start's own transaction under one lock every
automatic start takes, with the problem's row locked, so two sweeps at once never start two goals on one problem or
both take the last place a limit leaves.
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, owners
from meta_harness.health import fixing, rules, store
from meta_harness.health import settings as health_settings

log = logging.getLogger("meta_harness.health")

# The window starts_per_day counts automatic starts in.
DAY = timedelta(hours=24)
# How long an automatic start is kept to be counted: longer than DAY, so a late pass still counts it.
KEEP = timedelta(days=7)
# How many health_issue_filed events one read takes.
READ_LIMIT = 500
# What auto_start turns on.
HIGH = "high"


def _month_start(now: datetime) -> datetime:
    """The start of the calendar month, in UTC, that the costs' days are counted in."""
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _plural(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def ceiling(health: health_settings.Settings) -> Decimal:
    """The most one sysadmin goal may spend: its budget and the overage a blocking goal may run past it."""
    from meta_harness.planner import budget

    return health.goal_budget * (1 + Decimal(budget.DEFAULT_OVERAGE_PERCENT) / 100)


def drafting_spend(events: Any, since: datetime) -> Decimal:
    """What the issue drafts filed since a time cost, from their health_issue_filed events.

    Raises:
        ValueError: An event's cost is not an amount, or there is no event service to read.
        Exception: What the event service's read raises.
    """
    if events is None:
        raise ValueError("no event service is set up to read the drafts' costs from")
    total, position = Decimal(0), 0
    while True:
        page = events.read(position, READ_LIMIT, event_type="health_issue_filed", since=since.isoformat())
        found = page.get("events") or []
        for event in found:
            raw = str((event.get("payload") or {}).get("usd_cost") or "0")
            try:
                total += Decimal(raw)
            except InvalidOperation as err:
                raise ValueError(f"event {event.get('position')} gives its draft's cost as {raw!r}") from err
        if len(found) < READ_LIMIT:
            return total
        position = int(page.get("next_position") or found[-1]["position"])


def switch_holds() -> str | None:
    """Why the kill switch keeps every automatic start back, or None when it is off.

    Raises:
        Exception: What the switch's read raises.
    """
    from meta_harness.scheduler.admission import kill_switch_state

    engaged, draining = kill_switch_state()
    if engaged:
        return "the kill switch is on, so nothing starts on its own. It starts once the kill switch is off"
    if draining:
        return "the scheduler is draining, so nothing starts on its own. It starts once the drain ends"
    return None


def _open_goals(conn: psycopg.Connection) -> int:
    from meta_harness.planner.store import OPEN_GOAL_STATUSES

    row = conn.execute(
        "SELECT count(*) FROM planner.goal WHERE audience = %s AND status = ANY(%s)",
        (owners.SYSADMIN, list(OPEN_GOAL_STATUSES)),
    ).fetchone()
    return int(row[0]) if row else 0


def _started(conn: psycopg.Connection, now: datetime) -> int:
    row = conn.execute("SELECT count(*) FROM planner.health_auto_start WHERE started_at > %s", (now - DAY,)).fetchone()
    return int(row[0]) if row else 0


def _spend(conn: psycopg.Connection, since: datetime) -> tuple[Decimal, Decimal]:
    """The sysadmin goals' costs since a time, and what their open goals may still spend before their budgets stop
    them."""
    from meta_harness.planner.store import OPEN_GOAL_STATUSES

    spent = conn.execute(
        "SELECT COALESCE(sum(usd), 0) FROM costs.daily_cost WHERE day >= %s AND (lower(operator) = %s OR goal_id IN "
        "(SELECT id FROM planner.goal WHERE audience = %s))",
        (since.date(), owners.SYSTEM, owners.SYSADMIN),
    ).fetchone()
    left = conn.execute(
        "SELECT COALESCE(sum(GREATEST(max_usd * (1 + budget_overage_percent / 100.0) - spent_usd, 0)), 0) "
        "FROM planner.goal WHERE audience = %s AND status = ANY(%s) AND max_usd IS NOT NULL",
        (owners.SYSADMIN, list(OPEN_GOAL_STATUSES)),
    ).fetchone()
    return Decimal(str(spent[0] if spent else 0)), Decimal(str(left[0] if left else 0))


def limit(conn: psycopg.Connection, health: health_settings.Settings, drafting: Decimal, now: datetime) -> str | None:
    """Which limit holds the next automatic start, saying what to do; None when one may start. drafting: what the
    month's issue drafts cost."""
    from meta_harness.config import store as config_store

    slots = config_store.system_parallel()
    running = _open_goals(conn)
    if running >= slots:
        return (
            f"{running} System health {_plural(running, 'goal is', 'goals are')} open, the most system_parallel "
            f"({slots}) allows. It starts on its own when one ends, or press Fix it"
        )
    started = _started(conn, now)
    if started >= health.starts_per_day:
        return (
            f"{started} {_plural(started, 'fix', 'fixes')} started on their own in the last 24 hours, the most "
            f"starts_per_day ({health.starts_per_day}) allows. It starts on its own once the 24 hours pass, or press "
            "Fix it"
        )
    spent, left = _spend(conn, _month_start(now))
    spent += drafting
    one = ceiling(health)
    if spent + left + one > health.monthly_budget:
        return (
            f"System health spent ${spent:.2f} of its ${health.monthly_budget:.2f} monthly_budget this month and its "
            f"open goals may spend ${left:.2f} more, so another goal's ${one:.2f} could pass it. Raise monthly_budget "
            "under Configuration, System health, or press Fix it"
        )
    return None


def own_hold(problem: dict[str, Any]) -> str | None:
    """Why this problem never starts on its own, whatever the limits; None when it may."""
    if int(problem.get("regressed_count") or 0) > 0:
        return "it came back after a fix was deployed, so a sysadmin decides on the next fix. Press Fix it"
    if problem.get("first_dismissed_at") is not None:
        return "a sysadmin dismissed it before, so a sysadmin decides on its fix. Press Fix it"
    return None


def _candidates(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """The filed high defects whose row offers Fix it, the one filed longest ago first."""
    with conn.cursor(row_factory=dict_row) as cur:
        found = cur.execute(
            "SELECT * FROM planner.health_problem WHERE state = %s AND kind = %s AND priority = %s "
            "ORDER BY filed_at ASC NULLS LAST, signature",
            (rules.FILED, rules.DEFECT, rules.HIGH),
        ).fetchall()
    store.held(conn, found)
    return [p for p in found if "fix_it" in store.buttons(p)]


def _keep(holds: dict[str, str], now: datetime) -> None:
    """Records why each problem was held this pass, and that no other was."""
    with db.connect(autocommit=True) as conn, conn.transaction():
        conn.execute(
            "UPDATE planner.health_problem SET auto_held = NULL WHERE auto_held IS NOT NULL "
            "AND NOT signature = ANY(%s)",
            (list(holds),),
        )
        for signature, why in holds.items():
            conn.execute("UPDATE planner.health_problem SET auto_held = %s WHERE signature = %s", (why, signature))
        conn.execute("DELETE FROM planner.health_auto_start WHERE started_at < %s", (now - KEEP,))


def run(events: Any, health: health_settings.Settings, now: datetime | None = None) -> list[str]:
    """Starts a sysadmin goal on each filed high defect the limits let start, and records on each other why it
    waits. Returns the goals started. With auto_start off, or System health unable to start anything, it starts
    nothing, holds nothing, and stops nothing running."""
    now = now or datetime.now(UTC)
    if health.auto_start != HIGH or fixing.refusal(health) or fixing.slots_refusal():
        _keep({}, now)
        return []
    with db.connect(autocommit=True) as conn:
        candidates = _candidates(conn)
    holds: dict[str, str] = {}
    started: list[str] = []
    if not candidates:
        _keep(holds, now)
        return started
    held: str | None
    try:
        held = switch_holds()
    except Exception as err:  # noqa: BLE001 - nothing starts while the switch cannot be read
        held = f"the kill switch could not be read: {err}. It is read again at the next pass, or press Fix it"
    drafting = Decimal(0)
    if held is None:
        try:
            drafting = drafting_spend(events, _month_start(now))
        except Exception as err:  # noqa: BLE001 - nothing starts while the month's spend cannot be counted
            held = (
                f"System health's spend this month could not be read: {err}. It is read again at the next pass, or "
                "press Fix it"
            )
    for problem in candidates:
        signature = str(problem["signature"])
        if why := own_hold(problem) or held:
            holds[signature] = why
            continue
        try:
            goal = fixing.start(
                signature, events, fixing.AUTO_START, health, now, guard=lambda conn: limit(conn, health, drafting, now)
            )
        except fixing.Held as err:
            # The limits only tighten as goals start: each problem after this one waits for the same reason.
            held = holds[signature] = str(err)
            continue
        except store.NotFound:
            continue
        except store.Refused as err:
            holds[signature] = str(err)
            continue
        started.append(str(goal["id"]))
        log.info("system health started goal %s on problem %s on its own", goal["id"], signature)
    _keep(holds, now)
    return started
