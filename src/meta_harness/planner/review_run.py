"""One review run for every review the planner starts before work is built from what it reviews.

A review run reviews a subject: something with versions, a prompt, a skill, and a step to take with the findings.
A goal's plan is one subject (plan_review.py) and a goal's document the other (document_review.py). This module holds
what every review run needs, and never asks which subject it has:

- the reviewers in order: the subject names them, the one the goal's owner picked for reviews goes first when it is
  among them, and the task pins every one in that order, so the run moves to the next when one cannot go on. The
  review records the first;
- the read-only task: a planning task (type `plan`) that opens no pull request, told apart by its external ref,
  and titled for its subject (title). One the planner starts itself is held to what planning may spend unasked
  (planning_spend.py), and each is held to one review's spend limit (spend_limit);
- the locked skill in its prompt: the shipped skill's text, never a saved copy, so a pull request decides it, and
  the goal's fields every prompt shows (goal_fields);
- reading what the reviewer recorded with `submit_review`, the review tool every review run has, into findings
  (parse), and marking each earlier finding it names fixed or open;
- counting a problem once: a finding that says an earlier one is still open is that earlier finding (once), in the
  rows as they are read and as they are written;
- one row for each version reviewed, in the subject's table, numbered by round within one run of reviews, with who
  asked and the subject's own columns written in the same insert (Subject.extra);
- the answer a question gets, kept on its finding (answer) until a fix has written it into the subject, whatever a
  later review says of the question, and dropped when a review after that fix says it is still open;
- canceling a running review, which keeps the findings it recorded;
- where a version's review stands (standing, in one vocabulary for every subject), which findings block (blocking),
  how a page groups them (groups), the review as a page shows it (current), and what a finding the review raised
  lacks (written, by the one rule in outbound/findings.py): the three plain lines it opens with, and the answers of a
  question that offers none. Its evidence is kept as the reviewer wrote it.

The subject says the rest: which versions make one run of reviews, when a version may be reviewed and is owed a
review, its reviewers, its prompt, how a finding reads, and its own log lines.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal
import logging
import re
from typing import Any, Protocol, TypeVar

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors, goal_repos, outbound, overrides, owners, said, shown
from meta_harness.config import skills as shipped_skills
from meta_harness.config import store as config_store
from meta_harness.health import dispatch as health_dispatch
from meta_harness.outbound import findings as plain_lines
from meta_harness.planner import planning_spend
from meta_harness.work import Work

log = logging.getLogger("meta_harness.planner")

BLOCKING, ADVICE = "blocking", "advice"
# A finding's status. open: nothing has settled it. fixed: the reviewer said a revision fixed it. revised: the
# subject was sent back for it and nobody has looked again. dismissed: an operator said it is not a problem.
OPEN, FIXED, REVISED, DISMISSED = "open", "fixed", "revised", "dismissed"
# The states of a review that ended without reading its subject through.
NOT_READ = ("failed", "canceled")
# Who a run is recorded as when the planner starts it itself.
PLANNER = "planner"
# Where a version's review stands (standing), for every subject. NONE: it has none. DUE: it is owed one that has
# not started yet, said by a subject whose versions wait for their review (plan_review.standing). RUNNING.
# UNFINISHED: it did not start, failed or was canceled, so the version has not been reviewed. BLOCKED: it ended, and
# a finding that blocks is open across this run of reviews. PASSED: it ended with nothing that blocks open.
NONE, DUE, RUNNING, UNFINISHED, BLOCKED, PASSED = "", "due", "running", "unfinished", "blocked", "passed"
# The fields of a finding that say one thing together, so a finding said again takes each group whole from one review
# (_said_again): its three plain lines with whether they passed, and a question's answers with the best one's place and
# why it is the best.
LINES = (*plain_lines.FIELDS, plain_lines.PASSED)
CHOICES = plain_lines.CHOICES
# A finding's kind, in square brackets at the start of what the reviewer wrote.
_KIND = re.compile(r"^\s*\[(\w+)\]\s*")
# How a finding opens, after its kind, when it says an earlier one is still open: "Still open from d1-1." It is that
# earlier finding (once). The adversarial-plan-review skill asks for this form, and the document-review skill asks for
# no such finding, though its reviewers wrote some. The words, one id, in code marks or not, and the end of the
# sentence or a comma. A text that names an earlier finding any other way, or names two, is a finding of its own: one
# problem counted twice is seen, and one counted as another is lost.
_STILL_OPEN = re.compile(r"^\s*still open from `?(\w+-\d+)`?\s*(?:[.:;,]\s*|$)", re.IGNORECASE)


class ReviewError(errors.NotNow, RuntimeError):
    """The review cannot be done as asked. The message says why and what to do, for the operator."""


class Subject(Protocol):
    """What a review run asks of the thing it reviews. An item is one version of it, such as a plan as saved, with
    the `version` its table keys it by.

    `start` and `collect` call each method that may block in a worker thread, off the event loop: every one but
    the two log methods. config: the planning configuration, read once for each review that starts; None where the
    caller has not read it, for the subject to read only if it needs it."""

    # Its name in what the operator and the log read ("the plan was not reviewed"), and in the event types its
    # reviews record: <noun>_review_started when one starts and <noun>_review_finished when one ends.
    noun: str
    # The locked skill that holds the reviewer's instructions.
    skill: str
    # Its table of reviews in the planner's schema, keyed by goal and version: the columns every review has, and
    # those `extra` fills.
    table: str
    # The columns its table's rows are ordered by, oldest first.
    order: tuple[str, ...]
    # How its review tasks' external refs start: <ref>[-asked]:<goal id>:<version>.
    ref: str
    # The kind its review tasks are made with (tasks/kinds.py), which the scheduler and the run service read.
    kind: str
    # What the operator is told when it has no reviewer, with what to do.
    no_reviewer: str
    # What a person presses to start the count of planning spent unasked again, said when that count stops a review
    # the planner would start (planning_spend.refusal).
    restarts: str

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        """Of the goal's reviews, those of one run of reviews and revisions: the rounds counted so far."""
        ...

    def may_review(self, goal: dict, item: dict, asked_by: str | None, row: dict | None) -> bool:
        """Whether the item may be reviewed now: by the planner itself, or for the person who asked. row: the item's
        review in this run so far, or None; a person asking again of one that finished gets the next round only
        where the subject says so."""
        ...

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any] | None) -> bool:
        """Whether the planner starts a review of the item by itself, given this run of reviews."""
        ...

    def reviewers(self, goal: dict, config: dict[str, Any]) -> list[str]:
        """The candidates that may review the goal's item, in the sysadmin's order; empty when there is none."""
        ...

    def reads(self, goal: dict) -> Any:
        """What the prompt needs that is read for each review, before its task is made."""
        ...

    def prompt(self, goal: dict, item: dict, read: Any, earlier: list[dict[str, Any]], skill: str) -> str:
        """What the reviewer is asked: the skill's text as given, the item, what `reads` gave, and the earlier
        findings."""
        ...

    def parse(self, review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
        """What the reviewer recorded as findings, each with an id, severity and status (parse_findings)."""
        ...

    def passages(self, goal_id: str, version: Any, findings: list[dict[str, Any]]) -> list[str]:
        """The part of the version each finding is about, in its own words, for whoever writes the finding's plain
        lines (written); "" where the subject has none to give."""
        ...

    def extra(self, item: dict, person: str) -> dict[str, Any]:
        """The values of its table's own columns for the item's review, written with the row. person: who asked
        for the review, or "" for the planner."""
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
    planning_spend.counts_review(subject.ref, started(subject))
    return subject


def check_settings() -> None:
    """Raises RuntimeError when a subject's skill is missing or not locked, when a subject has no words for what its
    review found (said.REVIEW_LINES), or when no subject is registered."""
    if not SUBJECTS:
        raise RuntimeError(
            "no review subject is registered: the planner imports plan_review and document_review before it starts"
        )
    shipped_skills.check_locked([subject.skill for subject in SUBJECTS.values()])
    if unsaid := sorted({each.noun for each in SUBJECTS.values()} - said.REVIEW_LINES.keys()):
        raise RuntimeError(f"no line says what a {unsaid[0]} review found: add one to said.REVIEW_LINES")


def started(subject: Subject) -> str:
    """The event type a subject's review records when it starts."""
    return f"{subject.noun}_review_started"


def finished(subject: Subject) -> str:
    """The event type a subject's review records when it ends."""
    return f"{subject.noun}_review_finished"


def title(subject: Subject, goal: dict) -> str:
    """A review task's title: what it reviews, for which goal."""
    return f"Review the {subject.noun}: {goal.get('title') or goal['statement']}"[:300]


def policy_reviewers() -> list[str]:
    """The task policy's pull request reviewers, in order: read-only runs with the review tool. Empty when there is
    no policy to read."""
    try:
        return [
            str(r) for r in (config_store.current_document("task_policy").get("review") or {}).get("reviewers") or []
        ]
    except Exception:  # noqa: BLE001 - with no policy to read there is no reviewer, and the review says so
        return []


def spend_limit() -> Decimal:
    """The spend limit of one review, whatever its subject: Spend limit of one review, of a plan or a document, on
    the Advanced settings, read now. Left out, it is the planner's spend limit for whoever the work is for: the
    planning configuration's max_usd, or the goal owner's own on Settings."""
    from meta_harness.config import advanced

    return advanced.value("review_max_usd")


def skill_text(subject: Subject) -> str:
    """The reviewer's instructions: the shipped skill's text, without its frontmatter. Never the stored copy:
    the control plane puts this in a prompt, so a pull request decides what it says."""
    return shipped_skills.shipped_text(subject.skill)


def goal_fields(goal: dict) -> dict[str, str]:
    """The goal as every review's prompt shows it: its title, statement, the repo its run works in, its repos, and
    where the others are."""
    return {
        "title": goal.get("title") or "",
        "statement": goal["statement"],
        "repo": goal_repos.run_repos(goal["repos"])[0],
        "repos": ", ".join(goal["repos"]),
        "others": goal_repos.where_others(goal["repos"]),
    }


def parse_findings(
    review: dict[str, Any],
    round_no: int,
    mark: str,
    kinds: tuple[str, ...],
    ends: re.Pattern[str],
    more: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """What the reviewer recorded with `submit_review`, as findings, each with an id that stays its own:
    <mark><round>-<n>.

    A finding's `body` is its kind in square brackets (one of kinds, else none is kept), what is wrong, and a line
    `ends` finds, then what would settle it (`change`). Its `path` is what it is about (`tasks`). A finding that does
    not keep to that is still kept, with what it said. Its three plain lines are kept when the reviewer wrote any
    (plain_lines.Lines), and a question's answers (plain_lines.options). more: the subject's own fields of a finding, from the
    word `ends` caught (its first group, "" when it has none) and the finding as recorded; `asks` says that it is a
    question."""
    found = []
    for n, raw in enumerate(review.get("findings") or [], start=1):
        body = str(raw.get("body") or "").strip()
        kind = _KIND.match(body)
        rest = body[kind.end() :] if kind else body
        split = ends.split(rest, maxsplit=1)
        where = str(raw.get("path") or "").strip()
        finding = {
            "id": f"{mark}{round_no}-{n}",
            "kind": kind.group(1).lower() if kind and kind.group(1).lower() in kinds else "",
            "severity": BLOCKING if raw.get("blocking", True) else ADVICE,
            "says": split[0].strip(),
            "change": split[-1].strip() if len(split) > 1 else "",
            "tasks": [where] if where else [],
            "status": OPEN,
        }
        if more is not None:
            finding.update(more(split[1] if len(split) == 3 else "", raw))
        if lines := plain_lines.of(raw, body):
            finding.update(lines.fields())
        if finding.get("asks"):
            finding.update(plain_lines.options(raw, body))
        found.append(finding)
    return found


def as_read(row: dict) -> dict:
    """A row of a subject's table as its readers take it, with its times as text."""
    for key in ("created_at", "updated_at"):
        row[key] = row[key].isoformat()
    return row


def _table(subject: Subject) -> sql.Identifier:
    return sql.Identifier("planner", subject.table)


def _stored(subject: Subject, goal_id: str) -> list[dict]:
    """The goal's reviews of the subject as its table holds them, for `rows` and `_rows_to_change`."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            sql.SQL("SELECT * FROM {} WHERE goal_id = %s ORDER BY {}").format(
                _table(subject), sql.SQL(", ").join(map(sql.Identifier, subject.order))
            ),
            (goal_id,),
        )
        return [as_read(r) for r in cur.fetchall()]


def rows(subject: Subject, goal_id: str) -> list[dict]:
    """The goal's reviews of the subject, oldest first (Subject.order), each with every column its table has, as
    `as_read` gives a row, and each problem held once (once). Everything that reads a review's findings reads them
    here, so no page, count or prompt has a repeat to leave out."""
    return once(_stored(subject, goal_id))


def _rows_to_change(subject: Subject, goal_id: str) -> list[dict]:
    """The goal's reviews (rows), for a caller about to change a finding's status. A repeat the table holds as a
    finding of its own, from before `once`, is first written as `rows` reads it, so a status given to the earlier
    finding is not undone by the repeat at the next read."""
    stored = _stored(subject, goal_id)
    found = once(stored)
    for was, now in zip(stored, found, strict=True):
        if now["findings"] != was["findings"]:
            write(subject, goal_id, now["version"], findings=now["findings"])
    return found


def once(found: list[dict]) -> list[dict]:
    """The rows, oldest first, with each problem held once: a finding that says an earlier one is still open
    (_STILL_OPEN) is that earlier finding (_said_again), and its own row no longer holds it. An id names its newest
    finding, since a plan's rounds, and so its ids, start again after an operator's edit. So a finding whose own id an
    earlier one holds as a repeat's takes it from that one: a review asked for again keeps the round of the canceled
    one before it (_decide), and that one's repeat had this id. A status given by the id (settle) is then this
    finding's alone."""
    kept: list[list[dict[str, Any]]] = []
    # Where each id's finding is: its row and its place in it. A repeat's id leads to the finding it repeats.
    held: dict[str, tuple[int, int]] = {}
    for at, row in enumerate(found):
        kept.append([])
        for finding in row["findings"]:
            named = _STILL_OPEN.match(str(finding.get("says") or ""))
            earlier = held.get(named[1].lower()) if named else None
            if earlier is None:
                own = str(finding.get("id") or "")
                if own in held and kept[held[own][0]][held[own][1]].get("id") != own:
                    of_row, n = held[own]
                    was = kept[of_row][n]
                    kept[of_row][n] = {**was, "repeats": [i for i in was.get("repeats") or [] if i != own]}
                earlier = (at, len(kept[at]))
                kept[at].append(finding)
            else:
                of_row, n = earlier
                kept[of_row][n] = _said_again(kept[of_row][n], finding, row["version"])
            held |= dict.fromkeys(ids_of(finding), earlier)
    return [{**row, "findings": findings} for row, findings in zip(found, kept, strict=True)]


def _said_again(earlier: dict[str, Any], later: dict[str, Any], version: Any) -> dict[str, Any]:
    """The earlier finding once a later review said it is still open: under its own id, open again, as the later review
    put it, since those words and that line are about the version it read (`version`). What the later review left out
    stays as the earlier one said it. `repeats` holds the ids later reviews gave it (ids_of). One an operator
    dismissed stays dismissed.

    Its plain lines and its answers are the later review's when it gave any. The earlier ones stay only while they still
    fit what the finding says: the lines when the later review said nothing new, and the answers when it brought no fix
    or question of its own. Lines kept beside new evidence would say what the finding no longer does.

    The answer a question was given stays until a fix has written it into the subject (answered), so nobody is asked
    again what they answered because a review said it in other words. The question stays with it, in the words they
    answered: a later review that asks it another way, or chose a fix for it, changes nothing of the finding, since
    "yes" to one wording may be "no" to the other and the fix is told the question beside the answer. An option they
    picked is kept in its words once the later review offers other answers to the same question, since its number
    would name another."""
    to_write = bool(answered([earlier]))
    says = _STILL_OPEN.sub("", str(later["says"]))
    repeats = {"repeats": [*(earlier.get("repeats") or []), *sorted(ids_of(later))]}
    status = earlier["status"] if earlier["status"] == DISMISSED else later["status"]
    if to_write and later.get("change"):
        return {**earlier, **repeats, "status": status}
    nothing_new = not says and not later.get("change")
    if nothing_new:
        said_now = {**earlier, **repeats, "status": status}
    else:
        said_now = {**earlier, **later, **repeats, "id": earlier["id"], "status": status, "version": version}
        said_now["says"] = says or earlier["says"]
        if not later.get("change"):
            said_now.update({k: v for k, v in earlier.items() if k in ("change", "asks")})
    for together, earlier_fits in ((LINES, nothing_new), (CHOICES, not later.get("change"))):
        source = earlier if earlier_fits and not any(later.get(k) for k in together) else later
        said_now = {k: v for k, v in said_now.items() if k not in together}
        said_now |= {k: source[k] for k in together if k in source}
    # A question the later review settled with a fix has no choice left to make.
    if not said_now.get("asks"):
        said_now = {k: v for k, v in said_now.items() if k not in CHOICES}
    if not to_write:
        return _unanswered(said_now)
    if said_now.get("options") != earlier.get("options"):
        said_now["answer"] = {**earlier["answer"], "option": None, "words": answer_of(earlier)}
    return said_now


def _unanswered(finding: dict[str, Any]) -> dict[str, Any]:
    """The finding without the answer it was given, so its question is asked again."""
    return {k: v for k, v in finding.items() if k != "answer"}


def ids_of(finding: dict[str, Any]) -> set[str]:
    """Every id the reviews gave the finding: its own, and the one each later review that repeated it used (once)."""
    return {str(i) for i in (finding.get("id"), *(finding.get("repeats") or [])) if i}


def row_of(found: list[dict], version: Any) -> dict | None:
    """The review of this version among those found, or None."""
    return next((r for r in found if r["version"] == version), None)


def findings_of(found: list[dict]) -> list[dict[str, Any]]:
    """Every finding the rows hold, oldest row first."""
    return [f for r in found for f in r["findings"]]


def blocking(findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The findings that block and are still open: what a review leaves for its subject's owner or its next step."""
    return [f for f in findings if f.get("status") == OPEN and f.get("severity") == BLOCKING]


def asked(findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The open questions with no answer (answer_of), one whose record says no answer clearly among them: a question
    never reads as answered but by the answer it holds."""
    return [f for f in findings if f.get("status") == OPEN and f.get("asks") and not answer_of(f)]


def answered(findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The open questions that have an answer no one has written into the subject yet."""
    return [f for f in findings if f.get("status") == OPEN and f.get("asks") and answer_of(f)]


def answer_of(finding: dict[str, Any]) -> str:
    """The answer a question was given, in words: what the person typed, or the option picked with what it changes. ""
    when it has none, or its record names no option the question offers."""
    given, offered = finding.get("answer") or {}, finding.get("options") or []
    option = given.get("option")
    if option is None:
        return str(given.get("words") or "").strip()
    picked = offered[option - 1] if 1 <= option <= len(offered) else {}
    parts = (str(picked.get(part) or "").strip() for part in ("answer", "changes"))
    return " ".join(part if part.endswith((".", "!", "?")) else f"{part}." for part in parts if part)


def groups(findings: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """The findings' ids as a page groups them, so no page decides from a finding's fields: blocking (open, and it
    blocks), advice (open, and only advice), fixed (fixed or revised) and dismissed."""
    is_open = lambda f: f.get("status") == OPEN  # noqa: E731
    return {
        "blocking": [f.get("id") for f in blocking(findings)],
        "advice": [f.get("id") for f in findings if is_open(f) and f.get("severity") == ADVICE],
        "fixed": [f.get("id") for f in findings if f.get("status") in (FIXED, REVISED)],
        "dismissed": [f.get("id") for f in findings if f.get("status") == DISMISSED],
    }


def standing(found: list[dict], version: Any = None) -> str:
    """Where the review of the version stands among the rows of one run of reviews: NONE when none of them is its,
    RUNNING, UNFINISHED, BLOCKED or PASSED. version: None for the newest row's. Every subject's pages and passes
    read this one answer, so a page never says a review stands where the planner does not take it to."""
    row = row_of(found, version) if version is not None else (found[-1] if found else None)
    if row is None:
        return NONE
    if row["state"] == "running":
        return RUNNING
    if row["state"] in NOT_READ:
        return UNFINISHED
    return BLOCKED if blocking(findings_of(found)) else PASSED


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
        finished(subject),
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


def this_run(subject: Subject, goal_id: str) -> list[dict]:
    """The goal's reviews of one run of reviews and revisions (Subject.this_run)."""
    return subject.this_run(goal_id, rows(subject, goal_id))


def rounds_of(found: list[dict]) -> int:
    """How many rounds the rows of one run of reviews hold: their highest round. A version reviewed again keeps one
    row, whose round is its newest, so the count is not the rows'."""
    return max([len(found), *(int(r["round"]) for r in found)])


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
    # Whether it reviews again a version whose review finished: a person asked, and the subject allowed it.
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
    person = bool(asked_by) and asked_by != PLANNER
    found = this_run(subject, goal["id"])
    version = item["version"]
    row = row_of(found, version)
    if not subject.may_review(goal, item, asked_by, row):
        return None
    again = row is not None and row["state"] not in (*NOT_READ, "running")
    if row is not None and not (asked_by and (row["state"] in NOT_READ or (again and person))):
        return None
    config = _planning_settings()
    if not asked_by and not subject.owed(goal, item, found, config):
        return None
    others = subject.reviewers(goal, config)
    if not others:
        raise ReviewError(subject.no_reviewer)
    others = overrides.pick_first(others, overrides.job_pick(overrides.REVIEWS, owners.owner_of(goal)))
    return _Decided(
        config=config,
        version=version,
        row=row,
        again=again,
        reviewers=others,
        # One that runs again after a review that did not read the version through keeps that one's round.
        # Any other is the run's next round, after its highest, so a finding's id (round and number) names one finding.
        round_no=row["round"] if row and not again else rounds_of(found) + 1,
        earlier=[f for r in found if r is not row or again for f in r["findings"] if f["status"] in (OPEN, REVISED)],
        limit=spend_limit(),
    )


def ref_of(
    subject: Subject, goal_id: str, version: Any, person: bool, again_round: int | None, row: dict | None
) -> str:
    """A review task's external ref: <ref>[-asked]:<goal id>:<version>[:round-<n>][:after-<task id>]. One a person
    asked for is theirs, and is not counted as planning done unasked. One that reviews a version again names its round
    (again_round), and one that follows an earlier review of the version is a task of its own, named for that one.
    What the task is for is its kind (Subject.kind), never its ref."""
    return (
        f"{subject.ref}{'-asked' if person else ''}:{goal_id}:{version}"
        + (f":round-{again_round}" if again_round is not None else "")
        + (f":after-{row['task_id']}" if row and row.get("task_id") else "")
    )


def version_of(ref: str) -> int | None:
    """The version a review task read, from its external ref (ref_of). None for a ref that names none."""
    parts = ref.split(":")
    return int(parts[2]) if len(parts) > 2 and parts[2].isdecimal() else None


def _insert(subject: Subject, columns: dict[str, Any], on_conflict: sql.Composable) -> sql.Composed:
    """An insert of a review's row with these columns, then what it does when the version has one (ON CONFLICT)."""
    names = sql.SQL(", ").join(map(sql.Identifier, columns))
    values = sql.SQL(", ").join([sql.Placeholder()] * len(columns))
    return sql.SQL("INSERT INTO {} AS r ({}) VALUES ({}) {}").format(_table(subject), names, values, on_conflict)


async def start(
    subject: Subject, goal: dict, item: dict | None, tasks: Any, events: Any, asked_by: str | None = None
) -> dict | None:
    """Starts a review of the item when it may have one. Returns the review's task, or None.

    The planner starts one by itself when the subject says the item is owed one. asked_by: who asked for this
    review ("Review again"), so it is started whatever the rounds so far, and for a version whose review did not
    start, failed or was canceled. A person may also ask again for a version whose review finished, when the
    subject allows it (Subject.may_review). A person's asking is theirs to pay for. The planner's own asking is held
    to what planning may spend without asking, as every run it starts is. The row records who asked, and the
    subject's own columns (Subject.extra).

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
        why = await asyncio.to_thread(
            planning_spend.refusal, goal, decided.config, tasks, events, again=subject.restarts
        )
        if why:
            raise ReviewError(f"the {subject.noun} was not reviewed: {why}")
    read = await asyncio.to_thread(subject.reads, goal)

    def made() -> dict:
        skill = skill_text(subject)
        description = subject.prompt(goal, item, read, decided.earlier, skill)
        if skill not in description:
            raise ReviewError(f"its prompt leaves out the {subject.skill} skill. Report this to your Muxxy admin")
        repo, reads = goal_repos.run_repos(goal["repos"])
        repairs = [issue["ref"] for issue in item.get("issues") or []] if health_dispatch.repair_goal(goal) else None
        if repairs is not None:
            health_dispatch.guard_task(repairs)
        task = tasks.create(
            external_ref=ref_of(subject, goal["id"], version, person, round_no if decided.again else None, row),
            repo=repo,
            reads=reads,
            task_type="plan",
            kind=subject.kind,
            renews="plan",
            priority=goal["priority"],
            title=title(subject, goal),
            description=description,
            acceptance_checks=[],
            goal_id=goal["id"],
            pin=",".join(decided.reviewers),
            max_usd=str(decided.limit),
        )
        if repairs is not None:
            health_dispatch.guard_task(repairs, task["id"])
        return task

    try:
        task = await asyncio.to_thread(made)
    except Exception as err:  # noqa: BLE001 - said to the operator, and tried again at the next pass
        raise ReviewError(f"could not start the {subject.noun}'s review: {err}") from err

    def record() -> str | None:
        """Records the review as running, with who asked and the subject's own columns. Returns None when it did,
        else the task the version's row names: a review of it started or finished first."""
        extra = subject.extra(item, (asked_by or "") if person else "")
        columns = {
            "goal_id": goal["id"],
            "version": version,
            "round": round_no,
            "task_id": task["id"],
            "reviewer": reviewer,
            "state": "running",
            **extra,
        }
        kept = sql.SQL("").join(sql.SQL(", {0} = EXCLUDED.{0}").format(sql.Identifier(name)) for name in extra)
        sets = sql.SQL(
            "SET task_id = EXCLUDED.task_id, reviewer = EXCLUDED.reviewer, round = EXCLUDED.round{}, "
            "state = 'running', summary = '', "
            "findings = CASE WHEN r.state IN ('failed', 'canceled') THEN '[]'::jsonb ELSE r.findings END, "
            "updated_at = now() "
            "WHERE r.state IN ('failed', 'canceled') OR (%s AND r.state IN ('done', 'partial'))"
        ).format(kept)
        update = sql.SQL("ON CONFLICT (goal_id, version) DO UPDATE {}").format(sets)
        with db.session(autocommit=True) as conn:
            made = conn.execute(_insert(subject, columns, update), (*columns.values(), decided.again))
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
        started(subject),
        {"goal_id": goal["id"], "version": version, "round": round_no, "task_id": task["id"], "reviewer": reviewer},
        actor=asked_by or PLANNER,
        tags={"goal_id": goal["id"]},
    )
    return task


def not_started(subject: Subject, goal: dict, item: dict, reason: str, events: Any) -> bool:
    """Records that the review the version is owed could not start, with why, as a review that failed. Its page
    then says the version was not reviewed and offers the review again, and the planner stops trying at each pass.
    Returns False when the version already has a review."""
    found = this_run(subject, goal["id"])
    version = item["version"]
    if row_of(found, version) is not None:
        return False
    round_no = rounds_of(found) + 1
    columns = {
        "goal_id": goal["id"],
        "version": version,
        "round": round_no,
        "task_id": None,
        "reviewer": "",
        "state": "failed",
        "summary": reason,
        **subject.extra(item, ""),
    }
    with db.session(autocommit=True) as conn:
        made = conn.execute(_insert(subject, columns, sql.SQL("ON CONFLICT DO NOTHING")), tuple(columns.values()))
    if made.rowcount != 1:
        return False
    _ended(subject, events, goal["id"], version, round_no, "failed", [], PLANNER)
    return True


def cancel(subject: Subject, goal_id: str, tasks: Any, events: Any, who: str, reason: str) -> dict | None:
    """Ends the goal's running review: cancels its task and keeps the findings it recorded, with state
    "canceled". Returns the review's row, or None when no review runs. A task that already ended is no error."""
    running = next((r for r in rows(subject, goal_id) if r["state"] == "running"), None)
    if running is None:
        return None
    try:
        tasks.cancel(running["task_id"], reason, who)
    except Exception as err:  # noqa: BLE001 - a task that already ended cannot be canceled, and the review ends
        log.info("goal %s: %s review task %s was not canceled: %s", goal_id, subject.noun, running["task_id"], err)
    review = submitted(events, running["task_id"])
    found = subject.parse(review, running["round"]) if review else []
    ended = {"state": "canceled", "summary": str((review or {}).get("summary") or "").strip()}
    kept = _keep(subject, goal_id, running["version"], found, {}, {}, **ended)
    _ended(subject, events, goal_id, running["version"], running["round"], "canceled", kept.new, who)
    return {**running, **ended, "findings": kept.findings}


@dataclass(frozen=True)
class _Kept:
    """Where the findings of a review that ended went (_keep). findings: those its version's row now holds, which keeps
    its earlier rounds' too. new: the ones no earlier review had. again: the earlier findings it said are still open
    that other versions' rows hold, as they read now, but for one an operator dismissed."""

    findings: list[dict[str, Any]]
    new: list[dict[str, Any]]
    again: list[dict[str, Any]]


def _judged(
    subject: Subject,
    goal_id: str,
    found: list[dict],
    version: Any,
    recorded: list[dict[str, Any]],
    fixed: dict[str, bool],
) -> list[dict]:
    """This run of reviews' rows as the version's review leaves them, that version's last: its new findings on its own
    row, and what it says of its earlier findings on the rows that hold them. fixed: what it says of each in
    `previous`, by id. A finding that says an earlier one is still open opens that one again, whatever `previous` says
    of it, and adds none (once)."""
    named = [_STILL_OPEN.match(str(f.get("says") or "")) for f in recorded]
    fixed = fixed | {still[1].lower(): False for still in named if still}
    others = [row for row in subject.this_run(goal_id, found) if row["version"] != version]
    own = next(row for row in found if row["version"] == version)
    judged = [{**row, "findings": _marked(row["findings"], fixed)} for row in (*others, own)]
    judged[-1]["findings"] += recorded
    return once(judged)


def _keep(
    subject: Subject,
    goal_id: str,
    version: Any,
    recorded: list[dict[str, Any]],
    fixed: dict[str, bool],
    worded: dict[str, dict[str, Any]],
    **ended: Any,
) -> _Kept:
    """Writes what the version's review recorded (_judged) on the rows it changed, with what was written for its
    findings (worded: `written`), and `ended` (the review's state and summary) on the version's own."""
    found = _rows_to_change(subject, goal_id)
    held = {row["version"]: row["findings"] for row in found}
    *earlier, mine = [
        {**row, "findings": [{**f, **worded.get(f["id"], {})} for f in row["findings"]]}
        for row in _judged(subject, goal_id, found, version, recorded, fixed)
    ]
    for now in earlier:
        if now["findings"] != held[now["version"]]:
            write(subject, goal_id, now["version"], findings=now["findings"])
    write(subject, goal_id, version, findings=mine["findings"], **ended)
    given = {f["id"] for f in recorded}
    return _Kept(
        mine["findings"],
        [f for f in mine["findings"] if f["id"] in given],
        [f for row in earlier for f in row["findings"] if ids_of(f) & given and f["status"] == OPEN],
    )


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
    found = await asyncio.to_thread(rows, subject, goal["id"])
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
    recorded = await asyncio.to_thread(subject.parse, review, running["round"])
    fixed = {str(p.get("id") or "").strip(): bool(p.get("fixed")) for p in review.get("previous") or []}
    worded = await written(subject, goal, running["version"], recorded, fixed)
    state = "done" if task["status"] == "closed" else "canceled" if task["status"] == "canceled" else "partial"
    summary = str(review.get("summary") or "").strip()
    # The summary is the reviewer's own words, shown with its findings: through the writing pass, which they skip.
    [summary] = [str(s).strip() or summary for s in await outbound.plain([summary])] if summary else [summary]
    ended = {"state": state, "summary": summary}
    kept = await asyncio.to_thread(_keep, subject, goal["id"], running["version"], recorded, fixed, worded, **ended)
    _ended(subject, events, goal["id"], running["version"], running["round"], state, kept.new, PLANNER)
    # The step is given the earlier findings this review raised again too, wherever they are held: they are what it
    # found, though it adds none.
    collected = {**running, **ended, "findings": [*kept.findings, *kept.again]}
    if step is not None:
        await step(collected)
    return collected


def _marked(findings: list[dict[str, Any]], fixed: dict[str, bool]) -> list[dict[str, Any]]:
    """The findings, each the reviewer named in `previous` marked fixed or open, when nothing else settled it. A
    reviewer given one problem under two ids (ids_of) fixed it only when it says so of both. A question whose answer
    was written into the subject and that is still open is asked again (_unanswered)."""

    def marked(f: dict[str, Any]) -> dict[str, Any]:
        judged = [fixed[i] for i in ids_of(f) if i in fixed]
        if not judged or f["status"] not in (OPEN, REVISED):
            return f
        if all(judged):
            return {**f, "status": FIXED}
        return {**(_unanswered(f) if f["status"] == REVISED else f), "status": OPEN}

    return [marked(f) for f in findings]


def settle(subject: Subject, goal_id: str, finding_ids: list[str], status: str) -> int:
    """Gives each named finding of this run of reviews the status. Returns how many changed."""
    return _change(subject, goal_id, set(finding_ids), lambda f: {**f, "status": status})


def answer(subject: Subject, goal_id: str, finding_id: str, given: dict[str, Any]) -> bool:
    """Records the answer an open question of this run of reviews was given, on its finding: `given`, which the
    subject's own code decides. Returns whether it was recorded: False when the finding is no open question, or has
    an answer already, so a second press changes nothing."""
    return bool(_change(subject, goal_id, {finding_id}, lambda f: {**f, "answer": given} if asked([f]) else f))


def _change(subject: Subject, goal_id: str, named: set[str], change: Callable[[dict[str, Any]], dict[str, Any]]) -> int:
    """Writes what `change` makes of each finding these ids name, in this run of reviews: an earlier run's may have
    the same id (Subject.this_run). Returns how many it changed."""
    changed = 0
    for row in subject.this_run(goal_id, _rows_to_change(subject, goal_id)):
        new = [change(f) if ids_of(f) & named else f for f in row["findings"]]
        if new != row["findings"]:
            changed += sum(1 for a, b in zip(new, row["findings"], strict=True) if a != b)
            write(subject, goal_id, row["version"], findings=new)
    return changed


def _run_to(every: list[dict], version: Any) -> list[dict]:
    """The reviews of an earlier run that read this version, up to its own: each run of reviews starts at round 1."""
    found: list[dict] = []
    for row in every:
        found = [row] if row["round"] == 1 else [*found, row]
        if row["version"] == version:
            return found
    return []


def current(subject: Subject, goal_id: str, newest: Any = None, version: Any = None) -> dict | None:
    """The review as its page shows it: who reviewed, how many rounds, whether one is running, every finding of this
    run of reviews with its status, merged across rounds, what they count to, their ids as a page groups them
    (groups), and what it found in one line (said.review_line). None when there is none. newest: the subject's
    version now, which that line names when the review read an earlier one. version: the review of this version in
    place of the newest, with the rounds of its run before it."""
    every = rows(subject, goal_id)
    found = subject.this_run(goal_id, every)
    if version is not None:
        at = next((n for n, row in enumerate(found, start=1) if row["version"] == version), 0)
        # The subject says which reviews its newest run holds. An earlier run is known only by its rounds, which a
        # review asked for again changes.
        found = found[:at] or _run_to(every, version)
    # A review canceled when its subject was edited is of the version before: it stays, as it was, until a
    # review of a later version starts, and what it found is not asked of the edited version.
    stale = version is None and not found and bool(every) and every[-1]["state"] == "canceled"
    if stale:
        found = [every[-1]]
    if not found:
        return None
    findings = findings_of(found)
    grouped = groups(findings)
    latest = found[-1]
    review = {
        "reviewer": latest["reviewer"],
        "model": latest["reviewer"].rpartition(":")[2],
        "rounds": rounds_of(found),
        "state": latest["state"],
        "version": latest["version"],
        "task_id": latest["task_id"],
        # False for a review that could not start: its summary says why.
        "started": bool(latest["task_id"]),
        "summary": said.checked(latest["summary"] or ""),
        "findings": served(findings),
        "groups": grouped,
        "counts": {
            "found": len(findings),
            "fixed": len(grouped["fixed"]),
            "open": 0 if stale else len(grouped["blocking"]),
            "advice": 0 if stale else len(grouped["advice"]),
            "dismissed": len(grouped["dismissed"]),
        },
    }
    return {**review, "says": said.review_line(subject.noun, review, newest)}


def open_blocking(subject: Subject, goal_id: str) -> list[dict]:
    """The findings that block and are still open across this run of reviews, as a page shows them (current): none
    for a review of the version before an edit. The plan's (plan_review.open_blocking): a document's reviews are
    one run, and it counts them from its rows (document_review.still_blocking)."""
    review = current(subject, goal_id)
    return blocking(review["findings"]) if review and review["counts"]["open"] else []


def evidence(finding: dict[str, Any]) -> str:
    """What the reviewer wrote of a finding, as one text: what is wrong, then the fix or the question it ends in."""
    ends = f"{'Question' if finding.get('asks') else 'Fix'}: {finding['change']}" if finding.get("change") else ""
    return " ".join(part for part in (str(finding.get("says") or ""), ends) if part)


def _raised(
    subject: Subject, goal_id: str, version: Any, recorded: list[dict[str, Any]], fixed: dict[str, bool]
) -> dict[str, plain_lines.Finding]:
    """The open findings the version's review raised, by id, as whoever writes their lines and answers reads them: its
    new ones, and each earlier one it says is still open, in `previous` or as a finding, as they read once it is
    recorded (_judged). Each with its evidence, whichever review wrote it, and the passage of the version it is about.

    Answers are written only for a question that blocks. No page asks a suggestion's question of anyone, so answers
    for one would be paid for and shown on no button."""
    named = {f["id"] for f in recorded} | {i for i, is_fixed in fixed.items() if not is_fixed}
    if not named:
        return {}
    about: dict[Any, list[dict[str, Any]]] = {}
    for row in _judged(subject, goal_id, rows(subject, goal_id), version, recorded, fixed):
        for f in row["findings"]:
            if f["status"] == OPEN and ids_of(f) & named:
                about.setdefault(f.get("version") or row["version"], []).append(f)
    return {
        f["id"]: plain_lines.Finding(
            f,
            evidence({**f, "says": _STILL_OPEN.sub("", str(f["says"]))}),
            passage,
            asks=bool(f.get("change") and asked([f]) and blocking([f])),
        )
        for of_version, found in about.items()
        for f, passage in zip(found, subject.passages(goal_id, of_version, found), strict=True)
    }


async def written(
    subject: Subject, goal: dict, version: Any, recorded: list[dict[str, Any]], fixed: dict[str, bool]
) -> dict[str, dict[str, Any]]:
    """What each finding the version's review raised opens with, by its id (_raised): its three plain lines and whether
    they passed, and the answers of a question that offered none (plain_lines.worded). They are the reviewer's own, or
    written from its evidence for whoever the goal is for. So a review that only says an earlier finding is still open
    gives that one what it lacks. A question that has an answer gets no others to pick. The evidence stays as the
    reviewer wrote it: the subject's next step and the next review read it, and a page shows it (served)."""
    raised = await asyncio.to_thread(_raised, subject, goal["id"], version, recorded, fixed)
    found = await plain_lines.worded(
        list(raised.values()), subject.noun, f"goal {goal['id']}'s {subject.noun} review", Work.for_goal(goal)
    )
    return {name: one.fields() for name, one in zip(raised, found, strict=True)}


def served(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The findings as a page shows them: their plain lines and the reviewer's own words, with credentials redacted
    (outbound.as_written). One stored before findings had plain lines has none. A checked text stored beside its words
    (`shown_says`, `shown_change`) stays in its row and is read nowhere: it could leave out some of their sentences."""
    return outbound.as_written([{k: v for k, v in f.items() if not k.startswith("shown_")} for f in findings])
