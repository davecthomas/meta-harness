"""A spec goal's document, fixed in a pull request as its review asks: the improve stage (goal_types.IMPROVE).

    POST /v1/goals/{id}/document-improve   Improve the document, or Improve again: Muxxy fixes the document in a pull
                                           request, from the goal's newest review

A review that leaves a fix moves the goal from review to improve when a finding blocks, or when the goal stops after
Improve and no fix of it has landed yet (`after_review`). Every improvement is one pull request on one file
(document_lives.Place.lands_in): the document's own file, or, for an epic, an issue or an upload, a new
`docs/<name>.md` in the goal's first repo, whose first commit adds the document as Muxxy read it. The run service
makes that commit before the run starts (run_service/document_fix.py), and the run only edits its workspace.

The pull request comes from one fix issue for each review that left a fix, never a second (`planner.document_fix`, one
row for each review, by its round). `file_fix` files it through the issue builder in the goal's tracker: its body is
this code's words (said.fix_issue_body), with a Paths: line that names only the document, and this module gives the
draft its size (SIZE), so the builder never splits it. Its task is made through sweep.new_task, which takes the fix
issue of a goal in `reviewing` as covered by the review that asked for it. The task's prompt holds the locked skill
`document-improve` and the findings as the reviewer wrote them (`prompt`), never the issue. The scheduler admits that
task while the goal is reviewing (`running_task`, served as the goal's `document_fix`), and the Task Manager treats it
as an active goal's.

The goal's autonomy decides who merges the pull request, as for any task. At every level, Muxxy merges no improve
pull request that changes another file (run_service/activities.py merge_pr): it waits on its owner.

What the planner does for a goal in its improve stage at each pass (`turn`):

- once the pull request is open, it gets one comment with the questions left for the author, each with its line, and
  an epic or issue gets one comment that links it (`_tell`);
- a pull request no workflow watches is read, and its end recorded, as the sweep does for an active goal's;
- once it merges, the goal's document is read again where it lives (the new file, for an epic, an issue or an
  upload), and the goal goes back to review, where the new version gets its review. The first read at a new version
  leaves the findings the fix applied revised (`was_read`). A read that fails is tried again at each pass for
  READ_AGAIN_SECONDS from the merge, and past that the goal goes back to review with why and its findings open
  (`unread`);
- it lands only when its pull request merged. One that ends any other way (its pull request closed, its task closed
  with no merged pull request or canceled, or failed once nothing moves it on without a person: actions.moving) waits
  on the owner, says why, and offers Improve again, Review again and Accept as it is (`asks`, actions.IMPROVE_AGAIN).
  A failed task the Task Manager retries keeps the fix under way, and one a person retries on its page puts it back
  under way;
- Review again and Accept as it is leave the fix: its issue leaves the goal and is closed as not planned (`leave`).

No sweep tells the fix issue's tracker how its task stands while the goal reviews or plans, so each of those turns does
while there is something to tell (`progress`).
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from functools import partial
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg import sql
from fastapi import Depends, FastAPI
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import code_hosts, db, errors, outbound, prompts, remote, said
from meta_harness import shown as task_states
from meta_harness.code_hosts import PullRequest
from meta_harness.config import skills as shipped_skills
from meta_harness.config import store as config_store
from meta_harness.planner import (
    actions,
    closing,
    document_lives,
    goal_types,
    issue_builder,
    membership,
    review_run,
    sizing,
    specs,
    store,
    sweep,
    tracker_progress,
)
from meta_harness.planner.tracker import task_text
from meta_harness.planner.yolo import YOLO
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.scheduler.admission import AT_PULL_REQUEST
from meta_harness.supervisor import pulls
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError, post_decision

log = logging.getLogger("meta_harness.planner")

SKILL = "document-improve"
# The fix issue's filing key: document-fix:<goal id>:<round>, one issue for each review that left a fix.
KEY = "document-fix"
# Where a fix stands (planner.document_fix state). FILING: its issue is being filed. RUNNING: its task is under way.
# LANDED: its pull request merged. ENDED: its pull request closed, or its task failed or was canceled, or it could not
# be filed: why says so. LEFT: its goal moved past it without it, as its owner asked.
FILING, RUNNING, LANDED, ENDED, LEFT = "filing", "running", "landed", "ended", "left"
# The size this stage gives the fix issue, so the issue builder files it whole and never splits it: one document's
# fixes are one pull request.
SIZE = "medium"
# How long after its fix merged (landed_at) a document that cannot be read is read again at each pass, before the goal
# goes back to review with why: a read right after a merge can fail and pass at the next one.
READ_AGAIN_SECONDS = 600
# A line of the fix run's summary that names the answer it chose for a question, in the form its prompt asks
# (config/prompts/document-improve-v1.txt): the finding's id as the review gives it, d<round>-<n>
# (document_review.parse), after a list mark if any, then a colon and "chose". Any other line is no choice, such as
# one that starts with the id and says the question was left for the author.
_CHOSE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?(d\d+-\d+)[ \t]*:[ \t]*chose\b", re.MULTILINE | re.IGNORECASE)
COLUMNS = (
    "goal_id, round, version, ref, task_id, repo, path, finding_ids, seed, state, why, pr_url, told_at, linked_at, "
    "asked_by, created_at, updated_at, landed_at, read_at"
)


def check_settings() -> None:
    """Raises RuntimeError when the skill is missing or not locked, or the fix task's prompt cannot be filled, so the
    planner stops at startup rather than at a goal's improvement."""
    shipped_skills.check_locked([SKILL])
    finding = {"id": "d1-1", "severity": "blocking", "says": "s", "change": "c", "asks": False, "line": 3}
    question = {**finding, "id": "d1-2", "asks": True, "line": None}
    try:
        for lands in (document_lives.Lands("o/r", "p.md", False), document_lives.Lands("o/r", "docs/p.md", True)):
            for autonomy in ("standard", YOLO):
                prompt(
                    {"title": "t", "statement": "s", "autonomy": autonomy},
                    {"source": specs.ISSUE, "ref": "github:o/r#1"},
                    lands,
                    [finding, question],
                    "skill",
                )
    except prompts.PromptError as err:
        raise RuntimeError(f"the document improvement's prompt: {err}") from err


def skill_text() -> str:
    """The fix run's instructions: the shipped skill's text, never a saved copy, so a pull request decides it."""
    return shipped_skills.shipped_text(SKILL)


