"""Fix it: a sysadmin goal started on a filed problem's issue (docs/technical-design.md, Sysadmin goals).

A sysadmin presses Fix it on a filed problem's row, or on its `start_health_goal` need. `start` makes the sysadmin goal
for the problem's issue (health/goals.py) and moves the problem to fixing, with the goal on its row, in one
transaction that holds the row, so two presses never start two goals. Once that commits it records the goal's making
and `health_goal_started`, whose `by` is the sysadmin, or AUTO_START for a goal the sweep starts by itself.

The goal's budget is the task policy's `max_goal_usd`, in the mode `block`: a hard cap. Every start holds one lock while
it counts the open sysadmin goals, so they never number more than `system_parallel`. The month's budget, a hard cap
too, and the starts a day bind automatic starts alone (health/starting.py): Fix it is the sysadmin's own choice.
"""

import logging
from datetime import UTC, datetime
from typing import Any, Callable

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, goal_repos, outside, owners
from meta_harness.health import filing, goals, rules, store, verifying
from meta_harness.health import settings as health_settings
from meta_harness.planner import store as planner_store

log = logging.getLogger("meta_harness.health")

# The `by` of a goal System health started by itself, under its automatic start setting.
AUTO_START = "auto_start"
# The lock every start holds while it counts the open sysadmin goals, reads its limits and starts its goal.
START_LOCK = "health_goal_start"


class Held(store.Refused):
    """An automatic start a limit held: the message names the limit and what to do."""


def refusal(health: health_settings.Settings) -> str | None:
    """Why no goal may be started with these settings, saying what to fix; None when one may. The same as filing's:
    with suggestions or System health off, nothing is filed or started."""
    why = filing.refusal(health)
    return why.replace("Muxxy files nothing", "Muxxy fixes nothing") if why else None


def slots_refusal() -> str | None:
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


def open_goals(conn: psycopg.Connection) -> int:
    """How many sysadmin goals are open, one waiting on its plan among them."""
    row = conn.execute(
        "SELECT count(*) FROM planner.goal WHERE audience = %s AND status = ANY(%s)",
        (owners.SYSADMIN, list(planner_store.OPEN_GOAL_STATUSES)),
    ).fetchone()
    return int(row[0]) if row else 0


def parallel_full(conn: psycopg.Connection) -> tuple[int, int] | None:
    """The open sysadmin goals and the task policy's system_parallel when no other may open; None when one may."""
    from meta_harness.config import store as config_store

    slots = config_store.system_parallel()
    running = open_goals(conn)
    return (running, slots) if running >= slots else None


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
    if store.pattern(problem):
        raise store.Refused(store.PATTERN)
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
    if problem["kind"] != rules.DEFECT:
        raise store.Refused(store.not_a_defect(problem["kind"], "a goal starts"))
    ref = problem.get("issue_ref")
    if not ref:
        raise store.Refused("no issue is filed for this problem yet. Press File issue first")
    if problem.get("issue_missing_at"):
        raise store.Refused(f"{ref} is gone from the tracker. Press File issue to file the problem again")
    if problem.get("issue_closed_at"):
        raise store.Refused(f"{ref} is closed in the tracker. Reopen it there, then press Fix it again")
    _release(conn, str(ref))
    return str(ref)


def _release(conn: psycopg.Connection, ref: str) -> None:
    """Lets go of the issue when a sysadmin goal that ended still holds it, so the new goal takes it.

    Raises:
        store.Refused: An open goal, or a user's goal, holds the issue; the message names it and what to do.
    """
    row = conn.execute(
        "SELECT l.goal_id, g.status, g.audience FROM planner.issue_link l JOIN planner.goal g ON g.id = l.goal_id "
        "WHERE l.ref = %s AND NOT l.dropped",
        (ref,),
    ).fetchone()
    if row is None:
        return
    goal_id, status, audience = str(row[0]), str(row[1]), row[2]
    if audience == owners.SYSADMIN and status not in planner_store.OPEN_GOAL_STATUSES:
        planner_store.drop_ref(conn, goal_id, ref)
        return
    raise store.Refused(
        f"{ref} belongs to goal {goal_id}, which is {status}. Open that goal and remove the issue from it, then press "
        "Fix it again"
    )


