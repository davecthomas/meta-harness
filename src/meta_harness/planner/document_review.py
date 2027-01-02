"""A spec goal's document, reviewed before it is planned: the review run's second subject (review_run.py), and the
review stage's work. What follows the review's end, and the routes (Review again, Accept as it is), are
document_flow.py's; what the stage asks, says and shows is stages.Review's.

A gap in a document becomes a gap in every task planned from it. So a spec goal's first stage is review
(goal_types.REVIEW), under the status `reviewing`. Its reviewer is the task policy's pull request reviewers, in
order (review_run.policy_reviewers), the list a plan review falls back to; a document review has no model setting of
its own. The model the goal's owner picked for reviews goes first, as for a plan (review_run.py). Its instructions are
the locked skill `document-review`, put in its prompt.

The document is an item with versions: its version is its text's hash and nothing else (document_lives.version).
Before each review Muxxy reads the document where it lives and saves that text as the goal's specification
(document_lives.read),
and records beside the version where it read it. A version is reviewed once, unless a person asks again of a version
whose review did not finish. Muxxy starts at most the spec type's round limit of reviews unasked
(goal_types.round_limit), counted again from each review a person asks for, which the review after a person's answer
to one of its questions is.

What the planner does for a reviewing goal at each pass (`turn`):

- an ended review is read into its row, and its findings told where the document lives (an epic or issue gets one
  comment);
- with no review of the newest version, one starts, once for that version;
- a review that ended goes to document_flow.review_ended: one with no finding that blocks passes, and the goal stops
  after it or moves on; one with a finding that blocks, or one that did not finish, waits on its owner
  (actions.REVIEW_DOCUMENT), with Review again and Accept as it is, or with the first question it asks and its answers
  (actions.ANSWER_DOCUMENT, document_questions.py). A goal planned with findings left open has them in its plan prompt
  (`plan_block`).

The findings are always on the goal page (`current`), drawn as a plan review's are.
"""

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from meta_harness import code_hosts, outbound, prompts, said
from meta_harness.outbound import findings as plain_lines
from meta_harness.planner import document_fix, document_lives, goal_types, review_run, specs
from meta_harness.planner.tracker import task_text
from meta_harness.tasks import kinds

log = logging.getLogger("meta_harness.planner")

SKILL = "document-review"
# How a document review task's external ref starts: document-review[-asked]:<goal id>:<version> (review_run.ref_of).
# The scheduler admits these runs of a reviewing goal by their kind (kinds.DOCUMENT_REVIEW).
REF = "document-review"
KINDS = ("quality", "coherence", "completeness", "risk")
# Who answered a question of the document's review, as its finding keeps it (document_questions.py).
PERSON, MUXXY = "person", "muxxy"
# The line of a finding that says what would settle it: new text ("Fix"), or the author's choice ("Question").
_ENDS = re.compile(r"\n?\s*(Fix(?:\s*\([^)]*\))?|Question)\s*:\s*", re.IGNORECASE)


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
    """The goal's document reviews, oldest first, with where Muxxy read each version and who asked (review_run.rows).
    Every review of the document is one run of reviews (Document.this_run)."""
    return review_run.rows(DOCUMENT, goal_id)


def unasked_since_asked(found: list[dict]) -> int:
    """How many reviews Muxxy started by itself since the last one a person asked for: what the round limit
    counts."""
    count = 0
    for row in found:
        count = 0 if row.get("asked_by") else count + 1
    return count


def answered_by(goal_id: str, found: list[dict]) -> str:
    """The person the document's next review is for: who answered a question since its newest review, or whose answer
    that review's merged fix wrote into the document. "" when it follows no person's answer."""
    if not found:
        return ""
    newest = int(found[-1]["round"])
    fix = document_fix.of_round(goal_id, newest)
    applied = set(fix.finding_ids) if fix is not None and fix.state == document_fix.LANDED else set()
    for finding in review_run.findings_of(found):
        given = finding["answer"] if review_run.answer_of(finding) else {}
        if given.get("by") == PERSON and (given["round"] == newest or review_run.ids_of(finding) & applied):
            return str(given["who"])
    return ""


def owed(goal: dict, item: dict, found: list[dict]) -> bool:
    """Whether the planner starts a review of the document's version by itself: the goal is reviewing, the version
    has no review yet, and either Muxxy has started fewer than the round limit since a person last asked, or the review
    follows a person's answer to one of its questions (answered_by), which counts as theirs."""
    return (
        goal.get("status") == goal_types.REVIEWING
        and review_run.row_of(found, item["version"]) is None
        and (unasked_since_asked(found) < goal_types.round_limit() or bool(answered_by(goal["id"], found)))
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
        **review_run.goal_fields(goal),
        name=str(item.get("name") or ""),
        where=_where(item),
        cut=" " + prompts.render("review-document-cut", chars=f"{chars:,}").text if cut else "",
        document=numbered[:chars] + (" [cut]" if cut else ""),
        earlier=prompts.render("review-document-earlier", findings=findings) if earlier else "",
    ).text


