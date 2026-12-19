"""A spec goal's document, reviewed before it is planned: the review run's second subject (review_run.py).

    GET  /v1/goals/{id}/document-review          the document's review as the goal's page shows it
    POST /v1/goals/{id}/document-review          Review again: Muxxy reads the document where it lives and reviews it
    POST /v1/goals/{id}/document-review/accept   Accept as it is: the goal goes on with the findings left open

A gap in a document becomes a gap in every task planned from it. So a spec goal's first stage is review
(goal_types.REVIEW), under the status `reviewing`. Its reviewer is the task policy's pull request reviewers, in
order (review_run.policy_reviewers), the list a plan review falls back to; a document review has no model setting of
its own. Its instructions are the locked skill `document-review`, put in its prompt.

The document is an item with versions: its version is its text's hash and nothing else (`version`). Before each
review Muxxy reads the document where it lives and saves that text as the goal's specification (document_lives.py),
and records beside the version where it read it. A version is reviewed once, unless a person asks again of a version
whose review did not finish. Muxxy starts at most the spec type's round limit of reviews unasked
(goal_types.round_limit), counted again from each review a person asks for.

What the planner does for a reviewing goal at each pass (`turn`):

- an ended review is read into its row, and its findings told where the document lives (an epic or issue gets one
  comment);
- with no review of the newest version, one starts, once for that version;
- a review with no finding that blocks passes: a goal that stops after its review pauses there, "Reviewed: ready to
  build", and any other moves on to its plan (goal_types.move);
- a review with a finding that blocks, or one that did not finish, waits on its owner (actions.REVIEW_DOCUMENT), with
  Review again and Accept as it is. Accept as it is ends a goal that stops after its review "Accepted with N open
  findings", and plans any other with the findings left open: its plan prompt holds them (`plan_block`).

The findings are always on the goal page (`current`), drawn as a plan review's are.
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI
from psycopg.rows import dict_row

from meta_harness import db, errors, goal_repos, prompts, said
from meta_harness.planner import document_lives, goal_types, plan_review, review_run, specs, store
from meta_harness.planner.tracker import task_text
from meta_harness.run_service.shared import DOCUMENT_REVIEW_TITLE
from meta_harness.scheduler.admission import DOCUMENT_REVIEW, DOCUMENT_REVIEW_REF

log = logging.getLogger("meta_harness.planner")

SKILL = "document-review"
# How a document review task's external ref starts: document-review[-asked]:<goal id>:<version> (review_run.ref_of).
# The scheduler's, so the scheduler admits exactly these runs of a reviewing goal.
REF = DOCUMENT_REVIEW_REF
_REF = DOCUMENT_REVIEW
KINDS = ("quality", "coherence", "completeness", "risk")
_KIND = re.compile(r"^\s*\[(\w+)\]\s*")
_ENDS = re.compile(r"\n?\s*(Fix(?:\s*\([^)]*\))?|Question)\s*:\s*", re.IGNORECASE)
# Where a goal's document review stands (standing). NONE: none of its newest version yet. RUNNING. BLOCKED: it ended
# with a finding that blocks still open. UNFINISHED: it did not start, failed or was canceled. PASSED: it ended
# with nothing that blocks open.
NONE, RUNNING, BLOCKED, UNFINISHED, PASSED = "", "running", "blocked", "unfinished", "passed"


def check_settings() -> None:
    """Raises RuntimeError when a review prompt cannot be filled, so the planner stops at startup rather than a goal's
    review. The reviewer's skill is checked with every subject's (review_run.check_settings)."""
    goal = {"title": "t", "statement": "s", "repos": ["o/r"]}
    earlier = [{"id": "d1-1", "says": "s", "change": "c"}]
    try:
        for item in (
            {"text": "t", "name": "n", "source": specs.FILE, "repo": "o/r", "path": "p", "read_from": "r"},
            {"text": "t", "name": "n", "source": specs.ISSUE, "ref": "github:o/r#1", "read_from": "r"},
            {"text": "t", "name": "n", "source": specs.UPLOAD},
        ):
            prompt(goal, item, earlier, "skill")
        prompt(goal, {"text": "a longer text", "name": "n", "source": specs.UPLOAD}, [], "skill", chars=1)
    except prompts.PromptError as err:
        raise RuntimeError(f"the document review's prompt: {err}") from err


def is_review(task: dict) -> bool:
    """Whether a planning task is a document's review, by its external ref."""
    return bool(_REF.search(str(task.get("external_ref") or "")))


