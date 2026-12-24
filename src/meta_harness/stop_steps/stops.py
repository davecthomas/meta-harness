"""The record of each time a task stopped (tasks.stop), and which of a task's stops stands.

A task's own row holds only its last change. A cancel, or a new start, took away why the task had stopped before, so
nothing could say what would help it. Here each stop is a row of its own, and it keeps what the task's row loses: the
runs it ended with what they used and were allowed, the hash of the issue's words they ran from, the commit the work
stood at, and what started the task again.

The task store writes each row in the transaction that writes the task's status, while it holds the task's row lock
(tasks/store.py), so two writers never lose a stop or write it twice. This module holds that SQL and no rule about
who may do what. It imports `supervisor/failures.py`, which the run workflow imports too, and no store.

A task that stopped before the table has no row, and neither has one that code from before the table stopped while a
deploy ran both. A writer that moves such a task writes the missing row first (`settle`), since the status it is about
to replace is what the row is made from. `read` builds what is missing from the task's row and its events. It logs an
error only when the task has older rows, since then a writer was missed.
"""

import logging
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, LiteralString, NamedTuple, cast

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import errors, problems
from meta_harness.events import pages
from meta_harness.stop_steps import conditions, steps, table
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

# The steps a person's press only notes: each opens a page where the person changes something, and the task starts once
# that has changed.
NOTED = (
    steps.EDIT_ISSUE,
    steps.ADD_MODEL_KEY,
    steps.RECONNECT_GITHUB,
    steps.INSTALL_APP,
    steps.ALLOW_IN_SANDBOX,
    steps.RAISE_DISK,
    steps.MAKE_MUXXY_DEV,
    steps.RAISE_GOAL_BUDGET,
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
    was_offered: bool | None = None


class Ran(NamedTuple):
    """One of a task's runs, as run_service.run holds it. turns: those it finished, None when nothing says how many.
    end_reason: why it ended, or the type of the error that ended it. tier: the model tier of a coding run, else what the
    run was for."""

    id: str
    ended_at: datetime
    turns: int | None = None
    end_reason: str | None = None
    tier: str | None = None
    usd: Decimal | None = None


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
    "id, status, status_changed_at, status_reason, reason_kind, reason_facts, pr_url, resume, head_sha, pull_head, "
    "pull_work, words, stopped_by_switch, goal_ended, cancel_by, cancel_who, goal_id, repo"
)
# The id of the stop the task `t` is in. Its status says so too: code from before the table may cancel a task with no
# row, at a time before the failure it waited for.
_IN: LiteralString = (
    "(SELECT id FROM tasks.stop WHERE task_id = t.id AND at >= t.status_changed_at AND status = t.status "
    "ORDER BY id DESC LIMIT 1)"
)
_WHY = ("cause", "reason_kind", "reason_facts", "reason", "error_key")


# The kind of a stop of parallel attempts.
_NO_ATTEMPT = "no_attempt_finished"


