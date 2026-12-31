"""The supervisor's record of who has each open task.

One row per task that has not ended closed: who has it (rules.OWNERS), which situation decided that, why,
what an operator is asked to do, since when, and what the supervisor's own actions on it came to. The Task
API serves a task's row as its `standing` (`get`, `for_tasks`), read here because the table is the
supervisor's. The row of a stopped task also keeps what the task waits on (`Waits`), which only the Task Manager and
the steps of a stopped task read.
"""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, LiteralString

import psycopg
from psycopg.types.json import Jsonb
from psycopg.rows import dict_row

from meta_harness import outside, said
from meta_harness.supervisor.rules import WAITS_ON_OUTSIDE, Decision, over

# The situation in which the Task Manager found a review_unresolved task's last review passed at its pull request's
# current commit (rules._parked).
PASSED = "review_clean_conflict"


def review_passed(situation: str, facts: dict | None) -> bool:
    """Whether a standing says the Task Manager found the task's last review passed at its pull request's current
    commit: the ask for its merge or the Task Manager's own step (its situation), or that ask set aside or taken at
    YOLO (its facts' cause, rules._stopped). Every reader then asks for the merge (failures.review_passed)."""
    return PASSED in (situation, (facts or {}).get("cause"))


def review_conflicts(situation: str, facts: dict | None) -> bool:
    """Whether a standing that says the review passed (review_passed) found the pull request conflicting with its base
    too, which its decision's facts keep (`conflict`, rules._parked), so a card speaks of a conflict only then."""
    return review_passed(situation, facts) and bool((facts or {}).get("conflict"))


def checks_pending(situation: str, facts: dict | None) -> bool:
    """Whether a merge that waits does so for checks that have not finished, which its decision's facts keep (`on`,
    rules._to_merge). The other reason is that GitHub has not said yet whether it can merge."""
    return situation == "merge_waiting" and (facts or {}).get("on") == "checks_pending"


@dataclass
class Standing:
    task_id: str
    owner: str
    situation: str
    reason: str
    ask: str
    since: datetime
    attempts: int
    acted_at: datetime | None
    last_error: str
    # The outside system the task waits on (outside.py), when its owner is outside.
    system: str = ""
    # What a stopped task waits on (Waits).
    condition: str = ""
    about: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Waits:
    """What a stopped task waits on, as the Task Manager last worked it out (stop_steps/waiting.py). condition: of the
    stop that stands (stop_steps/conditions.py). about: the people, issues, repos and goals it is about, None when it is
    about none. It may hold an email, so nothing serves it. answer: what GitHub said of the condition, None when it said
    nothing new. steps: the steps offered."""

    condition: str
    about: dict[str, list[str]] | None
    answer: dict[str, Any] | None
    steps: dict[str, Any]


def read(conn: psycopg.Connection) -> dict[str, Standing]:
    """Every task's standing as the last pass left it."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT task_id, owner, situation, reason, coalesce(ask, '') AS ask, since, attempts, acted_at, "
            "coalesce(last_error, '') AS last_error, coalesce(system, '') AS system, "
            "coalesce(condition, '') AS condition, coalesce(about, '{}'::jsonb) AS about FROM supervisor.standing"
        )
        return {row["task_id"]: Standing(**row) for row in cur.fetchall()}


def save(conn: psycopg.Connection, task_id: str, decision: Decision) -> bool:
    """Save where a pass found the task. A task still in the situation it was in keeps when it entered it and
    what the supervisor did there; one in a new situation starts again. Returns whether the situation is new."""
    row = conn.execute(
        "INSERT INTO supervisor.standing (task_id, owner, situation, reason, ask, moves, saw, system, kind, facts) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (task_id) DO UPDATE SET owner = EXCLUDED.owner, reason = EXCLUDED.reason, ask = EXCLUDED.ask, "
        "kind = EXCLUDED.kind, facts = EXCLUDED.facts, "
        "moves = EXCLUDED.moves, saw = EXCLUDED.saw, system = EXCLUDED.system, checked_at = now(), "
        "since = CASE WHEN standing.situation = EXCLUDED.situation THEN standing.since ELSE now() END, "
        "attempts = CASE WHEN standing.situation = EXCLUDED.situation THEN standing.attempts ELSE 0 END, "
        "acted_at = CASE WHEN standing.situation = EXCLUDED.situation THEN standing.acted_at ELSE NULL END, "
        "last_error = CASE WHEN standing.situation = EXCLUDED.situation THEN standing.last_error ELSE NULL END, "
        "situation = EXCLUDED.situation "
        "RETURNING since = checked_at",
        (
            task_id,
            decision.owner,
            decision.situation,
            decision.reason,
            decision.ask or None,
            Jsonb(list(decision.moves)) if decision.moves else None,
            decision.saw or None,
            decision.system or None,
            decision.kind or None,
            Jsonb(decision.facts) if decision.facts else None,
        ),
    ).fetchone()
    return bool(row[0])


def acted(conn: psycopg.Connection, task_id: str, error: str = "") -> None:
    """Note one action of the supervisor's on the task, and why it failed when it did."""
    conn.execute(
        "UPDATE supervisor.standing SET attempts = attempts + 1, acted_at = now(), last_error = %s WHERE task_id = %s",
        (error or None, task_id),
    )