def plan_refused(goal_id: str, reason: str) -> bool:
    """Keeps why the planner refused a goal's plan on the problem the goal fixes (`fix_error`), before the planner
    cancels the goal. close_out then moves the problem back to filed, and the Health page shows the reason beside
    Fix it. Returns whether a fixing problem holds the goal."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE planner.health_problem SET fix_error = %s, updated_at = now() WHERE goal_id = %s AND state = %s "
            "RETURNING signature",
            (reason, goal_id, rules.FIXING),
        ).fetchone()
    return row is not None


def close_out(now: datetime | None = None, events: Any = None) -> list[str]:
    """Moves each fixing problem whose sysadmin goal ended on. A goal met with a merged pull request moves it to fix
    merged, with the merge on the row (health/verifying.py), which needs the goal's events: without them, or when
    they cannot be read, a met goal's problem waits for the next pass. Any other end (met with nothing merged,
    canceled, or gone) moves it back to filed, keeping that goal, its status and when on the row, so the Health page
    says what happened and Fix it may start another. A goal that started on its own and ended so marks the problem
    (auto_failed_at): it never starts on its own again. Returns the problems moved. The sweep calls it at each pass."""
    now = now or datetime.now(UTC)
    moved = verifying.reopened(events)
    with db.session(autocommit=True) as conn:
        ended = conn.execute(
            "SELECT h.signature, h.goal_id, g.status, g.repos FROM planner.health_problem h "
            "LEFT JOIN planner.goal g ON g.id = h.goal_id WHERE h.state = %s "
            "AND (g.id IS NULL OR NOT g.status = ANY(%s)) ORDER BY h.signature",
            (rules.FIXING, list(planner_store.OPEN_GOAL_STATUSES)),
        ).fetchall()
    for signature, goal_id, status, repos in ended:
        signature, goal_id = str(signature), str(goal_id or "")
        if status == "met":
            if events is None:
                continue
            try:
                # The merge in the repo the goal fixes: its first, the System health setting's.
                merge = verifying.merge_of(events, goal_id, goal_repos.item_repo(repos or []))
            except Exception as err:  # noqa: BLE001 - the next pass reads the goal's merges again
                # The event service's reads retry, and one still failing is its outage, named for the outage
                # rules (outside.py), which no issue on the tracker could fix.
                log.warning(
                    "system health could not read the merges of goal %s, which met problem %s: %s. It reads them at "
                    "the next pass", goal_id, signature, outside.mark(str(err), "event_service"),
                    extra={"problem": "outside"},
                )  # fmt: skip
                continue
            if merge is not None:
                with db.session(autocommit=True) as conn:
                    went = verifying.merged(conn, signature, goal_id, merge, now)
                if went:
                    moved.append(signature)
                    verifying.record(
                        events,
                        signature,
                        rules.FIX_MERGED,
                        rules.FIXING,
                        f"{merge.pr_url or merge.sha} merged",
                        goal_id,
                    )
                continue
        with db.session(autocommit=True) as conn:
            went = conn.execute(
                "UPDATE planner.health_problem SET state = %s, goal_ended_id = goal_id, goal_ended_status = %s, "
                "goal_ended_at = %s, goal_id = NULL, auto_failed_at = CASE WHEN goal_started_by = %s "
                "THEN COALESCE(auto_failed_at, %s) ELSE auto_failed_at END, updated_at = now() WHERE signature = %s "
                "AND state = %s AND goal_id IS NOT DISTINCT FROM %s RETURNING signature",
                (rules.FILED, status or "gone", now, AUTO_START, now, signature, rules.FIXING, goal_id or None),
            ).fetchone()
        if went:
            moved.append(signature)
            verifying.record(
                events, signature, rules.FILED, rules.FIXING, f"its goal ended {status or 'gone'} with no merged fix",
                goal_id or None,
            )  # fmt: skip
    return moved


def start(
    signature: str,
    events: Any,
    by: str,
    health: health_settings.Settings | None = None,
    now: datetime | None = None,
    guard: Callable[[psycopg.Connection], str | None] | None = None,
) -> dict[str, Any]:
    """Starts a sysadmin goal on a filed problem's issue, moves the problem to fixing with the goal on its row, and
    records the goal's making and health_goal_started. Returns the goal. by: the sysadmin who pressed Fix it, or
    AUTO_START.

    Every start, a sysadmin's or an automatic one, holds one lock while it counts the open sysadmin goals, so they
    never number more than the task policy's system_parallel. guard: the automatic start's other limits
    (health/starting.py), read under the same lock, so two sweeps never both pass a limit only one start fits; it
    returns why the start is held, or None. The month's budget and the starts a day bind automatic starts alone:
    Fix it is the sysadmin's own choice to spend, within the goal's own hard-capped budget.

    Raises:
        store.NotFound: No problem has that signature.
        store.Refused: Suggestions or System health are off, no task slot is kept for System health, as many
            sysadmin goals are open as system_parallel allows, or the problem is not one a goal starts on; the
            message says what to do. Held, a Refused, when an automatic start's limit held it.
    """
    now = now or datetime.now(UTC)
    health = health or health_settings.current()
    if why := refusal(health) or slots_refusal():
        raise store.Refused(why)
    # A goal that ended since the last sweep no longer holds the problem at fixing.
    close_out(now, events)
    with db.session(autocommit=True) as conn, conn.transaction():
        # One start at a time: each counts the open goals, and reads the limits, after the one before it committed.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (START_LOCK,))
        with conn.cursor(row_factory=dict_row) as cur:
            problem = cur.execute(
                "SELECT * FROM planner.health_problem WHERE signature = %s FOR UPDATE", (signature,)
            ).fetchone()
        if problem is None:
            raise store.NotFound(signature)
        ref = _checked(conn, problem)
        if full := parallel_full(conn):
            running, slots = full
            many = "goal is" if running == 1 else "goals are"
            if guard is not None:
                raise Held(
                    f"{running} System health {many} open, the most system_parallel ({slots}) allows. It starts on "
                    "its own when one ends"
                )
            raise store.Refused(
                f"{running} System health {many} open, the most system_parallel ({slots}) allows. Wait for one to "
                "end, or raise system_parallel under Configuration, Task policy"
            )
        if guard is not None and (held := guard(conn)):
            raise Held(held)
        try:
            goal = goals.create(conn, signature, ref, health, events=None, start=True)
        except planner_store.GoalError as err:
            raise store.Refused(str(err)) from err
        conn.execute(
            # A new goal forgets the last fix's merge, deploy and return; how many times it came back is kept, so
            # it never starts on its own.
            "UPDATE planner.health_problem SET state = %s, goal_id = %s, goal_started_at = %s, goal_started_by = %s, "
            f"{verifying.FORGET_FIX}, updated_at = now() WHERE signature = %s",
            (rules.FIXING, goal["id"], now, by, signature),
        )
        if by == AUTO_START:
            # The record of each goal that started on its own.
            conn.execute(
                "INSERT INTO planner.health_auto_start (goal_id, signature, started_at) VALUES (%s, %s, %s)",
                (goal["id"], signature, now),
            )
        held = [link["ref"] for link in planner_store.links(conn, goal["id"])]
    if events is None:
        return goal
    # The goal is made and kept: a record that fails is logged, and the start still stands.
    try:
        goals.announce(events, goal, held)
    except Exception as err:  # noqa: BLE001 - the goal stands without its goal_created record
        log.error(
            "goal %s, started for problem %s, was not recorded as made: %s: %s", goal["id"], signature,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip
    try:
        events.emit(
            "health_goal_started",
            {"signature": signature, "goal_id": goal["id"], "ref": ref, "by": by},
            # The sysadmin who pressed Fix it, or the system for an automatic start.
            actor=owners.SYSTEM if by == AUTO_START else by,
            tags={"goal_id": goal["id"]},
        )
    except Exception as err:  # noqa: BLE001 - the goal stands; the Inbox misses this one start
        log.error(
            "goal %s, started for problem %s, was not recorded as started: %s: %s", goal["id"], signature,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip
    return goal
