"""What a reviewer found, said in three plain lines first, with its evidence whole under "More detail".

A person who reads a review reads what the work is for, the problem, and the fix or the choice
(config/skills/plain-finding). The reviewer writes the lines beside its evidence, and a question's answers with them.
This module holds what every place that keeps or posts a finding does with them, whichever review found it:

    Lines    the three lines, and whether they passed the check
    options  a question's answers, which one the reviewer recommends, and why
    broken   the check, with no model: which rules of plain words the lines break, by name
    worded   the one rule. Lines that pass are kept. Missing or failing ones are written once from the evidence, by a
             skill chain, and checked again. Lines that fail twice stay as they are, marked, with one warning. The same
             call writes the answers of a question whose reviewer offered none. The writer never read the subject, so
             it recommends none of them
    drawn    a finding as the text of a post: the lines, then its evidence folded away

The writer is the writing pass's for findings: it uses that pass's model, limit and switch (run_service/writing.py),
and its cost is counted there. It takes the place of the pass over a finding's text, which now goes out as it was
written (outbound.AS_WRITTEN).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from meta_harness import outbound, prompts, said, skill_chain
from meta_harness.outbound import rules as writing_rules
from meta_harness.run_service import writing
from meta_harness.work import Work

log = logging.getLogger(__name__)

# The lines, in the order a person reads them, by the names the review tool gives them
# (images/harness-pi/extension/owned-tools.ts).
FIELDS = ("purpose", "problem", "fix")
# Whether a finding's lines passed the check, as it is stored and served beside them.
PASSED = "plain_ok"
# The skills that write the lines: what each one holds, then plain words.
CHAIN = ("plain-finding", "speak-simply")
# A question's answers, the place of the one the reviewer recommends, and why, by the names the review tool gives them.
CHOICES = ("options", "recommended", "recommended_why")
# How many answers a question may offer, as the review tool takes them: one alone is no choice.
FEWEST_OPTIONS, MOST_OPTIONS = 2, 4
# What the writer fills in. Every field is required, and null says there are no answers: a model that writes in the
# schema's order can skip an optional field and never return to it. An answer has no place for a recommendation.
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{line: {"type": "string"} for line in FIELDS},
        "options": {
            "type": ["array", "null"],
            "description": f"{FEWEST_OPTIONS} to {MOST_OPTIONS} answers when you are asked for them, else null.",
            "items": {
                "type": "object",
                "properties": {part: {"type": "string"} for part in ("answer", "changes")},
                "required": ["answer", "changes"],
                "additionalProperties": False,
            },
        },
    },
    "required": [*FIELDS, "options"],
    "additionalProperties": False,
}

# The rules the check holds the lines to, by the names a warning and a record give them.
MISSING, LONG, CODE_SPAN, CODE_NAME = "missing line", "long sentence", "code span", "code name"
PATH, LINE_NUMBER, FINDING_ID = "path", "line number", "finding id"
# The rule for the answers the writer gives: enough to choose between, each with words.
COUNT = f"{FEWEST_OPTIONS} to {MOST_OPTIONS} answers"
# What a warning names in their place when the writer gave none.
NO_ANSWER = "no answer from the writer"
MOST_WORDS = 25

_LINE_NUMBER = re.compile(r"\blines?\s+\d+|\bL\d+\b", re.IGNORECASE)
# A finding's id: a planner review's (d1-2), or a pull request review's (2.3), which is also how a number is written.
# So that one counts only where the words round it make it a name: at a sentence's start, in brackets, or after a word
# that names one, with no thing it counts after it.
_AFTER_AN_ID = r"(?=[\s]*(?:$|[.,;:!?)\]]|(?:is|was|did|does|has|still|again|and|or)\b))"
_FINDING_ID = re.compile(
    r"\b[a-z]\d+-\d+\b|(?:^|[.!?]\s+|[(\[]|\b(?:findings?|see|from|for|fixes)\s+)\d{1,2}\.\d{1,2}" + _AFTER_AN_ID,
    re.IGNORECASE,
)
# Quote marks after a sentence's stop, which hide the stop from the one place that splits sentences.
_CLOSING_QUOTE = re.compile(r"(?<=[.?!…])[\"”’)]+(?=\s)")
# A name with a capital inside it and nothing else that marks code: a product's (GitHub, PayPal) as often as a class's.
_LIKE_A_PRODUCT = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:\.js)?")


@dataclass(frozen=True)
class Lines:
    """A finding's three plain lines, each empty when nobody wrote it. passed: they broke no rule (`broken`). False
    when it holds no line."""

    purpose: str = ""
    problem: str = ""
    fix: str = ""
    passed: bool = False

    def __bool__(self) -> bool:
        return any(self.each())

    def each(self) -> tuple[str, str, str]:
        """The lines in the order a person reads them."""
        return self.purpose, self.problem, self.fix

    def fields(self) -> dict[str, Any]:
        """The lines as a finding is stored and served: each one it holds, and whether they passed."""
        found: dict[str, Any] = {name: line for name, line in zip(FIELDS, self.each(), strict=True) if line}
        return {**found, PASSED: self.passed}


def of(finding: Mapping[str, Any], evidence: str) -> Lines:
    """The lines a finding holds, checked: the review tool's finding, a stored one, or an event that recorded them.
    evidence: the finding's own text, which says which names in it are code."""
    purpose, problem, fix = (str(finding.get(name) or "").strip() for name in FIELDS)
    lines = Lines(purpose, problem, fix)
    return replace(lines, passed=not broken(lines, evidence))


