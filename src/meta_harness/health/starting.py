"""Automatic start: a sysadmin goal started on each filed high defect with no one pressing Fix it
(docs/specs/system-health.md, Automatic start).

With `auto_start` set to `high`, each pass of the sweep starts a goal for each filed high defect whose row offers
Fix it, the one filed longest ago first, while every limit holds:

- the open sysadmin goals, a goal waiting on its plan among them, number fewer than the task policy's
  `system_parallel` (fixing.start holds this for a sysadmin's Fix it too);
- fewer than `starts_per_day` goals started on their own in the last 24 hours;
- the month's System health spend leaves room under `monthly_budget` for one more goal's whole budget, the task
  policy's `max_goal_usd`, its overage included. The spend is, for each sysadmin goal, the larger of its harvested costs this calendar month (UTC) and
  what the planner last recorded it spent, less what was harvested before the month; the System line's other costs;
  what the open goals may still spend; and System health's own model calls (health/spend.py, and before that record
  began, the drafts' costs on `health_issue_filed`). While the cost harvest is failing or late, every start waits;
- the kill switch is off, and the scheduler is not draining.

These bind automatic starts alone: `monthly_budget` is a hard cap on what System health spends by itself, read
through over_monthly_budget, the one function an automatic start and a summary (health/summary.py) share, and a
sysadmin's Fix it is their own choice. A problem the health code logged or is about, one that came back after a fix,
one a sysadmin dismissed once, and one whose goal started on its own ended with no merged fix never starts on its
own (store.auto_hold). A start a limit holds leaves the problem filed, with the limit and what to do on its row
(`auto_held`), which the Health page shows and Needs you asks about as `start_health_goal` (actions.for_health).
Turning `auto_start` off starts nothing new and stops nothing running.

Each start runs fixing.start with the limits as its guard: read in the start's own transaction under the one lock
every start takes, with the problem's row locked, so two sweeps at once never start two goals on one problem or both
take the last place a limit leaves.
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, owners
from meta_harness.health import fixing, rules, spend, store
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
# How many harvest intervals the model costs may be behind before every start waits.
HARVESTS_LATE = 2
# What cannot be read now, by what, with the error last logged: each outage is logged once, when it begins.
_unread: dict[str, str] = {}


def _month_start(now: datetime) -> datetime:
    """The start of the calendar month, in UTC, that the costs' days are counted in."""
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _plural(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def _outage(what: str, err: BaseException | None) -> None:
    """Logs a read that failed once, when it starts failing, and forgets it once the read works again."""
    if err is None:
        _unread.pop(what, None)
        return
    if what not in _unread:
        log.warning(
            "system health could not read %s, so nothing starts on its own until it can: %s: %s", what,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip
    _unread[what] = str(err)


def ceiling() -> Decimal:
    """The most one sysadmin goal may spend: its budget, the task policy's max_goal_usd, and the overage a blocking
    goal may run past it."""
    from meta_harness.config import store as config_store
    from meta_harness.planner import budget

    return config_store.goal_spend_ceiling() * (1 + Decimal(budget.DEFAULT_OVERAGE_PERCENT) / 100)


def drafting_spend(events: Any, since: datetime, until: datetime | None) -> Decimal:
    """What the issue drafts filed from since to until cost, from their health_issue_filed events: the drafts filed
    before health/spend.py began its record. Nothing to read when until is no later than since.

    Raises:
        ValueError: An event's cost is not an amount, or there is no event service to read.
        Exception: What the event service's read raises.
    """
    if until is not None and until <= since:
        return Decimal(0)
    if events is None:
        raise ValueError("no event service is set up to read the drafts' costs from")
    total, position = Decimal(0), 0
    while True:
        page = events.read(position, READ_LIMIT, event_type="health_issue_filed", since=since.isoformat())
        found = page.get("events") or []
        for event in found:
            at = str(event.get("time_utc") or "")
            if until is not None and at and datetime.fromisoformat(at.replace("Z", "+00:00")) >= until:
                continue
            total += spend.amount((event.get("payload") or {}).get("usd_cost"))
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


def _started(conn: psycopg.Connection, now: datetime) -> int:
    row = conn.execute("SELECT count(*) FROM planner.health_auto_start WHERE started_at > %s", (now - DAY,)).fetchone()
    return int(row[0]) if row else 0


def harvest_holds(conn: psycopg.Connection, now: datetime) -> str | None:
    """Why the model costs cannot be trusted now: their last harvest failed or is late. None when they can."""
    from meta_harness.costs import api as costs_api
    from meta_harness.costs import model_source

    row = conn.execute(
        "SELECT harvested_at, error FROM costs.harvest WHERE source = %s", (model_source.SOURCE,)
    ).fetchone()
    late = timedelta(seconds=costs_api.harvest_seconds() * HARVESTS_LATE)
    if row is None:
        why = "the model costs were never harvested"
    elif row[1]:
        why = f"the last harvest of model costs failed: {row[1]}"
    elif now - row[0] > late:
        why = f"the model costs were last harvested at {row[0]:%Y-%m-%d %H:%M} UTC, over {HARVESTS_LATE} harvests ago"
    else:
        return None
    return f"{why}, so the month's spend is not known. It starts once the costs are harvested, or press Fix it"


def _spend(conn: psycopg.Connection, since: datetime) -> tuple[Decimal, Decimal]:
    """The sysadmin goals' and the System line's costs since a time, and what the open goals may still spend
    before their budgets stop them. Each goal open or changed this month counts the larger of its harvested costs
    this month and what the planner last recorded it spent less what was harvested before the month, so a harvest
    that lags behind the planner never hides spend."""
    from meta_harness.planner.store import OPEN_GOAL_STATUSES

    row = conn.execute(
        "WITH g AS (SELECT id, status, spent_usd, max_usd, budget_overage_percent FROM planner.goal "
        "WHERE audience = %(sysadmin)s AND (status = ANY(%(open)s) OR updated_at >= %(since)s)), "
        "c AS (SELECT goal_id, sum(usd) FILTER (WHERE day >= %(day)s) AS month, "
        "sum(usd) FILTER (WHERE day < %(day)s) AS before, sum(usd) AS life FROM costs.daily_cost "
        "WHERE goal_id IN (SELECT id FROM g) GROUP BY goal_id) "
        "SELECT COALESCE(sum(GREATEST(COALESCE(c.month, 0), g.spent_usd - COALESCE(c.before, 0))), 0), "
        "COALESCE(sum(CASE WHEN g.status = ANY(%(open)s) AND g.max_usd IS NOT NULL THEN GREATEST(g.max_usd * "
        "(1 + g.budget_overage_percent / 100.0) - GREATEST(g.spent_usd, COALESCE(c.life, 0)), 0) ELSE 0 END), 0) "
        "FROM g LEFT JOIN c ON c.goal_id = g.id",
        {"sysadmin": owners.SYSADMIN, "day": since.date(), "since": since, "open": list(OPEN_GOAL_STATUSES)},
    ).fetchone()
    other = conn.execute(
        "SELECT COALESCE(sum(usd), 0) FROM costs.daily_cost WHERE day >= %s AND lower(operator) = %s AND "
        "goal_id NOT IN (SELECT id FROM planner.goal WHERE audience = %s)",
        (since.date(), owners.SYSTEM, owners.SYSADMIN),
    ).fetchone()
    goals_spent = Decimal(str(row[0])) if row else Decimal(0)
    left = Decimal(str(row[1])) if row else Decimal(0)
    return goals_spent + Decimal(str(other[0] if other else 0)) + spend.since(conn, since), left


def month_spend(conn: psycopg.Connection, drafting: Decimal, now: datetime) -> tuple[Decimal, Decimal]:
    """What System health spent this calendar month (UTC), drafting included, and what its open goals may still
    spend: what `monthly_budget` is held against, by an automatic start and by a summary (health/summary.py).
    drafting: what the drafts filed this month before health/spend.py's record cost (month_drafting)."""
    spent, left = _spend(conn, _month_start(now))
    return spent + drafting, left


def over_monthly_budget(
    conn: psycopg.Connection, health: health_settings.Settings, drafting: Decimal, now: datetime, more: Decimal
) -> str | None:
    """Why spending `more` could take System health past its month's hard cap, `monthly_budget`; None when it fits.
    The one place the cap is read and held against the month's spend, by an automatic start and by a summary
    (health/summary.py), so the cap can move elsewhere with neither changing. drafting: what the drafts filed this
    month before health/spend.py's record cost."""
    spent, left = month_spend(conn, drafting, now)
    cap = health.monthly_budget
    if spent + left + more <= cap:
        return None
    return (
        f"System health spent ${spent:.2f} of its ${cap:.2f} monthly_budget this month and its open goals may spend "
        f"${left:.2f} more"
    )


def limit(conn: psycopg.Connection, health: health_settings.Settings, drafting: Decimal, now: datetime) -> str | None:
    """Which limit holds the next automatic start, besides system_parallel (fixing.start's), saying what to do; None
    when one may start. drafting: what the drafts filed this month before health/spend.py's record cost."""
    try:
        switch = switch_holds()
        _outage("the kill switch", None)
    except Exception as err:  # noqa: BLE001 - nothing starts while the switch cannot be read
        _outage("the kill switch", err)
        return f"the kill switch could not be read: {err}. It is read again at the next pass, or press Fix it"
    if switch:
        return switch
    started = _started(conn, now)
    if started >= health.starts_per_day:
        return (
            f"{started} {_plural(started, 'fix', 'fixes')} started on their own in the last 24 hours, the most "
            f"starts_per_day ({health.starts_per_day}) allows. It starts on its own once the 24 hours pass, or press "
            "Fix it"
        )
    if late := harvest_holds(conn, now):
        return late
    one = ceiling()
    if over := over_monthly_budget(conn, health, drafting, now, one):
        return (
            f"{over}, so another goal's ${one:.2f} could pass it. Raise monthly_budget under Configuration, System "
            "health, or press Fix it"
        )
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


def _still_filed(signature: str) -> bool:
    """Whether the problem is still filed with no goal on it: one that moved on since is no longer held."""
    with db.connect(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.health_problem WHERE signature = %s AND state = %s AND goal_id IS NULL",
            (signature, rules.FILED),
        ).fetchone()
    return row is not None


def month_drafting(events: Any, now: datetime) -> tuple[Decimal, str | None]:
    """What the drafts filed this month before health/spend.py's record cost, and why every start waits when that
    cannot be read."""
    since = _month_start(now)
    try:
        with db.connect(autocommit=True) as conn:
            began = spend.recorded_from(conn)
        found = drafting_spend(events, since, began)
    except Exception as err:  # noqa: BLE001 - nothing starts while the month's spend cannot be counted
        _outage("the drafts' costs", err)
        return Decimal(0), (
            f"System health's spend this month could not be read: {err}. It is read again at the next pass, or "
            "press Fix it"
        )
    _outage("the drafts' costs", None)
    return found, None


def run(events: Any, health: health_settings.Settings, now: datetime | None = None) -> list[str]:
    """Starts a sysadmin goal on each filed high defect the limits let start, and records on each other why it
    waits. Returns the goals started. With auto_start off, or System health unable to start anything, it starts
    nothing, holds nothing, and stops nothing running."""
    now = now or datetime.now(UTC)
    holds: dict[str, str] = {}
    started: list[str] = []
    try:
        if health.auto_start != HIGH or fixing.refusal(health) or fixing.slots_refusal():
            return started
        with db.connect(autocommit=True) as conn:
            candidates = _candidates(conn)
        if not candidates:
            return started
        drafting, unread = month_drafting(events, now)
        for problem in candidates:
            signature = str(problem["signature"])
            if why := store.auto_hold(problem) or unread:
                holds[signature] = why
                continue
            try:
                goal = fixing.start(
                    signature, events, fixing.AUTO_START, health, now,
                    guard=lambda conn: limit(conn, health, drafting, now),
                )  # fmt: skip
            except fixing.Held as err:
                holds[signature] = str(err)
                continue
            except store.NotFound:
                continue
            except store.Refused as err:
                # One that moved on since it was read is no longer this pass's to hold.
                if _still_filed(signature):
                    holds[signature] = str(err)
                continue
            except Exception as err:  # noqa: BLE001 - one problem's failure never ends the pass
                log.error(
                    "system health could not start a fix on problem %s on its own: %s: %s", signature,
                    type(err).__name__, err, extra={"problem": "defect"},
                )  # fmt: skip
                holds[signature] = (
                    "its fix could not start on its own. It is tried again at the next pass, or press Fix it; the "
                    "planner's log says why"
                )
                continue
            started.append(str(goal["id"]))
            log.info("system health started goal %s on problem %s on its own", goal["id"], signature)
        return started
    finally:
        _keep(holds, now)
