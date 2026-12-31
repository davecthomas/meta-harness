"""The task service's Postgres store and the task state machine."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, LiteralString, cast

import psycopg
from psycopg.rows import DictRow, TupleRow, dict_row
from psycopg.types.json import Jsonb

from meta_harness import access_levels, auth, code_hosts, owners, said, shown, sorting
from meta_harness.stop_steps import steps, stops
from meta_harness.stop_steps.checked import Checked, Seen
from meta_harness.supervisor import failures, pulls
from meta_harness.supervisor.goals import GoalEnd
from meta_harness.tasks import health_impact as impact, kinds
from meta_harness.scheduler import holds
from meta_harness.supervisor import standing
from meta_harness import display
from meta_harness import errors

if TYPE_CHECKING:
    from meta_harness.run_service.task_activities import Limits

TASK_TYPES = {"bug", "feature", "refactor", "dependency", "test", "security", "docs", "plan", "review", "fix", "smoke"}
# A deploy's own check that tasks still run (smoke.py): only a service creates one, and the lists a person
# reads leave them out unless asked.
SERVICE_TASK_TYPES = {"smoke"}
# Only the meta-harness creates these.
INTERNAL_TASK_TYPES = {"review", "fix"}
# These may name no acceptance check: a planning task's result is its issue drafts, and a smoke task passes by
# ending closed. So may a goal's task a service creates: the planner's for an issue it sized and ran with its
# gap shown, whose run asks the agent to run the repo's tests. Every other task says what shows it is done.
CHECKLESS_TASK_TYPES = {"plan", "smoke"}
COMPLEXITIES = {"low", "medium", "high"}

# Each status and the statuses `set_status` may move it to. closed is the end. failed and canceled end the task's
# workflow, and so do ready and review_unresolved. A task that stopped starts again only through a start that takes a
# Checked (stop_steps/checked.py), or one that `renew_decided`, `reopen` and `recover` name.
TRANSITIONS: dict[str, set[str]] = {
    # closed: a task sent back to its pull request, which merged outside Muxxy before the task started again.
    "queued": {"running", "blocked", "canceled", "closed"},
    "blocked": {"queued", "canceled"},
    "running": {"queued", "taken_over", "ready", "review_unresolved", "closed", "failed", "canceled"},
    "taken_over": {"running", "closed", "canceled"},
    "ready": {"closed", "canceled"},
    "review_unresolved": {"closed", "canceled"},
    "closed": set(),
    # closed: a failed task whose work other merged work covers (the planner's covered.py).
    # canceled: a person ended a failed task the Task Manager would run again (request_cancel).
    "failed": {"closed", "canceled"},
    "canceled": set(),
}
# Statuses a task does not leave by itself, and a cancel has nothing to stop in.
TERMINAL = set(shown.OVER)
# The statuses an operator may retry a task from, and may ask for its pull request's merge from. A ready task's retry
# sends it back through its review loop, as the Task Manager's Retry button for it says (supervisor/moves.py): its
# wait starts again a check that stopped, and the review that passed stands at the same commit.
RETRYABLE = ("ready", "review_unresolved", "failed", "canceled")
MERGEABLE = ("ready", "review_unresolved")
# A task with a pull request not worth finishing may be started over: its pull request is closed, and it runs
# fresh from the current base.
RESTARTABLE = ("ready", "review_unresolved", "failed", "canceled")
COLUMNS = (
    "id, caller, external_ref, repo, task_type, parent_task_id, goal_id, depends_on, priority, title, description, "
    "acceptance_checks, paths, complexity, max_tier, max_usd, pin, status, status_reason, cancel_requested, owner, "
    "pr_url, head_sha, created_at, updated_at, attempts, waiting_on, retries, resume, review_claimed_by, "
    "status_changed_at, status_revision, recoveries, spent_carried_usd, drives, name, resume_by, "
    "stopped_by_switch, goal_ended, restart_retries, reason_kind, reason_facts, reads, reason_author, "
    "work_began_at, waits_on, "
    "kind"
)
# What a count of many tasks reads of each: which it is, whose, where and when, how it stands, and its pull request.
# It is served as it is stored, so it holds no spend, which some who read a task may not see (owners.hide_spend).
BRIEF = "id, goal_id, repo, title, status, pr_url, created_at"
# A task's short name: at most this many words and characters, so it fits where an id did.
NAME_WORDS = 4
NAME_CHARS = 28
# Words that join two others. A name that ends on one reads as cut off.
JOINING_WORDS = (
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "of", "on", "or", "per", "the", "to",
    "vs", "with", "without",
)  # fmt: skip


def ends_on_joining_word(name: str) -> bool:
    """Whether a name ends on a word that joins two others, as a name cut mid-phrase does."""
    words = str(name or "").strip(" .:;,").lower().split()
    return bool(words) and words[-1] in JOINING_WORDS


# Tasks older than this get no name: their work is long over, and a page shows their title.
NAMED_DAYS = 30
# The most times the supervisor sends one parked task back by itself, for its merge or through its review
# loop, between an operator's retries. Past it the task waits for an operator.
MAX_DRIVES = 3
# How often the supervisor retries a task that failed because the worker restarted. Such a retry is not one of
# its drives, so it has a count and a cap of its own.
MAX_RESTART_RETRIES = 5
# The most times the supervisor sends one task back to the queue after finding no workflow behind it. Past
# it the task fails, for an operator: something ends its workflows, and another try would end the same way.
MAX_RECOVERIES = 3
# The most repos a task's runs read besides their own: each is a clone before its sandbox starts.
MAX_READS = 20


class TaskError(errors.NotNow, ValueError):
    """A request the task service refuses as the task stands. The message says why."""


class StatusChanged(TaskError):
    """A move asked for from the task as somebody read it found it moved since (set_status only_from and seen)."""


class Invalid(TaskError):
    """A task that cannot be created as it was sent: the sender changes it."""

    answers_with = 422


class NotFound(errors.NotThere, LookupError):
    """No task has that id or reference, or it is not the caller's to see. `ref` is what was asked for."""

    def __init__(self, ref: object = "") -> None:
        super().__init__("no such task")
        self.ref = ref


@dataclass
class NewTask:
    external_ref: str
    repo: str
    task_type: str
    priority: int
    title: str
    description: str
    acceptance_checks: list[str]
    parent_task_id: str | None = None
    goal_id: str | None = None
    depends_on: list[str] | None = None
    paths: list[str] | None = None
    complexity: str | None = None
    max_tier: str | None = None
    max_usd: Decimal | None = None
    pin: str | None = None
    # The repos its runs read besides their own, cloned read-only at /repos/<owner>/<name>.
    reads: list[str] | None = None
    # What the task is for beside its type (tasks/kinds.py), set once here: "" for an ordinary task.
    kind: str = ""
    # For the fix of a document that becomes a new file: the text its pull request's first commit adds at its path.
    seed: str | None = None
    # For the review and fix, or the review alone, of a pull request Muxxy did not open (kinds.ADOPTED): that pull
    # request, the task's from the moment it is made.
    pr_url: str | None = None
    # The hash of its issue's title and body, as the tracker returned them (planner/copies.py issue_words). None from a
    # caller with no issue, and from one that read none.
    words: str | None = None


def _pr_repo(pr_url: str) -> str:
    """The repo a pull request URL names, in lower case, or "" for a URL that names no GitHub pull request."""
    try:
        return code_hosts.pr_number(pr_url)[0].lower()
    except code_hosts.CodeHostError:
        return ""


def new_task_id() -> str:
    return f"t-{uuid.uuid4().hex[:12]}"


def check(task: NewTask, *, internal: bool) -> None:
    if task.task_type not in TASK_TYPES:
        raise Invalid(f"task_type {task.task_type!r} is not one of {sorted(TASK_TYPES)}")
    if task.task_type in (INTERNAL_TASK_TYPES | SERVICE_TASK_TYPES) and not internal:
        raise Invalid(f"only Muxxy creates {task.task_type} tasks")
    if task.task_type in INTERNAL_TASK_TYPES and not task.parent_task_id:
        raise Invalid(f"a {task.task_type} task needs parent_task_id")
    if task.kind and task.kind not in kinds.KINDS:
        raise Invalid(f"kind {task.kind!r} is not one of {sorted(kinds.KINDS)}")
    if (task.kind or task.seed is not None) and not internal:
        raise Invalid("only Muxxy creates a task with a kind or a seed")
    if task.seed is not None and (task.kind != kinds.DOCUMENT_FIX or len(task.paths or []) != 1):
        raise Invalid(f"only a {kinds.DOCUMENT_FIX} task with one path has a seed")
    if (task.pr_url is not None) != (task.kind in kinds.ADOPTED):
        raise Invalid(f"a {' or '.join(kinds.ADOPTED)} task names its pull request, and no other task is made with one")
    if task.pr_url is not None and _pr_repo(task.pr_url) != task.repo.lower():
        raise Invalid(f"{task.pr_url} is not a pull request of {task.repo}")
    if len(task.reads or []) > MAX_READS:
        raise Invalid(
            f"a task reads at most {MAX_READS} repos besides its own, and this one names {len(task.reads or [])}: "
            "name fewer"
        )
    if task.complexity is not None and task.complexity not in COMPLEXITIES:
        raise Invalid(f"complexity {task.complexity!r} is not one of {sorted(COMPLEXITIES)}")
    # The planner may make a goal's issue with no checks a task: its issue was sized and runs with the gap shown.
    checkless_goal_task = internal and task.goal_id is not None
    if not task.acceptance_checks and task.task_type not in CHECKLESS_TASK_TYPES and not checkless_goal_task:
        raise Invalid(f"a {task.task_type} task needs at least one acceptance check")


