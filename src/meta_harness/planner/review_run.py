"""One review run for every review the planner starts before work is built from what it reviews.

A review run reviews a subject: something with versions, a prompt, a skill, and a step to take with the findings.
The plan is its subject (plan_review.py). This module holds what every review run needs, and never asks which
subject it has:

- the reviewers in order: the subject names them, and the task pins every one in that order, so the run moves to
  the next when one cannot go on. The review records the first;
- the read-only task: a planning task (type `plan`) that opens no pull request, told apart by its external ref.
  One the planner starts itself is held to what planning may spend unasked (planning_spend.py);
- the locked skill in its prompt: the shipped skill's text, never a saved copy, so a pull request decides it;
- reading what the reviewer recorded with `submit_review`, the review tool every review run has, and marking each
  earlier finding it names fixed or open;
- one row for each version reviewed, in the subject's table, numbered by round within one run of reviews;
- canceling a running review, which keeps the findings it recorded.

The subject says the rest: which versions make one run of reviews, when a version is owed a review, its
reviewers, its prompt, how a finding reads, and the step `collect` takes once the findings are recorded.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Any, Protocol, TypeVar

from psycopg import sql
from psycopg.types.json import Jsonb

from meta_harness import db, errors, goal_repos, outbound, shown
from meta_harness.config import skills as shipped_skills
from meta_harness.config import store as config_store
from meta_harness.planner import planning_spend

log = logging.getLogger("meta_harness.planner")

BLOCKING, ADVICE = "blocking", "advice"
# A finding's status. open: nothing has settled it. fixed: the reviewer said a revision fixed it. revised: the
# subject was sent back for it and nobody has looked again. dismissed: an operator said it is not a problem.
OPEN, FIXED, REVISED, DISMISSED = "open", "fixed", "revised", "dismissed"
# The columns of a subject's table of reviews.
COLUMNS = "goal_id, version, round, task_id, reviewer, state, summary, findings, created_at, updated_at"
# The states of a review that ended without reading its subject through.
NOT_READ = ("failed", "canceled")
# Who a run is recorded as when the planner starts it itself.
PLANNER = "planner"


class ReviewError(errors.NotNow, RuntimeError):
    """The review cannot be done as asked. The message says why and what to do, for the operator."""


class Subject(Protocol):
    """What a review run asks of the thing it reviews. An item is one version of it, such as a plan as saved.

    `start` and `collect` call each method that may block in a worker thread, off the event loop: every one but
    `written`, which they await, and the two log methods. `cancel`, `not_started` and `settle` are plain
    functions, for their caller to run off the loop. config: the planning configuration, read once for each
    review that starts."""

    # Its name in what the operator and the log read: "the plan was not reviewed".
    noun: str
    # The locked skill that holds the reviewer's instructions.
    skill: str
    # Its table of reviews in the planner's schema, with COLUMNS, keyed by goal and version.
    table: str
    # How its review tasks' external refs start: <ref>[-asked]:<goal id>:<version>.
    ref: str
    # The event types its reviews record when one starts and when one ends.
    started: str
    finished: str
    # What the operator is told when it has no reviewer, with what to do.
    no_reviewer: str
    # Whether a person's ask reviews again a version whose review finished. The new review is the next round, in
    # the same row: the row keeps its findings, the reviewer sees them as earlier findings, and its own are added.
    reviews_again: bool

    def rows(self, goal_id: str) -> list[dict]:
        """The goal's reviews of it, oldest version first, as `as_read` gives a row."""
        ...

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        """Of the goal's reviews, those of one run of reviews and revisions: the rounds counted so far."""
        ...

    def version(self, item: dict) -> Any:
        """The item's version, as its table keys it."""
        ...

    def may_review(self, goal: dict, item: dict, asked_by: str | None) -> bool:
        """Whether the item may be reviewed now: by the planner itself, or for the person who asked."""
        ...

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any]) -> bool:
        """Whether the planner starts a review of the item by itself, given this run of reviews."""
        ...

    def reviewers(self, config: dict[str, Any]) -> list[str]:
        """The candidates its review pins, in order; empty when there is none."""
        ...

    def limit(self, config: dict[str, Any]) -> Any:
        """The spend limit of one review."""
        ...

    def title(self, goal: dict) -> str:
        """The review task's title."""
        ...

    def reads(self, goal: dict) -> Any:
        """What the prompt needs that is read for each review, before its task is made."""
        ...

    def prompt(self, goal: dict, item: dict, read: Any, earlier: list[dict[str, Any]], skill: str) -> str:
        """What the reviewer is asked: the skill's text as given, the item, what `reads` gave, and the earlier
        findings."""
        ...

    def parse(self, review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
        """What the reviewer recorded as findings, each with an id, severity and status."""
        ...

    async def written(self, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The findings with what people are shown of them, through the writing pass."""
        ...

    def log_runaway(self, goal_id: str, why: str) -> None:
        """Logs, as a defect, that no review started because the goal started too many planning runs."""
        ...

    def log_unread_task(self, goal_id: str, task_id: str, err: Exception) -> None:
        """Logs, as another system's failure, that the running review's task could not be read."""
        ...


# Every subject a review run reviews, by the start of its tasks' refs, each added by its own module (register).
# The planner's startup checks each one's skill (check_settings).
SUBJECTS: dict[str, Subject] = {}


_S = TypeVar("_S", bound=Subject)


def register(subject: _S) -> _S:
    """Adds the subject to SUBJECTS, and its reviews to what planning counts as its own spend when the planner
    starts one (planning_spend.counts_review). Returns it."""
    SUBJECTS[subject.ref] = subject
    planning_spend.counts_review(subject.ref, subject.started)
    return subject


def check_settings() -> None:
    """Raises RuntimeError when a subject's skill is missing or not locked, or when no subject is registered."""
    if not SUBJECTS:
        raise RuntimeError("no review subject is registered: the planner imports plan_review before it starts")
    shipped_skills.check_locked([subject.skill for subject in SUBJECTS.values()])


def policy_reviewers() -> list[str]:
    """The task policy's pull request reviewers, in order: read-only runs with the review tool. Empty when there is
    no policy to read."""
    try:
        return [
            str(r) for r in (config_store.current_document("task_policy").get("review") or {}).get("reviewers") or []
        ]
    except Exception:  # noqa: BLE001 - with no policy to read there is no reviewer, and the review says so
        return []


def skill_text(subject: Subject) -> str:
    """The reviewer's instructions: the shipped skill's text, without its frontmatter. Never the stored copy:
    the control plane puts this in a prompt, so a pull request decides what it says."""
    return shipped_skills.shipped_text(subject.skill)


def as_read(row: dict) -> dict:
    """A row of a subject's table as its readers take it, with its times as text."""
    for key in ("created_at", "updated_at"):
        row[key] = row[key].isoformat()
    return row


def row_of(found: list[dict], version: Any) -> dict | None:
    """The review of this version among those found, or None."""
    return next((r for r in found if r["version"] == version), None)


def _table(subject: Subject) -> sql.Identifier:
    return sql.Identifier("planner", subject.table)


def write(subject: Subject, goal_id: str, version: Any, **fields: Any) -> None:
    """Saves these fields of the review of the version."""
    sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in fields)
    values = [Jsonb(v) if name == "findings" else v for name, v in fields.items()]
    with db.session(autocommit=True) as conn:
        conn.execute(
            sql.SQL("UPDATE {} SET {}, updated_at = now() WHERE goal_id = %s AND version = %s").format(
                _table(subject), sets
            ),
            (*values, goal_id, version),
        )


def submitted(events: Any, task_id: str) -> dict | None:
    """What the task's reviewer last recorded with the review tool, or None."""
    page = events.read(0, 5000, task_id=task_id, event_type="review_submitted")
    last = max(page["events"], key=lambda e: e["position"], default=None)
    return (last or {}).get("payload")


def _ended(
    subject: Subject,
    events: Any,
    goal_id: str,
    version: Any,
    round_no: int,
    state: str,
    findings: list[dict[str, Any]],
    actor: str,
) -> None:
    """Records that a review ended, in this state, with these findings."""
    events.emit(
        subject.finished,
        {
            "goal_id": goal_id,
            "version": version,
            "round": round_no,
            "state": state,
            "findings": len(findings),
            "blocking": sum(1 for f in findings if f["severity"] == BLOCKING),
        },
        actor=actor,
        tags={"goal_id": goal_id},
    )


def _this_run(subject: Subject, goal_id: str) -> list[dict]:
    return subject.this_run(goal_id, subject.rows(goal_id))


def _planning_settings() -> dict[str, Any]:
    """The planning configuration. What planning may spend unasked is counted against it, whatever the subject."""
    # Imported here: planning imports a subject (plan_pass imports plan_review), which imports this module.
    from meta_harness.planner import planning

    return planning.settings()


@dataclass(frozen=True)
class _Decided:
    """What a review that starts is given, decided off the event loop."""

    config: dict[str, Any]
    version: Any
    row: dict | None
    # Whether it reviews again a version whose review finished (Subject.reviews_again).
    again: bool
    reviewers: list[str]
    round_no: int
    earlier: list[dict[str, Any]]
    limit: Any


def _decide(subject: Subject, goal: dict, item: dict, asked_by: str | None) -> _Decided | None:
    """Whether the item gets a review now, and with what: None when it gets none. Reads the subject's rows and the
    planning configuration once each, so it runs in a worker thread.

    Raises:
        ReviewError: The subject has no reviewer.
    """
    if not subject.may_review(goal, item, asked_by):
        return None
    person = bool(asked_by) and asked_by != PLANNER
    found = _this_run(subject, goal["id"])
    version = subject.version(item)
    row = row_of(found, version)
    again = row is not None and row["state"] not in (*NOT_READ, "running")
    if row is not None and not (
        asked_by and (row["state"] in NOT_READ or (again and person and subject.reviews_again))
    ):
        return None
    config = _planning_settings()
    if not asked_by and not subject.owed(goal, item, found, config):
        return None
    others = subject.reviewers(config)
    if not others:
        raise ReviewError(subject.no_reviewer)
    return _Decided(
        config=config,
        version=version,
        row=row,
        again=again,
        reviewers=others,
        # One that runs again after a review that did not read the version through keeps that one's round.
        round_no=row["round"] if row and not again else len(found) + 1,
        earlier=[f for r in found if r is not row or again for f in r["findings"] if f["status"] in (OPEN, REVISED)],
        limit=subject.limit(config),
    )


async def start(
    subject: Subject, goal: dict, item: dict | None, tasks: Any, events: Any, asked_by: str | None = None
) -> dict | None:
    """Starts a review of the item when it may have one. Returns the review's task, or None.

    The planner starts one by itself when the subject says the item is owed one. asked_by: who asked for this
    review ("Review again"), so it is started whatever the rounds so far, and for a version whose review did not
    start, failed or was canceled. A person may also ask again for a version whose review finished, when the
    subject reviews again (Subject.reviews_again). A person's asking is theirs to pay for. The planner's own
    asking is held to what planning may spend without asking, as every run it starts is.

    When another start recorded a review of the version first, this one records nothing, cancels the task it
    made, and returns None.

    Raises:
        ReviewError: The subject has no reviewer, planning may spend no more, or the task could not be started.
    """
    person = bool(asked_by) and asked_by != PLANNER
    if item is None:
        return None
    decided = await asyncio.to_thread(_decide, subject, goal, item, asked_by)
    if decided is None:
        return None
    version, row, round_no, reviewer = decided.version, decided.row, decided.round_no, decided.reviewers[0]

    if why := await asyncio.to_thread(planning_spend.runaway, goal["id"], tasks):
        subject.log_runaway(goal["id"], why)
        raise ReviewError(f"the {subject.noun} was not reviewed: {why}")
    if not person:
        why = await asyncio.to_thread(planning_spend.refusal, goal, decided.config, tasks, events)
        if why:
            raise ReviewError(f"the {subject.noun} was not reviewed: {why}")
    read = await asyncio.to_thread(subject.reads, goal)

    def made() -> dict:
        skill = skill_text(subject)
        description = subject.prompt(goal, item, read, decided.earlier, skill)
        if skill not in description:
            raise ReviewError(f"its prompt leaves out the {subject.skill} skill. Report this to your Muxxy admin")
        repo, reads = goal_repos.run_repos(goal["repos"])
        return tasks.create(
            # One a person asked for is theirs, and is not counted as planning done unasked. One that reviews a
            # version again names its round, and one that follows an earlier review of the version is a task of its
            # own, named for that one.
            external_ref=f"{subject.ref}{'-asked' if person else ''}:{goal['id']}:{version}"
            + (f":round-{round_no}" if decided.again else "")
            + (f":after-{row['task_id']}" if row and row.get("task_id") else ""),
            repo=repo,
            reads=reads,
            task_type="plan",
            priority=goal["priority"],
            title=subject.title(goal),
            description=description,
            acceptance_checks=[],
            goal_id=goal["id"],
            pin=",".join(decided.reviewers),
            max_usd=str(decided.limit),
        )

    try:
        task = await asyncio.to_thread(made)
    except Exception as err:  # noqa: BLE001 - said to the operator, and tried again at the next pass
        raise ReviewError(f"could not start the {subject.noun}'s review: {err}") from err

    def record() -> str | None:
        """Records the review as running. Returns None when it did, else the task the version's row names: a
        review of it started or finished first."""
        with db.session(autocommit=True) as conn:
            made = conn.execute(
                sql.SQL(
                    "INSERT INTO {} AS r (goal_id, version, round, task_id, reviewer, state) "
                    "VALUES (%s, %s, %s, %s, %s, 'running') ON CONFLICT (goal_id, version) DO UPDATE SET "
                    "task_id = EXCLUDED.task_id, reviewer = EXCLUDED.reviewer, round = EXCLUDED.round, "
                    "state = 'running', summary = '', "
                    "findings = CASE WHEN r.state IN ('failed', 'canceled') THEN '[]'::jsonb ELSE r.findings END, "
                    "updated_at = now() "
                    "WHERE r.state IN ('failed', 'canceled') OR (%s AND r.state IN ('done', 'partial'))"
                ).format(_table(subject)),
                (goal["id"], version, round_no, task["id"], reviewer, decided.again),
            )
            if made.rowcount == 1:
                return None
            held = conn.execute(
                sql.SQL("SELECT task_id FROM {} WHERE goal_id = %s AND version = %s").format(_table(subject)),
                (goal["id"], version),
            ).fetchone()
        return str((held or [""])[0] or "")

    if (held := await asyncio.to_thread(record)) is not None:
        # The task service gives back the task an external ref already names, so the task may be the row's own.
        if held != task["id"]:
            try:
                await asyncio.to_thread(
                    tasks.cancel, task["id"], "Another review of this version started first.", asked_by or PLANNER
                )
            except Exception as err:  # noqa: BLE001 - its run reads and records nothing anyone reads
                log.warning(
                    "goal %s: could not cancel %s review task %s after another review of the version started first: %s",
                    goal["id"],
                    subject.noun,
                    task["id"],
                    err,
                    extra={"problem": "outside"},
                )
        return None
    events.emit(
        subject.started,
        {"goal_id": goal["id"], "version": version, "round": round_no, "task_id": task["id"], "reviewer": reviewer},
        actor=asked_by or PLANNER,
        tags={"goal_id": goal["id"]},
    )
    return task


def not_started(subject: Subject, goal: dict, item: dict, reason: str, events: Any) -> bool:
    """Records that the review the version is owed could not start, with why, as a review that failed. Its page
    then says the version was not reviewed and offers the review again, and the planner stops trying at each pass.
    Returns False when the version already has a review."""
    found = _this_run(subject, goal["id"])
    version = subject.version(item)
    if row_of(found, version) is not None:
        return False
    round_no = len(found) + 1
    with db.session(autocommit=True) as conn:
        made = conn.execute(
            sql.SQL(
                "INSERT INTO {} (goal_id, version, round, task_id, reviewer, state, summary) "
                "VALUES (%s, %s, %s, NULL, '', 'failed', %s) ON CONFLICT DO NOTHING"
            ).format(_table(subject)),
            (goal["id"], version, round_no, reason),
        )
    if made.rowcount != 1:
        return False
    _ended(subject, events, goal["id"], version, round_no, "failed", [], PLANNER)
    return True


def cancel(subject: Subject, goal_id: str, tasks: Any, events: Any, who: str, reason: str) -> dict | None:
    """Ends the goal's running review: cancels its task and keeps the findings it recorded, with state
    "canceled". Returns the review's row, or None when no review runs. A task that already ended is no error."""
    running = next((r for r in subject.rows(goal_id) if r["state"] == "running"), None)
    if running is None:
        return None
    try:
        tasks.cancel(running["task_id"], reason, who)
    except Exception as err:  # noqa: BLE001 - a task that already ended cannot be canceled, and the review ends
        log.info("goal %s: %s review task %s was not canceled: %s", goal_id, subject.noun, running["task_id"], err)
    review = submitted(events, running["task_id"])
    found = subject.parse(review, running["round"]) if review else []
    # A version reviewed again keeps the findings of its earlier rounds.
    findings = running["findings"] + found
    summary = str((review or {}).get("summary") or "").strip()
    write(subject, goal_id, running["version"], state="canceled", findings=findings, summary=summary)
    _ended(subject, events, goal_id, running["version"], running["round"], "canceled", found, who)
    return {**running, "state": "canceled", "findings": findings, "summary": summary}


async def collect(
    subject: Subject,
    goal: dict,
    tasks: Any,
    events: Any,
    step: Callable[[dict], Awaitable[None]] | None = None,
) -> dict | None:
    """Reads an ended review's findings into its row, then takes the subject's step with what it collected, such
    as sending the planner back for what blocks. Returns the review collected, or None when none ended.

    step: what the subject does with a review that recorded findings. A review whose run recorded nothing takes
    no step: it is said as it is, never as a clean review."""
    found = await asyncio.to_thread(subject.rows, goal["id"])
    running = next((r for r in found if r["state"] == "running"), None)
    if running is None:
        return None
    try:
        task = await asyncio.to_thread(tasks.get, running["task_id"])
    except Exception as err:  # noqa: BLE001 - read again at the next pass
        subject.log_unread_task(goal["id"], running["task_id"], err)
        return None
    if task["status"] not in shown.RUN_ENDED:
        return None

    review = await asyncio.to_thread(submitted, events, task["id"])
    if review is None:
        state = "canceled" if task["status"] == "canceled" else "failed"
        await asyncio.to_thread(write, subject, goal["id"], running["version"], state=state)
        _ended(subject, events, goal["id"], running["version"], running["round"], state, [], PLANNER)
        return {**running, "state": state}
    this_run = await asyncio.to_thread(subject.this_run, goal["id"], found)
    new = await subject.written(await asyncio.to_thread(subject.parse, review, running["round"]))
    # What the reviewer says of its earlier findings, on the rows that hold them: this run's other versions, and
    # the earlier rounds of a version reviewed again, which its own row keeps before the new findings.
    fixed = {str(p.get("id") or "").strip(): bool(p.get("fixed")) for p in review.get("previous") or []}
    for row in this_run:
        if row["version"] == running["version"] or not row["findings"]:
            continue
        changed = _marked(row["findings"], fixed)
        if changed != row["findings"]:
            await asyncio.to_thread(write, subject, goal["id"], row["version"], findings=changed)
    findings = _marked(running["findings"], fixed) + new
    state = "done" if task["status"] == "closed" else "canceled" if task["status"] == "canceled" else "partial"
    summary = str(review.get("summary") or "").strip()
    # The summary is the reviewer's own words, shown with its findings: through the writing pass like them.
    [summary] = [str(s).strip() or summary for s in await outbound.plain([summary])] if summary else [summary]
    await asyncio.to_thread(
        write, subject, goal["id"], running["version"], state=state, findings=findings, summary=summary
    )
    _ended(subject, events, goal["id"], running["version"], running["round"], state, new, PLANNER)
    collected = {**running, "state": state, "findings": findings, "summary": summary}
    if step is not None:
        await step(collected)
    return collected


def _marked(findings: list[dict[str, Any]], fixed: dict[str, bool]) -> list[dict[str, Any]]:
    """The findings, each the reviewer named in `previous` marked fixed or open, when nothing else settled it."""
    return [
        {**f, "status": FIXED if fixed.get(f["id"]) else OPEN}
        if f["id"] in fixed and f["status"] in (OPEN, REVISED)
        else f
        for f in findings
    ]


def settle(subject: Subject, goal_id: str, finding_ids: list[str], status: str) -> int:
    """Gives each named finding the status. Returns how many changed."""
    changed = 0
    for row in subject.rows(goal_id):
        new = [
            {**f, "status": status} if f["id"] in finding_ids and f["status"] != status else f for f in row["findings"]
        ]
        if new != row["findings"]:
            changed += sum(1 for a, b in zip(new, row["findings"], strict=True) if a != b)
            write(subject, goal_id, row["version"], findings=new)
    return changed
