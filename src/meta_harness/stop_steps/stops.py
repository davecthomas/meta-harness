"""The record of each time a task stopped (tasks.stop), and which of a task's stops stands.

A task's own row holds only its last change. A cancel, or a new start, took away why the task had stopped before, so
nothing could say what would help it. Here each stop is a row of its own, and it keeps what the task's row loses: the
runs it ended with what they used and were allowed, the hash of the issue's words they ran from, the commit the work
stood at, and what started the task again.

The task store writes each row in the transaction that writes the task's status, while it holds the task's row lock
(tasks/store.py), so two writers never lose a stop or write it twice. This module holds that SQL and no rule about
who may do what. It imports `supervisor/failures.py`, which the run workflow imports too, and no store.

A task that stopped before the table has no row, and neither has one that code from before the table stopped while a
deploy ran both. `read` builds what is missing from the task's row and its events. It logs an error only when the task
has older rows, since then a writer was missed.
"""

import logging
import re
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, LiteralString, NamedTuple, cast

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import errors, problems
from meta_harness.events import pages
from meta_harness.supervisor import failures, pulls

log = logging.getLogger("meta_harness.tasks")

CANCELED = "canceled"
# The statuses a task stops in. A task in any other goes on by itself, waits at its pull request or is done.
STOPPED = ("failed", "review_unresolved", CANCELED)

# What ended a canceled task.
EndedBy = Literal["person", "goal", "issue_closed", "switch", "pull_request", "muxxy"]
PERSON: EndedBy = "person"
GOAL: EndedBy = "goal"
SWITCH: EndedBy = "switch"
PULL_REQUEST: EndedBy = "pull_request"
MUXXY: EndedBy = "muxxy"
# The kinds of a run that ended because its pull request was closed.
_CLOSED_KINDS = ("pull_closed_outside", "pull_closed_before")

# The steps that answer a stop, by the spec's names (docs/specs/actions-that-fix-the-cause.md, Steps).
RUN_AGAIN, RUN_FROM_START, STRONGER = "run_again", "run_from_start", "stronger"
REVIEW_AGAIN, FIX_STRONGER, MERGE = "review_again", "fix_stronger", "merge"
SPEND_MORE, START_OVER = "spend_more", "start_over"
# The steps a person's press only notes: each opens a page where the person changes something, and the task starts once
# that has changed.
NOTED = (
    "edit_issue",
    "add_model_key",
    "reconnect_github",
    "install_app",
    "allow_in_sandbox",
    "raise_disk",
    "make_muxxy_dev",
    "raise_goal_budget",
)


class NotStopped(errors.NotNow):
    """A write to the stop of a task that is not stopped."""


class SplitUnderWay(errors.NotNow):
    """A split that cannot start, since another is under way, or cannot end, since it is not the one under way."""


@dataclass(frozen=True)
class Ended:
    """What ended a canceled task, and who."""

    by: EndedBy
    who: str | None = None


class Commits(NamedTuple):
    """Where a task's pull request stands: its head, and its last commit that changed the work. A commit that only
    brings the base in is the first and not the second."""

    head: str
    work: str


@dataclass(frozen=True)
class Stop:
    """One stop, as tasks.stop holds it. id: None for one built from the task's own row, which has no row here."""

    task_id: str
    at: datetime
    status: str
    id: int | None = None
    cause: str | None = None
    reason_kind: str | None = None
    reason_facts: dict[str, Any] | None = None
    reason: str | None = None
    reads_as: str | None = None
    error_key: str | None = None
    ended_by: str | None = None
    ended_who: str | None = None
    runs: list[dict[str, Any]] = field(default_factory=list)
    limits: dict[str, Any] = field(default_factory=dict)
    words: str | None = None
    pr_url: str | None = None
    head_sha: str | None = None
    work_sha: str | None = None
    answered_by: str | None = None
    answered_who: str | None = None
    answered_at: datetime | None = None
    pressed_step: str | None = None
    pressed_at: datetime | None = None
    splitting_at: datetime | None = None
    splitting_id: str | None = None
    fixed_at: datetime | None = None


class Ran(NamedTuple):
    """One of a task's runs, as run_service.run holds it. turns: None when nothing says how many it took."""

    id: str
    ended_at: datetime
    turns: int | None = None
    end_reason: str | None = None