def create(conn: psycopg.Connection, caller: str, task: NewTask, *, internal: bool = False) -> tuple[dict, bool]:
    """Create a task, or return the caller's existing one with that external_ref. Returns (task, created)."""
    check(task, internal=internal)
    status = "blocked" if task.depends_on else "queued"
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, parent_task_id, goal_id, depends_on, "
            f"priority, title, description, acceptance_checks, paths, complexity, max_tier, max_usd, pin, status, reads, "
            f"kind, seed, pr_url, words) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            f"%s, %s, %s, %s, %s) "
            f"ON CONFLICT (caller, external_ref) DO NOTHING RETURNING {COLUMNS}",
            (
                new_task_id(),
                caller,
                task.external_ref,
                task.repo,
                task.task_type,
                task.parent_task_id,
                task.goal_id,
                task.depends_on or [],
                task.priority,
                task.title,
                task.description,
                Jsonb(task.acceptance_checks),
                task.paths or [],
                task.complexity,
                task.max_tier,
                task.max_usd,
                task.pin,
                status,
                task.reads or [],
                task.kind,
                task.seed,
                task.pr_url,
                task.words,
            ),
        )
        row = cur.fetchone()
        if row is not None:
            return _jsonable(row), True
        cur.execute(
            f"SELECT {COLUMNS} FROM tasks.task WHERE caller = %s AND external_ref = %s", (caller, task.external_ref)
        )
        return _jsonable(cur.fetchone()), False


def clean_name(name: str) -> str:
    """A short name as it is stored: single spaces, no quotes or closing period. Raises TaskError for one that
    is empty or too long to stand where an id did."""
    cleaned = " ".join(str(name or "").replace('"', "").replace("`", "").split()).strip(" .:;,")
    if not cleaned:
        raise Invalid("a task's name needs at least one word; send two to four that say what the task does")
    if len(cleaned.split()) > NAME_WORDS or len(cleaned) > NAME_CHARS:
        raise Invalid(f"the name {cleaned!r} is too long: send at most {NAME_WORDS} words and {NAME_CHARS} characters")
    if ends_on_joining_word(cleaned):
        raise Invalid(f"the name {cleaned!r} ends on a joining word: send a name that ends on a noun or a verb")
    return cleaned


def unnamed(conn: psycopg.Connection, limit: int = 60) -> tuple[list[dict], dict[str, list[str]]]:
    """The newest tasks with no name yet, or a name that ends on a joining word, and the names already taken in each of their goals. Review and fix
    runs and deploys' smoke tasks are never named: a person does not follow them by name."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT id, goal_id, title, task_type FROM tasks.task WHERE (name IS NULL OR lower(substring(trim(both ' .:;,' from name) from '[^ ]+$')) = ANY(%s)) "
            "AND task_type NOT IN ('review', 'fix', 'smoke') AND created_at > now() - make_interval(days => %s) "
            "ORDER BY created_at DESC LIMIT %s",
            (list(JOINING_WORDS), NAMED_DAYS, limit),
        )
        found = cur.fetchall()
        goals = sorted({t["goal_id"] for t in found if t["goal_id"]})
        cur.execute(
            "SELECT goal_id, name FROM tasks.task WHERE goal_id = ANY(%s) AND name IS NOT NULL ORDER BY name",
            (goals,),
        )
        taken: dict[str, list[str]] = {}
        for row in cur.fetchall():
            taken.setdefault(row["goal_id"], []).append(row["name"])
    return found, taken


def set_waits_on(conn: psycopg.Connection, task_id: str, refs: list[str] | None) -> dict:
    """Record the issues a blocked task still waits for (`depends_on` keeps every issue it waited for), or those a
    stopped one waits for because they make a change its work needs first (planner/first_changes.py). For a stopped one,
    an empty list says every issue it waited for closed, and null that this stop waits on none. set_status clears it
    when a task stops, so it always speaks of the stop the task is in."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"UPDATE tasks.task SET waits_on = %s WHERE id = %s RETURNING {COLUMNS}", (refs, task_id))
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        return _jsonable(row)


# A task in one of these runs next from the text it has then, so an edit of its issue still counts.
TAKES_TEXT = (*RETRYABLE, "queued", "blocked")


@dataclass(frozen=True)
class IssueText:
    """What a task says from what its issue says (planner/issue_task.py), with every issue it waits for and the hash of the
    issue's words. own: the words are ones Muxxy wrote in the issue itself, which ask for nothing new."""

    title: str
    description: str
    acceptance_checks: list[str]
    paths: list[str]
    depends_on: list[str]
    words: str
    own: bool


def take_text(conn: psycopg.Connection, task_id: str, seen: Seen, text: IssueText) -> tuple[dict, int | None]:
    """Gives a task that is not running its issue's text as it is now, for its next run. Its size, spend limit and tier
    stay: a step may have set them. Returns the task and the stop it is in when the issue's words changed, which keeps
    the hash of the words its run had.

    Raises:
        StatusChanged: The task moved since it was read, or it runs or has closed.
    """
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _moving(conn, task_id, "status, status_changed_at, retries, pr_url, words")
        if row is None:
            raise NotFound(task_id)
        if row["status"] not in TAKES_TEXT or seen.moved(Seen.of(row)):
            raise StatusChanged("the task moved after it was read, so it keeps the text it has")
        cur.execute(
            "UPDATE tasks.task SET title = %s, description = %s, acceptance_checks = %s, paths = %s, depends_on = %s, "
            f"words = %s, updated_at = now() WHERE id = %s RETURNING {COLUMNS}",
            (
                text.title,
                text.description,
                Jsonb(text.acceptance_checks),
                text.paths,
                text.depends_on,
                text.words,
                task_id,
            ),
        )
        taken = cur.fetchone()
        assert taken is not None  # the row is locked
        if text.words == row["words"]:
            return _jsonable(taken), None
        return _jsonable(taken), stops.reworded(conn, task_id, row["words"], text.words if text.own else None)


def pull_stands(conn: psycopg.Connection, task_id: str, pr_url: str, pull: stops.Commits) -> bool:
    """Keeps where the pull request that a parked task waits at stands now, and returns whether that changed anything.
    A later stop of the task, such as a cancel, says it. The stop the task is in keeps the commits it was made at.

    Nothing changes once the task has another pull request or has started again: its workflow says where it stands
    then."""
    with conn.transaction():
        if _moving(conn, task_id, "id") is None:
            raise NotFound(task_id)
        kept = conn.execute(
            "UPDATE tasks.task SET pull_head = %s, pull_work = %s WHERE id = %s AND pr_url = %s AND status = ANY(%s) "
            "AND (pull_head, pull_work) IS DISTINCT FROM (%s, %s)",
            (pull.head, pull.work, task_id, pr_url, list(MERGEABLE), pull.head, pull.work),
        )
    return kept.rowcount > 0


def set_name(conn: psycopg.Connection, task_id: str, name: str) -> dict:
    """Give a task its short name. A name another task of its goal has gets a number after it, so a name
    says which task within a goal."""
    cleaned = clean_name(name)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT goal_id FROM tasks.task WHERE id = %s", (task_id,))
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        chosen = cleaned
        if row["goal_id"]:
            # One naming at a time per goal, so two tasks never take the same name.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"task-name:{row['goal_id']}",))
            cur.execute(
                "SELECT lower(name) AS name FROM tasks.task WHERE goal_id = %s AND id <> %s AND name IS NOT NULL",
                (row["goal_id"], task_id),
            )
            taken = {r["name"] for r in cur.fetchall()}
            number = 2
            while chosen.lower() in taken:
                chosen = f"{cleaned} {number}"
                number += 1
        cur.execute(f"UPDATE tasks.task SET name = %s WHERE id = %s RETURNING {COLUMNS}", (chosen, task_id))
        return _jsonable(cur.fetchone())


# Where a task sent back to the queue goes on at its pull request: back through its review, to its merge, or to close
# it and start over (run_service/workflows.py _resume). A task keeps its pull request for these and no other.
ON_PULL_REQUEST = ("review", "merge", "restart")
# What a cancel left on a task that starts again: nobody asks for it any more.
NOT_CANCELED: LiteralString = "cancel_requested = false, cancel_by = NULL, cancel_who = NULL, "
# Where a task sent back to the queue starts afresh from the base: a new first run, or a start over. Its earlier runs
# are no part of the work it begins.
AFRESH = (None, "restart")