def _read(row: dict[str, Any]) -> dict[str, Any]:
    for key in ("created_at", "updated_at", "told_at", "linked_at", "landed_at", "read_at"):
        row[key] = row[key].isoformat() if row.get(key) is not None else None
    return row


def rows(goal_id: str) -> list[dict[str, Any]]:
    """The goal's fixes, oldest first."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM planner.document_fix WHERE goal_id = %s ORDER BY round", (goal_id,))
        return [_read(r) for r in cur.fetchall()]


def of_round(goal_id: str, round_no: int) -> dict[str, Any] | None:
    """The fix filed for the goal's review of this round, or None."""
    return next((r for r in rows(goal_id) if r["round"] == round_no), None)


def newest(goal_id: str) -> dict[str, Any] | None:
    """The goal's newest fix, or None."""
    found = rows(goal_id)
    return found[-1] if found else None


def landed(goal_id: str) -> bool:
    """Whether a fix of the goal's document has merged: the document was improved."""
    return any(r["state"] == LANDED for r in rows(goal_id))


# The lead of the sentence the code before kept as why on a fix whose document could not be read after it merged, around
# the read's own error: taken off, so the goal's sentences say it once (`read_error`).
_OLD_UNREAD = "Muxxy could not read the document after its fix merged: "


def read_error(fix: dict[str, Any]) -> str:
    """Why the fix's document could not be read after it merged: the read's own error, kept as the fix's why."""
    return str(fix.get("why") or "").removeprefix(_OLD_UNREAD)


def unread(goal_id: str, found: list[dict[str, Any]]) -> str:
    """Why the document could not be read where it lives once the goal's fix merged (`_landed`), so the review that fix
    asks for did not start: the read's own error, for said.fix_unread. Kept on the fix, never on the review it settles,
    which ran and keeps its findings. "" when the newest fix did not land, the document was read since, or a review
    started since. found: the goal's document reviews (document_review.rows)."""
    fix = newest(goal_id)
    if fix is None or fix["state"] != LANDED or not found or int(found[-1]["round"]) != int(fix["round"]):
        return ""
    return read_error(fix)


def under_way(goal_id: str) -> str:
    """Why the goal's improve stage cannot be left now, for its owner: its fix is under way, or it merged and the
    document's next review starts, or the document could not be read since and Muxxy reads it again (`_landed`). ""
    when it can be left: its fix ended without landing, or it has none."""
    fix = newest(goal_id)
    if fix is not None and fix["state"] in (FILING, RUNNING):
        return said.FIX_RUNNING
    if fix is not None and fix["state"] == LANDED:
        if fix.get("why"):
            return said.fix_reads_again(read_error(fix), READ_AGAIN_SECONDS // 60)
        return said.FIX_LANDED
    return ""


def merged(goal_id: str) -> bool:
    """Whether the goal's newest fix merged: in its improve stage, Muxxy reads the document and reviews it again."""
    fix = newest(goal_id)
    return fix is not None and fix["state"] == LANDED


def not_improvable(goal_id: str) -> str:
    """Why Improve the document does not run on the goal's review (`improvable`), for its owner: the review's fix
    merged, so Review again reviews the document as it is now, or the review left nothing for Muxxy to fix."""
    reviewed = _reviewed(goal_id)
    fix = of_round(goal_id, reviewed[1]) if reviewed else None
    return said.FIX_MERGED if fix is not None and fix["state"] == LANDED else said.NOTHING_TO_IMPROVE


def was_read(goal: dict[str, Any], version: str | None, events: Any) -> None:
    """The goal's document was read where it lives, at this version (None: it has none): at a pass after its fix
    merged (`_landed`), at Review again (document_review.start) or before a plan (service.read_document). The newest
    fix, when it merged, keeps no reason the document could not be read (`unread`). Only the first read since it
    merged (read_at) settles what it applied: when no review started since that fix and the document changed from the
    version its review read, the findings it applied read as revised (`_revise`). A document that reads as it was
    keeps them open, and so does a later read at another version, which is a later edit the next review reads."""
    from meta_harness.planner import document_review

    fix = newest(goal["id"])
    if fix is None or fix["state"] != LANDED:
        return
    if fix.get("why"):
        _write(goal["id"], fix["round"], why="")
    if fix.get("read_at"):
        return
    found = document_review.rows(goal["id"])
    changed = version is not None and version != fix["version"]
    if changed and found and int(found[-1]["round"]) == int(fix["round"]) and not _revise(goal, fix, events):
        # The findings stay open, and the next read revises them.
        return
    _write(goal["id"], fix["round"], read_at=datetime.now(UTC))


def running_task(conn: psycopg.Connection, goal_id: str) -> str | None:
    """The task of the goal's fix that is under way, or None: the one task besides its review runs that the scheduler
    starts while the goal is reviewing, and that the Task Manager treats as an active goal's."""
    row = conn.execute(
        "SELECT task_id FROM planner.document_fix WHERE goal_id = %s AND state = %s AND task_id IS NOT NULL "
        "ORDER BY round DESC LIMIT 1",
        (goal_id, RUNNING),
    ).fetchone()
    return str(row[0]) if row else None


def goal_state(goal: dict[str, Any] | None, task: dict[str, Any]) -> str:
    """The goal's status as the Task Manager reads it for one of its tasks: active for the fix of a reviewing goal's
    document, which runs as an active goal's task does; else the goal's own status, or none."""
    if goal is None:
        return "none"
    if goal.get("status") == goal_types.REVIEWING:
        with db.session(autocommit=True) as conn:
            if running_task(conn, str(goal["id"])) == task.get("id"):
                return "active"
    return str(goal["status"])


def covers(goal_id: str, ref: str) -> bool:
    """Whether the issue is the fix issue Muxxy is filing for a review of the goal's document, whose task is not made
    yet: the review that asked for it stands in for an approved plan (sweep.new_task), once. A fix under way, ended,
    left or landed has its task, or never gets another."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.document_fix WHERE goal_id = %s AND ref = %s AND state = %s", (goal_id, ref, FILING)
        ).fetchone()
    return row is not None


def refs(conn: psycopg.Connection, goal_id: str) -> set[str]:
    """The goal's fix issues, however each ended: no plan plans over one, since the improve stage runs it from its
    own prompt (service.issues_found)."""
    found = conn.execute(
        "SELECT ref FROM planner.document_fix WHERE goal_id = %s AND ref IS NOT NULL", (goal_id,)
    ).fetchall()
    return {str(row[0]) for row in found}


def is_fix(goal_id: str, ref: str) -> bool:
    """Whether the issue is a fix issue of the goal's document, however it ended: its task runs only while the goal
    improves its document, from the prompt this module writes, never from the issue."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.document_fix WHERE goal_id = %s AND ref = %s", (goal_id, ref)
        ).fetchone()
    return row is not None


