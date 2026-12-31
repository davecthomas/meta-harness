"""What the sysadmin sees of every user: who they are and how much they use, and none of their work's content.

    GET /v1/sysadmin/users            each user with their sign-in, goals, tasks, spend, keys and GitHub
                                      connection, the sysadmin goals' own line (System), and how full the
                                      deployment's sandboxes are. Anyone but a sysadmin gets their own row
    GET /v1/sysadmin/users/activity   each user's and System's use over time: each figure per bucket, from the
                                      first record to today (user_activity.py), or the Overview's rolling
                                      summary with window=24h (active_users.py)

The sysadmin console is for the person who runs the deployment (docs/technical-design.md, "Users"). The access table
says who reaches each path, at the edge and here (access_levels.py). A user's goals and tasks are counted here and
never listed: their statements, plans and events stay the user's own.

Whose a goal's work is, is decided once (WHOSE), and every count here reads it: a user's line, System's line and
the counts over time, so a goal, its tasks and its costs count for the same one everywhere.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI
from psycopg.rows import dict_row

from meta_harness.work import Work
from meta_harness import access_levels, db, inbound, kept, owners, shown, spend, spoken
from meta_harness.config import store as config_store
from meta_harness.costs import store as cost_store
from meta_harness.events import pages
from meta_harness.planner import active_users, activity, goal_types, store, trust_over_time, user_activity
from meta_harness.planner.progress import EventReader
from meta_harness.scheduler import slots
from meta_harness.tasks import rows as task_rows

# A task in the Running stage, as the Board and the Tasks page count it (shown.py).
RUNNING = shown.stage_sql([shown.RUNNING], "task")

# Whose a goal's work counts as, on the goal row `goal`: `system` for a sysadmin goal, Muxxy's own work on its
# problems, which counts toward no user (owners.SYSTEM, a name no person may have, and owners.SYSADMIN); else its
# owner, or its creator where it names none (owners.owner_of), in lower case as console users are kept.
WHOSE = "CASE WHEN goal.audience = 'sysadmin' THEN 'system' ELSE lower(COALESCE(goal.owner, goal.created_by)) END"
# What each one's work cost each day: the costs' operator, which names the user whose work it was or `system`.
SPEND = (
    f"SELECT lower(operator) AS who, day, sum(usd) AS usd FROM ({cost_store.DAILY_COSTS_TO_JOIN}) cost "
    "WHERE operator <> '' GROUP BY 1, 2"
)

# Each one's goals and open goals, tasks and running tasks, and spend, by whose they are: what a user's line and
# System's both count, joined on `email`.
GOALS_BY = """
SELECT WHOSE AS email, count(*) AS goals, count(*) FILTER (WHERE goal.status = ANY(%(open)s)) AS open_goals
FROM planner.goal goal GROUP BY 1
""".replace("WHOSE", WHOSE)
TASKS_BY = f"""
SELECT WHOSE AS email, count(*) AS tasks, count(*) FILTER (WHERE RUNNING_STAGE) AS running
FROM ({task_rows.TASKS_TO_JOIN}) task JOIN planner.goal goal ON goal.id = task.goal_id GROUP BY 1
""".replace("WHOSE", WHOSE).replace("RUNNING_STAGE", RUNNING)
SPENT_BY = f"SELECT who AS email, sum(usd) AS usd FROM ({SPEND}) spend GROUP BY 1"


def _counted(sql: str, email: str) -> str:
    """A query with each one's counts joined on the email it names, in place of COUNTS."""
    joins = (
        f"LEFT JOIN ({GOALS_BY}) g ON g.email = {email} LEFT JOIN ({TASKS_BY}) t ON t.email = {email} "
        f"LEFT JOIN ({SPENT_BY}) c ON c.email = {email}"
    )
    return sql.replace("COUNTS", joins)


STATS = _counted(
    """
SELECT u.email,
       CASE WHEN u.role = 'user' AND u.muxxy_dev THEN 'muxxy_dev' ELSE u.role END AS role,
       u.status,
       u.invited_at,
       u.last_sign_in_at,
       COALESCE(g.goals, 0) AS goals,
       COALESCE(g.open_goals, 0) AS open_goals,
       COALESCE(t.tasks, 0) AS tasks,
       COALESCE(t.running, 0) AS running_tasks,
       COALESCE(c.usd, 0) AS spent_usd,
       COALESCE(k.providers, '{}') AS key_providers,
       gh.login AS github_login
FROM planner.console_user u
COUNTS
LEFT JOIN (
    SELECT email, array_agg(provider ORDER BY provider) AS providers FROM planner.user_key GROUP BY 1
) k ON k.email = u.email
LEFT JOIN planner.github_connection gh ON lower(gh.identity) = u.email
ORDER BY u.status = 'deprovisioned', COALESCE(c.usd, 0) DESC, u.email
""",
    "u.email",
)