def version(text: str) -> str:
    """A document's version: its text's hash, and nothing else."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def item_of(spec: dict[str, Any], read_from: str = "") -> dict[str, Any]:
    """The goal's specification as the review run's item: its version, its text and where it lives."""
    return {**spec, "version": version(str(spec["text"])), "read_from": read_from}


def rows(goal_id: str) -> list[dict]:
    """The goal's document reviews, oldest first."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {review_run.COLUMNS}, read_from, asked_by FROM planner.document_review WHERE goal_id = %s "
            "ORDER BY round, created_at",
            (goal_id,),
        )
        return [review_run.as_read(r) for r in cur.fetchall()]


def unasked_since_asked(found: list[dict]) -> int:
    """How many reviews Muxxy started by itself since the last one a person asked for: what the round limit
    counts."""
    count = 0
    for row in found:
        count = 0 if row.get("asked_by") else count + 1
    return count


def owed(goal: dict, item: dict, found: list[dict]) -> bool:
    """Whether the planner starts a review of the document's version by itself: the goal is reviewing, the version
    has no review yet, and Muxxy has started fewer than the round limit since a person last asked."""
    return (
        goal.get("status") == goal_types.REVIEWING
        and review_run.row_of(found, item["version"]) is None
        and unasked_since_asked(found) < goal_types.round_limit()
    )


def shown_chars() -> int:
    """How many characters of the document a review's prompt carries: the limit planning puts on a goal's
    specification (the planning setting spec_chars), so the review reads what the plan will."""
    # Imported here: planning imports this module (plan_block).
    from meta_harness.planner import planning

    return int(planning.settings().get("spec_chars", specs.PROMPT_CHARS))


def _numbered(text: str) -> str:
    """The document with each line's number in front, as the skill reads it."""
    return "\n".join(f"{n:>4}  {line}" for n, line in enumerate(task_text(text).splitlines(), start=1))


def is_cut(text: str, chars: int) -> bool:
    """Whether a review's prompt holds only the start of the document: its numbered lines are longer than chars."""
    return len(_numbered(text)) > chars


def _where(item: dict) -> prompts.Prompt:
    """Where the document lives, for the reviewer (config/prompts/review-document-*.txt)."""
    if item.get("source") == specs.FILE and item.get("repo") and item.get("path"):
        return prompts.render(
            "review-document-file", path=item["path"], repo=item["repo"], read_from=item.get("read_from") or ""
        )
    if item.get("source") == specs.ISSUE and item.get("ref"):
        return prompts.render("review-document-issue", read_from=item.get("read_from") or item["ref"])
    return prompts.render("review-document-upload")


def prompt(
    goal: dict, item: dict, earlier: list[dict[str, Any]], skill: str | None = None, chars: int = specs.PROMPT_CHARS
) -> str:
    """What the reviewer is asked (config/prompts/review-document.txt): its instructions, the goal, where the
    document lives, the document with numbered lines, and on a later review its earlier findings. skill: the
    instructions' text, when the caller has read it. chars: how much of the numbered document the prompt holds
    (shown_chars); when it holds less than all of it, the prompt says so (review-document-cut)."""
    numbered = _numbered(str(item["text"]))
    cut = len(numbered) > chars
    findings = prompts.joined(
        "\n",
        [
            prompts.render("review-document-finding", id=f["id"], says=f["says"], change=f.get("change") or "")
            for f in earlier
        ],
    )
    return prompts.render(
        "review-document",
        skill=review_run.skill_text(DOCUMENT) if skill is None else skill,
        title=goal.get("title") or "",
        statement=goal["statement"],
        repo=goal_repos.run_repos(goal["repos"])[0],
        repos=", ".join(goal["repos"]),
        others=goal_repos.where_others(goal["repos"]),
        name=str(item.get("name") or ""),
        where=_where(item),
        cut=" " + prompts.render("review-document-cut", chars=f"{chars:,}").text if cut else "",
        document=numbered[:chars] + (" [cut]" if cut else ""),
        earlier=prompts.render("review-document-earlier", findings=findings) if earlier else "",
    ).text