class Told(NamedTuple):
    """An event about a task, with what its payload says."""

    what: str
    at: datetime
    says: dict[str, Any]


class Story(NamedTuple):
    """Everything `standing` reads of one task, oldest first."""

    stops: list[Stop]
    runs: list[Ran]
    told: list[Told]


# What names one error: a value that differs from task to task never makes two errors of one.
_ID = re.compile(r"\S+@\S+|\S*/\S*|\b[\w-]+\.[a-z]{1,5}\b|\b[0-9a-f]{7,40}\b")
# The most characters of a recorded line that name its error.
_KEY_CHARS = 300


def error_key(cause: str | None, reason: str | None) -> str | None:
    """What names a stop's error: its cause, and the first line it recorded with the ids, paths and numbers taken out.
    Two stops with one key are the same error, so what a sysadmin says is fixed is fixed for both."""
    line = next((line for line in str(reason or "").splitlines() if line.strip()), "")
    plain = _ID.sub("#", problems.masked(line))[:_KEY_CHARS].strip()
    return ": ".join(part for part in (cause or "", plain) if part) or None


# What a stop reads of its task.
_TASK = (
    "id, status, status_changed_at, status_reason, reason_kind, reason_facts, pr_url, head_sha, words, "
    "stopped_by_switch, goal_ended, cancel_by, cancel_who"
)
_WHY = ("cause", "reason_kind", "reason_facts", "reason", "error_key")


def _why(task: dict[str, Any]) -> dict[str, Any]:
    """Why the task stopped, as its row records it. A cancel is no error, so it has no key."""
    kind, facts, reason = task["reason_kind"], task["reason_facts"], task["status_reason"]
    cause = failures.cause_of(kind, facts) or None
    key = None if task["status"] == CANCELED else error_key(cause or kind, reason)
    return {"cause": cause, "reason_kind": kind, "reason_facts": facts, "reason": reason, "error_key": key}


def _ended(task: dict[str, Any], given: Ended | None) -> Ended | None:
    """What ended a canceled task: what the writer says, else what the task's row does. A person's cancel comes before
    the kill switch's, since a person who cancels has decided about the task."""
    if task["status"] != CANCELED:
        return None
    if given is not None:
        return given
    if task["reason_kind"] in _CLOSED_KINDS or task["status_reason"] == pulls.CLOSED_REASON:
        return Ended(PULL_REQUEST)
    asked = Ended(task["cancel_by"], task["cancel_who"]) if task["cancel_by"] else None
    if asked is not None and asked.by == PERSON:
        return asked
    if task["stopped_by_switch"]:
        return Ended(SWITCH)
    return asked or Ended(GOAL if task["goal_ended"] else MUXXY)


# Each writer below holds the task's row, so its reads and its write are of one moment.


def record(
    conn: psycopg.Connection,
    task_id: str,
    since: datetime,
    *,
    ended: Ended | None = None,
    pull: Commits | None = None,
) -> None:
    """Writes the stop the task has just made, in the transaction that moved it. Does nothing for a task that has not
    stopped.

    since: when the task last changed status before this, so the runs that ended after it are the ones this stop
    ended. ended: what ended a canceled task, when the writer knows. pull: where the task's pull request stands, when
    the writer knows."""
    task = _task(conn, task_id)
    if task is not None and task["status"] in STOPPED:
        _insert(conn, task, _ran_since(conn, task_id, since), ended, pull)


def revise(conn: psycopg.Connection, task_id: str) -> None:
    """Writes why the task is stopped again, on the stop it is in: its status stays and its reason changed, as when an
    approver sends a change back. A stop from before the status it has now is left as it is."""
    task = _task(conn, task_id)
    if task is None or task["status"] not in STOPPED:
        return
    why = _why(task)
    conn.execute(
        "UPDATE tasks.stop SET cause = %s, reason_kind = %s, reason_facts = %s, reason = %s, reads_as = NULL, "
        "error_key = %s WHERE id = (SELECT max(id) FROM tasks.stop WHERE task_id = %s) AND at >= %s",
        (
            why["cause"],
            why["reason_kind"],
            _json(why["reason_facts"]),
            why["reason"],
            why["error_key"],
            task_id,
            task["status_changed_at"],
        ),
    )