def users(conn: Any) -> list[dict[str, Any]]:
    """Each console user with what they have used, most spend first, deprovisioned users last."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(STATS, {"open": list(store.OPEN_GOAL_STATUSES)})
        rows = cur.fetchall()
    return [
        {
            "email": row["email"],
            "role": row["role"],
            "status": row["status"],
            "invited_at": row["invited_at"].isoformat() if row["invited_at"] else None,
            "last_sign_in_at": row["last_sign_in_at"].isoformat() if row["last_sign_in_at"] else None,
            "goals": int(row["goals"]),
            "open_goals": int(row["open_goals"]),
            "tasks": int(row["tasks"]),
            "running_tasks": int(row["running_tasks"]),
            "spent_usd": f"{row['spent_usd']:.2f}",
            "key_providers": list(row["key_providers"] or []),
            "github_login": row["github_login"],
        }
        for row in rows
    ]


# The sysadmin goals' line: Muxxy's own work on its problems, which counts toward no user (owners.py), counted as
# each user's is, for the one named `system`.
SYSTEM_STATS = _counted(
    """
SELECT COALESCE(g.goals, 0) AS goals,
       COALESCE(g.open_goals, 0) AS open_goals,
       COALESCE(t.tasks, 0) AS tasks,
       COALESCE(t.running, 0) AS running_tasks,
       COALESCE(c.usd, 0) AS spent_usd
FROM (SELECT %(system)s::text AS email) s
COUNTS
""",
    "s.email",
)


def system(conn: Any) -> dict[str, Any]:
    """The System line: the sysadmin goals' goals, tasks and spend, apart from every user's."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(SYSTEM_STATS, {"open": list(store.OPEN_GOAL_STATUSES), "system": owners.SYSTEM})
        row = cur.fetchone()
    return {
        "goals": int(row["goals"]),
        "open_goals": int(row["open_goals"]),
        "tasks": int(row["tasks"]),
        "running_tasks": int(row["running_tasks"]),
        "spent_usd": f"{row['spent_usd']:.2f}",
    }


def capacity(conn: Any) -> dict[str, Any]:
    """How full the deployment is: the sandboxes in use, the most at once, as the Scale and cost page says it
    (costs/vm_use.py), and what waits only for a free one, the runs of started tasks and the queued tasks. A sysadmin
    reads from these whether the limit is too low (docs/technical-design.md, "Users").

    sandboxes is None when the most cannot be read: the scheduler reports that setting itself.
    """
    try:
        most = config_store.max_parallel()
    except Exception:  # noqa: BLE001 - the scheduler stops on a bad value and names it
        most = None
    return {
        "sandboxes_in_use": slots.held(conn),
        "sandboxes": most,
        "waiting_for_sandbox": slots.waits(conn)[0],
    }


# Every goal with whose it is, when it first started and the columns its type is read from (goal_types.columns).
GOAL_ROWS = f"SELECT goal.id, {WHOSE} AS who, goal.started_at, {goal_types.columns('goal')} FROM planner.goal goal"
# A task that has since lost its PR still owns its creation and merge.
TASK_GOAL = f"FROM ({task_rows.TASKS_TO_JOIN}) task JOIN planner.goal goal ON goal.id = task.goal_id"
TASK_ROWS = f"SELECT task.id, {WHOSE} AS who, task.created_at {TASK_GOAL}"


def rows(conn: Any) -> user_activity.Rows:
    """What the counts over time are made from: every console user, a removed one's too, and every goal, task of a
    goal and day's cost, each with whose it is (WHOSE), as this module's other counts read them. Read here and
    never served."""
    with conn.cursor(row_factory=dict_row) as cur:
        people = {row["email"] for row in cur.execute("SELECT email FROM planner.console_user").fetchall()}
        goals = cur.execute(GOAL_ROWS).fetchall()
        tasks = cur.execute(TASK_ROWS).fetchall()
        spend = cur.execute(SPEND).fetchall()
    return user_activity.Rows(people, goals, tasks, spend)