def _moving(conn: psycopg.Connection, task_id: str, columns: LiteralString) -> dict[str, Any] | None:
    """These columns of a task that its caller is about to move, with the task's row locked until the caller's
    transaction ends. None for no such task. Every function here that changes a task's status takes the task through
    this, so the stop it leaves has its row first (stop_steps/stops.py settle), whatever code stopped it."""
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(f"SELECT {columns} FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,)).fetchone()
    if row is not None:
        stops.settle(conn, task_id)
    return row


# What a start of a stopped task reads of it: everything that says what was offered for it then (stop_steps/noted.py).
_STOPPED_AS: LiteralString = f"{COLUMNS}, words, pull_head, pull_work"


def held_to_start(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The task's row for a start of it, locked until the caller's transaction ends (stop_steps/checked.py check). None
    for no such task."""
    return _moving(conn, task_id, _STOPPED_AS)


def _next_work(row: dict[str, Any], resume: str | None) -> tuple[str | None, LiteralString]:
    """The one rule for the work a task carries back to the queue, for every send-back: renew, reopen, requeue,
    drive and recover. row is the task as it stands, with its pr_url and resume; resume is where the send-back asks
    its next workflow to go on. Returns where it goes on, and the part of the update that clears the pull request
    when the task leaves it behind and marks when new work began.

    - Back through its review, or to its merge: the task keeps its pull request, which is the work. The workflow ends
      the task merged when it has merged, and starts a new first run when it was closed.
    - Started over: the task keeps the old pull request only until its run records the new one (set_status). A
      send-back before then starts it over again, since a retry would go on at the pull request a person dropped.
    - Anything else is new work, from the base or from its last run's work: a reopened task, whose pull request
      merged, and one that had none. It carries no pull request into that work. Otherwise everything that reads
      pr_url as the task's pull request would take the old one for the new work's: the Task Manager would end the
      task as merged, a retry would resume at it, and Merge, Start over, the tracker and the console would name it.
      The old one stays in the task's events (pull_request_opened, pull_request_merged).

    A send-back that starts afresh (AFRESH) sets work_began_at. A later retry after a failure that was not the work's
    goes on only from a run that ended after it (run_service resume_state). Otherwise a recovery before the new
    work's first run would go on from the run before the send-back: for a reopened task, the work of the pull
    request that merged; after a retry on a stronger model or after the work's own failure, the work set aside."""
    if resume == "review" and pulls.starting_over(row) and row.get("pr_url"):
        resume = "restart"
    carries: LiteralString = (
        "" if resume in ON_PULL_REQUEST else "pr_url = NULL, head_sha = NULL, pull_head = NULL, pull_work = NULL, "
    )
    if resume in AFRESH:
        carries += "work_began_at = now(), "
    return resume, carries


def _remake(
    cur: psycopg.Cursor[DictRow], task_id: str, task: NewTask, row: dict[str, Any], reason: str, resume: str | None
) -> dict:
    """Make the task over from what its issue says now and send it back to the queue: renew and reopen differ only in
    which tasks they take, the reason and where the next workflow goes on. Its tries, spend and fix rounds start
    from nothing, as after a person's retry. person_retries counts the new go too: a failed check is re-run once
    for each go at the task (run_service/checks_again.py earlier), and new work's checks are new."""
    resume, carries = _next_work(row, resume)
    cur.execute(
        "UPDATE tasks.task SET status = %s, status_reason = %s, reason_kind = NULL, reason_facts = NULL, "
        f"reason_author = NULL, resume = %s, resume_by = NULL, {carries}"
        f"retries = retries + 1, person_retries = person_retries + 1, {NOT_CANCELED}"
        "stopped_by_switch = false, goal_ended = '', waiting_on = NULL, updated_at = now(), "
        "status_changed_at = now(), status_revision = status_revision + 1, "
        "spent_carried_usd = 0, drives = 0, restart_retries = 0, security_fixes = 0, security_fix_subject = NULL, "
        "title = %s, description = %s, acceptance_checks = %s, paths = %s, goal_id = %s, repo = %s, task_type = %s, "
        "priority = %s, complexity = coalesce(%s, complexity), max_usd = coalesce(%s, max_usd), depends_on = %s, "
        f"reads = %s, words = %s WHERE id = %s RETURNING {COLUMNS}",
        (
            "blocked" if task.depends_on else "queued",
            reason,
            resume,
            task.title,
            task.description,
            Jsonb(task.acceptance_checks),
            task.paths or [],
            task.goal_id,
            task.repo,
            task.task_type,
            task.priority,
            task.complexity,
            task.max_usd,
            task.depends_on or [],
            task.reads or [],
            task.words,
            task_id,
        ),
    )
    updated = cur.fetchone()
    assert updated is not None
    impact.record(cur.connection, updated)
    return _jsonable(updated)


# A task in one of these has ended short of its issue: what is submitted for the issue again replaces what the
# task was made from.
RENEWABLE = ("canceled", "failed")


def renew(
    conn: psycopg.Connection, start: Checked, task: NewTask, person: str | None = None
) -> tuple[dict, str] | None:
    """Make a canceled or failed task over from what its issue says now, and send it back to the queue: its
    title, description, acceptance checks, paths, goal, repo, reads and priority are the submitted ones, and its size
    and spend limit too when submitted. Returns (task, previous status), or None when the task is not one to
    renew (it is running, waiting on someone, or done).

    A task with a pull request keeps it and resumes at its review, as a retry does: the workflow goes on with
    one still open, ends the task when it has merged, and starts a new first run when it was closed unmerged.

    An issue is one task, by its ref. So an issue edited after its first task ended, or taken in by another
    goal, would otherwise run again from the text it had the first time.

    A coding task the kill switch stopped is not renewed for the same goal: it stays stopped until a person
    retries it. A planning task is, since Plan again may submit the same ref.

    start: checked in this transaction. person: who asked for it, None when Muxxy took the issue in by itself. The stop
    it answers keeps it."""
    return _renew(conn, start.row, task, start.who, person)


def renew_decided(
    conn: psycopg.Connection, task_id: str, task: NewTask, actor: str, person: str | None = None
) -> tuple[dict, str] | None:
    """`renew` with no Checked, for a task that something other than its stop starts again: a plan made it, another goal
    took its issue in, or a person added the issue back or undid its split."""
    with conn.transaction():
        row = held_to_start(conn, task_id)
        return None if row is None else _renew(conn, row, task, actor, person)


def _renew(
    conn: psycopg.Connection, row: dict[str, Any], task: NewTask, actor: str, person: str | None
) -> tuple[dict, str] | None:
    if row["status"] not in RENEWABLE:
        return None
    if row["stopped_by_switch"] and row["task_type"] != "plan" and row["goal_id"] == task.goal_id:
        return None
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        reason = f"{actor} remade it from its issue's current text"
        renewed = _remake(cur, row["id"], task, row, reason, "review" if row["pr_url"] else None)
        # New words are what the table of a stopped task's steps waits for, so nobody asks whether it offered those.
        same = task.words is not None and task.words == row["words"]
        stops.answer(conn, row["id"], _answers(renewed["resume"]), person or stops.MUXXY, row if same else None)
        return renewed, row["status"]


# The status a task ends in when its issue is closed: its pull request merged, or its work was covered.
REOPENABLE = ("closed",)


def reopen(conn: psycopg.Connection, task_id: str, task: NewTask, actor: str) -> tuple[dict, str]:
    """Put a closed task back in the queue from what its issue says now, because the issue was opened again.

    The task keeps its id and external ref, so its new pull request closes the issue again. It starts a new first
    run with no pull request: the one it had merged, and was the earlier work's (_next_work). That pull request and
    the earlier runs and events stay in its history. Returns (task, previous status). Raises TaskError for a task in
    any other status, and NotFound for no such task."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _moving(conn, task_id, "status, pr_url, resume, kind")
        if row is None:
            raise NotFound(task_id)
        if row["status"] not in REOPENABLE:
            raise TaskError(f"reopen takes only a closed task, and this one is {row['status']}")
        if kinds.adopted(row):
            # Its pull request is its work, and it merged: a new first run would start new work from the base.
            raise TaskError("a task on a pull request Muxxy did not open ends when that pull request merges")
        reason = f"{actor} reopened it: its issue was opened again"
        reopened = _remake(cur, task_id, task, row, reason, None)
        # A task that had stopped before it closed starts its work over: that stop is never why it is stopped again.
        stops.answer(conn, task_id, steps.START_OVER, stops.MUXXY)
        return reopened, row["status"]


def get(conn: psycopg.Connection, task_id: str) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM tasks.task WHERE id = %s", (task_id,))
        row = cur.fetchone()
    # A task of a goal a console user does not own is, to them, no task at all (owners.py).
    if row is None or not owners.sees_goal(conn, row["goal_id"]):
        raise NotFound(task_id)
    return _jsonable(row)


def rows_of(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, dict]:
    """These tasks' rows by id, as `get` gives them, with what the row keeps for a stop: the hash of the issue's words
    and where the pull request stands (stop_steps/stops.py). A task that is not there is left out. It asks nothing about
    who may see them, so it is for the deployment's own work, or for the tasks of a goal its caller has loaded for whoever
    is asking."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_STOPPED_AS} FROM tasks.task WHERE id = ANY(%s)", (task_ids,))
        return {row["id"]: _jsonable(row) for row in cur.fetchall()}


def as_got(row: dict[str, Any]) -> dict[str, Any]:
    """A row of `_moving`'s as `rows_of` gives it, for a reader that has it once its lock is gone."""
    return _jsonable(dict(row))


def hold(conn: psycopg.Connection, task_id: str) -> dict:
    """The task's status, its pull request and what it waits on now, its row held until the caller's transaction ends,
    for a press that decides by them. Whatever moves a task takes its row first and its approval's (approvals.py) after
    it, so two presses at once go one after the other.

    Raises:
        NotFound: There is no such task.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            "SELECT status, pr_url, waits_on FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,)
        ).fetchone()
    if row is None:
        raise NotFound(task_id)
    return row


def get_to_change(conn: psycopg.Connection, task_id: str) -> dict:
    """The task, for whoever is asking to change it: cancel, retry, restart, message, answer its review or its budget.
    Every write that names a task loads it here, since the row rules hold reads only (row_rules.py).

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They read its goal and may not change it. The error says who can.
    """
    return _held(conn, task_id, access_levels.CHANGE)


def get_to_approve(conn: psycopg.Connection, task_id: str) -> dict:
    """The task, for whoever is asking to approve a change of it that waits for them: its pull request's merge, or
    its workflow change's push.

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They read its goal and may not approve it. The error says who can.
    """
    return _held(conn, task_id, access_levels.APPROVE)


def get_spend(conn: psycopg.Connection, task_id: str) -> dict:
    """The task, for whoever is asking to see what it spent: spend stays the owner's on a goal the Muxxy devs share
    (access_levels.SPEND_STAYS_OWNERS).

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They read its goal and not its spend. The error says who sees it.
    """
    task = get(conn, task_id)
    goal, found = owners.goal_access(conn, task["goal_id"])
    if not found.spend:
        raise auth.NotAllowed(*owners.why_no_spend(goal or {}))
    return task


def _held(conn: psycopg.Connection, task_id: str, wanted: str) -> dict:
    """The task, when whoever is asking may do what they want with its goal (access_levels.LEVELS)."""
    task = get(conn, task_id)
    goal, found = owners.goal_level(conn, task["goal_id"])
    if not access_levels.at_least(found, wanted):
        raise auth.NotAllowed(*owners.why_not(goal or {}, wanted))
    return task


def seed(conn: psycopg.Connection, task_id: str) -> str | None:
    """The text a document fix's first commit adds, for a fix that adds the document as a new file (NewTask.seed), or
    None. Read alone, never on the task's row: it may hold a whole document, which no list of tasks carries."""
    with conn.cursor() as cur:
        cur.execute("SELECT goal_id, seed FROM tasks.task WHERE id = %s", (task_id,))
        row = cur.fetchone()
    if row is None or not owners.sees_goal(conn, row[0]):
        raise NotFound(task_id)
    return row[1]


def find(conn: psycopg.Connection, caller: str | None, external_ref: str) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        if caller is None:
            cur.execute(f"SELECT {COLUMNS} FROM tasks.task WHERE external_ref = %s", (external_ref,))
        else:
            cur.execute(
                f"SELECT {COLUMNS} FROM tasks.task WHERE caller = %s AND external_ref = %s", (caller, external_ref)
            )
        row = cur.fetchone()
    if row is None or not owners.sees_goal(conn, row["goal_id"]):
        raise NotFound(external_ref)
    return _jsonable(row)


# What `GET /v1/tasks` sorts by: each name and the SQL it orders by (sorting.py). The Tasks page's columns. A sort
# by running_time is not here: run times come from the event service, so the route works that one out (service.py).
SORTS: dict[str, sorting.Column] = {
    "title": "lower(NULLIF(title, ''))",
    "status": (shown.stage_place_sql(), "status"),
    # Blocked tasks, then queued ones by the kind of the scheduler's hold. Any other task has no reason to wait.
    "why_waiting": (
        "(CASE status WHEN 'blocked' THEN 0 WHEN 'queued' THEN 1 END)",
        f"(SELECT kind FROM ({holds.HOLDS_TO_JOIN}) task_hold WHERE task_id = tasks.task.id)",
    ),
    "repo": "NULLIF(repo, '')",
    "pull_request": "CAST(substring(pr_url FROM '/pull/([0-9]+)$') AS numeric)",
    "last_updated": "status_changed_at",
}
RUN_TIME_SORT = "running_time"
# Rows that tie: the newest change first, then the id, so a row is on one page only.
TIE_ORDER = "status_changed_at DESC NULLS LAST, id"


def _filtered(
    caller: str | None,
    statuses: list[str] | None,
    goal_id: str | None,
    pr: bool | None,
    q: str | None,
    waiting: bool | None,
    smoke: bool,
    has_it: str | None,
    stages: list[str] | None,
    claimed: list[str] | None,
    ids: list[str] | None,
    goal_ids: list[str] | None = None,
) -> tuple[str, list, str]:
    """The WHERE text, its values and the order of the tasks the filters match (list_tasks says what each
    means). Both the page and the ids of a sort the database cannot do read the same filters."""
    clauses, params = [], []
    if ids is not None:
        clauses.append("id = ANY(%s)")
        params.append(ids)
    if mine := owners.goal_clause():
        clauses.append(mine[0])
        params += mine[1]
    if not smoke:
        clauses.append("task_type <> 'smoke'")
    if waiting is not None:
        # A wait for a free sandbox is nobody's to answer, so it is no wait here (shown.waits_on_person).
        on_a_person = f"coalesce(waiting_on, '{shown.FOR_SANDBOX}') <> '{shown.FOR_SANDBOX}'"
        clauses.append(on_a_person if waiting else f"NOT ({on_a_person})")
    if caller is not None:
        clauses.append("caller = %s")
        params.append(caller)
    if statuses:
        clauses.append("status = ANY(%s)")
        params.append(statuses)
    if goal_id:
        clauses.append("goal_id = %s")
        params.append(goal_id)
    if goal_ids is not None:
        clauses.append("goal_id = ANY(%s)")
        params.append(goal_ids)
    if stages:
        clauses.append(shown.stage_sql(stages))
    if pr is not None:
        clauses.append("pr_url IS NOT NULL" if pr else "pr_url IS NULL")
    if q:
        clauses.append("(title ILIKE %s OR id ILIKE %s OR external_ref ILIKE %s OR name ILIKE %s)")
        params += [f"%{q}%"] * 4
    order = "priority DESC, created_at, id"
    if has_it:
        # A goal that is paused or planning holds its tasks on purpose: that is the goal's to show, not a
        # list of every one of its tasks. A closed task is nobody's, whatever record the supervisor still holds
        # until its next pass forgets it (moves.served).
        record = (
            f"id IN (SELECT task_id FROM ({standing.STANDINGS_TO_JOIN}) standing "
            "WHERE owner = %s AND situation <> 'goal_not_active')"
        )
        # A task whose claimed step ran out is the operator's, whatever its record says (moves.has_it).
        holder = f"({record} OR id = ANY(%s))" if has_it == "operator" else f"{record} AND NOT id = ANY(%s)"
        clauses.append(f"status <> 'closed' AND {holder}")
        params += [has_it, claimed or []]
        order = f"(SELECT since FROM ({standing.STANDINGS_TO_JOIN}) standing WHERE task_id = tasks.task.id), id"
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params, order


def list_tasks(
    conn: psycopg.Connection,
    caller: str | None,
    statuses: list[str] | None,
    goal_id: str | None,
    limit: int,
    offset: int = 0,
    pr: bool | None = None,
    q: str | None = None,
    waiting: bool | None = None,
    smoke: bool = False,
    has_it: str | None = None,
    stages: list[str] | None = None,
    claimed: list[str] | None = None,
    ids: list[str] | None = None,
    sort: str | None = None,
    descending: bool = False,
    goal_ids: list[str] | None = None,
    brief: bool = False,
) -> tuple[list[dict], int]:
    """One page of tasks, highest priority then oldest first, and how many match in all.

    pr True: only tasks with a pull request; False: only tasks without one; None: either.
    q: text in the title, the name, the id or the issue ref, any case.
    waiting True: only tasks waiting on an operator (shown.waits_on_person); False: only those that are not.
    smoke: also list deploys' smoke tasks, which a list for a person leaves out.
    has_it: only tasks the supervisor found this owner to have (operator, supervisor, workflow, scheduler or
    planner), longest in their situation first. A closed task is nobody's.
    stages: only tasks in these stages (shown.STAGES), as every page that shows tasks by stage reads them.
    claimed: the tasks a person has though their record names another owner, since a step the Task Manager claimed
    ran out untaken (moves.has_it): has_it counts them as the operator's and as no one else's.
    ids: only these tasks, such as the ones the planner's list of needs asks about (the Tasks page's Waits on you).
    goal_ids: only the tasks of these goals, such as the open goals the planner's list of needs reads at once.
    sort: a name in SORTS: the whole list is ordered by it before the page is taken, in place of the order above.
    brief: only the columns in BRIEF of each task.
    """
    where, params, order = _filtered(
        caller, statuses, goal_id, pr, q, waiting, smoke, has_it, stages, claimed, ids, goal_ids
    )
    if sort:
        order = sorting.order_by(SORTS, sort, descending, TIE_ORDER)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            cast(
                LiteralString,
                f"SELECT {BRIEF if brief else COLUMNS} FROM tasks.task {where} ORDER BY {order} LIMIT %s OFFSET %s",
            ),
            [*params, limit, offset],
        )
        rows = [_jsonable(row) for row in cur.fetchall()]
        cur.execute(cast(LiteralString, f"SELECT count(*) AS n FROM tasks.task {where}"), params)
        return rows, cur.fetchone()["n"]