def _write(goal_id: str, round_no: int, **fields: Any) -> None:
    sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in fields)
    with db.session(autocommit=True) as conn:
        conn.execute(
            sql.SQL("UPDATE planner.document_fix SET {}, updated_at = now() WHERE goal_id = %s AND round = %s").format(
                sets
            ),
            (*fields.values(), goal_id, round_no),
        )


def fixes(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The open findings that end with a fix: new text for the lines they name."""
    return [f for f in found if f["status"] == review_run.OPEN and f.get("change") and not f.get("asks")]


def questions(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The open findings that end with a question for the document's author."""
    return [f for f in found if f["status"] == review_run.OPEN and f.get("change") and f.get("asks")]


def is_yolo(goal: dict[str, Any]) -> bool:
    """Whether the goal is YOLO: its fix answers each question that is not about scope."""
    return goal.get("autonomy") == YOLO


def leaves_a_fix(goal: dict[str, Any], found: list[dict[str, Any]], tried_ids: set[str] | None = None) -> bool:
    """Whether the open findings leave something for a fix to do: a fix to apply, or on a YOLO goal a question no fix
    was given yet (tried_ids: the ids earlier fixes were given), since a question a fix left open is about scope.
    Questions alone on any other goal wait for the author."""
    asked = [f for f in questions(found) if f["id"] not in (tried_ids or set())]
    return bool(fixes(found)) or (is_yolo(goal) and bool(asked))


def tried(goal_id: str) -> set[str]:
    """The ids of the findings the goal's earlier fixes were given."""
    return {str(i) for r in rows(goal_id) for i in (r.get("finding_ids") or [])}


def settles(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The findings a fix is given: every open one that ends with a fix or a question, in order."""
    return [f for f in found if f["status"] == review_run.OPEN and f.get("change")]


def prompt(
    goal: dict[str, Any],
    spec: dict[str, Any],
    lands: document_lives.Lands,
    findings: list[dict[str, Any]],
    skill: str | None = None,
) -> str:
    """What the fix task is asked (config/prompts/improve-document.txt): the locked skill, the goal, the one file it
    edits, whether the goal is YOLO, and the findings as the reviewer wrote them. skill: the instructions' text, when
    the caller has read it."""

    def change(f: dict[str, Any]) -> prompts.Prompt:
        if f.get("asks"):
            return prompts.render("improve-document-question", text=f["change"])
        return prompts.render("improve-document-fix", text=f["change"])

    listed = prompts.joined(
        "\n",
        [
            prompts.render(
                "improve-document-finding",
                id=f["id"],
                severity=f["severity"],
                line=prompts.render("improve-document-line", line=str(f["line"])) if f.get("line") else "",
                says=f["says"],
                change=change(f),
            )
            for f in findings
        ],
    )
    yolo = prompts.render("improve-document-yolo") if is_yolo(goal) else prompts.render("improve-document-not-yolo")
    source = str(spec.get("ref") or spec.get("name") or "the upload")
    return prompts.render(
        "improve-document",
        skill=skill_text() if skill is None else skill,
        title=goal.get("title") or "",
        statement=goal["statement"],
        path=lands.path,
        repo=lands.repo,
        new=prompts.render("improve-document-new", source=source) if lands.new else "",
        yolo=yolo,
        findings=listed,
    ).text


def _open_findings(goal_id: str) -> list[dict[str, Any]]:
    # document_review imports this module where it decides an improvement, so it is imported here.
    from meta_harness.planner import document_review

    return document_review.open_findings(document_review.rows(goal_id))


def _reviewed(goal_id: str) -> tuple[str, int] | None:
    """The version of the document the goal's newest review read, and that review's round, or None."""
    from meta_harness.planner import document_review

    found = document_review.rows(goal_id)
    return (str(found[-1]["version"]), int(found[-1]["round"])) if found else None


async def _lands(goal: dict[str, Any], spec: dict[str, Any], tracker: Any) -> document_lives.Lands:
    """The one file the fix edits. A new file whose path a file in the repo holds already takes the goal's id in its
    name, so the pull request adds a file and never rewrites one."""
    lands = document_lives.of(spec, tracker).lands_in(goal, spec)
    if not lands.new:
        return lands
    try:
        found = await code_hosts.of().file(lands.repo, lands.path)
    except code_hosts.CodeHostError:
        # Most often there is no such file. Should one be there after all, the run's first commit stops rather than
        # rewrite it (run_service/document_fix.py).
        return lands
    if found:
        stem = lands.path.removesuffix(".md")
        return document_lives.Lands(lands.repo, f"{stem}-{str(goal['id'])[-8:]}.md", True)
    return lands


async def file_fix(goal: dict[str, Any], tracker: Any, tasks: Any, events: Any, who: str) -> dict[str, Any] | None:
    """Files the fix issue for the goal's newest review and makes its task: once for that review, whoever calls.
    Returns the fix's row, or None when the goal has no review or no document. A filing that fails is kept as a fix
    that ended, with why, so the goal waits on its owner with Improve again. tracker: the goal's tracker."""
    reviewed = await asyncio.to_thread(_reviewed, goal["id"])
    spec = await asyncio.to_thread(specs.of, goal["id"])
    if reviewed is None or spec is None:
        return None
    version, round_no = reviewed
    found = await asyncio.to_thread(of_round, goal["id"], round_no)
    if found is not None and found["state"] != FILING:
        return found
    person = who if who != review_run.PLANNER else ""
    if found is None:
        lands = await _lands(goal, spec, tracker)
        given = [f["id"] for f in settles(await asyncio.to_thread(_open_findings, goal["id"]))]

        def kept() -> None:
            with db.session(autocommit=True) as conn:
                conn.execute(
                    "INSERT INTO planner.document_fix (goal_id, round, version, repo, path, finding_ids, seed, state, "
                    "asked_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (goal_id, round) DO NOTHING",
                    (
                        goal["id"],
                        round_no,
                        version,
                        lands.repo,
                        lands.path,
                        Jsonb(given),
                        spec["text"] if lands.new else None,
                        FILING,
                        person,
                    ),
                )

        await asyncio.to_thread(kept)
    row = await asyncio.to_thread(of_round, goal["id"], round_no)
    if row is None or row["state"] != FILING:
        return row
    try:
        return await _file(goal, spec, row, tracker, tasks, events, who)
    except (TrackerError, TaskApiError, sweep.Unplanned, ValueError, outbound.Blocked) as err:
        why = str(err).strip().rstrip(".")
        log.error(
            "goal %s: Muxxy could not file the fix of its document: %s", goal["id"], why, extra={"problem": "work"}
        )
        await asyncio.to_thread(_write, goal["id"], round_no, state=ENDED, why=why)
        _ended(events, goal["id"], row, ENDED, why, who)
        return await asyncio.to_thread(of_round, goal["id"], round_no)


def _lands_of(row: dict[str, Any]) -> document_lives.Lands:
    return document_lives.Lands(row["repo"], row["path"], row["seed"] is not None)


def _given(goal_id: str, row: dict[str, Any]) -> list[dict[str, Any]]:
    """The open findings the fix was given, in the order the review wrote them."""
    ids = set(row.get("finding_ids") or [])
    return [f for f in settles(_open_findings(goal_id)) if f["id"] in ids]


async def _file(
    goal: dict[str, Any], spec: dict[str, Any], row: dict[str, Any], tracker: Any, tasks: Any, events: Any, who: str
) -> dict[str, Any] | None:
    """Files the fix issue, makes its task through sweep.new_task, and puts its card on the goal's board."""
    round_no = row["round"]
    lands = _lands_of(row)

    async def keep(made: Any, part: issue_builder.Part | None) -> None:
        def taken() -> None:
            with db.session(autocommit=True) as conn:
                store.add_refs(conn, goal["id"], [(made.ref, lands.repo)], picked=False)
                conn.execute(
                    "UPDATE planner.document_fix SET ref = %s, updated_at = now() WHERE goal_id = %s AND round = %s",
                    (made.ref, goal["id"], round_no),
                )

        await asyncio.to_thread(taken)

    title = said.FIX_ISSUE_TITLE.format(path=lands.path)
    body = said.fix_issue_body(lands.path, lands.repo, round_no, list(row.get("finding_ids") or []), lands.new)
    draft = issue_builder.Draft(
        f"{KEY}:{goal['id']}:{round_no}",
        lands.repo,
        title,
        body,
        goal_id=goal["id"],
        by=who,
        goal=goal,
        # Its size is this stage's: one document's fixes are one pull request, never split.
        sized=sizing.Sized(SIZE, reasons=["one document's fixes, in one file"]),
    )
    written = await issue_builder.write(draft, tracker, events, keep)
    ref = written.issues[-1].ref

    def held() -> None:
        # The issue an earlier fix of this review left, which its tracker would not close, is taken back: the
        # builder finds it open for the key and files none.
        with db.session(autocommit=True) as conn:
            store.add_refs(conn, goal["id"], [(ref, lands.repo)], picked=False)

    await asyncio.to_thread(held)
    given = await asyncio.to_thread(_given, goal["id"], row)
    task = await _task(goal, spec, lands, ref, title, given, tasks)
    await asyncio.to_thread(_bind, goal, lands, ref, task, title)
    await asyncio.to_thread(_write, goal["id"], round_no, ref=ref, task_id=task["id"], state=RUNNING, why="")
    events.emit(
        "document_fix_filed",
        {"goal_id": goal["id"], "round": round_no, "version": row["version"], "ref": ref, "task_id": task["id"]},
        actor=who,
        tags={"goal_id": goal["id"]},
    )
    return await asyncio.to_thread(of_round, goal["id"], round_no)


async def _task(
    goal: dict[str, Any],
    spec: dict[str, Any],
    lands: document_lives.Lands,
    ref: str,
    title: str,
    given: list[dict[str, Any]],
    tasks: Any,
) -> dict[str, Any]:
    """Makes the fix issue's task through sweep.new_task, the one way a goal's issue becomes a task: its prompt holds
    the skill and the findings as written, its paths only the document, and its spend limit the task policy's for
    SIZE."""
    limit = await asyncio.to_thread(config_store.max_usd_for_size, SIZE)
    fresh = await asyncio.to_thread(_load, goal["id"])
    spend: dict[str, Any] = {"max_usd": limit} if limit else {}
    return await sweep.new_task(
        tasks,
        fresh,
        ref,
        repo=lands.repo,
        task_type="docs",
        title=task_text(title)[:300],
        description=prompt(fresh, spec, lands, given),
        acceptance_checks=[
            f"The pull request changes only {lands.path}.",
            "Each finding with a fix is in the document at the lines it names, or the run says why it is not.",
        ],
        paths=[lands.path],
        complexity=sizing.COMPLEXITY_FOR_SIZE[SIZE],
        **spend,
    )


def _load(goal_id: str) -> dict[str, Any]:
    with db.session(autocommit=True) as conn:
        return store.get(conn, goal_id)


def _bind(goal: dict[str, Any], lands: document_lives.Lands, ref: str, task: dict, title: str) -> None:
    """Records the fix issue's task on its link, so the goal's board shows its card as any issue's."""
    with db.session(autocommit=True) as conn:
        store.bind_task(conn, ref, goal["id"], lands.repo, [], task["id"], title[:300], [])


def _ended(events: Any, goal_id: str, row: dict[str, Any], state: str, why: str, who: str) -> None:
    events.emit(
        "document_fix_ended",
        {"goal_id": goal_id, "round": row["round"], "version": row["version"], "state": state, "why": why},
        actor=who,
        tags={"goal_id": goal_id},
    )


def enter(goal_id: str, who: str, events: Any, frm: str, **also: Any) -> dict[str, Any] | None:
    """Moves the goal into its improve stage from `frm` (goal_types.move), with `also` changed in the same update.
    Returns the goal, or None when another pass moved it first."""
    done = goal_types.move(goal_id, frm, goal_types.IMPROVE, who, events, **also)
    return done[0] if done else None


def fixable(goal: dict[str, Any]) -> bool:
    """Whether running the goal's improve stage now leaves Muxxy something to fix (`start`): the newest review's fix
    is to be filed or to run again, or that review leaves a fix (`leaves_a_fix`). False when it ends the stage at
    once: no review ran, or what is left only the document's author can answer."""
    reviewed = _reviewed(goal["id"])
    if reviewed is None:
        return False
    found = of_round(goal["id"], reviewed[1])
    if found is not None:
        return found["state"] in (FILING, ENDED, LEFT)
    return leaves_a_fix(goal, _open_findings(goal["id"]), tried(goal["id"]))


def improvable(goal: dict[str, Any]) -> bool:
    """Whether Improve the document runs on the goal's review, which waits on its owner: the review blocks, and running
    the improve stage leaves Muxxy something to fix (`fixable`), so a review whose fix landed or is under way gets no
    second fix issue. The review's need offers the button (document_review.asks) and POST /document-improve takes it by
    this one rule."""
    from meta_harness.planner import document_review

    found = document_review.rows(goal["id"])
    return document_review.standing(goal["id"], found) == document_review.BLOCKED and fixable(goal)


async def start(goal: dict[str, Any], tracker: Any, tasks: Any, events: Any, who: str) -> None:
    """Runs the improve stage of a goal a person just moved into it: the fix of its newest review is filed, or, when
    that review's fix ended before, it runs again (`again`). A review that leaves nothing to fix ends the stage at
    once, as its review left the document (document_review.go_on). The rule is `fixable`'s, which Improve this
    document's sentence reads."""
    reviewed = await asyncio.to_thread(_reviewed, goal["id"])
    found = await asyncio.to_thread(of_round, goal["id"], reviewed[1]) if reviewed else None
    if found is not None and found["state"] in (ENDED, LEFT):
        await again(goal, found, tracker, tasks, events, who)
        return
    if found is not None:
        if found["state"] == FILING:
            await file_fix(goal, tracker, tasks, events, who)
        return
    if await asyncio.to_thread(fixable, goal):
        await file_fix(goal, tracker, tasks, events, who)
        return
    # document_review imports this module, so it is imported here.
    from meta_harness.planner import document_review

    # The stage ends as the review left the document: accepted with what still blocks, or as no review that ran.
    if not await asyncio.to_thread(lambda: document_review.reviewed(document_review.rows(goal["id"]))):
        how = goal_types.UNREVIEWED
    elif await asyncio.to_thread(review_run.open_blocking, document_review.DOCUMENT, goal["id"]):
        how = goal_types.ACCEPTED
    else:
        how = goal_types.REVIEWED
    await document_review.go_on(goal["id"], who, events, how)


async def again(
    goal: dict[str, Any], fix: dict[str, Any], tracker: Any, tasks: Any, events: Any, who: str
) -> dict[str, Any] | None:
    """Improve again: a fix that ended without landing runs again, on the same fix issue, whose task is retried. One
    that could not be filed is filed. One its goal went on without, whose issue left the goal and was closed
    (`leave`), is filed anew: the issue builder files a new issue for the key, or takes back the one still open
    when its tracker refused the close, and the goal holds it again (`_file`)."""
    if fix["state"] == LEFT or not fix.get("task_id") or not fix.get("ref"):
        await asyncio.to_thread(
            _write, goal["id"], fix["round"], state=FILING, why="", ref=None, task_id=None, pr_url=""
        )
        return await file_fix(goal, tracker, tasks, events, who)
    try:
        await asyncio.to_thread(tasks.retry, fix["task_id"], None, who)
    except TaskApiError as err:
        raise errors.NotNow(f"The fix could not run again: {err}. Try again in a minute.") from err
    # Its pull request and the marks of its comments stay: a run that opens another clears them when the next pass
    # finds its address (turn), and one still open got its comments already.
    await asyncio.to_thread(_write, goal["id"], fix["round"], state=RUNNING, why="")
    return await asyncio.to_thread(of_round, goal["id"], fix["round"])


async def leave(goal: dict[str, Any], tracker: Any, tasks: Any, events: Any, who: str, accepted: bool) -> None:
    """The goal moves past its improve stage without its fix (Review again, or Accept as it is when accepted): the fix
    that ended is left, so it asks nothing more. Its issue leaves the goal (membership.leave, whose end_task ends its
    task) and is closed as not planned, after a comment that says why (closing.close_with_reason), so no plan plans
    over it and the goal can be met. A close the tracker refuses is logged: the issue stays open, outside the goal.

    Raises:
        OutsideError: The Task API would not cancel the fix's task. Nothing changed: the person tries again.
    """
    for fix in await asyncio.to_thread(rows, goal["id"]):
        if fix["state"] != ENDED:
            continue
        if fix.get("ref"):
            await _let_go(goal, str(fix["ref"]), tracker, tasks, events, who, accepted)
        await asyncio.to_thread(_write, goal["id"], fix["round"], state=LEFT)


def _held(ref: str) -> dict[str, Any] | None:
    """The issue's link: which goal holds it, and whether that goal let it go."""
    with db.session(autocommit=True) as conn:
        return store.link(conn, ref)


async def _let_go(
    goal: dict[str, Any], ref: str, tracker: Any, tasks: Any, events: Any, who: str, accepted: bool
) -> None:
    """Takes a left fix's issue out of the goal and closes it on its tracker as not planned, with why."""
    link = await asyncio.to_thread(_held, ref)
    if link is not None and link["goal_id"] == goal["id"] and not link.get("dropped"):
        await asyncio.to_thread(membership.leave, goal["id"], ref, True, who, tasks, events)
    close = getattr(tracker, "close_unplanned", None)
    if link is None or close is None:
        return
    why = said.fix_left(who, accepted)
    signed = Provenance(COMMENT, goal=goal["id"])
    body = partial(outbound.for_tracker, why, ref, outbound.COMMENT, outbound.FIXED, provenance=signed)
    try:
        await closing.close_with_reason(tracker, link, why, body, partial(close, ref))
    except (TrackerError, ValueError, outbound.Blocked) as err:
        log.warning(
            "goal %s: could not close %s, the issue of the document fix it went on without: %s",
            goal["id"],
            ref,
            err,
            extra={"problem": "outside"},
        )


async def after_review(goal: dict[str, Any], blocks: bool, tracker: Any, tasks: Any, events: Any) -> bool:
    """What a goal in its review stage does once its review ended, when it stops after a stage past review: with a
    review that leaves a fix, the goal moves to improve and its fix is filed, when a finding blocks, or when it stops
    after Improve and no fix of it has landed yet. Returns True when it moved the goal, False when the review stage
    goes on as before (a review that passed moves on or ends the stage; one that blocks with only questions waits).
    A review whose fix was filed already is never filed again."""
    stop = goal_types.stop_from(goal, goal_types.kept_in(goal))
    if stop == goal_types.REVIEW or not (blocks or stop == goal_types.IMPROVE):
        return False
    reviewed = await asyncio.to_thread(_reviewed, goal["id"])
    if reviewed is None or await asyncio.to_thread(of_round, goal["id"], reviewed[1]) is not None:
        return False
    if not blocks and await asyncio.to_thread(landed, goal["id"]):
        return False
    open_now = await asyncio.to_thread(_open_findings, goal["id"])
    if not leaves_a_fix(goal, open_now, await asyncio.to_thread(tried, goal["id"])):
        return False
    moved = await asyncio.to_thread(
        enter, goal["id"], review_run.PLANNER, events, goal_types.REVIEW, only_if=goal_types.REVIEWING
    )
    if moved is None:
        return False
    await file_fix(moved, tracker, tasks, events, review_run.PLANNER)
    return True


async def _pull(task: dict[str, Any]) -> PullRequest | None:
    """The fix task's pull request as the code host has it now, or None when it cannot be read: the next pass reads
    it again."""
    try:
        repo, number = code_hosts.pr_number(task["pr_url"])
        return await code_hosts.of().read_pull_request(repo, number)
    except (code_hosts.CodeHostError, ValueError):
        return None


async def _pull_ended(
    goal: dict[str, Any], task: dict[str, Any], pull: PullRequest, tasks: Any, events: Any
) -> dict[str, Any]:
    """Records the end of the pull request of a fix task that waits at it, which no sweep watches while the goal
    reviews, by the sweep's own rule for an active goal's (sweep._record_end). Returns the task as it is now."""
    if pull.state in ("open", "draft"):
        return task
    result = sweep.SweepResult(goal["id"])
    try:
        await sweep._record_end(goal, task, pull, tasks, events, result)
    except TaskApiError as err:
        log.warning(
            "goal %s: could not record the end of its document fix's pull request %s: %s",
            goal["id"],
            task["pr_url"],
            err,
            extra={"problem": "outside"},
        )
        return task
    if task["id"] not in (*result.merged, *result.canceled):
        # Closed by the wait for its checks and not reopened (pulls.left_closed): a person reopens it.
        return task
    status, reason = pulls.end_of(pull.state)
    # The end's reason is why the fix did not land, whatever the Task API's answer kept of it.
    return {**task, "status": status, "status_reason": reason}


def _summary(events: Any, task_id: str) -> str:
    """What the fix run said in its final message, which its pull request's description holds."""
    page = events.read(0, 500, task_id=task_id, event_type="pull_request_summary")
    first = [e for e in page.get("events") or [] if not (e.get("payload") or {}).get("fix_round")]
    return str(((first[-1] if first else {}).get("payload") or {}).get("text") or "")


async def _tell(goal: dict[str, Any], fix: dict[str, Any], task: dict[str, Any], tracker: Any, events: Any) -> None:
    """Once the fix's pull request is open: one comment on it with the questions left for the author, each with its
    line, and one comment that links it on an epic or issue whose document it adds as a file. Each is marked once it
    is posted (told_at, linked_at), and the marks stay while the pull request is the same one, so neither is posted
    twice. A comment that fails is logged, and the next pass tries that one again."""
    if not fix.get("told_at") and await _ask_on_pull(goal, fix, task, events):
        await asyncio.to_thread(_write, goal["id"], fix["round"], told_at=datetime.now(UTC))
    if not fix.get("linked_at") and await _link(goal, fix, task, tracker):
        await asyncio.to_thread(_write, goal["id"], fix["round"], linked_at=datetime.now(UTC))


# What a comment the fix posts may fail with: the next pass posts it again.
_NOT_POSTED = (
    code_hosts.CodeHostError,
    TrackerError,
    outbound.Blocked,
    remote.Unreachable,
    remote.Refused,
    ValueError,
)


def _not_posted(goal: dict[str, Any], task: dict[str, Any], err: Exception) -> bool:
    log.warning(
        "goal %s: could not post the questions or the link of its document fix's pull request %s: %s",
        goal["id"],
        task["pr_url"],
        err,
        extra={"problem": "outside"},
    )
    return False


async def _ask_on_pull(goal: dict[str, Any], fix: dict[str, Any], task: dict[str, Any], events: Any) -> bool:
    """Posts the questions left for the author on the fix's pull request, in one comment, each with its line. On a
    YOLO goal a question its run chose an answer for, which its final message names by id, is not left. Returns
    whether nothing is left to post: True once posted, or when no question is left."""
    try:
        asked = questions(await asyncio.to_thread(_given, goal["id"], fix))
        if asked and is_yolo(goal):
            chose = set(_CHOSE.findall(await asyncio.to_thread(_summary, events, task["id"])))
            asked = [f for f in asked if f["id"] not in chose]
        if not asked:
            return True
        lines = [said.question_left(f["id"], f.get("line"), f["change"]) for f in asked]
        body = await outbound.prepare(
            "\n".join([said.QUESTIONS_LEFT, "", *lines]),
            outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.GENERATED),
        )
        repo, number = code_hosts.pr_number(task["pr_url"])
        signed = Provenance(COMMENT, goal=goal["id"], task=task["id"])
        await code_hosts.of().comment(repo, number, body, provenance=signed)
        return True
    except _NOT_POSTED as err:
        return _not_posted(goal, task, err)


async def _link(goal: dict[str, Any], fix: dict[str, Any], task: dict[str, Any], tracker: Any) -> bool:
    """Posts the comment that links the fix's pull request on the epic or issue whose document it adds as a file, as a
    decision: where the document's fix went, so it reaches every tracker, a router's included. Muxxy never edits that
    issue's description. Returns whether nothing is left to post: True once posted, or for any other document."""
    try:
        spec = await asyncio.to_thread(specs.of, goal["id"])
        if fix.get("seed") is None or not spec or spec.get("source") != specs.ISSUE or not spec.get("ref"):
            return True
        ref = str(spec["ref"])
        linked = await outbound.for_tracker(
            said.fix_opened(task["pr_url"], fix["path"], fix["repo"]),
            ref,
            outbound.COMMENT,
            outbound.FIXED,
            provenance=Provenance(COMMENT, goal=goal["id"], task=task["id"]),
        )
        await post_decision(tracker, ref, linked)
        return True
    except _NOT_POSTED as err:
        return _not_posted(goal, task, err)


def untold(goal_id: str, tracker: Any, tasks: Any) -> bool:
    """Whether tracker_progress.write has something to tell the tracker of one of the goal's fix issues now: while it
    has, each turn of the goal writes (`progress`). Each fix's task is asked what the write would tell, and whether the
    tracker takes it for that issue (tracker_progress.owed): a fix that merged as its closed task, any other as the Task
    API has it. tracker: the goal's tracker.

    Raises:
        TaskApiError: The Task API would not give a fix's task.
    """
    fixes = {str(fix["ref"]): fix for fix in rows(goal_id) if fix.get("ref")}
    if not fixes:
        return False
    with db.session(autocommit=True) as conn:
        held = [link for link in store.links(conn, goal_id) if link["ref"] in fixes and link.get("task_id")]
    progress = tracker_progress.writes(tracker)
    for link in held:
        if not progress and link.get("state") != "open":
            continue
        fix = fixes[link["ref"]]
        if fix["state"] == LANDED:
            # Its task closed with its pull request merged, and stays so: asked as that, with no read of it.
            task = {"id": link["task_id"], "status": "closed", "pr_url": fix.get("pr_url") or ""}
        else:
            task = tasks.get(link["task_id"])
        if tracker_progress.owed(tracker, link, task) is not None:
            return True
    return False


# What telling the fix issue's tracker may fail with besides a tracker's refusal, which tracker_progress.write keeps:
# the Task API's failure, and a comment the outbound pipeline stops. The next turn tries again.
_NOT_TOLD = (TaskApiError, remote.Unreachable, outbound.Blocked)


async def progress(goal: dict[str, Any], tracker: Any, tasks: Any, events: Any, failures: dict[str, str]) -> None:
    """Tells the trackers of the goal's issues how their tasks stand, as the sweep tells an active goal's
    (tracker_progress.write, which covers every issue the goal holds): the fix issue's pull request, and on a tracker
    that closes an issue only when told, its merge. No sweep does it while the goal reviews or plans, so each of those
    turns does, while the write has something to tell of a fix issue (`untold`). The write says only what changed, so
    one that failed is tried again at the next turn. A failure is logged once, until another takes its place or a write
    goes through. failures: what each goal's last write could not do."""
    failed: list[str] = []
    try:
        if not await asyncio.to_thread(untold, goal["id"], tracker, tasks):
            failures.pop(goal["id"], None)
            return
        await tracker_progress.write(goal, tracker, tasks, failed, events)
    except _NOT_TOLD as err:
        failed.append(str(err))
    why = "; ".join(failed)
    if not why:
        failures.pop(goal["id"], None)
        return
    if failures.get(goal["id"]) != why:
        log.warning(
            "goal %s: could not tell the tracker how its document's fix stands: %s",
            goal["id"],
            why,
            extra={"problem": "outside"},
        )
    failures[goal["id"]] = why


def _reads_again(fix: dict[str, Any]) -> bool:
    """Whether a document that could not be read after its fix merged is read again at the next pass: for
    READ_AGAIN_SECONDS from the merge (landed_at). A fix that landed before that column counts from its last change."""
    try:
        landed_at = datetime.fromisoformat(str(fix.get("landed_at") or fix.get("updated_at") or ""))
    except ValueError:
        return False
    return (datetime.now(UTC) - landed_at).total_seconds() < READ_AGAIN_SECONDS


def _revise(goal: dict[str, Any], fix: dict[str, Any], events: Any) -> bool:
    """The findings the merged fix applied that are still open read as revised (review_run.REVISED): they block
    nothing, no plan lists them and Accept counts none of them, and the next review still gets them to mark fixed or
    open. It applied each one given it that ends with a fix, and on a YOLO goal each question its run's summary names as
    answered (`_CHOSE`, as `_ask_on_pull` reads it). Every other question stays open: no fix answered it. Returns False
    when the event service could not give a YOLO run's summary: every finding stays open, and the caller reads again
    later."""
    from meta_harness.planner import document_review

    given = set(fix.get("finding_ids") or [])
    try:
        chose = set(_CHOSE.findall(_summary(events, fix["task_id"]))) if is_yolo(goal) and fix.get("task_id") else set()
    except (remote.Unreachable, remote.Refused) as err:
        log.warning(
            "goal %s: could not read its document fix's summary, so the findings it applied stay open until the next "
            "read: %s",
            goal["id"],
            err,
            extra={"problem": "outside"},
        )
        return False
    applied = [
        f["id"] for f in _open_findings(goal["id"]) if f["id"] in given and (not f.get("asks") or f["id"] in chose)
    ]
    if applied:
        review_run.settle(document_review.DOCUMENT, goal["id"], applied, review_run.REVISED)
    return True


async def _landed(goal: dict[str, Any], fix: dict[str, Any], tracker: Any, events: Any) -> bool:
    """The fix's pull request merged: an epic, an issue or an upload now lives as the file it added, the document is
    read again where it lives, and the goal goes back to review, where its new version gets a review. Returns whether
    its review's turn follows.

    A document read at a new version leaves the findings the fix applied revised (`was_read`). A document that cannot
    be read keeps the fix landed, with why, and the goal in its improve stage, and the next pass reads it again, for
    READ_AGAIN_SECONDS from the merge. Past that, the goal goes back to review all the same, with why on the fix
    (`unread`) and its findings open, since the saved text is still the one before the fix: the review the fix settles
    stays as it ran, and the goal waits on its owner with Review again and Accept as it is. That failure is logged
    once. The next read that works revises them (`was_read`)."""
    from meta_harness.planner import document_review

    if fix["state"] != LANDED:
        await asyncio.to_thread(_write, goal["id"], fix["round"], state=LANDED, why="", landed_at=datetime.now(UTC))
        _ended(events, goal["id"], fix, LANDED, "", review_run.PLANNER)
        fix = await asyncio.to_thread(of_round, goal["id"], fix["round"]) or {**fix, "state": LANDED, "why": ""}
    spec = await asyncio.to_thread(specs.of, goal["id"])
    if spec is not None and fix.get("seed") is not None and spec.get("source") != specs.FILE:

        def lives_there() -> None:
            with db.session(autocommit=True) as conn:
                document_lives.moved_to(conn, goal["id"], spec, _lands_of(fix), review_run.PLANNER)

        await asyncio.to_thread(lives_there)
    fresh = await asyncio.to_thread(_load, goal["id"])
    unread, read = "", None
    try:
        read = await document_lives.refresh(fresh, tracker, review_run.PLANNER)
    except document_lives.Unreadable as err:
        unread = str(err).strip().rstrip(".")
    if not unread:
        version = document_review.version(str(read[0]["text"])) if read else None
        await asyncio.to_thread(was_read, fresh, version, events)
    elif unread != read_error(fix):
        # Before the move, so the goal is never back in review without its reason, nor with an old one.
        await asyncio.to_thread(_write, goal["id"], fix["round"], why=unread)
    if unread and _reads_again(fix):
        log.info(
            "goal %s: its document could not be read after its fix merged, so Muxxy reads it again at its next pass: %s",
            goal["id"],
            unread,
        )
        return False

    def back() -> tuple[dict, dict] | None:
        return goal_types.move(
            goal["id"], goal_types.IMPROVE, goal_types.REVIEW, review_run.PLANNER, events, only_if=goal_types.REVIEWING
        )

    moved = await asyncio.to_thread(back)
    if moved is None or not unread:
        return moved is not None
    log.warning(
        "goal %s: its document could not be read after its fix merged, so its next review waits: %s",
        goal["id"],
        unread,
        extra={"problem": "outside"},
    )
    return False


async def turn(goal: dict[str, Any], tasks: Any, events: Any, tracker: Any) -> bool:
    """A goal's turn in its improve stage (the module's docstring says what it does). Returns True when the goal went
    back to review in this turn, for its review's turn to follow. tracker: the goal's tracker."""
    fix = await asyncio.to_thread(newest, goal["id"])
    if fix is None:
        return False
    if fix["state"] == FILING:
        await file_fix(goal, tracker, tasks, events, fix.get("asked_by") or review_run.PLANNER)
        return False
    if fix["state"] == LANDED:
        return await _landed(goal, fix, tracker, events)
    if fix["state"] not in (RUNNING, ENDED) or not fix.get("task_id"):
        return False
    try:
        task = await asyncio.to_thread(tasks.get, fix["task_id"])
    except TaskApiError as err:
        log.warning(
            "goal %s: could not read its document fix's task %s: %s",
            goal["id"],
            fix["task_id"],
            err,
            extra={"problem": "outside"},
        )
        return False
    if fix["state"] == ENDED:
        if task["status"] not in ("queued", *task_states.LIVE):
            return False
        # Its task runs again, on a person's Retry on its page: the fix is under way again.
        await asyncio.to_thread(_write, goal["id"], fix["round"], state=RUNNING, why="")
        fix = {**fix, "state": RUNNING, "why": ""}
    if task.get("pr_url") and task["pr_url"] != fix.get("pr_url"):
        # Another pull request: its comments are posted on it. The goal's turn tells the fix issue's tracker (`progress`).
        await asyncio.to_thread(_write, goal["id"], fix["round"], pr_url=task["pr_url"], told_at=None, linked_at=None)
        fix = {**fix, "pr_url": task["pr_url"], "told_at": None, "linked_at": None}
    if task.get("pr_url") and not (fix.get("told_at") and fix.get("linked_at")):
        await _tell(goal, fix, task, tracker, events)
    pull = await _pull(task) if task.get("pr_url") and task["status"] in (*AT_PULL_REQUEST, "closed") else None
    if pull is not None and task["status"] in AT_PULL_REQUEST:
        task = await _pull_ended(goal, task, pull, tasks, events)
    if task["status"] == "closed":
        # The fix landed only when its pull request merged. A run can close its task with none: the base branch had
        # the work already, or it needs a person.
        if pull is not None and pull.state == "merged":
            return await _landed(goal, fix, tracker, events)
        if task.get("pr_url") and pull is None:
            return False
        why = str(task.get("status_reason") or "").strip().rstrip(".") or said.FIX_CLOSED
        await asyncio.to_thread(_write, goal["id"], fix["round"], state=ENDED, why=why)
        _ended(events, goal["id"], fix, ENDED, why, review_run.PLANNER)
        return False
    if task["status"] == "failed" and actions.moving(task):
        # The Task Manager has its next step, a retry most often, or has yet to look: a failure is final only once
        # nothing moves the task on without a person (actions.moving, the rule its needs and its standing read).
        return False
    if task["status"] in ("failed", "canceled"):
        why = str(task.get("status_reason") or "").strip().rstrip(".") or f"its task {task['status']}"
        await asyncio.to_thread(_write, goal["id"], fix["round"], state=ENDED, why=why)
        _ended(events, goal["id"], fix, ENDED, why, review_run.PLANNER)
    return False


def asks(goal: dict[str, Any]) -> dict[str, Any] | None:
    """What the goal's improve stage asks its owner, for the list of needs (actions.IMPROVE_AGAIN): why its fix ended
    without landing. None while it asks nothing: the goal is not improving, or its fix is under way or landed."""
    if goal.get("status") != goal_types.REVIEWING or not goal_types.improving(goal):
        return None
    fix = newest(goal["id"])
    if fix is not None and fix["state"] in (FILING, RUNNING, LANDED):
        return None
    return {"why": str((fix or {}).get("why") or "")}


def shown(goal_id: str) -> dict[str, Any] | None:
    """The goal's newest fix as its page shows it: where it stands, its issue, its task, its pull request and why it
    ended. None when the goal has none."""
    fix = newest(goal_id)
    if fix is None:
        return None
    return {k: fix[k] for k in ("round", "state", "ref", "task_id", "repo", "path", "pr_url", "why")} | {
        "new": fix["seed"] is not None
    }


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: Callable[[str], dict],
    tasks: Any,
    events: Any,
    tracker: Callable[[dict], Any],
    served: Callable[[str], Awaitable[dict]],
) -> None:
    """Adds the route. tracker(goal): the goal's tracker. served(goal_id): the goal as its own read serves it."""

    @app.post("/v1/goals/{goal_id}/document-improve")
    async def improve(goal_id: str, who: str = Depends(operator)) -> dict:
        """Improve the document, on a review that blocks and waits on its owner with no fix of its own yet (`improvable`),
        and Improve again, after a fix that ended without landing: Muxxy fixes the document in a pull request from the
        goal's newest review. On a goal that stops after its review, the stop moves on to Improve, as Improve this
        document does."""
        goal = await asyncio.to_thread(load, goal_id)
        if goal.get("status") != goal_types.REVIEWING:
            raise errors.NotNow(said.NOT_REVIEWING)
        if goal_types.in_review(goal):
            if not await asyncio.to_thread(improvable, goal):
                raise errors.NotNow(await asyncio.to_thread(not_improvable, goal_id))
            stop = goal_types.stop_fields(goal_types.IMPROVE) if goal_types.stops_after_review(goal) else {}
            moved = await asyncio.to_thread(
                enter, goal_id, who, events, goal_types.REVIEW, only_if=goal_types.REVIEWING, **stop
            )
            if moved is None:
                raise errors.NotNow(said.MOVED_ON)
            await start(moved, tracker(moved), tasks, events, who)
            return await served(goal_id)
        if why := await asyncio.to_thread(under_way, goal_id):
            raise errors.NotNow(why)
        await start(goal, tracker(goal), tasks, events, who)
        return await served(goal_id)