OPEN_BY_USER = f"""
SELECT u.email, coalesce(g.open_goals, 0) AS open_goals
FROM planner.console_user u LEFT JOIN ({GOALS_BY}) g ON g.email = u.email
"""

# Keep older open PRs, including drafts and those on canceled tasks. An old end need not be read again unless
# the task changed or we saw a PR event for it in the window.
PULL_ROWS = f"""
SELECT task.id, {WHOSE} AS who, task.repo, task.pr_url, task.status, task.updated_at, goal.goal_type, goal.pull_request,
       ending.outcome
{TASK_GOAL}
LEFT JOIN planner.ended_pull_request ending ON ending.task_id = task.id AND ending.pr_url = task.pr_url
WHERE (task.id = ANY(%(touched)s) OR
       (task.pr_url IS NOT NULL AND (task.updated_at >= %(since)s OR
                                    (%(include_old)s AND task.status <> 'closed' AND ending.outcome IS NULL))))
"""


def _pull_rows(cur: Any, events: list[dict], since: datetime, users: list[str] | None = None) -> list[dict]:
    """The summary includes older open PRs for active accounts. Recovery needs recent PRs across all accounts."""
    touched = {e["task_id"] for e in events if e["event_type"] in active_users.PULL_EVENTS and e.get("task_id")}
    query = PULL_ROWS if users is None else f"{PULL_ROWS} AND {WHOSE} = ANY(%(users)s)"
    return cur.execute(
        query, {"users": users, "touched": list(touched), "since": since, "include_old": users is not None}
    ).fetchall()


def missing_creations(pool: db.Pool, reader: EventReader, since: datetime) -> dict[str, set[str]]:
    """Recent PRs without an opening, by PR key and possible opening tasks.

    Include finished tasks and people whose only work was the missing creation. A publication summary can
    survive even if the task never got its PR URL. Only look up a PR using a task of that same repo.
    """
    recent = pages.every(reader.read, event_type=",".join(active_users.PULL_EVENTS), since=since.isoformat())
    with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        tasks = _pull_rows(cur, recent, since)
    repos = {task["id"]: task["repo"].lower() for task in tasks}
    history = activity.task_events(reader, list(repos), active_users.PULL_EVENTS)
    missing = {}
    for key, pull in active_users.pull_records(tasks, history, since).items():
        if pull.known:
            continue
        repo, _, number = key.rpartition("/")
        same_repo = {task for task in pull.candidates if repos[task] == repo}
        if number.isdigit() and same_repo:
            missing[key] = same_repo
    return missing


def summary(pool: db.Pool, reader: EventReader, now: datetime) -> dict[str, Any]:
    """Read work in the last day, then only the PRs that could affect those accounts' counts.

    No database connection waits on the event service. Its first read is bounded by time and type; the other
    reads only the relevant tasks' PR histories, in batches, to include older opens and ends.
    """
    since = spend.last_day(now)
    events = pages.every(reader.read, event_type=active_users.RECENT, since=since.isoformat())
    with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        calls = spend.latest_costs(conn, since, now)
        goal_ids = {activity.goal_of(e) for e in events if e["event_type"] in user_activity.GOAL_EVENTS}
        goal_ids.update(goal for goal, _, _, _ in calls if goal)
        task_ids = {e["task_id"] for e in events if e.get("task_id")}
        task_ids.update(task for _, task, _, _ in calls if task)
        goals = cur.execute(
            f"{GOAL_ROWS} WHERE goal.started_at >= %s OR goal.id = ANY(%s)", (since, list(goal_ids))
        ).fetchall()
        tasks = cur.execute(
            f"{TASK_ROWS} WHERE task.created_at >= %s OR task.id = ANY(%s)", (since, list(task_ids))
        ).fetchall()
        counts = cur.execute(OPEN_BY_USER, {"open": list(store.OPEN_GOAL_STATUSES)}).fetchall()
        open_goals = {row["email"]: row["open_goals"] for row in counts}
        people = active_users.accounts(since, now, open_goals, goals, tasks, events, calls)
        if not people:
            return active_users.answer(since, people)
        pulls = _pull_rows(cur, events, since, list(people))
    history = activity.task_events(reader, [task["id"] for task in pulls], active_users.PULL_EVENTS)
    active_users.count_pulls(people, pulls, history, since)
    return active_users.answer(since, people)