class Document:
    """A goal's document as a review run's subject (review_run.Subject): an item is one version of its text, as
    saved, with where Muxxy read it (`read_from`). `owed` calls this module's function at call time, so a test that
    replaces it replaces it for the review run too."""

    noun = "document"
    skill = SKILL
    table = "document_review"
    # A version reviewed again is the newest review: its row takes the run's next round.
    order: tuple[str, ...] = ("round", "created_at")
    ref = REF
    kind = kinds.DOCUMENT_REVIEW
    no_reviewer = said.NO_DOCUMENT_REVIEWER
    restarts = "Review again on the goal's page"

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        # Every review of the document is one run: its findings keep their ids, and each later review is told the
        # earlier ones. The round limit counts from a person's asking (unasked_since_asked).
        return found

    def may_review(self, goal: dict, item: dict, asked_by: str | None, row: dict | None) -> bool:
        """A document with text is reviewed while its goal is reviewing. A person's Review again reviews a version
        whose review finished, as the next round."""
        return bool(str(item.get("text") or "").strip()) and goal.get("status") == goal_types.REVIEWING

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any] | None) -> bool:
        return owed(goal, item, found)

    def reviewers(self, goal: dict, config: dict[str, Any]) -> list[str]:
        """The task policy's pull request reviewers, in order: a document review has no model setting of its own."""
        return review_run.policy_reviewers()

    def reads(self, goal: dict) -> Any:
        """How much of the document the prompt holds (shown_chars)."""
        return shown_chars()

    def prompt(self, goal: dict, item: dict, read: Any, earlier: list[dict[str, Any]], skill: str) -> str:
        return prompt(goal, item, earlier, skill, chars=int(read))

    def parse(self, review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
        """A review's findings as the document keeps them, each with an id that stays its own: d<round>-<n>.

        The reviewer records with `submit_review` (the skill's "Recording the review"): `path` is the document's
        path or the section a finding is about, `line` its first line, and `body` the kind in square brackets, what
        is wrong, and a line that starts "Fix" with new text or "Question" with the author's choice."""

        def more(label: str, raw: dict[str, Any]) -> dict[str, Any]:
            line = raw.get("line")
            # A question waits on the author's choice, among the answers it may offer; a fix is new text for the lines
            # it names.
            return {"asks": label.lower().startswith("question"), "line": line if isinstance(line, int) else None}

        return review_run.parse_findings(review, round_no, "d", KINDS, _ENDS, more)

    def passages(self, goal_id: str, version: Any, findings: list[dict[str, Any]]) -> list[str]:
        """The passage each finding is about (passage_of), while the saved text is the version reviewed."""
        spec = specs.of(goal_id)
        text = str(spec["text"]) if spec else ""
        same = bool(text) and document_lives.version(text) == version
        return [passage_of(text, f["line"]) if same and f.get("line") else "" for f in findings]

    def extra(self, item: dict, person: str) -> dict[str, Any]:
        """Where Muxxy read the version, and who asked for its review: the round limit counts from a person's
        asking (unasked_since_asked)."""
        return {"read_from": str(item.get("read_from") or ""), "asked_by": person}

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
    return [f for f in review_run.findings_of(found) if f["status"] == review_run.OPEN]


def reviewed(found: list[dict]) -> bool:
    """Whether a review of the goal's document ran: one read a version through, whatever it found."""
    return any(r["state"] not in (*review_run.NOT_READ, "running") for r in found)


PASSAGE_LINES = 8
PASSAGE_CHARS = 800
_COMMIT = re.compile(r" at commit ([0-9a-f]{7,40})$")


def passage_of(text: str, line: int) -> str:
    """The passage a finding at `line` is about: from that line to the end of its paragraph, at most PASSAGE_LINES
    lines and PASSAGE_CHARS characters, as the reviewer read the numbered text (_numbered). It starts at `line`, so
    how many lines it holds says where it ends."""
    lines = task_text(text).splitlines()
    if not 1 <= line <= len(lines):
        return ""
    kept: list[str] = []
    for raw in lines[line - 1 : line - 1 + PASSAGE_LINES]:
        if kept and not raw.strip():
            break
        kept.append(raw)
    return "\n".join(kept)[:PASSAGE_CHARS].rstrip()


def link_to(spec: dict | None, read_from: str, line: int | None, passage: str = "") -> str:
    """Where a file's reviewed commit shows the lines a finding is about: the file at the commit Muxxy read, from
    that line to the end of its passage, when it has one (code_hosts.file_url). Empty for a document that is not a
    file in a repo, or one read with no commit."""
    commit = _COMMIT.search(read_from or "")
    if not spec or spec.get("source") != specs.FILE or not commit or not spec.get("repo") or not spec.get("path"):
        return ""
    last = line + passage.count("\n") if line and passage else None
    return code_hosts.file_url(str(spec["repo"]), commit.group(1), str(spec["path"]), line, last)


def _with_passage(finding: dict, found: list[dict], spec: dict | None, text: str) -> dict:
    """A finding with the passage it is about and, for a file, a link to it at the reviewed commit. The passage comes
    from the saved text, so only a finding of the version that text is gets one: the text of an earlier version is
    not kept. One a later review raised again is about the version that review read (review_run.once)."""
    row = (
        review_run.row_of(found, finding["version"])
        if finding.get("version")
        else next((r for r in found if any(f["id"] == finding["id"] for f in r["findings"])), None)
    )
    if row is None:
        return finding
    line = finding.get("line")
    line = line if isinstance(line, int) and line > 0 else None
    same = bool(text) and row["version"] == document_lives.version(text)
    passage = passage_of(text, line) if same and line else ""
    return {**finding, "passage": passage, "url": link_to(spec, str(row["read_from"] or ""), line, passage)}


def _with_answer(finding: dict) -> dict:
    """A finding with the answer its question was given and who gave it, in words (`answered`). Muxxy's own, the best
    one, comes with why the review recommends it."""
    said_as = review_run.answer_of(finding)
    if not said_as:
        return finding
    given = finding["answer"]
    by_muxxy = given["by"] == MUXXY
    if by_muxxy and given["option"] == finding.get("recommended") and finding.get("recommended_why"):
        said_as = f"{said_as} {finding['recommended_why']}"
    return {**finding, "answered": said.answered(by_muxxy, said_as)}


def current(goal_id: str) -> dict | None:
    """The document's review as its page shows it (review_run.current), with the answer each question was given
    (_with_answer), where its newest review stands (review_run.standing), where Muxxy read the text, and how many
    characters of it the review read when that was not all of it (shown_chars, else None). None when there is none."""
    review = review_run.current(DOCUMENT, goal_id)
    if review is None:
        return None
    found = rows(goal_id)
    spec, chars = specs.of(goal_id), shown_chars()
    text = str(spec["text"]) if spec else ""
    cut = bool(found) and document_lives.version(text) == found[-1]["version"] and is_cut(text, chars)
    review["findings"] = [_with_answer(_with_passage(f, found, spec, text)) for f in review["findings"]]
    return {
        **review,
        "standing": review_run.standing(found),
        "read_from": found[-1]["read_from"] if found else "",
        "shown_chars": chars if cut else None,
    }


def asks(goal: dict) -> dict | None:
    """What the goal's document review asks its owner, for the list of needs (actions.REVIEW_DOCUMENT): the open
    findings that block and whether they are all questions no one has answered, why the review did not finish, or that
    Muxxy reviewed the document as many times as it does unasked and it changed since (`limit`). A question that
    blocks is asked all the same past that limit: only its author can answer it, and no more reviews would. A review
    whose fix merged and whose document could not be read after says so, with why and what still blocks (`merged`,
    document_fix.unread). Which question is asked, with its answers, and whether Improve the document is offered are
    the stage's (stages.Review.asks). None while it asks nothing: the goal is not in its review stage, or its review
    runs, has not started, or passed, or a person answered and the changed document's review starts (answered_by)."""
    if goal_types.stage_of(goal) != goal_types.REVIEW:
        return None
    found = rows(goal["id"])
    newest = _newest(goal["id"])
    blocking = still_blocking(found)
    asked = review_run.asked(blocking)
    if found and changed_since(goal["id"], found):
        if answered_by(goal["id"], found):
            return None
        if not asked and not owed(goal, {"version": newest}, found):
            return {"blocking": len(blocking), "why": "", "limit": goal_types.round_limit()}
    if why := document_fix.unread(goal["id"], found):
        return {"blocking": len(blocking), "why": why, "merged": True}
    stands = review_run.standing(found)
    if stands == review_run.BLOCKED:
        return {
            "blocking": len(blocking),
            "why": "",
            "questions": bool(blocking) and len(asked) == len(blocking),
        }
    if stands == review_run.UNFINISHED:
        return {"blocking": 0, "why": str(found[-1]["summary"] or "").strip()}
    return None


def still_blocking(found: list[dict]) -> list[dict]:
    """The findings that block and are still open across the document's reviews (its rows, `rows`): what its need
    counts, what Accept leaves open and what decides how its stage ended."""
    return review_run.blocking(review_run.findings_of(found))


def how_left(goal_id: str) -> str:
    """How the goal's document review left the document, for a stage that ends as it did (document_flow.improve):
    UNREVIEWED when no review ran, ACCEPTED while a finding that blocks is open, else REVIEWED."""
    found = rows(goal_id)
    if not reviewed(found):
        return goal_types.UNREVIEWED
    return goal_types.ACCEPTED if still_blocking(found) else goal_types.REVIEWED


def _change_for_plan(finding: dict) -> str:
    """What would settle a finding, for the plan: its fix or its question, with the answer it was given, if any."""
    answer = _with_answer(finding).get("answered") or ""
    return " ".join(part for part in (str(finding.get("change") or ""), answer) if part)


def plan_block(goal_id: str) -> prompts.Prompt | None:
    """What the plan of a goal whose document was reviewed is told of the findings still open
    (config/prompts/plan-goal-review-findings.txt), or None when none is open. A question its owner answered, whose fix
    did not land, comes with the answer."""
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
                change=_change_for_plan(f),
            )
            for f in found
        ],
    )
    return prompts.render("plan-goal-review-findings", findings=listed)