def options(finding: Mapping[str, Any], evidence: str) -> dict[str, Any]:
    """The answers a question offers, as `options` with, in `recommended`, the place from 1 of the one that keeps the
    most of what the work promises, and in `recommended_why` the reason; empty when it offers no choice. An answer with
    no words is left out, and so is a best one that is not among the rest. A reason goes only with a best one, and only
    in plain words, as a line does (_breaks). One that breaks a rule is left out, and its answer stays recommended.
    evidence: the finding's own text, which says which names in the reason are code."""
    given = [
        (place, {"answer": answer, "changes": str(one.get("changes") or "").strip(), "keeps": one.get("keeps") is True})
        for place, one in enumerate(finding.get("options") or [], start=1)
        if isinstance(one, dict) and (answer := str(one.get("answer") or "").strip())
    ][:MOST_OPTIONS]
    if len(given) < FEWEST_OPTIONS:
        return {}
    found: dict[str, Any] = {"options": [one for _, one in given]}
    best = next((at for at, (place, _) in enumerate(given, start=1) if place == finding.get("recommended")), None)
    if best is None:
        return found
    why = " ".join(str(finding.get("recommended_why") or "").split())
    return {**found, "recommended": best, **({"recommended_why": why} if why and not _breaks([why], evidence) else {})}


def _names_code(line: str, evidence: str) -> bool:
    """Whether a line holds a name of code. A name that could be a product's is code only when the evidence marks it
    as code."""
    marked = " ".join([*writing.CODE_SPAN.findall(evidence), *(m.group(0) for m in writing.FENCE.finditer(evidence))])
    found = [
        name
        for name in writing.named_in_code(line)
        if not _LIKE_A_PRODUCT.fullmatch(name) or re.search(rf"\b{re.escape(name)}\b", marked)
    ]
    return bool(found or said.leaks(line))


def broken(lines: Lines, evidence: str) -> list[str]:
    """The names of the rules the lines break, never their text; empty when they pass."""
    given = [line for line in lines.each() if line]
    return [*([MISSING] if len(given) < len(FIELDS) else []), *_breaks(given, evidence)]


def _breaks(given: Sequence[str], evidence: str) -> list[str]:
    """The names of the rules for plain words that these texts break: a finding's lines, an answer or a reason."""
    whole = [_CLOSING_QUOTE.sub("", line) for line in given]
    # A path, and what stands in a code span, is one broken rule, so its names are not counted as another.
    bare = [writing.PATH.sub(" ", writing.CODE_SPAN.sub(" ", line)) for line in given]
    checks = {
        LONG: any(len(one.split()) > MOST_WORDS for line in whole for one in said.sentences(line)),
        CODE_SPAN: any(writing.CODE_SPAN.search(line) for line in given),
        CODE_NAME: any(_names_code(line, evidence) for line in bare),
        PATH: any(writing.paths(writing.CODE_SPAN.sub(" ", line)) for line in given),
        LINE_NUMBER: any(_LINE_NUMBER.search(line) for line in given),
        FINDING_ID: any(_FINDING_ID.search(line) for line in given),
    }
    return [rule for rule, breaks in checks.items() if breaks]


