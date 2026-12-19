"""A spec goal's document, reviewed before it is planned: the review run's second subject (review_run.py), and the
review stage's work. What follows the review's end, and the routes (Review again, Accept as it is), are
document_flow.py's; what the stage asks, says and shows is stages.Review's.

A gap in a document becomes a gap in every task planned from it. So a spec goal's first stage is review
(goal_types.REVIEW), under the status `reviewing`. Its reviewer is the task policy's pull request reviewers, in
order (review_run.policy_reviewers), the list a plan review falls back to; a document review has no model setting of
its own. Its instructions are the locked skill `document-review`, put in its prompt.

The document is an item with versions: its version is its text's hash and nothing else (document_lives.version).
Before each review Muxxy reads the document where it lives and saves that text as the goal's specification
(document_lives.read),
and records beside the version where it read it. A version is reviewed once, unless a person asks again of a version
whose review did not finish. Muxxy starts at most the spec type's round limit of reviews unasked
(goal_types.round_limit), counted again from each review a person asks for.

What the planner does for a reviewing goal at each pass (`turn`):

- an ended review is read into its row, and its findings told where the document lives (an epic or issue gets one
  comment);
- with no review of the newest version, one starts, once for that version;
- a review that ended goes to document_flow.review_ended: one with no finding that blocks passes, and the goal stops
  after it or moves on; one with a finding that blocks, or one that did not finish, waits on its owner
  (actions.REVIEW_DOCUMENT), with Review again and Accept as it is. A goal planned with findings left open has them
  in its plan prompt (`plan_block`).

The findings are always on the goal page (`current`), drawn as a plan review's are.
"""

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from psycopg.rows import dict_row

from meta_harness import db, goal_repos, prompts, said
from meta_harness.planner import document_fix, document_lives, goal_types, plan_review, review_run, specs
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


def item_of(spec: dict[str, Any], read_from: str = "") -> dict[str, Any]:
    """The goal's specification as the review run's item: its version, its text and where it lives."""
    return {**spec, "version": document_lives.version(str(spec["text"])), "read_from": read_from}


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
    """Where the document lives, for the reviewer (Place.said_where)."""
    return document_lives.of(item, None).said_where(item, str(item.get("read_from") or ""))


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
    no_reviewer = said.NO_DOCUMENT_REVIEWER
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
    cut = bool(found) and document_lives.version(text) == found[-1]["version"] and is_cut(text, chars)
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
    findings that block and whether they are all questions for the author, why the review did not finish, or that
    Muxxy reviewed the document as many times as it does unasked and it changed since (`limit`). A review whose fix
    merged and whose document could not be read after says so, with why and what still blocks (`merged`,
    document_fix.unread). Whether Improve the document is offered is the improve stage's (stages.Review.asks). None
    while it asks nothing: the goal is not in its review stage, or its review runs, has not started, or passed."""
    if goal_types.stage_of(goal) != goal_types.REVIEW:
        return None
    found = rows(goal["id"])
    newest = _newest(goal["id"])
    if found and newest is not None and not owed(goal, {"version": newest}, found):
        if review_run.row_of(found, newest) is None:
            return {"blocking": 0, "why": "", "limit": goal_types.round_limit()}
    if why := document_fix.unread(goal["id"], found):
        return {"blocking": len(review_run.open_blocking(DOCUMENT, goal["id"])), "why": why, "merged": True}
    stands = standing(goal["id"], found)
    if stands == BLOCKED:
        blocking = review_run.open_blocking(DOCUMENT, goal["id"])
        return {
            "blocking": len(blocking),
            "why": "",
            "questions": bool(blocking) and all(f.get("asks") for f in blocking),
        }
    if stands == UNFINISHED:
        return {"blocking": 0, "why": str(found[-1]["summary"] or "").strip()}
    return None


def how_left(goal_id: str) -> str:
    """How the goal's document review left the document, for a stage that ends as it did (document_flow.improve):
    UNREVIEWED when no review ran, ACCEPTED while a finding that blocks is open, else REVIEWED."""
    if not reviewed(rows(goal_id)):
        return goal_types.UNREVIEWED
    return goal_types.ACCEPTED if review_run.open_blocking(DOCUMENT, goal_id) else goal_types.REVIEWED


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
    """Reads the goal's document where it lives (document_lives.read), saves that text as its specification, and
    starts a review of that version when it may have one (review_run.start). Returns the review's task, or None.
    asked_by: the person who pressed Review again, whose asking is theirs to pay for and starts the round limit's count
    again.

    Raises:
        review_run.ReviewError: The document could not be read, the task policy names no reviewer, planning may spend
            no more, or the task could not be started.
    """
    try:
        current = await document_lives.read(goal, tracker, asked_by or review_run.PLANNER, events)
    except document_lives.Unreadable as err:
        raise review_run.ReviewError(said.document_unread(err)) from err
    if current is None:
        return None
    item = {**current.spec, "version": current.version, "read_from": current.read_from}
    task = await review_run.start(DOCUMENT, goal, item, tasks, events, asked_by)
    if task is not None:

        def mark() -> None:
            person = asked_by if asked_by and asked_by != review_run.PLANNER else ""
            with db.session(autocommit=True) as conn:
                conn.execute(
                    "UPDATE planner.document_review SET read_from = %s, asked_by = %s WHERE goal_id = %s AND version = %s",
                    (current.read_from, person, goal["id"], item["version"]),
                )

        await asyncio.to_thread(mark)
    return task


def _newest(goal_id: str) -> str | None:
    """The version of the goal's document as saved now, or None when it has none."""
    spec = specs.of(goal_id)
    return document_lives.version(str(spec["text"])) if spec else None


async def turn(
    goal: dict,
    tasks: Any,
    events: Any,
    tracker: Any,
    load: Callable[[str], dict],
    failures: dict[str, str] | None = None,
) -> tuple[dict, str] | None:
    """A reviewing goal's turn in the planner's pass: an ended review is read and its findings told where the
    document lives; with no review of the newest version, one starts. A review that could not start is kept as one
    that failed, with why, so the goal waits on its owner with Review again. Returns the goal as it is now and how its
    review stands (BLOCKED or PASSED) once that review ended, for what follows it (document_flow.review_ended), else
    None. failures: what each goal's review last could not do, so the same failure is logged once."""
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
    return fresh, stands