def answer(conn: psycopg.Connection, task_id: str, step: str, who: str) -> None:
    """Records what started the task again, on every stop of it that nothing has answered. A task canceled after it
    failed has two, and its start answers both. who: MUXXY, or the person who pressed the step."""
    conn.execute(
        "UPDATE tasks.stop SET answered_by = %s, answered_who = %s, answered_at = now() "
        "WHERE task_id = %s AND answered_at IS NULL",
        (step, who, task_id),
    )


def switched(conn: psycopg.Connection, task_id: str) -> None:
    """Says that the kill switch ended the task, on the cancel it is in. The scheduler marks a task after it stopped
    the run, and the run may have ended first."""
    conn.execute(
        "UPDATE tasks.stop s SET ended_by = %s, ended_who = NULL FROM tasks.task t WHERE t.id = %s "
        "AND t.status = %s AND s.id = (SELECT max(id) FROM tasks.stop WHERE task_id = t.id) AND s.status = t.status "
        "AND s.at >= t.status_changed_at",
        (SWITCH, task_id, CANCELED),
    )


def current(conn: psycopg.Connection, task_id: str) -> int | None:
    """The id of the stop the task is in, None for a task that is not stopped. A task that stopped with no row, before
    the table or under code from before it, gets its row here, so that what is noted on its stop has a place."""
    with conn.transaction():
        locked = conn.execute("SELECT status FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,)).fetchone()
        if locked is None or locked[0] not in STOPPED:
            return None
        task = _task(conn, task_id)
        assert task is not None
        row = conn.execute(
            "SELECT id FROM tasks.stop WHERE task_id = %s AND at >= %s ORDER BY id DESC LIMIT 1",
            (task_id, task["status_changed_at"]),
        ).fetchone()
        return row[0] if row else _insert(conn, task, _last_runs(conn, task))


def press(conn: psycopg.Connection, task_id: str, step: str) -> int:
    """Notes a step a person pressed on the stop the task is in, and returns that stop's id.

    Raises:
        errors.YoursToFix: The step is not one that is only noted (NOTED).
        NotStopped: The task is not stopped.
    """
    if step not in NOTED:
        raise errors.YoursToFix(f"{step!r} is not a step to note. Send one of {', '.join(NOTED)}")
    with conn.transaction():
        stop = _must_be_stopped(conn, task_id)
        conn.execute("UPDATE tasks.stop SET pressed_step = %s, pressed_at = now() WHERE id = %s", (step, stop))
        return stop


def start_split(conn: psycopg.Connection, task_id: str) -> tuple[int, str]:
    """Marks a split of the task's issue as under way, and returns its stop's id and the attempt's own id. Only that
    attempt ends it (end_split).

    It is refused while another is under way, however long ago that one began: its parts may exist though its answer
    was lost, and a second split would make them twice. The planner looks for them before it ends one.

    Raises:
        NotStopped: The task is not stopped.
        SplitUnderWay: Another split of its issue has not ended.
    """
    with conn.transaction():
        stop = _must_be_stopped(conn, task_id)
        # On any stop that nothing has answered: a cancel during a split makes a newer stop, and ends no split.
        going = conn.execute(
            "SELECT 1 FROM tasks.stop WHERE task_id = %s AND splitting_id IS NOT NULL AND answered_at IS NULL LIMIT 1",
            (task_id,),
        ).fetchone()
        if going:
            raise SplitUnderWay("the issue is being split already. Wait for that split to end, then reload the page")
        attempt = uuid.uuid4().hex
        conn.execute(
            "UPDATE tasks.stop SET splitting_at = now(), splitting_id = %s WHERE id = %s",
            (attempt, stop),
        )
        return stop, attempt


def end_split(conn: psycopg.Connection, task_id: str, attempt: str) -> int:
    """Ends the split this attempt began, and returns its stop's id.

    Raises:
        SplitUnderWay: The attempt is not the one under way: it ended before, or another has begun since.
    """
    row = conn.execute(
        "UPDATE tasks.stop SET splitting_at = NULL, splitting_id = NULL WHERE task_id = %s AND splitting_id = %s "
        "RETURNING id",
        (task_id, attempt),
    ).fetchone()
    if row is None:
        raise SplitUnderWay("this split is not the one under way, so it ended nothing. Reload the page")
    return row[0]


def fix(conn: psycopg.Connection, key: str) -> list[tuple[int, str]]:
    """Marks an error as fixed on every stop it has caused, for each task still stopped, and returns each stop's id
    with its task's. A stop already marked keeps its time and is not returned."""
    rows = conn.execute(
        "UPDATE tasks.stop s SET fixed_at = now() FROM tasks.task t WHERE s.error_key = %s AND s.fixed_at IS NULL "
        "AND s.answered_at IS NULL AND t.id = s.task_id AND t.status = ANY(%s) RETURNING s.id, s.task_id",
        (key, list(STOPPED)),
    ).fetchall()
    return sorted((row[0], row[1]) for row in rows)


def _must_be_stopped(conn: psycopg.Connection, task_id: str) -> int:
    """The id of the stop the task is in.

    Raises:
        NotStopped: It is in none.
    """
    stop = current(conn, task_id)
    if stop is None:
        raise NotStopped("the task is not stopped. Reload the page to see where it stands")
    return stop


def _task(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {_TASK} FROM tasks.task WHERE id = %s", (task_id,)).fetchone()


def _json(value: Any) -> Jsonb | None:
    return None if value is None else Jsonb(value)


def _insert(
    conn: psycopg.Connection,
    task: dict[str, Any],
    ran: list[dict[str, Any]],
    given: Ended | None = None,
    pull: Commits | None = None,
) -> int:
    """Writes the task's stop from its row as it stands, and returns its id."""
    stop = _built(task, ran, given)
    if stop.pr_url:
        pull = pull or _stood(conn, task["id"], stop.pr_url)
        if pull is not None:
            stop = replace(stop, head_sha=pull.head, work_sha=pull.work)
    row = conn.execute(
        "INSERT INTO tasks.stop (task_id, at, status, cause, reason_kind, reason_facts, reason, error_key, ended_by, "
        "ended_who, runs, limits, words, pr_url, head_sha, work_sha) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            stop.task_id,
            stop.at,
            stop.status,
            stop.cause,
            stop.reason_kind,
            _json(stop.reason_facts),
            stop.reason,
            stop.error_key,
            stop.ended_by,
            stop.ended_who,
            Jsonb(stop.runs),
            Jsonb(stop.limits),
            stop.words,
            stop.pr_url,
            stop.head_sha,
            stop.work_sha,
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def _built(task: dict[str, Any], ran: list[dict[str, Any]], given: Ended | None = None) -> Stop:
    """The stop a task is in, from its own row and the runs it ended."""
    ended = _ended(task, given)
    return Stop(
        task_id=task["id"],
        at=task["status_changed_at"],
        status=task["status"],
        **_why(task),
        ended_by=ended.by if ended else None,
        ended_who=ended.who if ended else None,
        runs=[_used(run) for run in ran],
        limits={run["id"]: run["limits"] for run in ran if run["limits"]},
        words=task["words"],
        pr_url=task["pr_url"] or None,
        # The commit its pull request opened at, which is all a task's row says.
        head_sha=task["head_sha"] or None,
        work_sha=task["head_sha"] or None,
    )


def _stood(conn: psycopg.Connection, task_id: str, pr_url: str) -> Commits | None:
    """Where the pull request stood when the task last stopped with it, None when no stop says. A cancel of a task that
    waits at its pull request, or in the queue, moved nothing. The run workflow says where one it moved stands."""
    row = conn.execute(
        "SELECT pr_url, head_sha, work_sha FROM tasks.stop WHERE task_id = %s ORDER BY id DESC LIMIT 1", (task_id,)
    ).fetchone()
    return Commits(row[1], row[2]) if row and row[0] == pr_url and row[1] and row[2] else None


def work_at(conn: psycopg.Connection, task_id: str, pr_url: str, head: str) -> str:
    """The last commit that changed the work of a pull request that is at `head` now. That is `head` itself, unless the
    task last stopped there and its stop says that the head only brought the base in."""
    stood = _stood(conn, task_id, pr_url)
    return stood.work if stood is not None and stood.head == head else head


_RUN = "id, route_tier, model, turns, spent_usd, base_sha, limits, started_at, ended_at, end_reason"


def _ran_since(conn: psycopg.Connection, task_id: str, since: datetime | None) -> list[dict[str, Any]]:
    """The runs a stop ended, of those that ended since (None: of all the task's): the last one, and each that was
    going at the same time, as parallel attempts are. A run that ended before the last one began did its work and
    stopped nothing."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {_RUN} FROM run_service.run WHERE task_id = %s AND ended_at >= coalesce(%s, ended_at) "
            "ORDER BY ended_at DESC, attempt_no DESC",
            (task_id, since),
        )
        rows = cur.fetchall()
    if not rows or rows[0]["started_at"] is None:
        return rows[:1]
    last, *earlier = rows
    return [*reversed([run for run in earlier if run["ended_at"] > last["started_at"]]), last]


def _last_runs(conn: psycopg.Connection, task: dict[str, Any]) -> list[dict[str, Any]]:
    """The runs of a stop that no writer recorded. Nothing says when the task left the status before it, so they are
    the task's last ones. A cancel has them only when it ended a run, which its reason says."""
    if task["status"] == CANCELED and task["reason_kind"] not in ("run_canceled", "pull_closed_outside"):
        return []
    return _ran_since(conn, task["id"], None)


def _used(run: dict[str, Any]) -> dict[str, Any]:
    """What a run used, as a stop keeps it."""
    began, spent = run["started_at"], run["spent_usd"]
    return {
        "id": run["id"],
        "tier": run["route_tier"],
        "model": run["model"],
        "turns": run["turns"],
        "minutes": round((run["ended_at"] - began).total_seconds() / 60, 1) if began else None,
        "usd": str(spent) if isinstance(spent, Decimal) else spent,
        "base_sha": run["base_sha"],
    }


# Reading a task's stops.

# The columns of a row that `Stop` holds, which are all of them.
_COLUMNS = cast(LiteralString, ", ".join(Stop.__dataclass_fields__))
# What a canceled task's events say of the work since it stopped, and what an older run's say it used.
_TOLD = (
    "pull_request_opened",
    "pull_request_reviewed",
    "pull_request_checks",
    "pull_request_summary",
    "base_brought_in",
    "task_status_changed",
    "task_restarted",
    "task_driven",
)
_USED = ("turn_finished", "run_prompt", "run_guidance")


def saved(conn: psycopg.Connection, task_ids: Iterable[str]) -> dict[str, list[Stop]]:
    """The stops each task has a row for, oldest first."""
    found: dict[str, list[Stop]] = {}
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM tasks.stop WHERE task_id = ANY(%s) ORDER BY id", (list(task_ids),))
        for row in cur.fetchall():
            found.setdefault(row["task_id"], []).append(Stop(**row))
    return found


def read(conn: psycopg.Connection, events: Callable[..., dict[str, Any]], task_ids: Iterable[str]) -> dict[str, Story]:
    """What `standing` reads of each of these tasks, for those that are stopped. events: the event client's read. It is
    asked for canceled tasks, since the newest stop of any other stands whatever came before it, and for the runs of a
    stop with no row.

    A stop with no row is built from the task's own row, and a canceled task's stop before it from its last
    `task_status_changed` that says it failed or was left unresolved. Neither is saved: `current` saves the one a press
    needs."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {_TASK} FROM tasks.task WHERE id = ANY(%s) AND status = ANY(%s)",
            (list(task_ids), list(STOPPED)),
        )
        tasks = {row["id"]: row for row in cur.fetchall()}
    stops = saved(conn, tasks)
    unsaved = {}
    for task_id, task in tasks.items():
        known = stops.setdefault(task_id, [])
        if known and known[-1].at >= task["status_changed_at"]:
            continue
        unsaved[task_id] = _last_runs(conn, task)
        if known:
            log.error(
                "task %s is %s and nothing recorded that stop, so Muxxy reads it from the task itself. Find the code "
                "that writes the task's status without stop_steps.stops.record",
                task_id,
                task["status"],
                extra={"problem": "defect"},
            )
    canceled = [task_id for task_id, task in tasks.items() if task["status"] == CANCELED]
    runs = _runs(conn, canceled)
    unsaid = [task_id for task_id in canceled if any(run.turns is None for run in runs.get(task_id, []))]
    unsaid += [task_id for task_id, ran in unsaved.items() if any(_lacks(run) for run in ran)]
    used = _used_by(_told(events, unsaid, _USED))
    for task_id, ran in unsaved.items():
        stops[task_id].append(_built(tasks[task_id], [_filled(run, used.get(run["id"], {})) for run in ran]))
    told = _told(events, canceled, _TOLD)
    found = {}
    for task_id, known in stops.items():
        if all(stop.status == CANCELED for stop in known):
            known = [*_from_events(task_id, told.get(task_id, [])), *known]
        ran = [run._replace(turns=used.get(run.id, {}).get("turns", run.turns)) for run in runs.get(task_id, [])]
        found[task_id] = Story(known, ran, told.get(task_id, []))
    return found


def _told(read: Callable[..., dict[str, Any]], task_ids: list[str], types: tuple[str, ...]) -> dict[str, list[Told]]:
    """These tasks' events of these types, oldest first."""
    found: dict[str, list[Told]] = {}
    for event in pages.for_tasks(read, task_ids, event_type=",".join(types)):
        says = {**(event.get("payload") or {}), "run_id": event.get("run_id")}
        at = datetime.fromisoformat(str(event["time_utc"]))
        found.setdefault(event["task_id"], []).append(Told(event["event_type"], at, says))
    return found


def _runs(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, list[Ran]]:
    """Each task's runs, oldest first."""
    found: dict[str, list[Ran]] = {}
    for task_id, *run in conn.execute(
        "SELECT task_id, id, ended_at, turns, end_reason FROM run_service.run WHERE task_id = ANY(%s) ORDER BY ended_at",
        (task_ids,),
    ):
        found.setdefault(task_id, []).append(Ran(*run))
    return found


def _from_events(task_id: str, told: list[Told]) -> list[Stop]:
    """A canceled task's last stop that was no cancel, from the event that told it. None for a task that was never
    stopped before. The event names no pull request, so the last one opened before it is the stop's."""
    told_it = [each for each in told if each.what == "task_status_changed" and each.says.get("to") in STOPPED[:2]]
    if not told_it:
        return []
    last = told_it[-1]
    opened = [each for each in told if each.what == "pull_request_opened" and each.at <= last.at]
    row = {
        "status": last.says["to"],
        "reason_kind": last.says.get("reason_kind"),
        "reason_facts": last.says.get("reason_facts"),
        "status_reason": last.says.get("reason"),
    }
    pr_url = opened[-1].says.get("pr_url") if opened else None
    return [Stop(task_id=task_id, at=last.at, status=row["status"], **_why(row), pr_url=pr_url)]


def _lacks(run: dict[str, Any]) -> bool:
    return run["turns"] is None or run["started_at"] is None or run["base_sha"] is None


def _used_by(told: dict[str, list[Told]]) -> dict[str, dict[str, Any]]:
    """What each run's own events say it used: its turns, when it began and the commit it started from."""
    found: dict[str, dict[str, Any]] = {}
    for each in (event for events in told.values() for event in events):
        run = found.setdefault(str(each.says["run_id"]), {})
        if each.what == "turn_finished":
            run["turns"] = run.get("turns", 0) + 1
        elif each.what == "run_prompt":
            run.setdefault("started_at", each.at)
        else:
            run["base_sha"] = each.says.get("base")
    return found


def _filled(run: dict[str, Any], says: dict[str, Any]) -> dict[str, Any]:
    """A run's record with what its events say where the record says nothing, as one from before those columns does."""
    return run | {name: value for name, value in says.items() if run[name] is None}


# Which stop stands.

# What a run has to do to get past a stop. The sets of causes stand in for the conditions of the table that will read
# each failure (stop_steps/table.py): until it is there, they say which condition a cause falls in.
_OPENED, _TURN, _REVIEW, _CHECKS, _CONFLICT, _MOVED = "opened", "turn", "review", "checks", "conflict", "moved"
# A task too big for one run, or whose issue does not say enough, by what the failure reads as.
_WORK_TOO_BIG = ("limit", "cut_off", "no_change")
_ISSUE_UNCLEAR = ("workflow_change_insecure",)
_CHECK_FAILS = ("checks_still_fail", "check_limit_unknown", "check_stopped", "merge_refused_check_stopped")
_CONFLICTS = ("conflict_unresolved", "clean_conflict_no_round")


def standing(stops: Sequence[Stop], runs: Sequence[Ran] = (), told: Sequence[Told] = ()) -> Stop | None:
    """The stop that says why a stopped task is stopped, from its stops, its runs and its events, each oldest first.

    The newest one, unless it is a cancel: that says only that someone ended the task. Then the last stop that was no
    cancel stands, unless a run since got past it, so a stop the work has solved never comes back. None when nothing is
    in the way: the task was healthy when it was canceled."""
    before = [index for index, stop in enumerate(stops) if stop.status != CANCELED]
    if not before:
        return None
    stop, later = stops[before[-1]], stops[before[-1] + 1 :]
    return None if later and _got_past(stop, later, runs, told) else stop


def _got_past(stop: Stop, later: Sequence[Stop], runs: Sequence[Ran], told: Sequence[Told]) -> bool:
    """Whether the task's work went past what stopped it. later: the stops after it, all of them cancels."""
    if any(each.answered_by == START_OVER for each in (stop, *later)):
        return True
    since = [each for each in told if each.at > stop.at]
    if any(each.what == "task_restarted" or each.says.get("action") == "restart" for each in since):
        # A start over from before each stop kept what answered it.
        return True
    opened = [each.says.get("pr_url") for each in since if each.what == "pull_request_opened"]
    if any(url and url != stop.pr_url for url in (*opened, *(each.pr_url for each in later))):
        # It has a pull request it did not have then, so its work is new since.
        return True
    asks = _asks(stop)
    if asks == _OPENED:
        return False
    if asks == _TURN:
        ended = {run["id"] for run in stop.runs}
        after = [run for run in runs if run.ended_at > stop.at and run.id not in ended]
        return any(run.turns and not _same_way(run, stop) for run in after)
    fixes = [each for each in since if each.what == "pull_request_summary" and each.says.get("changed") is True]
    reviews = [each for each in since if each.what == "pull_request_reviewed"]
    if asks == _MOVED:
        return bool(fixes or reviews)
    # A fix run asked to resolve a conflict that pushed one resolved it, and a review runs on a branch that holds its
    # base's newest work (run_service/base_activities.py).
    if asks == _CONFLICT and any(each.says.get("asked") == "conflict" for each in fixes):
        return True
    passed = [each for each in reviews if each.says.get("verdict") == "clean"]
    if asks == _CHECKS:
        passed = [each for each in since if each.what == "pull_request_checks" and each.says.get("state") == "passed"]
    return any(_newer(stop, later, each, since, fixes) for each in passed)


def _asks(stop: Stop) -> str:
    """What a run has to do to get past this stop."""
    found = failures.read(stop.reason, stop.reason_kind, stop.reason_facts)
    if not stop.pr_url:
        unclear = found.diagnosis in _WORK_TOO_BIG or found.cause in _ISSUE_UNCLEAR
        return _OPENED if unclear else _TURN
    if found.cause in _CONFLICTS or found.diagnosis == "clean_conflict":
        return _CONFLICT
    if found.cause in _CHECK_FAILS:
        return _CHECKS
    # A fix run at its turns or its time left the pull request as unfinished as one at its last fix round did.
    if found.cause in failures.FINDINGS or found.diagnosis in ("fix_rounds", "limit"):
        return _REVIEW
    return _MOVED


def _same_way(run: Ran, stop: Stop) -> bool:
    """Whether the run ended on the cause that made the stop, such as the same outage."""
    return bool(stop.cause) and failures.cause_of(run.end_reason, None) == stop.cause


def _newer(stop: Stop, later: Sequence[Stop], passed: Told, since: Sequence[Told], fixes: Sequence[Told]) -> bool:
    """Whether what passed was the work as changed since the stop. A commit that only brought the base in changed none
    of it, so the same work passed there."""
    after = next((each for each in later if each.at >= passed.at and each.work_sha), None)
    if after is not None and after.work_sha == stop.work_sha:
        return False
    head = passed.says.get("head_sha")
    stands = [each for each in since if each.what == "base_brought_in" and each.says.get("review_stands")]
    brought = {each.says.get("head_sha") for each in stands}
    if head not in (stop.work_sha, stop.head_sha) and head not in brought:
        return True
    return any(fix.at <= passed.at for fix in fixes)