def brief(finding: Mapping[str, Any], evidence: str) -> str:
    """A finding in one line, for a place with no room for a card: its problem line when its lines passed, else its
    evidence. finding: as it is stored or served."""
    return str(finding.get("problem") or evidence) if finding.get(PASSED) else evidence


@dataclass(frozen=True)
class Finding:
    """One finding a review raised. recorded: it as the reviewer sent it, with the lines and the answers it wrote, if
    any. evidence: its text. passage: the part of the document or the change it is about, when the caller has it. asks:
    it is a question that waits for its author's answer, so one with no answers to pick gets them written."""

    recorded: Mapping[str, Any]
    evidence: str
    passage: str = ""
    asks: bool = False


@dataclass(frozen=True)
class Worded:
    """A finding's lines, as every place shows them. by_writer: the writer wrote them, in place of the reviewer's.
    outcome: what the writer did, for the review's `writing_checked` record (writing.record), or None when it was not
    asked. answers: the answers the writer gave a question that had none, as `options` gives them, none recommended."""

    lines: Lines
    by_writer: bool = False
    outcome: writing.Outcome | None = None
    # The rules these lines break, when the writer was asked and they still do.
    broken: tuple[str, ...] = ()
    answers: Mapping[str, Any] = field(default_factory=dict)
    # The rules the answers the writer gave break, so none of them is kept.
    answers_broken: tuple[str, ...] = ()

    def fields(self) -> dict[str, Any]:
        """What a finding is stored and served with: its lines, and the answers the writer gave it."""
        return {**self.lines.fields(), **self.answers}


@dataclass(frozen=True)
class _Lacks:
    """What one finding lacks. lines: those it has, checked. rules: those they break. answers: whether it is a
    question that offers its author none to pick."""

    finding: Finding
    lines: Lines
    rules: tuple[str, ...]
    answers: bool

    def __bool__(self) -> bool:
        """Whether the writer has anything to write, and evidence to write it from."""
        return bool(self.rules or self.answers) and bool(self.finding.evidence.strip())


def _lacks(finding: Finding) -> _Lacks:
    lines = of(finding.recorded, finding.evidence)
    answers = finding.asks and not options(finding.recorded, finding.evidence)
    return _Lacks(finding, lines, tuple(broken(lines, finding.evidence)), answers)


def _answers(given: Any, evidence: str) -> tuple[dict[str, Any], list[str]]:
    """The answers the writer gave, as `options` gives them, and the names of the rules they break. One that breaks a
    rule drops them all: a question that shows some of its answers steers its author. Neither for a writer that gave
    none, since it found no short list that settles the question."""
    if not given:
        return {}, []
    kept = options({"options": given}, evidence)
    found = kept.get("options") or []
    rules = [
        *([COUNT] if len(found) != len(given) else []),
        *([MISSING] if any(not one["changes"] for one in found) else []),
        *_breaks([text for one in found for text in (one["answer"], one["changes"]) if text], evidence),
    ]
    return ({} if rules else kept), rules


def _told(lacks: _Lacks, subject: str) -> prompts.Prompt:
    """What the writer is told to write: the three lines, and the answers when the finding lacks them."""
    lines = prompts.render("finding-lines", subject=subject)
    return prompts.joined("\n\n", [lines, prompts.render("finding-lines-answers")]) if lacks.answers else lines