def matching_ids(
    conn: psycopg.Connection,
    caller: str | None,
    statuses: list[str] | None,
    goal_id: str | None,
    pr: bool | None = None,
    q: str | None = None,
    waiting: bool | None = None,
    smoke: bool = False,
    has_it: str | None = None,
    stages: list[str] | None = None,
    claimed: list[str] | None = None,
    ids: list[str] | None = None,
    goal_ids: list[str] | None = None,
) -> list[str]:
    """The id of every task the filters match (list_tasks says what each means), in TIE_ORDER, for a sort the
    database cannot do."""
    where, params, _ = _filtered(
        caller, statuses, goal_id, pr, q, waiting, smoke, has_it, stages, claimed, ids, goal_ids
    )
    with conn.cursor() as cur:
        cur.execute(cast(LiteralString, f"SELECT id FROM tasks.task {where} ORDER BY {TIE_ORDER}"), params)
        return [row[0] for row in cur.fetchall()]


def claimable(conn: psycopg.Connection) -> list[dict]:
    """The tasks a step the Task Manager claims may be on, as their page reads it (moves.claim_passed): a running task
    held for budget, whose limit it may raise, and a failed task whose record may claim its retry (the record names
    the Task Manager, or is from before the task failed: moves.may_claim_retry). A record that names a person or an
    outside system leaves its task out: a person has it already, and an outside system holds it whatever a claim
    says. More than the claims that ran out: whether each did is read from the task."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {COLUMNS} FROM tasks.task t WHERE EXISTS ("
            f"SELECT 1 FROM ({standing.STANDINGS_TO_JOIN}) s WHERE s.task_id = t.id AND s.owner NOT IN ('operator', 'outside') "
            "AND ((t.status = 'running' AND t.waiting_on = 'budget') OR (t.status = 'failed' "
            "AND (s.owner = 'supervisor' OR s.checked_at < t.status_changed_at))))"
        )
        return [_jsonable(row) for row in cur.fetchall()]


def seen(conn: psycopg.Connection, task_ids: list[str]) -> set[str]:
    """Which of these tasks are whoever is asking's own figures: all of them for a service's own work, and for a
    console user the tasks of the goals they run (owners.held_tasks), not those of goals they only read. For figures
    added up from events, which carry a task's id, such as Performance: a person's own cost."""
    return owners.held_tasks(conn, task_ids)


def readable_figures(conn: psycopg.Connection, task_ids: list[str]) -> set[str]:
    """Which of these tasks whoever is asking reads, with what they cost: all of them for a service's own work, and for
    a console user the tasks of the goals they read and whose spend they see (owners.held_tasks). For figures about
    the work a person reads that carry its cost, such as Reviewer findings: a Muxxy dev counts their own tasks and the
    system goals' tasks, and never the tasks of another dev's goal, whose spend stays its owner's."""
    return owners.held_tasks(conn, task_ids, access_levels.READ, spend=True)