def in_words(goal_id: str, gaps: list[str], choices: dict[str, list[str]]) -> tuple[list[str], dict[str, list[str]]]:
    """The plan's gaps, and each gap's answers kept under its new text, with each open finding's id the planner left
    in one replaced by the finding in one line (plain_lines.brief): a reader of the plan never sees the review's ids."""
    found = open_findings(rows(goal_id))
    if not found or not any(f.get("id") for f in found):
        return gaps, choices
    said_as = {str(f["id"]): plain_lines.brief(f, str(f.get("says") or "").strip()) for f in found if f.get("id")}
    says = {name: words for name, words in said_as.items() if words}
    if not says:
        return gaps, choices
    ids = re.compile(
        r"(?<![\w-])(" + "|".join(re.escape(i) for i in sorted(says, key=len, reverse=True)) + r")(?![\w-])"
    )

    def worded(gap: str) -> str:
        return ids.sub(lambda m: says[m.group(1)], gap)

    return [worded(g) for g in gaps], {worded(g): answers for g, answers in choices.items()}


def findings_text(collected: dict) -> str:
    """The review's findings in one text, as an epic or issue gets them: the reviewer's summary, then each finding with
    its plain lines first and what the reviewer wrote after them (plain_lines.drawn). A tracker draws no folded
    section, so More detail is a line of its own."""
    lines = [str(collected.get("summary") or "").strip()]
    for f in collected.get("findings") or []:
        evidence = review_run.evidence(f)
        where = f" ({', '.join(f['tasks'])}{', line ' + str(f['line']) if f.get('line') else ''})" if f["tasks"] else ""
        mark = "Blocks" if f["severity"] == review_run.BLOCKING else "Suggestion"
        text = plain_lines.drawn(plain_lines.of(f, evidence), evidence, asks=bool(f.get("asks")), folds=False)
        lines.append(outbound.listed(f"{f['id']}, {mark}{where}", text))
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
    return await review_run.start(DOCUMENT, goal, item, tasks, events, asked_by)