async def _written(lacks: _Lacks, subject: str, work: Work) -> tuple[Lines, list[dict[str, str]], str]:
    """One model call that writes the three lines from a finding's evidence, and its answers when they are asked for.
    Returns the lines, checked, the answers as the writer gave them, and what the call cost. Raises what the call
    raises (ai.ask)."""
    finding, before = lacks.finding, lacks.lines
    config = writing.settings()
    # The words a model is sent and what it answers are checked for credentials, as every text the pass cleans is.
    more = [
        *(
            [prompts.render("finding-lines-passage", passage=outbound.as_written(finding.passage))]
            if finding.passage
            else []
        ),
        *(
            [
                prompts.render(
                    "finding-lines-before",
                    broken=", ".join(lacks.rules),
                    lines=outbound.as_written("\n".join(line for line in before.each() if line)),
                )
            ]
            if before and lacks.rules
            else []
        ),
    ]
    answer = await skill_chain.ask(
        work,
        "clean_up",
        f"{config['engine']}:{config['model']}",
        writing_rules.after(_told(lacks, subject)),
        prompts.render(
            "finding-lines-input",
            evidence=outbound.as_written(said.capped(finding.evidence, writing.MAX_REWRITE_CHARS)),
            more=prompts.joined("\n", more),
        ),
        SCHEMA,
        chain=CHAIN,
        max_tokens=int(config["max_response_tokens"]),
        timeout=writing.REWRITE_SECONDS,
        purpose=writing.SPEND,
    )
    where = outbound.Context(outbound.OWN, outbound.COMMENT, outbound.AS_WRITTEN)

    async def text(given: Mapping[str, Any], name: str) -> str:
        return str(await outbound.prepare(" ".join(str(given.get(name) or "").split()), where))

    lines = {name: await text(answer.data, name) for name in FIELDS}
    # Only an answer's words are read. Nothing else the writer says of one, such as that it is the best, is.
    answers = [
        {part: await text(one, part) for part in ("answer", "changes")}
        for one in (answer.data.get("options") or [] if lacks.answers else [])
    ]
    return of(lines, finding.evidence), answers, answer.usd


async def _asked(lacks: _Lacks, spent: bool, subject: str, work: Work, until: float) -> Worded:
    """The writer's step of the rule (`worded`), for a finding that lacks lines that pass, or a question's answers.
    spent: whether the day's limit is. until: the event loop's time by which the writer must have answered."""
    lines, rules, config = lacks.lines, lacks.rules, writing.settings()
    outcome = writing.Outcome(
        text="\n".join(line for line in lines.each() if line),
        findings=len(rules),
        categories=dict.fromkeys(rules, 1),
        skill=CHAIN[0],
        model=f"{config['engine']}:{config['model']}",
    )
    if spent:
        outcome.reason = "the daily limit for rewrites is spent, so the plain lines were not written"
        return Worded(lines, outcome=outcome)
    try:
        async with asyncio.timeout_at(until):
            written, given, outcome.usd_cost = await _written(lacks, subject, work)
    except Exception as err:  # noqa: BLE001 - a review is kept and posted whatever its lines cost
        # A failure's own words can repeat what the writer was sent, so only its kind is kept, in the log.
        log.info("a finding's plain lines were not written: %s", type(err).__name__)
        outcome.reason = "the model did not write the plain lines, so the finding opens with its evidence"
        # Told once: of the lines when the finding needed them, else of the answers.
        silent = (NO_ANSWER,)
        return Worded(lines, outcome=outcome, broken=silent if rules else (), answers_broken=() if rules else silent)
    outcome.rewritten = True
    answers, faults = _answers(given, lacks.finding.evidence)
    return replace(_better(lacks, written, outcome), answers=answers, answers_broken=tuple(faults))


def _better(lacks: _Lacks, written: Lines, outcome: writing.Outcome) -> Worded:
    """The lines a finding keeps once the writer gave these: the reviewer's own when they passed. outcome: what the
    writer did, which this completes."""
    lines, rules = lacks.lines, lacks.rules
    if not rules:
        return Worded(lines, outcome=outcome)
    left = broken(written, lacks.finding.evidence)
    outcome.findings_after = len(left)
    if left:
        outcome.reason = f"the plain lines still break these rules: {', '.join(left)}"
    if left and lines:
        # The reviewer read the subject and the writer did not, so between two that fail, the reviewer's stay.
        return Worded(lines, outcome=outcome, broken=rules)
    if not written:
        return Worded(lines, outcome=outcome, broken=(NO_ANSWER,))
    outcome.before, outcome.text, outcome.kept = outcome.text, "\n".join(line for line in written.each() if line), True
    return Worded(written, by_writer=True, outcome=outcome, broken=tuple(left))