def goals_of(conn: psycopg.Connection, task_ids: list[str]) -> tuple[dict[str, str | None], dict[str, str]]:
    """Each of these tasks' goal (None for a task of no goal) and its type, by task id. A task that is gone is
    left out of both."""
    if not task_ids:
        return {}, {}
    rows = conn.execute("SELECT id, goal_id, task_type FROM tasks.task WHERE id = ANY(%s)", (task_ids,)).fetchall()
    return {row[0]: row[1] for row in rows}, {row[0]: row[2] or "" for row in rows}


def set_status(
    conn: psycopg.Connection,
    task_id: str,
    status: str,
    reason: str | None = None,
    only_from: str | None = None,
    ended: stops.Ended | None = None,
    pull: stops.Commits | None = None,
    seen: Seen | None = None,
    health_impact: impact.ImpactIn | None = None,
    **fields: Any,
) -> tuple[dict, str]:
    """Move a task to a new status, with any of pr_url, head_sha, owner and waiting_on ("" clears it; a task
    that leaves running stops waiting). Returns (task, previous status). only_from: the status the move is for; a
    task that has left it since, such as one a person retried, is not moved (StatusChanged). seen: the same for a task
    that may have left and come back: it is not moved unless it is still on the go the caller read it on.

    A task started over keeps the old pull request's pr_url until its run records the new one. The new pr_url
    ends its `restart`, so from then on the task holds that pull request as any task does
    (scheduler/admission.py has_open_pull_request). Only this update sees both URLs.

    A move to a status a task stops in writes its stop (stop_steps/stops.py), and a new reason for the one it is in
    goes on that stop. ended: what canceled it, which goes on the stop alone. pull: where its pull request stands now.
    The row keeps it whatever the status, so a later stop whose writer does not know, such as a cancel of a ready task,
    says it too. The row's head_sha stays the commit the pull request opened at. None is for a caller that does not
    know."""
    if status not in TRANSITIONS:
        raise TaskError(f"unknown status {status!r}")
    allowed = {
        *("pr_url", "head_sha", "owner", "waiting_on"),
        *("reason_kind", "reason_facts", "reason_author", "goal_ended", "waits_on"),
    }
    if set(fields) - allowed:
        raise TaskError(f"set_status takes only {sorted(allowed)}")
    if "waits_on" in fields and status != "blocked":
        raise TaskError("only a blocked task waits for other issues")
    if fields.get("waiting_on") and fields["waiting_on"] not in WAITING_ON:
        raise TaskError(f"waiting_on is one of {', '.join(WAITING_ON)}")
    if "waiting_on" in fields:
        fields["waiting_on"] = fields["waiting_on"] or None
    elif status != "running":
        fields["waiting_on"] = None
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _moving(conn, task_id, "status, status_changed_at, status_revision, retries, pr_url, resume")
        if row is None:
            raise NotFound(task_id)
        previous = row["status"]
        if health_impact and (health_impact.attempt, health_impact.revision) != (
            row["retries"],
            row["status_revision"],
        ):
            raise StatusChanged("The task changed after this failure. Check the task again.")
        if only_from and previous != only_from:
            raise StatusChanged(f"the task is {previous} now, not {only_from}, so it was not made {status}")
        if seen is not None and seen.moved(Seen.of(row)):
            raise StatusChanged(f"the task moved after it was read, so it was not made {status}")
        if status != previous and status not in TRANSITIONS[previous]:
            raise TaskError(f"a {previous.replace('_', ' ')} task cannot become {status.replace('_', ' ')}")
        sets = ["status = %s", "status_reason = %s", "updated_at = now()", "status_revision = status_revision + 1"]
        replaced = bool(fields.get("pr_url")) and fields["pr_url"] != row["pr_url"]
        if replaced and pulls.starting_over(row):
            # The run of a task started over opened its new pull request: the start over is done.
            sets.append("resume = NULL")
        if replaced:
            # The commit the other one opened at is not this one's.
            fields.setdefault("head_sha", None)
        if replaced and pull is None and fields["head_sha"]:
            # It has just opened, so its first commit is all of it.
            pull = stops.Commits(fields["head_sha"], fields["head_sha"])
        # A reason with no kind is cleaned when a person reads it: the kind of an earlier change must not stay.
        fields["reason_kind"] = fields.get("reason_kind") or None
        # Likewise the author: a later change with none is Muxxy's own.
        fields["reason_author"] = fields.get("reason_author") or None
        fields["reason_facts"] = (
            Jsonb(fields["reason_facts"]) if fields.get("reason_kind") and fields.get("reason_facts") else None
        )
        if status != previous:
            sets.append("status_changed_at = now()")
        if status not in ("running", "canceled"):
            # It ended another way before the kill switch's stop reached it.
            sets.append("stopped_by_switch = false")
        if status not in (*shown.LIVE, "canceled"):
            # Likewise its goal's cancel.
            sets.append("goal_ended = ''")
        if status != previous and status in ("failed", "review_unresolved"):
            # What an earlier wait or stop of the task waited for is not what this stop does (set_waits_on).
            sets.append("waits_on = NULL")
        params: list[Any] = [status, reason]
        columns = dict(fields)
        if pull is not None or replaced:
            columns |= {"pull_head": pull.head if pull else None, "pull_work": pull.work if pull else None}
        for name, value in columns.items():
            sets.append(f"{name} = %s")
            params.append(value)
        cur.execute(
            cast(LiteralString, f"UPDATE tasks.task SET {', '.join(sets)} WHERE id = %s RETURNING {COLUMNS}"),
            [*params, task_id],
        )
        moved = cur.fetchone()
        assert moved is not None  # The task is locked until the status and its impact commit together.
        stop_id = None
        if status == previous and status in stops.STOPPED:
            stop_id = stops.revise(conn, task_id)
        elif status in stops.STOPPED:
            stop_id = stops.record(conn, task_id, row["status_changed_at"], ended=ended)
        impact.record(conn, moved, stop_id, health_impact)
        return _jsonable(moved), previous


def request_cancel(
    conn: psycopg.Connection,
    task_id: str,
    reason: str,
    goal_ended: GoalEnd = "",
    ended: stops.Ended | None = None,
) -> tuple[dict, str]:
    """Cancel a task whose workflow does not run, or flag one whose workflow runs (shown.LIVE) for the scheduler to
    stop. It decides on the status read under the row's lock, so a task that starts meanwhile is flagged, not
    marked canceled while its workflow goes on. goal_ended: how its goal ended, when that is why it is
    canceled. The task keeps it, so nobody reads it as a decision about this task.

    ended: what cancels it, and who. None: its goal when goal_ended says so, else Muxxy. A running task keeps it
    (cancel_by) until its run has ended and its stop is written. The first to ask is kept, but a person who asks after
    Muxxy or a goal takes its place: they have decided about the task."""
    ended = ended or stops.Ended(stops.GOAL if goal_ended else stops.MUXXY)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _moving(conn, task_id, "status, cancel_requested, cancel_by, cancel_who")
        if row is None:
            raise NotFound(task_id)
        status = row["status"]
        if status not in shown.CANCELABLE:
            raise TaskError(f"the task is already {status}. Reload the page to see it")
        if status not in shown.LIVE:
            return set_status(
                conn, task_id, "canceled", reason, ended=ended, reason_author="person", goal_ended=goal_ended
            )
        asked = row["cancel_by"] if row["cancel_requested"] else None
        if asked and (asked == stops.PERSON or ended.by != stops.PERSON):
            ended = stops.Ended(asked, row["cancel_who"])
        cur.execute(
            "UPDATE tasks.task SET cancel_requested = true, cancel_by = %s, cancel_who = %s, goal_ended = %s, "
            f"updated_at = now(), status_revision = status_revision + 1 WHERE id = %s RETURNING {COLUMNS}",
            (ended.by, ended.who, goal_ended, task_id),
        )
        requested = cur.fetchone()
        assert requested is not None
        impact.record(conn, requested)
        return _jsonable(requested), status