def _why(task: dict[str, Any], ran: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Why the task stopped, as its row records it. ran: the runs it ended, oldest first. The last of them, as many as
    the parallel attempts that stopped, say what those ended on. A cancel is no error, so it has no key."""
    kind, facts, reason = task["reason_kind"], task["reason_facts"], task["status_reason"]
    ends = [(run["end_reason"] or "", run["turns"] or 0) for run in ran][-_attempts(kind, facts) :]
    shared = failures.attempts_cause(ends) if kind == _NO_ATTEMPT else ""
    cause = failures.cause_of(shared, None) or failures.cause_of(kind, facts) or None
    key = None if task["status"] == CANCELED else error_key(cause or kind, reason)
    return {"cause": cause, "reason_kind": kind, "reason_facts": facts, "reason": reason, "error_key": key}


def _attempts(kind: str | None, facts: dict[str, Any] | None) -> int:
    """How many attempts a failure ended at once."""
    return int((facts or {}).get("count") or 1) if kind == _NO_ATTEMPT else 1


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


def settle(conn: psycopg.Connection, task_id: str) -> int | None:
    """Makes the task's stops say what its row does, and returns the id of the stop it is in, None for a task that is
    not stopped. Every writer in tasks/store.py calls it before it moves a task, since the move takes away the status
    a missing row is made from.

    A task that stopped with no row, before the table or under code from before it, gets its row here. An older stop
    that the task has left with no answer started again under such code: it is closed as answered by nobody known, so
    the next start answers only the stops the task is in."""
    with conn.transaction():
        locked = conn.execute(
            "SELECT status, status_changed_at FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,)
        ).fetchone()
        if locked is None:
            return None
        status, since = locked
        stop = None
        if status in STOPPED:
            row = conn.execute(f"SELECT {_IN} FROM tasks.task t WHERE id = %s", (task_id,)).fetchone()
            stop = row[0] if row else None
            if stop is None:
                task = _task(conn, task_id)
                assert task is not None
                stop = _save_newest(conn, _built(task, _last_runs(conn, task)))
        _close_left(conn, task_id, status, since)
        return stop


def _close_left(conn: psycopg.Connection, task_id: str, status: str, since: datetime) -> None:
    """Closes each stop with no answer that the task has left. since: when it took the status it has now, which is the
    latest that it can have started again.

    A stopped task starts again before it takes any status but canceled and closed. Those two may follow the stop
    directly, so only a run that ended since says that it started."""
    conn.execute(
        "UPDATE tasks.stop s SET answered_at = %s WHERE s.task_id = %s AND s.answered_at IS NULL AND s.at < %s "
        "AND (%s OR EXISTS (SELECT 1 FROM run_service.run r WHERE r.task_id = s.task_id AND r.ended_at > s.at))",
        (since, task_id, since, status not in (CANCELED, "closed")),
    )


def record(conn: psycopg.Connection, task_id: str, since: datetime, *, ended: Ended | None = None) -> None:
    """Writes the stop the task has just made, in the transaction that moved it. Does nothing for a task that has not
    stopped.

    since: when the task last changed status before this, so the runs that ended after it are the ones this stop
    ended. ended: what ended a canceled task, when the writer knows."""
    task = _task(conn, task_id)
    if task is not None and task["status"] in STOPPED:
        _save_newest(conn, _built(task, _ran_since(conn, task, since), ended))


def revise(conn: psycopg.Connection, task_id: str) -> None:
    """Writes why the task is stopped again, on the stop it is in: its status stays and its reason changed, as when an
    approver sends a change back."""
    task = _task(conn, task_id)
    if task is None or task["status"] not in STOPPED:
        return
    row = conn.execute(
        f"SELECT runs FROM tasks.task t JOIN tasks.stop s ON s.id = {_IN} WHERE t.id = %s", (task_id,)
    ).fetchone()
    why = _why(task, row[0] if row else ())
    stop = Stop(task_id=task_id, at=task["status_changed_at"], status=task["status"], **why, pr_url=_pull_of(task))
    conn.execute(
        "UPDATE tasks.stop s SET cause = %s, reason_kind = %s, reason_facts = %s, reason = %s, reads_as = %s, "
        f"error_key = %s FROM tasks.task t WHERE t.id = %s AND s.id = {_IN}",
        (
            why["cause"],
            why["reason_kind"],
            _json(why["reason_facts"]),
            why["reason"],
            _reads_as(stop, task),
            why["error_key"],
            task_id,
        ),
    )


class Answered(NamedTuple):
    """A start that was just saved: the stops it answered, the step it was and who took it (as a stop keeps them), and
    the task's row just before it."""

    stops: list[int]
    at: datetime
    step: str
    who: str
    before: dict[str, Any]


# Where `answer` leaves what the starts of this piece of work answered, None when nobody asked (`answers`).
_given: ContextVar[list[Answered] | None] = ContextVar("the starts of this piece of work", default=None)


@contextmanager
def answers() -> Iterator[list[Answered]]:
    """What the starts made inside answered, once they are saved: a list that `answer` adds to."""
    given: list[Answered] = []
    token = _given.set(given)
    try:
        yield given
    finally:
        _given.reset(token)


def answer(conn: psycopg.Connection, task_id: str, step: str, who: str, before: dict[str, Any] | None = None) -> None:
    """Records what started the task again, on every stop of it that nothing has answered: the one it was in, and the
    failure before it when that is a cancel. All get one time. `settle` has closed those it left before. who: MUXXY, or
    the person who pressed the step. before: the task's row as the start found it under its lock, None when nobody needs to know what
    was offered for it (stop_steps/noted.py)."""
    rows = conn.execute(
        "UPDATE tasks.stop SET answered_by = %s, answered_who = %s, "
        "answered_at = greatest(now(), (SELECT max(at) FROM tasks.stop WHERE task_id = %s)) "
        "WHERE task_id = %s AND answered_at IS NULL RETURNING id, answered_at",
        (step, who, task_id, task_id),
    ).fetchall()
    given = _given.get()
    if given is not None and before is not None and rows:
        given.append(Answered([row[0] for row in rows], rows[0][1], step, who, before))


def note(conn: psycopg.Connection, start: Answered, was_offered: bool) -> None:
    """Notes whether the table offered the step that started the task again, on the stops which that start answered."""
    conn.execute("UPDATE tasks.stop SET was_offered = %s WHERE id = ANY(%s)", (was_offered, start.stops))


def asked(step: str, who: str | None) -> str:
    """The request that started a task again by this step (steps.STEPS), as a stop keeps the two. The Task Manager's review
    of a pull request is a request of its own, which may resolve a conflict too."""
    return steps.REVIEW if step == steps.REVIEW_AGAIN and who == MUXXY else steps.STEPS[step].request


def switched(conn: psycopg.Connection, task_id: str) -> None:
    """Says that the kill switch ended the task, on the cancel it is in, unless a person canceled it. The scheduler
    marks a task after it stopped the run, and the run may have ended first."""
    conn.execute(
        "UPDATE tasks.stop s SET ended_by = %s, ended_who = NULL FROM tasks.task t WHERE t.id = %s "
        f"AND t.status = %s AND s.id = {_IN} AND s.ended_by IS DISTINCT FROM %s",
        (SWITCH, task_id, CANCELED, PERSON),
    )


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


def reworded(conn: psycopg.Connection, task_id: str, before: str | None, own: str | None) -> int | None:
    """The stop a task is in whose issue's words changed, None for one that is not stopped. The stop keeps the words its
    run had, which tells of the edit. own: the new words when Muxxy wrote them itself. They ask for nothing new, so each
    stop that nothing has answered and that had the words from before them (before) has these: the one the task is in, and
    the failure before it when that is a cancel."""
    stop = settle(conn, task_id)
    if stop is not None and own is not None:
        conn.execute(
            "UPDATE tasks.stop SET words = %s WHERE task_id = %s AND answered_at IS NULL AND words = %s",
            (own, task_id, before),
        )
    return stop


def being_split(conn: psycopg.Connection, task_id: str) -> bool:
    """Whether a split of the task's issue is under way, on any stop that nothing has answered: a cancel during a split
    makes a newer stop, and ends no split."""
    going = conn.execute(
        "SELECT 1 FROM tasks.stop WHERE task_id = %s AND splitting_id IS NOT NULL AND answered_at IS NULL LIMIT 1",
        (task_id,),
    ).fetchone()
    return going is not None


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
        if being_split(conn, task_id):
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


def fix(conn: psycopg.Connection, events: Callable[..., dict[str, Any]], key: str) -> list[tuple[int, str]]:
    """Marks an error as fixed on the stop that stands for each stopped task, when that is a stop on this error, and
    returns each stop's id with its task's. One already marked keeps its time and is not returned. All are marked, or
    none is. events: as `read`.

    The stop that stands may have been answered, as when a task was canceled before its next run took a turn. It may
    have no row either, and gets one here. A canceled task whose rows are all cancels may have such a failure."""
    asked = dict(
        conn.execute(
            "SELECT id, status_changed_at FROM tasks.task t WHERE status = ANY(%s) AND (EXISTS "
            f"(SELECT 1 FROM tasks.stop s WHERE s.task_id = t.id AND s.error_key = %s) OR {_IN} IS NULL "
            "OR NOT EXISTS (SELECT 1 FROM tasks.stop s WHERE s.task_id = t.id AND s.status <> %s))",
            (list(STOPPED), key, CANCELED),
        ).fetchall()
    )
    standings = {task_id: standing(*story) for task_id, story in read(conn, events, asked).items()}
    marked = []
    # In one order, so two who mark at once never wait for each other.
    with conn.transaction():
        for task_id, stop in sorted(standings.items()):
            if stop is None or stop.error_key != key or stop.fixed_at is not None:
                continue
            settle(conn, task_id)
            moved = conn.execute("SELECT status_changed_at FROM tasks.task WHERE id = %s", (task_id,)).fetchone()
            if moved is None or moved[0] != asked[task_id]:
                # It started or stopped again since, so that is no longer the stop it is in.
                continue
            # One with no row may have got it since it was read: above, or from another who marked the same error.
            rows = [row for row in saved(conn, [task_id]).get(task_id, []) if row.status != CANCELED]
            stop_id = stop.id or (rows[-1].id if rows else _save(conn, stop))
            # The key once more: a new reason on the same status changes it (`revise`).
            row = conn.execute(
                "UPDATE tasks.stop SET fixed_at = now() WHERE id = %s AND error_key = %s AND fixed_at IS NULL "
                "RETURNING id",
                (stop_id, key),
            ).fetchone()
            if row is not None:
                marked.append((row[0], task_id))
    return sorted(marked)


def _must_be_stopped(conn: psycopg.Connection, task_id: str) -> int:
    """The id of the stop the task is in.

    Raises:
        NotStopped: It is in none.
    """
    stop = settle(conn, task_id)
    if stop is None:
        raise NotStopped("the task is not stopped. Reload the page to see where it stands")
    return stop


def _task(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {_TASK} FROM tasks.task WHERE id = %s", (task_id,)).fetchone()


def _json(value: Any) -> Jsonb | None:
    return None if value is None else Jsonb(value)


def _save_newest(conn: psycopg.Connection, stop: Stop) -> int:
    """Writes the stop the task is in, and returns its id. It comes after every other of the task's, whatever its status
    says: that has the time its writer began, which may be before the writer it waited for."""
    row = conn.execute("SELECT max(at) FROM tasks.stop WHERE task_id = %s", (stop.task_id,)).fetchone()
    last = row[0] if row else None
    return _save(conn, stop if last is None else replace(stop, at=max(stop.at, last)))


def _save(conn: psycopg.Connection, stop: Stop) -> int:
    """Writes a stop, and returns its id."""
    row = conn.execute(
        "INSERT INTO tasks.stop (task_id, at, status, cause, reason_kind, reason_facts, reason, reads_as, error_key, "
        "ended_by, ended_who, runs, limits, words, pr_url, head_sha, work_sha) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            stop.task_id,
            stop.at,
            stop.status,
            stop.cause,
            stop.reason_kind,
            _json(stop.reason_facts),
            stop.reason,
            stop.reads_as,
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
    """The stop a task is in, from its own row and the runs it ended. One whose pull request opened before the row kept
    where that stands takes the commit it opened at."""
    ended = _ended(task, given)
    pr_url = _pull_of(task)
    stop = Stop(
        task_id=task["id"],
        at=task["status_changed_at"],
        status=task["status"],
        **_why(task, ran),
        ended_by=ended.by if ended else None,
        ended_who=ended.who if ended else None,
        runs=[_used(run) for run in ran],
        limits={run["id"]: run["limits"] for run in ran if run["limits"]},
        words=task["words"],
        pr_url=pr_url,
        head_sha=(task["pull_head"] or task["head_sha"]) if pr_url else None,
        work_sha=(task["pull_work"] or task["head_sha"]) if pr_url else None,
    )
    return replace(stop, reads_as=_reads_as(stop, task))


def _reads_as(stop: Stop, task: dict[str, Any]) -> str | None:
    """What the failure reads as by the table. None for a cancel, which is no failure."""
    return None if stop.status == CANCELED else table.reading(stop, task)


def _pull_of(task: dict[str, Any]) -> str | None:
    """The pull request that is the task's work. One that is starting over has none until its run opens the new one."""
    return None if pulls.starting_over(task) else task["pr_url"] or None


def pull_at(conn: psycopg.Connection, task_id: str, pr_url: str) -> Commits | None:
    """Where this pull request of the task's stood when a status last said it, or as it opened when none did. None when
    neither is known."""
    row = conn.execute(
        "SELECT coalesce(pull_head, head_sha), coalesce(pull_work, head_sha) FROM tasks.task "
        "WHERE id = %s AND pr_url = %s AND coalesce(pull_head, head_sha) IS NOT NULL",
        (task_id, pr_url),
    ).fetchone()
    return Commits(*row) if row else None


# end_reason: a run that an error ended has no reason of its own, and keeps that error's type.
_RUN: LiteralString = (
    "id, attempt_no, route_tier, model, turns, spent_usd, base_sha, limits, started_at, stopped_at, ended_at, "
    "coalesce(end_reason, ended_on) AS end_reason"
)


def _ran_since(conn: psycopg.Connection, task: dict[str, Any], since: datetime | None) -> list[dict[str, Any]]:
    """The runs a stop ended, of those that ended since (None: of all the task's): the ones its failure names, by their
    attempt. A run after them, such as the review of a base that may have the work already, stopped nothing. Parallel
    attempts that code from before their numbers were recorded only counted are the last that many.

    A stop that names none ended the last run, and each that was going at the same time, as parallel attempts are. A
    run that ended before the last one began did its work and stopped nothing."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {_RUN} FROM run_service.run WHERE task_id = %s AND ended_at >= coalesce(%s, ended_at) "
            "ORDER BY ended_at DESC, attempt_no DESC",
            (task["id"], since),
        )
        rows = cur.fetchall()
    facts = task["reason_facts"] or {}
    named = facts.get("attempts") or [facts.get("run")]
    if task["reason_kind"] == _NO_ATTEMPT and "attempts" not in facts:
        named = sorted(run["attempt_no"] for run in rows)[-_attempts(_NO_ATTEMPT, facts) :]
    those = [run for run in reversed(rows) if run["attempt_no"] in named]
    if those:
        return those
    if not rows or rows[0]["started_at"] is None:
        return rows[:1]
    last, *earlier = rows
    return [*reversed([run for run in earlier if run["ended_at"] > last["started_at"]]), last]


def _last_runs(conn: psycopg.Connection, task: dict[str, Any]) -> list[dict[str, Any]]:
    """The runs of a stop that no writer recorded. Nothing says when the task left the status before it, so they are
    the task's last ones since the last stop it has a row for, which had those before. A cancel has them only when it
    ended a run, which its reason says."""
    if task["status"] == CANCELED and task["reason_kind"] not in ("run_canceled", "pull_closed_outside"):
        return []
    row = conn.execute("SELECT max(at) FROM tasks.stop WHERE task_id = %s", (task["id"],)).fetchone()
    return _ran_since(conn, task, row[0] if row else None)


def _used(run: dict[str, Any]) -> dict[str, Any]:
    """What a run used, as a stop keeps it. Its minutes are those its agent worked: not its wait for a slot before, nor
    for the parallel attempts beside it after."""
    began, stopped, spent = run["started_at"], run["stopped_at"], run["spent_usd"]
    return {
        "id": run["id"],
        "tier": run["route_tier"],
        "model": run["model"],
        "turns": run["turns"],
        "minutes": round((stopped - began).total_seconds() / 60, 1) if began and stopped else None,
        "usd": str(spent) if isinstance(spent, Decimal) else spent,
        "base_sha": run["base_sha"],
        "end_reason": run["end_reason"],
    }


# Reading a task's stops.

# The columns of a row that `Stop` holds, which are all of them.
_COLUMNS = cast(LiteralString, ", ".join(Stop.__dataclass_fields__))
# What a person did with a review, which may change its verdict (`settled`).
_REVIEWED = (
    "operator_review_claimed",
    "operator_review_submitted",
    "operator_review_released",
    "finding_dismissed",
)
# What each start of a task is told as.
STARTS = ("task_restarted", "task_retried", "task_driven")
# What a canceled task's events say of the work since it stopped, and (USED) what an older run's say it used.
TOLD = (
    "pull_request_opened",
    "pull_request_reviewed",
    "pull_request_checks",
    "pull_request_summary",
    "base_brought_in",
    "task_status_changed",
    *STARTS,
    *_REVIEWED,
)
USED = ("turn_finished", "run_prompt", "run_guidance", "run_finished")


def saved(conn: psycopg.Connection, task_ids: Iterable[str]) -> dict[str, list[Stop]]:
    """The stops each task has a row for, oldest first."""
    found: dict[str, list[Stop]] = {}
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM tasks.stop WHERE task_id = ANY(%s) ORDER BY at, id", (list(task_ids),))
        for row in cur.fetchall():
            found.setdefault(row["task_id"], []).append(Stop(**row))
    return found


def read(
    conn: psycopg.Connection,
    events: Callable[..., dict[str, Any]],
    task_ids: Iterable[str],
    also: tuple[str, ...] = (),
) -> dict[str, Story]:
    """What `standing` reads of each of these tasks, for those that are stopped. events: the event client's read. It is
    asked for canceled tasks, since the newest stop of any other stands whatever came before it, and for runs whose
    record does not say what they used. also: other types of event the caller reads. With any, every stopped task's runs
    and events are read, which `streak` needs too.

    A stop with no row is built from the task's own row, and a canceled task's failure with no row from its last
    `task_status_changed` that says it failed or was left unresolved. Neither is saved: `settle` saves the first before
    the task moves, and `fix` the one it marks."""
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
        if known and known[-1].at >= task["status_changed_at"] and known[-1].status == task["status"]:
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
    heard = list(tasks) if also else canceled
    runs = runs_of(conn, heard)
    unsaid = [task_id for task_id in heard if unsaid_turns(runs.get(task_id, ()))]
    unsaid += [task_id for task_id, ran in unsaved.items() if any(_lacks(run) for run in ran)]
    old = _old_runs(conn, stops)
    unsaid += [task_id for task_id, _ in old.values()]
    used = _used_by(events_of(events, unsaid, USED))
    stops = _with_use(stops, old, used)

    for task_id, known in stops.items():
        if task_id in unsaved:
            known.append(_built(tasks[task_id], [_filled(run, used) for run in unsaved[task_id]]))
    told = events_of(events, heard, tuple(dict.fromkeys((*TOLD, *also))))
    found = {}
    for task_id, known in stops.items():
        ran = _with_turns(runs.get(task_id, []), used)
        failure = _untold(tasks[task_id], known, told.get(task_id, []), ran) if task_id in canceled else None
        if failure is not None:
            # The stop the task is in stays the last, whatever its event's time says.
            known = [*sorted([*known[:-1], failure], key=lambda stop: stop.at), known[-1]]
        found[task_id] = Story(known, ran, told.get(task_id, []))
    return found


def events_of(
    read: Callable[..., dict[str, Any]], task_ids: list[str], types: tuple[str, ...]
) -> dict[str, list[Told]]:
    """These tasks' events of these types, oldest first by their own time: two services that tell of one task may be
    heard in another order."""
    found: dict[str, list[Told]] = {}
    for event in pages.for_tasks(read, task_ids, event_type=",".join(types)):
        says = {**(event.get("payload") or {}), "run_id": event.get("run_id"), "source": event.get("source")}
        at = datetime.fromisoformat(str(event["time_utc"]))
        found.setdefault(event["task_id"], []).append(Told(event["event_type"], at, says))
    return {task_id: sorted(told, key=lambda each: each.at) for task_id, told in found.items()}


def settled(told: Iterable[Told]) -> list[Told]:
    """The events, each review with the verdict that stood. A person who took a review over decides its round, whatever
    the agent said of it, and a round whose every finding they dismissed is clean (run_service/workflows.py). Its
    follow-ups are none of those: they never held the merge. A round they held and gave no verdict on has none, "", since
    nothing says what they found."""
    found: list[Told] = []
    last, held, dismissed = -1, False, set[Any]()

    def came_to(verdict: str, findings: int) -> None:
        if last >= 0:
            review = found[last]
            found[last] = review._replace(says={**review.says, "verdict": verdict, "findings": findings})

    for each in told:
        found.append(each)
        if each.what == "pull_request_reviewed":
            last, dismissed = len(found) - 1, set()
        elif each.what == "operator_review_claimed":
            held = True
        elif each.what == "operator_review_released":
            held = False
        elif each.what == "operator_review_submitted":
            held = False
            came_to(str(each.says.get("verdict")), (each.says.get("kept") or 0) + (each.says.get("findings") or 0))
        elif each.what == "finding_dismissed" and last >= 0 and each.says.get("round") == found[last].says.get("round"):
            dismissed.add(each.says.get("finding"))
            review = found[last].says
            holding, follow_ups = review.get("findings") or 0, set(review.get("follow_ups") or ())
            # The findings are numbered from 1, with the follow-ups among them.
            numbered = set(range(1, holding + len(follow_ups) + 1))
            if holding and numbered - follow_ups <= dismissed:
                came_to("clean", 0)
        elif each.what in STARTS and held:
            # The start took the review from whoever held it.
            held = False
            came_to("", 0)
    if held:
        came_to("", 0)
    return found


def runs_of(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, list[Ran]]:
    """Each task's runs, oldest first."""
    found: dict[str, list[Ran]] = {}
    for task_id, *run in conn.execute(
        "SELECT task_id, id, ended_at, turns, coalesce(end_reason, ended_on), route_tier, spent_usd FROM run_service.run "
        "WHERE task_id = ANY(%s) ORDER BY ended_at",
        (task_ids,),
    ):
        found.setdefault(task_id, []).append(Ran(*run))
    return found


def _untold(task: dict[str, Any], known: Sequence[Stop], told: Sequence[Told], ran: Sequence[Ran]) -> Stop | None:
    """A canceled task's last failure when no row of it is a failure, from the event that told it. None for a task that
    never failed, and for one with a row: an event does not say which row it is of, and a failure with none after one
    with a row takes code from before the table that runs beside this, as for the seconds of a deploy."""
    failures_told = [each for each in told if each.what == "task_status_changed" and each.says.get("to") in STOPPED[:2]]
    if not failures_told or any(stop.status != CANCELED for stop in known):
        return None
    last = _as_told(task, failures_told[-1], told, ran)
    # The task left this failure for the cancel it is in, so it came before that one by either clock.
    return replace(last, at=min(last.at, task["status_changed_at"] - timedelta(microseconds=1)))


def _as_told(task: dict[str, Any], change: Told, told: Sequence[Told], ran: Sequence[Ran]) -> Stop:
    """The stop that this `task_status_changed` told, as far as an event says it."""
    row = {
        "status": change.says["to"],
        "reason_kind": change.says.get("reason_kind"),
        "reason_facts": change.says.get("reason_facts"),
        "status_reason": change.says.get("reason"),
    }
    ended = [run._asdict() for run in ran if run.ended_at <= change.at]
    pr_url = _pull_then(task, told, change.at)
    return Stop(task_id=task["id"], at=change.at, status=row["status"], **_why(row, ended), pr_url=pr_url)


def history(
    conn: psycopg.Connection,
    events: Callable[..., dict[str, Any]],
    task_ids: Iterable[str],
    also: tuple[str, ...] = (),
) -> dict[str, Story]:
    """Every stop of each of these tasks, whatever their status is now: those with a row, and before the first of them
    each that an event told. An event says no more than why the task stopped, so such a stop has no id, runs, limits or
    words. What started the task after it is what the events tell of it (`_answered`). events and also: as `read`, which
    also says what an older run used."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_TASK} FROM tasks.task WHERE id = ANY(%s)", (list(task_ids),))
        tasks = {row["id"]: row for row in cur.fetchall()}
    rows, runs = saved(conn, tasks), runs_of(conn, list(tasks))
    old = _old_runs(conn, rows)
    unsaid = [each for each in tasks if unsaid_turns(runs.get(each, ()))] + [task_id for task_id, _ in old.values()]
    used = _used_by(events_of(events, unsaid, USED))
    rows = _with_use(rows, old, used)
    told = events_of(events, list(tasks), tuple(dict.fromkeys((*TOLD, *also))))
    found = {}
    for task_id, task in tasks.items():
        known, ran, heard = rows.get(task_id, []), _with_turns(runs.get(task_id, []), used), told.get(task_id, [])
        before = [
            _as_told(task, each, heard, ran)
            for each in heard
            if each.what == "task_status_changed"
            and each.says.get("to") in STOPPED
            and each.says.get("to") != each.says.get("from")
            and (not known or each.at < known[0].at)
        ]
        found[task_id] = Story([*_answered(before, known[:1], heard), *known], ran, heard)
    return found


def _answered(before: Sequence[Stop], saved: Sequence[Stop], told: Sequence[Told]) -> list[Stop]:
    """Stops that only events told, each with the start after it. saved: the first stop with a row, if any. A cancel is no
    start: what started the task after it answered the stop before it too. Once the task runs, is ready, stops or closes
    again, whatever started it did so before, so a later start is another stop's. So it is once a task that left its stop
    for the queue is canceled there. A start that no event told, but that a task left its stop for the queue by, is one
    that nobody knows more of."""
    found = []
    later = (*before, *saved)
    for index, stop in enumerate(before):
        since = [each for each in told if each.at > stop.at]
        ends = [each.at for each in later[index + 1 :] if each.status != CANCELED]
        ends += [each.at for each in since if _moved(each) in ("running", "ready", "closed")]
        left = next((each for each in since if _moved(each) in ("queued", "blocked")), None)
        if left is not None:
            ends += [each.at for each in later[index + 1 :] if each.at > left.at]
        until = min(ends, default=None)
        since = [each for each in since if until is None or each.at < until]
        left = left if left in since else None
        start = next((each for each in since if each.what in STARTS), None)
        first = min((each.at for each in (start, left) if each is not None), default=None)
        by = next((each for each in saved if each.status == CANCELED and each.answered_at is not None), None)
        if by is not None and (until is None or by.at < until) and (first is None or first > by.at):
            stop = replace(stop, answered_by=by.answered_by, answered_who=by.answered_who, answered_at=by.answered_at)
        elif start is not None:
            # The planner takes an issue in again by itself, and then no person asked.
            own = start.what == "task_driven" or bool(start.says.get("renewed"))
            who = MUXXY if own else PERSON
            stop = replace(stop, answered_by=_step_told(start), answered_who=who, answered_at=start.at)
        elif left is not None:
            stop = replace(stop, answered_at=left.at)
        found.append(stop)
    return found


def _moved(each: Told) -> str:
    """The status an event says the task moved to, "" for any other event."""
    return str(each.says.get("to") or "") if each.what == "task_status_changed" else ""


def until(story: Story, at: datetime) -> Story:
    """What had happened just before a task was started at this moment, with that start on none of its stops."""
    before = []
    for stop in (each for each in story.stops if each.at <= at):
        if stop.answered_at is not None and stop.answered_at >= at:
            stop = replace(stop, answered_by=None, answered_who=None, answered_at=None, was_offered=None)
        if stop.fixed_at is not None and stop.fixed_at > at:
            stop = replace(stop, fixed_at=None)
        before.append(stop)
    ran = [run for run in story.runs if run.ended_at <= at]
    return Story(before, ran, [each for each in story.told if each.at < at])


def _step_told(start: Told) -> str:
    """The step that a start's event says it was. A retry that kept nothing began from the base."""
    action, resume = start.says.get("action"), start.says.get("resume")
    if start.what == "task_restarted" or "restart" in (action, resume):
        return steps.START_OVER
    if "merge" in (action, resume):
        return steps.MERGE
    if resume == "review":
        return steps.REVIEW_AGAIN
    return steps.RUN_AGAIN if resume == failures.GOES_ON else steps.RUN_FROM_START


def _pull_then(task: dict[str, Any], told: Sequence[Told], at: datetime) -> str | None:
    """The pull request that was the task's work at this moment: the last one it had opened, unless its work began
    again after that. A task that opened none has had the same one all along, as one Muxxy was asked to review."""
    opened = [each for each in told if each.what == "pull_request_opened"]
    if not opened:
        return _pull_of(task)
    then = [each for each in opened if each.at <= at]
    if not then or any(then[-1].at < each.at < at and _began_again(each) for each in told):
        return None
    return then[-1].says.get("pr_url")


def _began_again(each: Told) -> bool:
    """Whether the event says that the task's work began again from nothing: a start over, a retry of one that had no
    pull request yet, or its closed issue opened again."""
    if each.what == "task_status_changed":
        return each.says.get("from") == "closed"
    return each.what == "task_restarted" or "restart" in (each.says.get("action"), each.says.get("resume"))


def _lacks(run: dict[str, Any]) -> bool:
    return run["turns"] is None or run["started_at"] is None or run["base_sha"] is None


def _old_runs(conn: psycopg.Connection, stops: dict[str, list[Stop]]) -> dict[str, tuple[str, dict[str, Any]]]:
    """The runs that these saved stops keep with something missing, by id, each with its task's. A run kept with its
    limits is from after these columns, and lacks only what it never had."""
    of = {
        run["id"]: task_id
        for task_id, known in stops.items()
        for stop in known
        for run in stop.runs
        if run["id"] not in stop.limits
    }
    return {run["id"]: (of[run["id"]], run) for run in _named(conn, list(of)) if _lacks(run)}


def _with_use(
    stops: dict[str, list[Stop]], old: dict[str, tuple[str, dict[str, Any]]], used: dict[str, dict[str, Any]]
) -> dict[str, list[Stop]]:
    """The stops with what their runs used filled in, by the runs' own events."""

    def filled(run: dict[str, Any]) -> dict[str, Any]:
        if run["id"] in old:
            return _used(_filled(old[run["id"]][1], used))
        return run | {"turns": _turns(run["id"], run["turns"], used)}

    return {
        task_id: [replace(stop, runs=[filled(run) for run in stop.runs]) for stop in known]
        for task_id, known in stops.items()
    }


def _used_by(told: dict[str, list[Told]]) -> dict[str, dict[str, Any]]:
    """What each run's own events say it used: the turns it finished, when it began and stopped, and the commit it
    started from. A run that ended by itself says how long it worked. One that was stopped has only its prompt to say
    when it began, which was recorded just before."""
    found: dict[str, dict[str, Any]] = {}
    for each in (event for events in told.values() for event in events):
        run = found.setdefault(str(each.says["run_id"]), {})
        if each.what == "turn_finished":
            run["turns"] = run.get("turns", 0) + 1
        elif each.what == "run_prompt":
            run.setdefault("started_at", each.at)
        elif each.what == "run_finished":
            worked = timedelta(milliseconds=each.says.get("elapsed_ms") or 0)
            run |= {"stopped_at": each.at, "started_at": each.at - worked}
        else:
            run["base_sha"] = each.says.get("base")
    return found


def unsaid_turns(runs: Iterable[Ran]) -> bool:
    """Whether the record of one of these runs does not say how many turns it finished."""
    return any(run.turns is None for run in runs)


def _turns(run_id: str, said: int | None, used: dict[str, dict[str, Any]]) -> int | None:
    return used.get(run_id, {}).get("turns") if said is None else said


def _with_turns(runs: Iterable[Ran], used: dict[str, dict[str, Any]]) -> list[Ran]:
    return [run._replace(turns=_turns(run.id, run.turns, used)) for run in runs]


def _filled(run: dict[str, Any], used: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A run's record with what its events say (`_used_by`) where the record says nothing, as one from before those
    columns does."""
    filled = run | {name: value for name, value in used.get(run["id"], {}).items() if run[name] is None}
    if run["started_at"] is None and filled["stopped_at"] is None:
        # Nothing says when an older run stopped, so it is taken to be when it was recorded.
        filled["stopped_at"] = run["ended_at"]
    return filled


def _named(conn: psycopg.Connection, run_ids: list[str]) -> list[dict[str, Any]]:
    """These runs' records."""
    if not run_ids:
        return []
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {_RUN} FROM run_service.run WHERE id = ANY(%s)", (run_ids,)).fetchall()


# Which stop stands.

# What a run has to do to get past a stop.
_OPENED, _TURN, _REVIEW, _CHECKS, _CONFLICT, _MOVED = "opened", "turn", "review", "checks", "conflict", "moved"
# What it has to do on a pull request, by the condition the stop fell in. A stop on any other needs only a fix that was
# pushed or a review's verdict.
_ON_A_PULL_REQUEST = {
    conditions.FINDINGS: _REVIEW,
    conditions.FIX_UNFINISHED: _REVIEW,
    conditions.CHECK_FAILING: _CHECKS,
    conditions.CONFLICT: _CONFLICT,
}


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


def streak(stops: Sequence[Stop], runs: Sequence[Ran] = (), told: Sequence[Told] = ()) -> list[Stop]:
    """The stops on the condition of the one that stands, since the task last got past it, oldest first and with that one
    last. Empty when none stands. An outage neither counts in nor breaks the streak of another condition. An edit of the
    issue starts a new one, for a condition that words can change."""
    stands = standing(stops, runs, told)
    if stands is None:
        return []
    condition = table.condition_of(stands)
    words = conditions.CONDITIONS[condition].words
    found = [stands]
    failures_before = [stop for stop in stops[: stops.index(stands)] if stop.status != CANCELED]
    cut_off: set[str] = set()
    for stop in reversed(failures_before):
        fell_in = table.condition_of(stop)
        if fell_in == conditions.SYSTEM_DOWN and condition != conditions.SYSTEM_DOWN:
            # Its runs ended on the outage, whatever they did first, so they got past nothing.
            cut_off |= {str(run["id"]) for run in stop.runs}
            continue
        since = [each for each in stops[stops.index(stop) + 1 :] if each.at <= found[0].at]
        then = found[0].at
        ran = [run for run in runs if run.ended_at <= then and run.id not in cut_off]
        heard = [each for each in told if each.at <= then]
        edited = words and None not in (stop.words, found[0].words) and stop.words != found[0].words
        if fell_in != condition or edited or _got_past(stop, since, ran, heard):
            break
        found.insert(0, stop)
    return found


# What ran out, by the reading of the stop, as a run names what it used. Any other stop is judged by its turns.
_RAN_OUT = {
    "max_minutes": "minutes",
    "time_limit": "minutes",
    "spend_limit": "usd",
    "spend_limit_used": "usd",
    "fix_spend_used": "usd",
    "run_cleanup_failed": "usd",
}


def tried(stop: Stop, after: Sequence[dict[str, Any]]) -> bool:
    """Whether what started the task again after this stop was tried, for a task canceled since. after: the runs since,
    as a stop keeps them (`_used`), oldest first. The last one tried it when it used at least as much of what ran out as
    the run before it. When neither is known it counts as tried, since a wrong button costs a run."""
    if not after:
        return False
    used = _RAN_OUT.get(stop.reads_as or table.reading(stop), "turns")
    before, now = (stop.runs[-1].get(used) if stop.runs else None), after[-1].get(used)
    return before is None or now is None or Decimal(str(now)) >= Decimal(str(before))


def _got_past(stop: Stop, later: Sequence[Stop], runs: Sequence[Ran], told: Sequence[Told]) -> bool:
    """Whether the task's work went past what stopped it, by the stops, the runs and the events after it."""
    if any(each.answered_by == steps.START_OVER for each in (stop, *later)):
        return True
    since = [each for each in told if each.at > stop.at]
    if any(_began_again(each) for each in since):
        # A start over that no stop kept: from before the table, or of a task that had closed since.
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
    reviews = [each for each in settled(told) if each.what == "pull_request_reviewed" and each.at > stop.at]
    if asks == _MOVED:
        return bool(fixes or reviews)
    # A fix run asked to resolve a conflict that pushed one resolved it, and a review runs on a branch that holds its
    # base's newest work (run_service/base_activities.py).
    if asks == _CONFLICT and any(each.says.get("asked") == "conflict" for each in fixes):
        return True
    passed = [each for each in reviews if each.says.get("verdict") == "clean"]
    if asks == _CHECKS:
        passed = [each for each in since if each.what == "pull_request_checks" and each.says.get("state") == "passed"]
    return any(_newer(stop, later, each, told) for each in passed)


def _asks(stop: Stop) -> str:
    """What a run has to do to get past this stop."""
    condition = table.condition_of(stop)
    if stop.pr_url:
        return _ON_A_PULL_REQUEST.get(condition, _MOVED)
    return _OPENED if condition in (conditions.TOO_BIG, conditions.ISSUE_TEXT) else _TURN


def _same_way(run: Ran, stop: Stop) -> bool:
    """Whether the run ended as what made the stop did, such as on the same outage: as one of the runs it ended, or on
    the stop's own cause, which a check after the run may have found."""
    ends = {_met(each.get("end_reason")) for each in stop.runs} | {_met(stop.cause)}
    return bool(ends & {_met(run.end_reason)} - {""})


def _met(end: str | None) -> str:
    """What a run met when it ended for this reason, as one name for the several a failure has: the reason of the run,
    and the kind of the stop that every run came to. An end that no cause knows is its own. Empty for one that says
    nothing, and for a run that did its work, which met nothing."""
    if end in failures.DID_ITS_WORK:
        return ""
    cause = failures.CAUSES.get(end or "")
    return (cause.system or cause.diagnosis if cause else "") or end or ""


def _newer(stop: Stop, later: Sequence[Stop], passed: Told, told: Sequence[Told]) -> bool:
    """Whether what passed was the work as changed since the stop. A commit that only brought the base in changed none
    of it, so the same work passed there. Nor did one that a review or a check named before the stop: the row of an older
    task may hold only the commit its pull request opened at. With no commit to compare, only a fix says so."""
    then = {stop.work_sha, stop.head_sha, *(each.says.get("head_sha") for each in told if each.at <= stop.at)} - {None}
    # The cancel after it says which commit last changed the work: one from before the stop, whatever the head is now,
    # is the work that stopped.
    after = next((each for each in later if each.at >= passed.at and each.work_sha), None)
    if after is not None and after.work_sha in then:
        return False
    since = [each for each in told if each.at > stop.at]
    stands = [each for each in since if each.what == "base_brought_in" and each.says.get("review_stands")]
    if then and passed.says.get("head_sha") not in then | {each.says.get("head_sha") for each in stands}:
        return True
    fixes = [each for each in since if each.what == "pull_request_summary" and each.says.get("changed") is True]
    return any(fix.at <= passed.at for fix in fixes)