async def worded(findings: Sequence[Finding], subject: str, review: str, work: Work) -> list[Worded]:
    """The plain lines of the findings a review raised, in order: the one rule every review follows. The reviewer's
    lines are kept when they pass the check. When they are missing or fail, the writer is asked once and its lines are
    checked. Lines that fail again are kept as they are, marked not passed, and one warning names the rules they break.
    A question that waits for an answer (Finding.asks) and offers none to pick gets them from the same call. Answers
    that break a rule are all left out, with a warning of their own, and the author types one.
    A finding with no evidence gets no lines and asks for none, and none is asked for while the writing pass is off.
    Never raises, and takes no longer than that pass may (writing.PASS_SECONDS).

    subject: what was reviewed, as the writer is told it: a document, a plan or a change. review: which review it was,
    as the warning names it, with the goal's or the task's id. work: who the review is for and who pays."""
    lacking = [_lacks(finding) for finding in findings]
    if not any(lacking) or not await asyncio.to_thread(writing.enabled):
        return [Worded(each.lines) for each in lacking]
    until = asyncio.get_running_loop().time() + writing.PASS_SECONDS

    async def one(lacks: _Lacks) -> Worded:
        return await _asked(lacks, spent, subject, work, until) if lacks else Worded(lacks.lines)

    with work.run():
        spent = await asyncio.to_thread(writing.limit_spent)
        found = await asyncio.gather(*(one(each) for each in lacking))
    failed = [each for each in found if each.broken]
    if failed:
        # Only the rules' names: a finding's words, and an error that may repeat them, stay out of the log.
        log.warning(
            "The plain lines of %d of %d findings in %s break these rules after one rewrite: %s. Read those findings "
            "under More detail. If this repeats, make config/skills/plain-finding say the rule more clearly",
            len(failed),
            len(findings),
            review,
            ", ".join(dict.fromkeys(rule for each in failed for rule in each.broken)),
            extra={"problem": "work"},
        )
    if unanswered := [each for each in found if each.answers_broken]:
        log.warning(
            "The answers written for %d of %d findings in %s were left out: %s. The author types an answer to each. "
            "If this repeats, make config/skills/plain-finding say the rule more clearly",
            len(unanswered),
            len(findings),
            review,
            ", ".join(dict.fromkeys(rule for each in unanswered for rule in each.answers_broken)),
            extra={"problem": "work"},
        )
    return list(found)


def check_settings() -> None:
    """Raises RuntimeError when a skill that writes the lines is not shipped and locked."""
    skill_chain.check(CHAIN)


# What each line is called where a person reads a finding. A question has a choice in place of a fix.
PURPOSE, PROBLEM, FIX, CHOICE = "What it is for", "The problem", "Suggested fix", "Your choice"
MORE = "More detail"


def drawn(lines: Lines, evidence: str, *, purpose: str = PURPOSE, asks: bool = False, folds: bool = True) -> str:
    """A finding as the Markdown of a post: its lines, then its evidence whole under More detail. The section starts
    open when the lines did not pass, so nothing a reader needs is hidden. A finding with no lines is its evidence.
    purpose: what the first line is called. asks: it is a question. folds: whether the place draws a <details> section,
    as GitHub does and Jira does not."""
    if not lines:
        return evidence
    called = (purpose, PROBLEM, CHOICE if asks else FIX)
    said_first = "\n".join(f"**{name}:** {line}" for name, line in zip(called, lines.each(), strict=True) if line)
    if not evidence.strip():
        return said_first
    if not folds:
        return f"{said_first}\n\n**{MORE}:** {evidence}"
    opened = "<details>" if lines.passed else "<details open>"
    return f"{said_first}\n\n{opened}<summary>{MORE}</summary>\n\n{writing.closed(evidence)}\n\n</details>"