def parse(review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
    """A review's findings as the document keeps them, each with an id that stays its own: d<round>-<n>.

    The reviewer records with `submit_review` (the skill's "Recording the review"): `path` is the document's path
    or the section a finding is about, `line` its first line, and `body` the kind in square brackets, what is wrong,
    and a line that starts "Fix" with new text or "Question" with the author's choice. A finding that does not keep
    to that is still kept, with what it said."""
    found = []
    for n, raw in enumerate(review.get("findings") or [], start=1):
        body = str(raw.get("body") or "").strip()
        kind = _KIND.match(body)
        rest = body[kind.end() :] if kind else body
        split = _ENDS.split(rest, maxsplit=1)
        says = split[0].strip()
        label, change = (split[1], split[2].strip()) if len(split) == 3 else ("", "")
        where = str(raw.get("path") or "").strip()
        line = raw.get("line")
        found.append(
            {
                "id": f"d{round_no}-{n}",
                "kind": kind.group(1).lower() if kind and kind.group(1).lower() in KINDS else "",
                "severity": review_run.BLOCKING if raw.get("blocking", True) else review_run.ADVICE,
                "says": says,
                "change": change,
                # A question waits on the author's choice; a fix is new text for the lines it names.
                "asks": label.lower().startswith("question"),
                "tasks": [where] if where else [],
                "line": line if isinstance(line, int) else None,
                "status": review_run.OPEN,
            }
        )
    return found


class Document:
    """A goal's document as a review run's subject (review_run.Subject): an item is one version of its text, as
    saved. Each method calls this module's function at call time, so a test that replaces one replaces it for the
    review run too."""

    noun = "document"
    skill = SKILL
    table = "document_review"
    ref = REF
    started, finished = "document_review_started", "document_review_finished"
    no_reviewer = (
        "no pull request reviewer is set in the task policy, so the document was not reviewed. Add one to the task "
        "policy's review.reviewers, then press Review again"
    )
    # What the reviewer wrote that people read: through the writing pass (review_run.written).
    written_fields: tuple[str, ...] = ("says", "change")
    # A person's Review again reviews a version whose review finished, as the next round.
    reviews_again = True
    restarts = "Review again on the goal's page"

    def rows(self, goal_id: str) -> list[dict]:
        return rows(goal_id)

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        # Every review of the document is one run: its findings keep their ids, and each later review is told the
        # earlier ones. The round limit counts from a person's asking (unasked_since_asked).
        return found

    def version(self, item: dict) -> Any:
        return item["version"]

    def saved_at(self, item: dict) -> str:
        # The document is read and saved just before its review starts (start), so a version is never left waiting
        # unreviewed: the planner starts a review of any version with none (turn).
        return str(item.get("saved_at") or "")

    def may_review(self, goal: dict, item: dict, asked_by: str | None) -> bool:
        """A document with text is reviewed while its goal is reviewing."""
        return bool(str(item.get("text") or "").strip()) and goal.get("status") == goal_types.REVIEWING

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any] | None) -> bool:
        return owed(goal, item, found)

    def reviewers(self, config: dict[str, Any]) -> list[str]:
        """The task policy's pull request reviewers, in order: a document review has no model setting of its own."""
        return review_run.policy_reviewers()

    def limit(self, config: dict[str, Any]) -> Any:
        """One review's spend limit: as a plan review's, from the planning configuration."""
        return plan_review.review_limit(config)

    def title(self, goal: dict) -> str:
        return f"{DOCUMENT_REVIEW_TITLE}{goal.get('title') or goal['statement']}"[:300]

    def reads(self, goal: dict) -> Any:
        """How much of the document the prompt holds (shown_chars)."""
        return shown_chars()

    def prompt(self, goal: dict, item: dict, read: Any, earlier: list[dict[str, Any]], skill: str) -> str:
        return prompt(goal, item, earlier, skill, chars=int(read))

    def parse(self, review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
        return parse(review, round_no)

    # The document review's own log lines, with its own words: System health knows each problem by them
    # (problems.signature).
    def log_runaway(self, goal_id: str, why: str) -> None:
        log.error("goal %s: no document review was started: %s", goal_id, why, extra={"problem": "defect"})

    def log_unread_task(self, goal_id: str, task_id: str, err: Exception) -> None:
        log.warning(
            "goal %s: could not read its document review's task %s: %s",
            goal_id,
            task_id,
            err,
            extra={"problem": "outside"},
        )


DOCUMENT = review_run.register(Document())


def open_findings(found: list[dict]) -> list[dict]:
    """The findings still open across the goal's reviews, as their rows keep them."""
    return [f for r in found for f in r["findings"] if f["status"] == review_run.OPEN]


def reviewed(found: list[dict]) -> bool:
    """Whether a review of the goal's document ran: one read a version through, whatever it found."""
    return any(r["state"] not in (*review_run.NOT_READ, "running") for r in found)


def standing(goal_id: str, found: list[dict], newest: str | None = None) -> str:
    """Where the goal's document review stands (NONE, RUNNING, BLOCKED, UNFINISHED or PASSED): the review of the
    newest version, else of the last one reviewed. found: the goal's rows. newest: the version of the document as saved
    now, which has no review yet when no row has it. A finished review blocks while a finding that blocks is open
    across the goal's reviews (review_run.open_blocking)."""
    row = review_run.row_of(found, newest) if newest is not None else (found[-1] if found else None)
    if row is None:
        return NONE
    if row["state"] == "running":
        return RUNNING
    if row["state"] in review_run.NOT_READ:
        return UNFINISHED
    return BLOCKED if review_run.open_blocking(DOCUMENT, goal_id) else PASSED


def current(goal_id: str) -> dict | None:
    """The document's review as its page shows it (review_run.current), with where it stands, where Muxxy read the
    text, how many characters of it the review read when that was not all of it (shown_chars, else None), and which
    findings are which by id, so no page decides from a finding's fields. None when there is none."""
    review = review_run.current(DOCUMENT, goal_id)
    if review is None:
        return None
    found = rows(goal_id)
    spec, chars = specs.of(goal_id), shown_chars()
    text = str(spec["text"]) if spec else ""
    cut = bool(found) and version(text) == found[-1]["version"] and is_cut(text, chars)
    findings = review["findings"]
    is_open = lambda f: f["status"] == review_run.OPEN  # noqa: E731
    return {
        **review,
        "standing": standing(goal_id, found),
        "read_from": found[-1]["read_from"] if found else "",
        "shown_chars": chars if cut else None,
        "groups": {
            "blocking": [f["id"] for f in findings if is_open(f) and f["severity"] == review_run.BLOCKING],
            "advice": [f["id"] for f in findings if is_open(f) and f["severity"] == review_run.ADVICE],
            "settled": [f["id"] for f in findings if not is_open(f)],
        },
    }


def asks(goal: dict) -> dict | None:
    """What the goal's document review asks its owner, for the list of needs (actions.REVIEW_DOCUMENT): the open
    findings that block, whether they are all questions for the author and whether Improve the document is offered,
    why the review did not finish, or that Muxxy reviewed the document as many times as it does unasked and it
    changed since (`limit`). A review whose fix merged and whose document could not be read after says so, with why
    and what still blocks (`merged`, document_improve.unread). None while it asks nothing: the goal is not in its
    review stage, or its review runs, has not started, or passed. The improve stage asks for itself
    (document_improve.asks)."""
    from meta_harness.planner import document_improve

    if goal.get("status") != goal_types.REVIEWING or not goal_types.in_review(goal):
        return None
    found = rows(goal["id"])
    newest = _newest(goal["id"])
    if found and newest is not None and not owed(goal, {"version": newest}, found):
        if review_run.row_of(found, newest) is None:
            return {"blocking": 0, "why": "", "limit": goal_types.round_limit()}
    if why := document_improve.unread(goal["id"], found):
        return {"blocking": len(review_run.open_blocking(DOCUMENT, goal["id"])), "why": why, "merged": True}
    stands = standing(goal["id"], found)
    if stands == BLOCKED:
        blocking = review_run.open_blocking(DOCUMENT, goal["id"])
        return {
            "blocking": len(blocking),
            "why": "",
            "questions": bool(blocking) and all(f.get("asks") for f in blocking),
            # Improve the document is offered where the goal stops after its review: past it, a fix runs by itself.
            "improve": goal_types.stops_after_review(goal) and document_improve.improvable(goal),
        }
    if stands == UNFINISHED:
        return {"blocking": 0, "why": str(found[-1]["summary"] or "").strip()}
    return None


def plan_block(goal_id: str) -> prompts.Prompt | None:
    """What the plan of a goal whose document was reviewed is told of the findings still open
    (config/prompts/plan-goal-review-findings.txt), or None when none is open."""
    found = open_findings(rows(goal_id))
    if not found:
        return None
    listed = prompts.joined(
        "\n",
        [
            prompts.render(
                "plan-goal-review-finding",
                id=f["id"],
                severity=f["severity"],
                says=f["says"],
                change=f.get("change") or "",
            )
            for f in found
        ],
    )
    return prompts.render("plan-goal-review-findings", findings=listed)


def findings_text(collected: dict) -> str:
    """The review's findings in one text, as an epic or issue gets them: the reviewer's summary, then each finding
    with its fix or question. A model's words, which outbound.prepare passes through the writing pass."""
    lines = [str(collected.get("summary") or "").strip()]
    for f in collected.get("findings") or []:
        where = f" ({', '.join(f['tasks'])}{', line ' + str(f['line']) if f.get('line') else ''})" if f["tasks"] else ""
        mark = "Blocks" if f["severity"] == review_run.BLOCKING else "Advice"
        change = f" {'Question' if f.get('asks') else 'Fix'}: {f['change']}" if f.get("change") else ""
        lines.append(f"- {f['id']}, {mark}{where}: {f['says']}{change}")
    return "\n".join(line for line in lines if line)


async def _tell(goal: dict, collected: dict, tracker: Any) -> None:
    """Tells where the document lives what the review found: an epic or issue gets one comment. A comment the
    tracker refuses is logged: the findings are on the goal page all the same."""
    if not collected.get("findings") and not collected.get("summary"):
        return
    spec = await asyncio.to_thread(specs.of, goal["id"])
    if spec is None:
        return
    try:
        await document_lives.of(spec, tracker).tell(goal, spec, findings_text(collected), review_run.PLANNER)
    except Exception as err:  # noqa: BLE001 - the findings are on the goal page
        log.warning(
            "goal %s: could not post its document review's findings on %s: %s. The goal's page shows them",
            goal["id"],
            spec.get("ref") or spec.get("name"),
            err,
            extra={"problem": "outside"},
        )


async def start(goal: dict, tasks: Any, events: Any, tracker: Any, asked_by: str | None = None) -> dict | None:
    """Reads the goal's document where it lives, saves that text as its specification, and starts a review of that
    version when it may have one (review_run.start). Returns the review's task, or None. asked_by: the person who
    pressed Review again, whose asking is theirs to pay for and starts the round limit's count again.

    Raises:
        review_run.ReviewError: The document could not be read, the task policy names no reviewer, planning may spend
            no more, or the task could not be started.
    """
    try:
        refreshed = await document_lives.refresh(goal, tracker, asked_by or review_run.PLANNER)
    except document_lives.Unreadable as err:
        raise review_run.ReviewError(
            f"the document was not reviewed: {err}. Fix the document where it lives, then press Review again"
        ) from err
    if refreshed is None:
        return None
    from meta_harness.planner import document_improve

    spec, read_from = refreshed
    # Read, whether this review starts or not: a fix that merged keeps no reason the document could not be read, and the
    # findings it applied read as revised when the document changed since its review.
    await asyncio.to_thread(document_improve.was_read, goal, version(str(spec["text"])), events)
    item = item_of(spec, read_from)
    task = await review_run.start(DOCUMENT, goal, item, tasks, events, asked_by)
    if task is not None:

        def mark() -> None:
            person = asked_by if asked_by and asked_by != review_run.PLANNER else ""
            with db.session(autocommit=True) as conn:
                conn.execute(
                    "UPDATE planner.document_review SET read_from = %s, asked_by = %s WHERE goal_id = %s AND version = %s",
                    (read_from, person, goal["id"], item["version"]),
                )

        await asyncio.to_thread(mark)
    return task


def _newest(goal_id: str) -> str | None:
    """The version of the goal's document as saved now, or None when it has none."""
    spec = specs.of(goal_id)
    return version(str(spec["text"])) if spec else None


async def go_on(goal_id: str, who: str, events: Any, how: str) -> dict | None:
    """The review and improve stages are over for the goal (how: REVIEWED when its review passed, ACCEPTED when its
    owner accepted it, UNREVIEWED when they accepted it with no review that ran): one that stops after its review or
    its improvement pauses there, keeping how it ended, and any other moves on to its plan. A goal that stops after
    Improve, whose review passed after a fix of it merged, ends "Improved". Returns the goal, or None when another
    pass moved it first."""
    from meta_harness.planner import document_improve

    def stop_or_move() -> dict | None:
        with db.session(autocommit=True) as conn:
            row, kept = store.get(conn, goal_id), goal_types.stored(conn, goal_id)
        stop, stage = goal_types.stop_from(row, kept), goal_types.stage_from(row, kept)
        if stop in goal_types.KEPT_STAGES:
            if (
                stage != stop
                and document_improve.enter(goal_id, who, events, stage, only_if=goal_types.REVIEWING) is None
            ):
                return None
            ending = how
            if how == goal_types.REVIEWED and stop == goal_types.IMPROVE and document_improve.landed(goal_id):
                ending = goal_types.IMPROVED
            left_open = len(review_run.open_blocking(DOCUMENT, goal_id)) if how == goal_types.ACCEPTED else 0
            return goal_types.stop_at_stage(goal_id, ending, who, events, left_open)
        moved = goal_types.move(
            goal_id, stage, goal_types.PLAN, who, events, only_if=goal_types.REVIEWING, status="planning"
        )
        return moved[0] if moved else None

    return await asyncio.to_thread(stop_or_move)


async def turn(
    goal: dict,
    tasks: Any,
    events: Any,
    tracker: Any,
    load: Callable[[str], dict],
    failures: dict[str, str] | None = None,
) -> dict | None:
    """A reviewing goal's turn in the planner's pass: an ended review is read and its findings told where the
    document lives; with no review of the newest version, one starts; a review that passed ends the stage. A
    review that could not start is kept as one that failed, with why, so the goal waits on its owner with Review
    again. Returns the goal when it left its review in this turn, else None. failures: what each goal's review last
    could not do, so the same failure is logged once."""
    failures = failures if failures is not None else {}

    async def told(collected: dict) -> None:
        await _tell(goal, collected, tracker)

    await review_run.collect(DOCUMENT, goal, tasks, events, told)
    fresh = await asyncio.to_thread(load, goal["id"])
    if fresh.get("status") != goal_types.REVIEWING:
        return None
    found = await asyncio.to_thread(rows, goal["id"])
    newest = await asyncio.to_thread(_newest, goal["id"])
    stands = await asyncio.to_thread(standing, goal["id"], found, newest)
    if stands == NONE and newest is not None:
        item = {"version": newest}
        if not owed(fresh, item, found):
            return None
        try:
            await start(fresh, tasks, events, tracker)
            failures.pop(goal["id"], None)
        except review_run.ReviewError as err:
            if failures.get(goal["id"]) != str(err):
                # Most often planning_spend refused the goal's review; a reviewer missing from the setup also lands here.
                log.error("goal %s: %s", goal["id"], err, extra={"problem": "work"})
                failures[goal["id"]] = str(err)
            spec = await asyncio.to_thread(specs.of, goal["id"])
            if spec is not None:
                await asyncio.to_thread(review_run.not_started, DOCUMENT, fresh, item_of(spec), str(err), events)
        return None
    if stands not in (BLOCKED, PASSED):
        return None
    from meta_harness.planner import document_improve

    # The document could not be read after its fix merged, so the review the fix asks for did not start: the goal waits
    # on its owner with why (asks), and never goes on from the review before the fix.
    if await asyncio.to_thread(document_improve.unread, goal["id"], found):
        return None
    # A review that leaves a fix moves the goal to improve, when a finding blocks or it stops after Improve.
    if await document_improve.after_review(fresh, stands == BLOCKED, tracker, tasks, events):
        return None
    if stands != PASSED:
        return None
    return await go_on(goal["id"], review_run.PLANNER, events, goal_types.REVIEWED)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: Callable[[str], dict],
    tasks: Any,
    events: Any,
    tracker: Callable[[dict], Any],
    planned: Callable[[dict, str], Awaitable[Any]],
    served: Callable[[str], Awaitable[dict]],
) -> None:
    """Adds the routes. tracker(goal): the goal's tracker. planned(goal, who): starts the first planning run of a goal
    that just moved to its plan (service.plan_one). served(goal_id): the goal as its own read serves it, so a page
    shows the answer at once in every list."""

    def reviewing(goal_id: str) -> dict:
        goal = load(goal_id)
        if goal.get("status") != goal_types.REVIEWING:
            raise errors.NotNow(said.NOT_REVIEWING)
        return goal

    @app.get("/v1/goals/{goal_id}/document-review")
    def document_review(goal_id: str, who: str = Depends(operator)) -> dict:
        """The goal's document review, with every finding, as its page shows it."""
        load(goal_id)
        return {"review": current(goal_id)}

    async def back_to_review(goal: dict, who: str) -> dict:
        """A goal in its improve stage goes back to review on its owner's Review again, leaving the fix that ended
        (document_improve.leave). A fix still under way is not left: its pull request decides first."""
        from meta_harness.planner import document_improve

        if not goal_types.improving(goal):
            return goal
        if why := await asyncio.to_thread(document_improve.under_way, goal["id"]):
            raise errors.NotNow(why)
        await document_improve.leave(goal, tracker(goal), tasks, events, who, accepted=False)
        moved = await asyncio.to_thread(
            goal_types.move,
            goal["id"],
            goal_types.IMPROVE,
            goal_types.REVIEW,
            who,
            events,
            only_if=goal_types.REVIEWING,
        )
        if moved is None:
            raise errors.NotNow(said.MOVED_ON)
        return moved[0]

    @app.post("/v1/goals/{goal_id}/document-review")
    async def review_again(goal_id: str, who: str = Depends(operator)) -> dict:
        """Review again: Muxxy reads the document where it lives and reviews it, however many reviews it has had. A
        version whose review finished is reviewed again as its next round (Document.reviews_again). A goal whose fix
        of its document ended without landing goes back to review."""
        goal = await asyncio.to_thread(reviewing, goal_id)
        goal = await back_to_review(goal, who)
        try:
            started = await start(goal, tasks, events, tracker(goal), asked_by=who)
        except review_run.ReviewError as err:
            raise errors.NotNow(str(err)) from err
        if started is None:
            raise errors.NotNow(said.DOCUMENT_REVIEW_RUNNING)
        return {"review": await asyncio.to_thread(current, goal_id)}

    @app.post("/v1/goals/{goal_id}/document-review/accept")
    async def accept(goal_id: str, who: str = Depends(operator)) -> dict:
        """Accept as it is: the review's open findings stay open, and the goal goes on, leaving a fix of its document
        that ended without landing. One that stops after its review or its improvement ends "Accepted with N open
        findings", or "Accepted without a review" when no review ran; any other is planned, with the findings in its
        plan prompt."""
        from meta_harness.planner import document_improve

        goal = await asyncio.to_thread(reviewing, goal_id)
        found = await asyncio.to_thread(rows, goal_id)
        if goal_types.improving(goal):
            if why := await asyncio.to_thread(document_improve.under_way, goal_id):
                raise errors.NotNow(why)
            await document_improve.leave(goal, tracker(goal), tasks, events, who, accepted=True)
        elif await asyncio.to_thread(standing, goal_id, found) == RUNNING:
            raise errors.NotNow(said.DOCUMENT_REVIEW_RUNNING)
        elif await asyncio.to_thread(asks, goal) is None:
            raise errors.NotNow(said.NOTHING_TO_ACCEPT)
        # Read before the findings are counted, so a merged fix's findings read as revised first, and the count the
        # goal keeps and the event records is the one its plan reads. A document that cannot be read keeps them open.
        try:
            read = await document_lives.refresh(goal, tracker(goal), who)
        except document_lives.Unreadable:
            read = None
        if read is not None:
            await asyncio.to_thread(document_improve.was_read, goal, version(str(read[0]["text"])), events)
        left_open = len(await asyncio.to_thread(review_run.open_blocking, DOCUMENT, goal_id))
        how = goal_types.ACCEPTED if reviewed(found) else goal_types.UNREVIEWED
        goal = await go_on(goal_id, who, events, how)
        if goal is None:
            raise errors.NotNow(said.NOT_REVIEWING)
        events.emit(
            "document_review_accepted",
            {"goal_id": goal_id, "open": left_open},
            actor=who,
            tags={"goal_id": goal_id},
        )
        if goal.get("status") == "planning":
            await planned(goal, who)
        return await served(goal_id)