# The counts over time are kept until a goal, a task, a user or a run's spend changes, and a minute at most: the cost
# harvest that adds a day's spend records no event.
ACTIVITY_KINDS = ("goal", "task", "users", "spend")
ACTIVITY_SECONDS = 60.0


STATISTICS_SPOKEN = spoken.Spoken(
    "Says how many users there are, how many goals and tasks and how much they spent, and how full the task sandboxes are.",
    ("how many users are there", "show the user statistics", "how full are the sandboxes", "how much have users spent"),
)

ACTIVITY_SPOKEN = spoken.Spoken(
    "Shows how each user and System used Muxxy over time.",
    ("show the user activity", "how active are the users", "how has use of muxxy changed"),
    takes={"tz": spoken.Input.words()},
)


def register(app: FastAPI, operator: Callable[..., str], events: EventReader) -> None:
    """Adds the sysadmin routes, which the access table holds (access_levels.USER_STATISTICS, USER_ACTIVITY)."""

    @app.get("/v1/sysadmin/users", openapi_extra=spoken.route(STATISTICS_SPOKEN))
    def user_statistics(who: str = Depends(operator)) -> dict:
        """Each user with their last sign-in, how many goals and tasks they have, what their work has spent,
        which providers they have a key for and their GitHub login. Counts only: nothing of a user's work. Read as
        the deployment, past each user's row rules: a sysadmin counts every user's work, and reads none of it.
        A row shows a person, so whoever does not read the users (access_levels.USERS) gets their own row alone
        (scope `own`), with the same totals."""
        everyones = owners.reads_area(access_levels.USERS)
        with (
            Work.for_deployment("the sysadmin's counts of each user's work").run(),
            app.state.pool.connection() as conn,
        ):
            found = users(conn)
            own = system(conn)
            full = capacity(conn)
        active = [u for u in found if u["status"] != "deprovisioned"]
        return {
            "scope": "all" if everyones else "own",
            "users": found if everyones else [u for u in found if u["email"] == who.lower()],
            # Muxxy's own work on its problems, on a line of its own: it is no user's.
            **({"system": own} if everyones else {}),
            "totals": {
                "users": len(active),
                "signed_in": sum(1 for u in active if u["last_sign_in_at"]),
                "open_goals": sum(u["open_goals"] for u in [*found, own]),
                "running_tasks": sum(u["running_tasks"] for u in [*found, own]),
                "spent_usd": f"{sum(float(u['spent_usd']) for u in [*found, own]):.2f}",
            },
            "capacity": full,
        }

    answers = kept.Answers()

    @app.get("/v1/sysadmin/users/activity", openapi_extra=spoken.route(ACTIVITY_SPOKEN))
    def users_over_time(
        tz: str | None = None, window: Literal["24h"] | None = None, who: str = Depends(operator)
    ) -> dict:
        """Each user's use of Muxxy over time, and System's, for the User activity tab: each figure per bucket from
        the first record to today, dated in the time zone tz names (user_activity.answer). Counts and sums only:
        it names users, and no goal, task or document. `trust` holds each Muxxy dev's trust score per bucket, the bar
        and how many are trusted (trust_over_time.py). Read as the deployment, as the counts above are. The answer
        is kept by zone and day until a goal, a task or a user changes, and a minute at most."""
        if window:
            with (
                Work.for_deployment("the sysadmin's counts of each user's work").run(),
                inbound.reading("each user's activity", "Reload the page to try again"),
            ):
                return summary(app.state.pool, events, datetime.now(UTC))
        zone = activity.zone_of(tz)

        def build() -> tuple[dict, bool]:
            with (
                Work.for_deployment("the sysadmin's counts of each user's work over time").run(),
                inbound.reading("each user's activity", "Reload the page to try again"),
            ):
                with app.state.pool.connection() as conn:
                    found = rows(conn)
                answer = user_activity.answer(found, events, tz=tz)
                with app.state.pool.connection() as conn:
                    answer["trust"] = trust_over_time.for_activity(conn, answer, zone)
                return answer, True

        today = datetime.now(zone).date().isoformat()
        return answers.answer(
            (tz or "", today),
            kept.audience(access_levels.ADMIN, who),
            build,
            kinds=ACTIVITY_KINDS,
            seconds=ACTIVITY_SECONDS,
        )