def _newest(goal_id: str) -> str | None:
    """The version of the goal's document as saved now, or None when it has none."""
    spec = specs.of(goal_id)
    return document_lives.version(str(spec["text"])) if spec else None


def changed_since(goal_id: str, found: list[dict]) -> bool:
    """Whether the goal's document changed since its reviews (found): the version saved now has none."""
    newest = _newest(goal_id)
    return newest is not None and review_run.row_of(found, newest) is None


async def turn(
    goal: dict,
    tasks: Any,
    events: Any,
    tracker: Any,
    load: Callable[[str], dict],
    failures: dict[str, str] | None = None,
) -> tuple[dict, str] | None:
    """A reviewing goal's turn in the planner's pass: an ended review is read and its findings told where the
    document lives; with no review of the newest version, one starts, for the person whose answer it follows, if any
    (answered_by). A review that could not start is kept as one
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
    stands = review_run.standing(found, newest)
    if stands == review_run.NONE and newest is not None:
        item = {"version": newest}
        if not owed(fresh, item, found):
            return None
        try:
            person = await asyncio.to_thread(answered_by, goal["id"], found)
            await start(fresh, tasks, events, tracker, person or None)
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
    if stands not in (review_run.BLOCKED, review_run.PASSED):
        return None
    return fresh, stands