def mark_stopped_by_switch(conn: psycopg.Connection, task_id: str, retries: int) -> bool:
    """Records that the kill switch stopped this try of the task, so nothing but a person starts it again.

    retries: the try the scheduler stopped. A later try is another one, and is not marked. Nor is a task
    someone had already asked to cancel: the switch is not what ended it. A person's cancel is read from who asked and
    from the stop too, since the report may come after a recovery ended the task and cleared the request (recover).
    Returns whether it is marked."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "UPDATE tasks.task t SET stopped_by_switch = true, updated_at = now() WHERE id = %s AND retries = %s "
            "AND status IN ('running', 'canceled') AND NOT cancel_requested AND cancel_by IS DISTINCT FROM %s "
            f"AND NOT EXISTS (SELECT 1 FROM ({stops.STOPS_TO_JOIN}) s WHERE s.task_id = t.id AND s.at >= t.status_changed_at "
            "AND s.ended_by = %s) RETURNING id",
            (task_id, retries, stops.PERSON, stops.PERSON),
        )
        marked = cur.fetchone() is not None
        if marked:
            # The run may have ended, and its stop been written, before the switch was named.
            stops.switched(conn, task_id)
        return marked


def _jsonable(row: dict) -> dict:
    for key in ("created_at", "updated_at"):
        if key in row:
            row[key] = row[key].isoformat()
    if row.get("status_changed_at") is not None:
        row["status_changed_at"] = row["status_changed_at"].isoformat()
    if row.get("max_usd") is not None:
        row["max_usd"] = str(row["max_usd"])
    if "spent_carried_usd" in row:
        row["spent_carried_usd"] = str(row["spent_carried_usd"])
    if "status_reason" in row:
        # What a person reads for the task's last status change: its kind's sentence at every voice, or the
        # reason cleaned (said.py `served`).
        row["said"] = said.served(
            row["status_reason"], row.get("reason_kind"), row.get("reason_facts"), raw_by=row.get("reason_author")
        )
        said.link_pull(row["said"], row.get("pr_url"))
    if "status" in row:
        # Whether the task has ended, decided here so a page never reads it from the raw status.
        row["ended"] = row["status"] in TERMINAL
    return row


# How an operator message reaches a running task: at its next turn, when it would stop, or stop it after this turn.
# budget is the operator's answer to a task held for budget: its own endpoint queues it, not the messages one.
# review is an operator's word on a review that waits for them: a finding dismissed, or go on to the fix now.
# pause and resume say the task's goal was paused or resumed: a coding or fix run stops after its turn and holds.
MESSAGE_KINDS = ("next_turn", "after_stop", "stop", "choose", "budget", "review", "workflow", "pause", "resume")
# What a running task may wait on: a person's decision, or a free sandbox for its next run, which comes by itself.
WAITING_ON = ("budget", "review", "operator_review", "workflow_change", shown.FOR_SANDBOX)
# The most attempts a task makes at once.
MAX_ATTEMPTS = 4


def set_attempts(conn: psycopg.Connection, task_id: str, count: int) -> dict:
    """Ask a task that has not started to make `count` attempts at once. Refused once it runs."""
    if not 1 <= count <= MAX_ATTEMPTS:
        raise TaskError(f"attempts is 1 to {MAX_ATTEMPTS}")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"UPDATE tasks.task SET attempts = %s, updated_at = now() WHERE id = %s AND status IN ('queued', 'blocked') "
            f"RETURNING {COLUMNS}",
            (count, task_id),
        )
        row = cur.fetchone()
    if row is None:
        get(conn, task_id)
        raise TaskError("only a task that has not started can make several attempts")
    return _jsonable(row)


def add_message(conn: psycopg.Connection, task_id: str, body: str, deliver: str, actor: str) -> dict:
    """Queue an operator's message for a running task. Refused unless the task is running."""
    if deliver not in MESSAGE_KINDS:
        raise TaskError(f"when is one of {', '.join(MESSAGE_KINDS)}")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT status FROM tasks.task WHERE id = %s FOR SHARE", (task_id,))
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        if row["status"] != "running":
            raise TaskError(f"a {row['status']} task has no run to message. Reload the page to see where it stands")
        cur.execute(
            "INSERT INTO tasks.task_message (task_id, body, deliver, actor) VALUES (%s, %s, %s, %s) "
            "RETURNING id, task_id, body, deliver, actor",
            (task_id, body, deliver, actor),
        )
        return dict(cur.fetchone())


# Why a task on a pull request Muxxy did not open is never started over (kinds.adopted).
NEVER_STARTED_OVER = (
    "Muxxy did not open this pull request, so it never closes it to start over. Retry sends it back through its review"
)
# Why a task that only reviews a pull request Muxxy did not open is never merged (kinds.PULL_REQUEST_REVIEW).
NEVER_MERGED = "This task only reviews the pull request and posts the review. Merge the pull request on GitHub"


def retried_from(row: dict[str, Any], complexity: str | None) -> str | None:
    """Where a retried task's next workflow picks up: at its pull request when it has one. Without one, it goes on
    from the work its last run kept when its failure was not the work's (failures.goes_on), unless a stronger model
    was asked for, which tries the task afresh. Else a new first run starts from the base (None)."""
    if row["pr_url"]:
        return "review"
    if complexity is None and failures.goes_on(row):
        return failures.GOES_ON
    return None


def _answers(resume: str | None, complexity: str | None = None, more: bool = False) -> str:
    """The step a send-back is, as the stop it answers records it. The send-back names no step, so this reads it from
    what it did. resume: where the task goes on, as _next_work settled it, which may differ from what was asked: a
    retry of a task that was starting over starts over. more: its spend limit went up."""
    if resume == "merge":
        return steps.MERGE
    if resume == "restart":
        return steps.START_OVER
    if complexity == "high":
        return steps.FIX_STRONGER if resume == "review" else steps.STRONGER
    if more:
        return steps.SPEND_MORE
    if resume == "review":
        return steps.REVIEW_AGAIN
    return steps.RUN_AGAIN if resume == failures.GOES_ON else steps.RUN_FROM_START


def _goes_to(waits: Sequence[str]) -> tuple[str, list[str] | None]:
    """The status of a task that starts again and the issues it waits for: the queue, or blocked by those still open."""
    return ("blocked", list(waits)) if waits else ("queued", None)


def requeue(
    conn: psycopg.Connection,
    start: Checked,
    max_usd: Decimal | None = None,
    complexity: str | None = None,
    limits: "Limits | None" = None,
    waits: Sequence[str] = (),
) -> tuple[dict, str]:
    """Sends a task whose workflow ended back to the queue, for a new RunTask workflow. start: whose step is one of the
    actions below, checked in this transaction.

    action restart: from ready, review_unresolved, failed or canceled, with a pull request; the workflow closes
    the pull request, deletes its branch and starts a new first run from the current base.
    action retry: from ready, review_unresolved, failed or canceled. A task with a pull request resumes at its review
    loop. One without goes on from the work its last run kept when its failure was not the work's, and starts
    with a new first run otherwise (retried_from). action merge: from ready or review_unresolved, with a pull
    request; the workflow merges it and waits for the merge commit's checks. max_usd, when given, is the task's
    new spend limit; either way the new workflow's runs start from nothing spent. complexity, when given, is
    set on the task, so its next runs route to a stronger tier (high: complex). action review: from ready or
    review_unresolved, with a pull request, which goes back through its review loop: an approver's press on a change
    to Muxxy's own repo (approval_api.py). limits: the limits a task runs with (task_activities.limits), which the
    caller reads before it takes the lock. A retry with a new max_usd needs them, to record whether its limit went up.
    waits: the open issues it has to wait for first, by its issue as it is now (refreshing.py): it is blocked by them.
    """
    if complexity is not None and complexity not in COMPLEXITIES:
        raise TaskError(f"complexity {complexity!r} is not one of {sorted(COMPLEXITIES)}")
    task_id, action, actor, row = start.task_id, start.step, start.who, start.row
    allowed = {"retry": RETRYABLE, "merge": MERGEABLE, "restart": RESTARTABLE, "review": MERGEABLE}[action]
    from meta_harness.run_service import task_activities

    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        if row["status"] not in allowed:
            done = {"retry": "retried", "merge": "merged", "restart": "started over", "review": "reviewed again"}[
                action
            ]
            raise TaskError(f"a {row['status']} task cannot be {done}. Reload the page to see where it stands")
        if action == "merge" and not row["pr_url"]:
            raise TaskError("the task has no pull request to merge")
        if action == "review" and not row["pr_url"]:
            raise TaskError("the task has no pull request to review. Reload the page to see where it stands")
        if action == "restart" and not row["pr_url"]:
            raise TaskError("the task has no pull request to start over from: retry it instead")
        if action == "restart" and kinds.adopted(row):
            raise TaskError(NEVER_STARTED_OVER)
        if action == "merge" and kinds.of(row) == kinds.PULL_REQUEST_REVIEW:
            raise TaskError(NEVER_MERGED)
        resume, carries = _next_work(row, action if action != "retry" else retried_from(row, complexity))
        what = {
            "merge": "asked for its pull request's merge",
            "restart": "started it over from the current default branch",
            "retry": "retried it",
            "review": "sent its pull request through its review again",
        }[action]
        if complexity:
            what += " with a stronger model"
        if action == "review":
            # A new round is its reviewer's: a claim left on an earlier one would hold it for that person's verdict.
            carries += "review_claimed_by = NULL, "
        cur.execute(
            "UPDATE tasks.task SET status = %s, waits_on = %s, status_reason = %s, reason_kind = NULL, reason_facts = NULL, reason_author = NULL, resume = %s, resume_by = 'operator', "
            f"{carries}"
            "retries = retries + 1, status_revision = status_revision + 1, person_retries = person_retries + 1, stopped_by_switch = false, "
            f"goal_ended = '', {NOT_CANCELED}waiting_on = NULL, max_usd = coalesce(%s, max_usd), updated_at = now(), "
            "status_changed_at = now(), spent_carried_usd = 0, drives = 0, restart_retries = 0, security_fixes = 0, security_fix_subject = NULL, complexity = coalesce(%s, complexity) "
            f"WHERE id = %s RETURNING {COLUMNS}",
            (*_goes_to(waits), f"{actor} {what}", resume, max_usd, complexity, task_id),
        )
        sent = cur.fetchone()
        assert sent is not None
        # Its own limit, or the one a task with none runs with.
        more = limits is not None and max_usd is not None and max_usd > Decimal(task_activities.limit_of(row, limits))
        impact.record(conn, sent)
        stops.answer(conn, task_id, _answers(resume, complexity, more), actor, row)
        return _jsonable(sent), row["status"]