def save_waits(conn: psycopg.Connection, found: dict[str, Waits], others: list[str]) -> dict[str, dict[str, Any]]:
    """Saves what each of these stopped tasks waits on, where it changed, and takes it off `others`, which are not
    stopped. What GitHub answered stays with those: it names its stop, and the note on their start asks for it
    (stop_steps/noted.py). Returns the steps saved before, of each task that had some."""
    with conn.transaction():
        rows = conn.execute(
            "SELECT task_id, condition, about, answer, steps FROM supervisor.standing WHERE task_id = ANY(%s) FOR UPDATE",
            (list(found),),
        ).fetchall()
        last = {
            task_id: Waits(condition or "", about, answer, steps) for task_id, condition, about, answer, steps in rows
        }
        news = {
            task_id: replace(found[task_id], answer=found[task_id].answer or was.answer)
            for task_id, was in last.items()
        }
        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE supervisor.standing SET condition = %s, about = %s, answer = %s, steps = %s WHERE task_id = %s",
                [
                    (each.condition or None, _json(each.about), _json(each.answer), _json(each.steps), task_id)
                    for task_id, each in news.items()
                    if each != last[task_id]
                ],
            )
        conn.execute(
            "UPDATE supervisor.standing SET condition = NULL, about = NULL, steps = NULL "
            "WHERE task_id = ANY(%s) AND steps IS NOT NULL",
            (others,),
        )
    return {task_id: each.steps for task_id, each in last.items() if each.steps}


def _json(value: dict[str, Any] | None) -> Jsonb | None:
    return None if value is None else Jsonb(value)


def answers(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, dict[str, Any]]:
    """What GitHub last said of each of these stopped tasks' conditions (Waits.answer), for those it was asked of."""
    rows = conn.execute(
        "SELECT task_id, answer FROM supervisor.standing WHERE task_id = ANY(%s) AND answer IS NOT NULL", (task_ids,)
    ).fetchall()
    return dict(rows)


def forget(conn: psycopg.Connection, keep: list[str]) -> None:
    """Drop the rows of tasks a pass no longer lists: they ended closed, and nothing is left to have."""
    conn.execute("DELETE FROM supervisor.standing WHERE NOT (task_id = ANY(%s))", (keep,))


def for_tasks(conn: psycopg.Connection, task_ids: list[str], autonomy: dict[str, str] | None = None) -> dict[str, dict]:
    """Each of these tasks' standing as the Task API serves it. A task with none is left out. `outside` is the
    id of the outside system the task waits on, or None.

    An unreadable table says who has none of these tasks, which is Muxxy's database not answering and no
    person's to act on: each task then stands as waiting on the database, so no page reads a failed task as
    its owner's to retry. A task's page still shows the task."""
    if not task_ids:
        return {}
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT task_id, owner, situation, reason, ask, since, checked_at, attempts, last_error, "
                "coalesce(moves, '[]'::jsonb) AS moves, coalesce(saw, '') AS saw, system, kind, facts "
                "FROM supervisor.standing WHERE task_id = ANY(%s)",
                (task_ids,),
            )
            rows = cur.fetchall()
    except psycopg.Error as err:
        outside.gave_up("database", str(err))
        return {task_id: unread() for task_id in task_ids}
    # The read that failed is the one that says the database is back: without it the database stayed unsettled
    # for good after three failed reads. A set lookup when it never gave up.
    outside.worked("database")
    return {
        row["task_id"]: {
            **{
                key: row[key]
                for key in ("owner", "situation", "reason", "ask", "attempts", "last_error", "moves", "saw")
            },
            "since": row["since"].isoformat(),
            "checked_at": row["checked_at"].isoformat(),
            # Nobody has the task and nothing more is done for it: said as that, not as someone's.
            "over": over(row["owner"], row["situation"]),
            "system": row["system"] or "",
            "outside": (row["system"] or None) if row["owner"] == "outside" else None,
            "review_passed": review_passed(row["situation"], row["facts"]),
            "review_conflicts": review_conflicts(row["situation"], row["facts"]),
            "checks_pending": checks_pending(row["situation"], row["facts"]),
            # The task was canceled, and whether its pull request is still open could not be read (rules._decide).
            "pull_unread": bool((row["facts"] or {}).get("pull_unread")),
            # What a person reads for the standing, at every voice (said.py `served`): the decision's sentence, or
            # for a row from before kinds, its reason cleaned.
            # autonomy: each task's goal's level, at which Assertive and YOLO read one sentence.
            "said": said.served(row["reason"], row["kind"], row["facts"], (autonomy or {}).get(row["task_id"])),
            # What happens next, alone: the step the card of a task that waits for another change gives
            # (explain.diagnose).
            "next": said.next_of(row["kind"], row["facts"]) if row["kind"] in said.KINDS else "",
        }
        for row in rows
    }


def unread() -> dict:
    """The standing of a task whose record could not be read: it waits on Muxxy's database, and nobody is asked."""
    now = datetime.now(UTC).isoformat()
    return {
        "owner": "outside",
        "situation": WAITS_ON_OUTSIDE,
        "reason": outside.says("database"),
        "ask": None,
        "attempts": 0,
        "last_error": None,
        "moves": [],
        "saw": "",
        "since": now,
        "checked_at": now,
        "over": False,
        "system": "database",
        "outside": "database",
        # Who has the task is not known, so what it waits on is not either (planner/outside_work.py).
        "unread": True,
        "said": said.served(outside.says("database")),
    }


def get(conn: psycopg.Connection, task_id: str, autonomy: str | None = None) -> dict | None:
    return for_tasks(conn, [task_id], {task_id: autonomy} if autonomy else None).get(task_id)


# The columns of a standing that another package's query joins: the query puts this where the table's name would be, and
# each name in it stays when the table changes.
STANDINGS_TO_JOIN: LiteralString = (
    "SELECT task_id, owner, situation, reason, since, checked_at FROM supervisor.standing"
)
