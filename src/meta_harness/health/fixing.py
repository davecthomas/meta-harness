"""Fix it: a sysadmin goal started on a filed problem's issue (docs/specs/system-health.md, Sysadmin goals).

A sysadmin presses Fix it on a filed problem's row, or on its `start_health_goal` need. `start` makes the sysadmin goal
for the problem's issue (health/goals.py) and moves the problem to fixing, with the goal on its row, in one
transaction that holds the row, so two presses never start two goals. Once that commits it records the goal's making
and `health_goal_started`, whose `by` is the sysadmin, or AUTO_START for a goal the sweep starts by itself.

The goal's budget is System health's `goal_budget`, in the mode `block`: a hard cap. The month's budget and the starts
a day limit only automatic start, which is the sweep's to check before it calls `start`.
"""

from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, owners
from meta_harness.health import filing, goals, rules, store
from meta_harness.health import settings as health_settings
from meta_harness.planner import store as planner_store

# The `by` of a goal System health started by itself, under its automatic start setting.
AUTO_START = "auto_start"


def refusal(health: health_settings.Settings) -> str | None:
    """Why no goal may be started with these settings, saying what to fix; None when one may. The same as filing's:
    with suggestions or System health off, nothing is filed or started."""
    why = filing.refusal(health)
    return why.replace("Muxxy files nothing", "Muxxy fixes nothing") if why else None


def _slots() -> str | None:
    """Why a sysadmin goal's tasks could not run now, from the task policy's slots kept for them; None when they
    can."""
    from meta_harness.config import store as config_store

    try:
        slots = config_store.system_parallel()
    except Exception as err:  # noqa: BLE001 - the scheduler cannot read it either, so nothing would run
        return f"the task policy could not be read: {err}. Fix it under Configuration, Task policy"
    if slots <= 0:
        return (
            "the task policy keeps no task slots for System health (system_parallel is 0), so its goal's tasks would "
            "never run. Set system_parallel above 0 under Configuration, Task policy"
        )
    return None


def _open_goal(conn: psycopg.Connection, signature: str) -> tuple[str, str] | None:
    """The open sysadmin goal made for this problem, as (id, status), or None."""
    row = conn.execute(
        "SELECT id, status FROM planner.goal WHERE source = ARRAY[%s, %s]::text[] AND audience = 'sysadmin' "
        "AND status = ANY(%s) ORDER BY created_at DESC LIMIT 1",
        (goals.SOURCE, signature, list(planner_store.OPEN_GOAL_STATUSES)),
    ).fetchone()
    return (str(row[0]), str(row[1])) if row else None


def _checked(conn: psycopg.Connection, problem: dict[str, Any]) -> str:
    """The issue a goal may be started on for the problem, as its ref.

    Raises:
        store.Refused: The problem is not one a goal starts on; the message says why and what to do.
    """
    if store.own(problem):
        raise store.Refused(
            "the health code itself logged this problem, and a fault there never starts a goal to fix itself. Fix "
            "its issue by hand, or start a goal on it from New goal"
        )
    if found := _open_goal(conn, problem["signature"]):
        raise store.Refused(f"goal {found[0]} is already fixing this problem ({found[1]}). Open that goal")
    if problem["state"] != rules.FILED:
        raise store.Refused(
            f"the problem is {problem['state']}, and a goal starts only on a filed one. Read the Health page again "
            "for its state"
        )
    ref = problem.get("issue_ref")
    if not ref:
        raise store.Refused("no issue is filed for this problem yet. Press File issue first")
    if problem.get("issue_missing_at"):
        raise store.Refused(f"{ref} is gone from the tracker. Press File issue to file the problem again")
    if problem.get("issue_closed_at"):
        raise store.Refused(f"{ref} is closed in the tracker. Reopen it there, then press Fix it again")
    return str(ref)


def start(
    signature: str,
    events: Any,
    by: str,
    health: health_settings.Settings | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Starts a sysadmin goal on a filed problem's issue, moves the problem to fixing with the goal on its row, and
    records the goal's making and health_goal_started. Returns the goal. by: the sysadmin who pressed Fix it, or
    AUTO_START.

    Raises:
        store.NotFound: No problem has that signature.
        store.Refused: Suggestions or System health are off, no task slot is kept for System health, or the problem
            is not one a goal starts on; the message says what to do.
    """
    now = now or datetime.now(UTC)
    health = health or health_settings.current()
    if why := refusal(health) or _slots():
        raise store.Refused(why)
    with db.connect(autocommit=True) as conn, conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            problem = cur.execute(
                "SELECT * FROM planner.health_problem WHERE signature = %s FOR UPDATE", (signature,)
            ).fetchone()
        if problem is None:
            raise store.NotFound(signature)
        ref = _checked(conn, problem)
        try:
            goal = goals.create(conn, signature, ref, health, events=None, start=True)
        except planner_store.GoalError as err:
            raise store.Refused(str(err)) from err
        conn.execute(
            "UPDATE planner.health_problem SET state = %s, goal_id = %s, goal_started_at = %s, goal_started_by = %s, "
            "updated_at = now() WHERE signature = %s",
            (rules.FIXING, goal["id"], now, by, signature),
        )
        held = [link["ref"] for link in planner_store.links(conn, goal["id"])]
    goals.announce(events, goal, held)
    events.emit(
        "health_goal_started",
        {"signature": signature, "goal_id": goal["id"], "ref": ref, "by": by},
        # The sysadmin who pressed Fix it, or the system for an automatic start.
        actor=owners.SYSTEM if by == AUTO_START else by,
        tags={"goal_id": goal["id"]},
    )
    return goal