def drive(
    conn: psycopg.Connection,
    start: Checked,
    why: str,
    spent_usd: Decimal,
    counted: bool = True,
    complexity: str | None = None,
    after_restart: bool | None = None,
    waits: Sequence[str] = (),
) -> tuple[dict, str]:
    """Sends a parked task back to the queue for the supervisor: a `ready` or `review_unresolved` task whose
    workflow ended with its pull request open, which the supervisor found it can move on. start: whose step is one of
    the actions below, checked in this transaction.

    action merge: its next workflow merges the pull request, and resolves a conflict with its base first.
    action restart: its pull request is closed and its branch deleted, and it runs fresh from the current base,
    its tries counted from nothing, as after an operator's Start over. action review: its pull request goes back through checks, review and fixes. action retry: a `failed`
    task whose failure was the system's runs again, from the work its last run kept (retried_from). Any way the workflow
    counts spent_usd, what the task's runs spent so far, against its spend limit: unlike an operator's retry,
    a drive never gives a task its limit again. Refused once the task has been driven MAX_DRIVES times.
    counted False: the drive is not one of those tries, as for a retry after the worker's own restart, which a
    deploy causes, or after an outside system came back. after_restart True: the retry follows the worker's own
    restart, so it adds to restart_retries, which the supervisor caps at MAX_RESTART_RETRIES (rules.retries); the
    spend it carries also bounds it. after_restart None, from a supervisor that does not say, as during a deploy:
    every uncounted retry adds to restart_retries, as before. complexity: set on the task, so its next runs route
    to a stronger tier (high: complex). waits: as `requeue` takes them. Returns (task, previous status).
    """
    task_id, action, row = start.task_id, start.step, start.row
    if action not in ("merge", "review", "retry", "restart"):
        raise TaskError(f"a drive is merge, review, retry or restart, not {action!r}")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        if action == "retry":
            if row["status"] != "failed":
                raise TaskError(f"a {row['status']} task has not failed")
        elif row["status"] not in MERGEABLE:
            raise TaskError(f"a {row['status']} task is not waiting with a pull request open")
        elif not row["pr_url"]:
            raise TaskError("the task has no pull request")
        if action == "restart" and kinds.adopted(row):
            raise TaskError(NEVER_STARTED_OVER)
        if action == "merge" and kinds.of(row) == kinds.PULL_REQUEST_REVIEW:
            raise TaskError(NEVER_MERGED)
        # A start-over is a new attempt at the task, as an operator's is: its tries are counted from nothing.
        restart = action == "restart"
        if counted and not restart and row["drives"] >= MAX_DRIVES:
            raise TaskError(f"the Task Manager has already sent the task back {row['drives']} times")
        what = {
            "merge": "asked for its merge",
            "review": "sent it back for another review",
            "retry": "retried it",
            "restart": "started it over from the current default branch",
        }[action]
        resume, carries = _next_work(row, action if action != "retry" else retried_from(row, complexity))
        restarted = (not counted and action == "retry") if after_restart is None else after_restart
        cur.execute(
            "UPDATE tasks.task SET status = %s, waits_on = %s, status_reason = %s, reason_kind = NULL, reason_facts = NULL, reason_author = NULL, resume = %s, resume_by = 'supervisor', "
            f"{carries}"
            "retries = retries + 1, status_revision = status_revision + 1, "
            "drives = CASE WHEN %s THEN 0 ELSE drives + %s END, "
            f"restart_retries = CASE WHEN %s THEN 0 ELSE restart_retries + %s END, {NOT_CANCELED}waiting_on = NULL, "
            "spent_carried_usd = %s, "
            "complexity = coalesce(%s, complexity), "
            f"updated_at = now(), status_changed_at = now() WHERE id = %s RETURNING {COLUMNS}",
            (
                *_goes_to(waits),
                f"{why}, so the Task Manager {what} "
                + (
                    "(once)"
                    if restart
                    else f"(try {row['drives'] + 1} of {MAX_DRIVES})"
                    if counted
                    else "(not one of its tries)"
                ),
                resume,
                restart,
                1 if counted else 0,
                restart,
                1 if restarted else 0,
                spent_usd,
                complexity,
                task_id,
            ),
        )
        sent = cur.fetchone()
        assert sent is not None
        impact.record(conn, sent)
        stops.answer(conn, task_id, _answers(resume, complexity), start.who, row)
        return _jsonable(sent), row["status"]


def recover(conn: psycopg.Connection, task_id: str, why: str, spent_usd: Decimal) -> tuple[dict, str]:
    """Ends the wait of a task that has no RunTask workflow behind it, which nothing else would end.

    The supervisor calls it for a `running` task, or a `queued` one the scheduler started, whose workflow
    ended or never existed (why says which). A task asked to cancel, or that the kill switch stopped, is
    canceled: nothing is left to stop.
    Otherwise it goes back to the queue for a new workflow, which resumes at its pull request when it has
    one, and goes on from the work its last run kept when it has none: the last run of its current work, so a
    recovery before that work's first run starts from the base (_next_work). It counts spent_usd, what its runs spent
    so far, against its spend limit. After MAX_RECOVERIES it
    fails instead, for an operator. Returns (task, previous status).
    """
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _moving(
            conn,
            task_id,
            "status, status_changed_at, pr_url, resume, cancel_requested, stopped_by_switch, recoveries",
        )
        if row is None:
            raise NotFound(task_id)
        if row["status"] not in ("running", "queued"):
            raise TaskError(f"a {row['status']} task has no workflow to recover")
        carries = ""
        # A task that ends while it was starting over is still to start over: its pr_url names the one it left.
        resume = "restart" if pulls.starting_over(row) else None
        if row["cancel_requested"]:
            status, reason = "canceled", f"it was asked to cancel, and {why}"
        elif row["stopped_by_switch"]:
            status, reason = "canceled", f"the kill switch stopped it, and {why}"
        elif row["recoveries"] >= MAX_RECOVERIES:
            status = "failed"
            reason = (
                f"{why}, for the {row['recoveries'] + 1}th time: its workflows keep ending without finishing, "
                "so it was not started again"
            )
        else:
            # Its workflow ended or never was, which is Muxxy's failure and not the work's: with no pull request,
            # the next run goes on from the work the last one kept.
            status = "queued"
            resume, carries = _next_work(row, "review" if row["pr_url"] else failures.GOES_ON)
            reason = f"{why}, so the Task Manager sent it back to the queue (recovery {row['recoveries'] + 1})"
        recovered = 1 if status == "queued" else 0
        cur.execute(
            "UPDATE tasks.task SET status = %s, status_reason = %s, reason_kind = NULL, reason_facts = NULL, reason_author = NULL, resume = %s, resume_by = NULL, "
            f"{carries}waiting_on = NULL, "
            "retries = retries + %s, recoveries = recoveries + %s, spent_carried_usd = %s, "
            "cancel_requested = false, updated_at = now(), status_changed_at = now(), status_revision = status_revision + 1 "
            f"WHERE id = %s RETURNING {COLUMNS}",
            (status, reason, resume, recovered, recovered, spent_usd, task_id),
        )
        moved = cur.fetchone()
        assert moved is not None
        # One that failed or was canceled: a task sent back to the queue has made no stop.
        stop_id = stops.record(conn, task_id, row["status_changed_at"])
        impact.record(conn, moved, stop_id)
        return _jsonable(moved), row["status"]


def review_word(conn: psycopg.Connection, task_id: str, body: str, actor: str) -> dict:
    """Queues an operator's word on the review a task holds for them (a dismissal, or go on now) for its
    workflow. Refused unless the task is running and waiting on its review. Returns the task."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM tasks.task WHERE id = %s FOR SHARE", (task_id,))
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        if row["status"] != "running" or row["waiting_on"] != "review":
            raise TaskError("the task is not holding a review for an operator. Reload the page to see where it stands")
        cur.execute(
            "INSERT INTO tasks.task_message (task_id, body, deliver, actor) VALUES (%s, %s, 'review', %s)",
            (task_id, body, actor),
        )
        return _jsonable(row)


def claim_review(conn: psycopg.Connection, task_id: str, actor: str) -> dict:
    """An operator takes the review of a running task's pull request over: the round in flight, or the next,
    waits for their verdict. The first claim wins. Queues the claim for the task's workflow. Returns the task."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,))
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        if row["status"] != "running" or not row["pr_url"]:
            raise TaskError("only a running task with a pull request has a review to take over")
        if row["review_claimed_by"] and row["review_claimed_by"] != actor:
            raise TaskError(f"{row['review_claimed_by']} already holds this review")
        if row["review_claimed_by"] == actor:
            return _jsonable(row)
        cur.execute(
            f"UPDATE tasks.task SET review_claimed_by = %s, updated_at = now() WHERE id = %s RETURNING {COLUMNS}",
            (actor, task_id),
        )
        row = cur.fetchone()
        cur.execute(
            "INSERT INTO tasks.task_message (task_id, body, deliver, actor) VALUES (%s, %s, 'review', %s)",
            (task_id, f"claim:{actor}", actor),
        )
        return _jsonable(row)


def end_review_claim(conn: psycopg.Connection, task_id: str, actor: str, word: str) -> dict:
    """The operator who holds a task's review gives it back (word "release") or gives their verdict (word
    "verdict:<json>", once the round waits for it). Queues the word for the workflow. Returns the task."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,))
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        if not row["review_claimed_by"]:
            raise TaskError("no one holds this task's review. Reload the page to see who does")
        if row["review_claimed_by"] != actor:
            raise TaskError(f"{row['review_claimed_by']} holds this review, not {actor}")
        if word.startswith("verdict:") and (row["status"] != "running" or row["waiting_on"] != "operator_review"):
            raise TaskError(
                "the agent's review has not finished, so the round does not take a verdict yet. Give yours when it ends"
            )
        cur.execute(
            f"UPDATE tasks.task SET review_claimed_by = NULL, updated_at = now() WHERE id = %s RETURNING {COLUMNS}",
            (task_id,),
        )
        row = cur.fetchone()
        cur.execute(
            "INSERT INTO tasks.task_message (task_id, body, deliver, actor) VALUES (%s, %s, 'review', %s)",
            (task_id, word, actor),
        )
        return _jsonable(row)


def decide_budget(conn: psycopg.Connection, task_id: str, action: str, max_usd: Decimal | None, actor: str) -> dict:
    """An operator's answer to a task held for budget: raise (with a new spend limit for the task, or none when
    its goal's budget was raised) or end. Queues it for the task's workflow. Returns the task."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT status, waiting_on, max_usd, spent_carried_usd FROM tasks.task WHERE id = %s FOR UPDATE",
            (task_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise NotFound(task_id)
        if row["status"] != "running" or row["waiting_on"] != "budget":
            raise TaskError("the task is not held for budget. Reload the page to see where it stands")
        body = action
        if action == "raise" and max_usd is not None:
            if row["max_usd"] is not None and max_usd <= row["max_usd"]:
                raise TaskError(f"the new limit must be above the task's {display.money(row['max_usd'])}")
            cur.execute("UPDATE tasks.task SET max_usd = %s, updated_at = now() WHERE id = %s", (max_usd, task_id))
            # The workflow counts only what its own runs spent, against a limit that had the earlier runs'
            # spend taken off when it started. Its new limit has the same taken off, so the task as a whole
            # stops at max_usd and not at max_usd more.
            body = f"raise:{max_usd - (row['spent_carried_usd'] or 0)}"
        cur.execute(
            "INSERT INTO tasks.task_message (task_id, body, deliver, actor) VALUES (%s, %s, 'budget', %s)",
            (task_id, body, actor),
        )
        cur.execute(f"SELECT {COLUMNS} FROM tasks.task WHERE id = %s", (task_id,))
        return _jsonable(cur.fetchone())


def pending_messages(conn: psycopg.Connection, limit: int = 100) -> list[dict]:
    """Messages not yet handed to their task's workflow, oldest first.

    A message is written for the run its task was on. One whose task is no longer running, or has changed
    status since the message was written, is dropped first and never handed over: a task's workflow keeps its
    id when the task is retried, so an old "stop" or budget answer would reach a run it was not meant for. And
    messages that can never be delivered would fill the page and hold newer ones back."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "UPDATE tasks.task_message m SET dropped_at = now() FROM tasks.task t "
            "WHERE m.delivered_at IS NULL AND m.dropped_at IS NULL AND t.id = m.task_id "
            "AND (t.status <> 'running' OR m.created_at < t.status_changed_at)"
        )
        cur.execute(
            "SELECT id, task_id, body, deliver FROM tasks.task_message "
            "WHERE delivered_at IS NULL AND dropped_at IS NULL ORDER BY id LIMIT %s",
            (limit,),
        )
        return [dict(row) for row in cur.fetchall()]


def mark_delivered(conn: psycopg.Connection, message_id: int) -> None:
    with conn.transaction():
        conn.execute("UPDATE tasks.task_message SET delivered_at = now() WHERE id = %s", (message_id,))


def in_repos(
    conn: psycopg.Connection, goal_id: str, repos: list[str], statuses: list[str]
) -> list[tuple[str, str, str, str, str | None]]:
    """The goal's tasks in these repos, named in lower case, that have one of these statuses, oldest first: each one's
    id, title, repo, status and pull request."""
    return conn.execute(
        "SELECT id, title, repo, status, pr_url FROM tasks.task "
        "WHERE goal_id = %s AND lower(repo) = ANY(%s) AND status = ANY(%s) ORDER BY created_at, id",
        (goal_id, repos, statuses),
    ).fetchall()


def titles(conn: psycopg.Connection, task_ids: list[str], with_names: bool = False) -> list[tuple[str, str]]:
    """Each of these tasks' id and title. with_names: its short name follows its title."""
    column: LiteralString = "concat_ws(' · ', title, name)" if with_names else "title"
    return conn.execute(f"SELECT id, {column} FROM tasks.task WHERE id = ANY(%s)", (task_ids,)).fetchall()


def name_and_title(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """What a task is named from (shown.task_name): its id, its short name and its title."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT id, name, title FROM tasks.task WHERE id = %s", (task_id,))
        return cur.fetchone()


def announced_tasks(
    conn: psycopg.Connection, left_out: list[str], task_ids: list[str]
) -> list[tuple[str, str, str | None]]:
    """The id, status and goal of each task whose status is none of left_out, and of each of task_ids whatever its
    status."""
    return conn.execute(
        "SELECT id, status, goal_id FROM tasks.task WHERE NOT status = ANY(%s) OR id = ANY(%s)", (left_out, task_ids)
    ).fetchall()


def person_retries(conn: psycopg.Connection, task_id: str) -> TupleRow | None:
    """How many times a person has sent the task back, None for no such task."""
    return conn.execute("SELECT person_retries FROM tasks.task WHERE id = %s", (task_id,)).fetchone()


def take_security_fix(conn: psycopg.Connection, task_id: str, subject: str, most: int) -> TupleRow | None:
    """Counts one more fix run for what a security review refused (subject), and returns the task's id. None, and
    nothing is counted, once the task has had the most it may."""
    return conn.execute(
        "UPDATE tasks.task SET security_fixes = security_fixes + 1, security_fix_subject = %s "
        "WHERE id = %s AND security_fixes < %s RETURNING id",
        (subject, task_id, most),
    ).fetchone()


def security_fix_subject(conn: psycopg.Connection, task_id: str) -> TupleRow | None:
    """What the task's last fix run for a security review was for, None for no such task."""
    return conn.execute("SELECT security_fix_subject FROM tasks.task WHERE id = %s", (task_id,)).fetchone()


def status_held(conn: psycopg.Connection, task_id: str) -> TupleRow | None:
    """The task's status and since when it has it, under a lock that each send-back waits for, held until the caller's
    transaction ends. None for no such task.

    Raises:
        psycopg.errors.LockNotAvailable: Another change holds the row now, and it may be a retry.
    """
    return conn.execute(
        "SELECT status, status_changed_at FROM tasks.task WHERE id = %s FOR SHARE NOWAIT", (task_id,)
    ).fetchone()


def in_statuses(conn: psycopg.Connection, statuses: list[str]) -> list[TupleRow]:
    """Each task in one of these statuses: its id, its status and since when it has it."""
    return conn.execute(
        "SELECT id, status, status_changed_at FROM tasks.task WHERE status = ANY(%s)", (statuses,)
    ).fetchall()


def statuses_in_goal(conn: psycopg.Connection, goal_id: str) -> list[TupleRow]:
    """The id and status of every task the goal made, those whose issue has left it too. For what the goal spent."""
    return conn.execute("SELECT id, status FROM tasks.task WHERE goal_id = %s", (goal_id,)).fetchall()


def maybe_merged_since(conn: psycopg.Connection, repo: str, since: datetime, found: list[str]) -> list[TupleRow]:
    """The id of each task in the repo whose pull request may have merged since then: one with a pull request that
    changed since, and each of those found merged (found), since that moves no task that had ended before."""
    return conn.execute(
        "SELECT id FROM tasks.task WHERE repo = %s AND (pr_url IS NOT NULL AND updated_at > %s OR id = ANY(%s))",
        (repo, since, found),
    ).fetchall()
