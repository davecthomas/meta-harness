"""What a reviewer found, said in three plain lines first, with its evidence whole under "More detail".

A person who reads a review reads what the work is for, the problem, and the fix or the choice
(config/skills/plain-finding). The reviewer writes the lines beside its evidence. This module holds what every place
that keeps or posts a finding does with them, whichever review found it:

    Lines    the three lines, and whether they passed the check
    broken   the check, with no model: which rules of plain words the lines break, by name
    worded   the one rule. Lines that pass are kept. Missing or failing ones are written once from the evidence, by a
             skill chain, and checked again. Lines that fail twice stay as they are, marked, with one warning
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
from dataclasses import dataclass, replace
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
SCHEMA = {
    "type": "object",
    "properties": {field: {"type": "string"} for field in FIELDS},
    "required": list(FIELDS),
    "additionalProperties": False,
}

# How many answers a question may offer, as the review tool takes them: one alone is no choice.
FEWEST_OPTIONS, MOST_OPTIONS = 2, 4

# The rules the check holds the lines to, by the names a warning and a record give them.
MISSING, LONG, CODE_SPAN, CODE_NAME = "missing line", "long sentence", "code span", "code name"
PATH, LINE_NUMBER, FINDING_ID = "path", "line number", "finding id"
# What a warning names in their place when the writer gave no lines.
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
        found = {field: line for field, line in zip(FIELDS, self.each(), strict=True) if line}
        return {**found, PASSED: self.passed}


def of(finding: Mapping[str, Any], evidence: str) -> Lines:
    """The lines a finding holds, checked: the review tool's finding, a stored one, or an event that recorded them.
    evidence: the finding's own text, which says which names in it are code."""
    purpose, problem, fix = (str(finding.get(field) or "").strip() for field in FIELDS)
    lines = Lines(purpose, problem, fix)
    return replace(lines, passed=not broken(lines, evidence))


def options(finding: Mapping[str, Any]) -> dict[str, Any]:
    """The answers a question offers, as `options` with, in `recommended`, the place from 1 of the one that keeps the
    most of what the work promises; empty when it offers no choice. An answer with no words is left out, and so is a
    best one that is not among the rest."""
    given = [
        (place, {"answer": answer, "changes": str(one.get("changes") or "").strip(), "keeps": one.get("keeps") is True})
        for place, one in enumerate(finding.get("options") or [], start=1)
        if isinstance(one, dict) and (answer := str(one.get("answer") or "").strip())
    ][:MOST_OPTIONS]
    if len(given) < FEWEST_OPTIONS:
        return {}
    best = next((at for at, (place, _) in enumerate(given, start=1) if place == finding.get("recommended")), None)
    return {"options": [one for _, one in given], **({"recommended": best} if best else {})}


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
    whole = [_CLOSING_QUOTE.sub("", line) for line in given]
    # A path, and what stands in a code span, is one broken rule, so its names are not counted as another.
    bare = [writing.PATH.sub(" ", writing.CODE_SPAN.sub(" ", line)) for line in given]
    checks = {
        MISSING: len(given) < len(FIELDS),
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
    """One finding of a new review. recorded: it as the reviewer sent it, with the lines it wrote, if any. evidence:
    its text. passage: the part of the document or the change it is about, when the caller has it."""

    recorded: Mapping[str, Any]
    evidence: str
    passage: str = ""


@dataclass(frozen=True)
class Worded:
    """A finding's lines, as every place shows them. by_writer: the writer wrote them, in place of the reviewer's.
    outcome: what the writer did, for the review's `writing_checked` record (writing.record), or None when it was not
    asked."""

    lines: Lines
    by_writer: bool = False
    outcome: writing.Outcome | None = None
    # The rules these lines break, when the writer was asked and they still do.
    broken: tuple[str, ...] = ()


async def _written(
    finding: Finding, before: Lines, rules: Sequence[str], subject: str, work: Work
) -> tuple[Lines, str]:
    """One model call that writes the three lines from a finding's evidence. Returns them, checked, and what the call
    cost. Raises what the call raises (ai.ask)."""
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
                    broken=", ".join(rules),
                    lines=outbound.as_written("\n".join(line for line in before.each() if line)),
                )
            ]
            if before
            else []
        ),
    ]
    answer = await skill_chain.ask(
        work,
        "clean_up",
        f"{config['engine']}:{config['model']}",
        writing_rules.after(prompts.render("finding-lines", subject=subject)),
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
    given = [" ".join(str(answer.data.get(field) or "").split()) for field in FIELDS]
    lines = {field: str(await outbound.prepare(line, where)) for field, line in zip(FIELDS, given, strict=True)}
    return of(lines, finding.evidence), answer.usd


async def _asked(finding: Finding, lines: Lines, spent: bool, subject: str, work: Work, until: float) -> Worded:
    """The writer's step of the rule (`worded`), for a finding whose lines are missing or fail. spent: whether the day's
    limit is. until: the event loop's time by which the writer must have answered."""
    rules, config = broken(lines, finding.evidence), writing.settings()
    before = "\n".join(line for line in lines.each() if line)
    outcome = writing.Outcome(
        text=before,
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
            written, outcome.usd_cost = await _written(finding, lines, rules, subject, work)
    except Exception as err:  # noqa: BLE001 - a review is kept and posted whatever its lines cost
        # A failure's own words can repeat what the writer was sent, so only its kind is kept, in the log.
        log.info("a finding's plain lines were not written: %s", type(err).__name__)
        outcome.reason = "the model did not write the plain lines, so the finding opens with its evidence"
        return Worded(lines, outcome=outcome, broken=(NO_ANSWER,))
    outcome.rewritten = True
    left = broken(written, finding.evidence)
    outcome.findings_after = len(left)
    if left:
        outcome.reason = f"the plain lines still break these rules: {', '.join(left)}"
    if left and lines:
        # The reviewer read the subject and the writer did not, so between two that fail, the reviewer's stay.
        return Worded(lines, outcome=outcome, broken=tuple(rules))
    if not written:
        return Worded(lines, outcome=outcome, broken=(NO_ANSWER,))
    outcome.before, outcome.text, outcome.kept = before, "\n".join(line for line in written.each() if line), True
    return Worded(written, by_writer=True, outcome=outcome, broken=tuple(left))


async def worded(findings: Sequence[Finding], subject: str, review: str, work: Work) -> list[Worded]:
    """The plain lines of a new review's findings, in order: the one rule every review follows. The reviewer's lines
    are kept when they pass the check. When they are missing or fail, the writer is asked once and its lines are
    checked. Lines that fail again are kept as they are, marked not passed, and one warning names the rules they break.
    A finding with no evidence gets no lines and asks for none, and none is asked for while the writing pass is off.
    Never raises, and takes no longer than that pass may (writing.PASS_SECONDS).

    subject: what was reviewed, as the writer is told it: a document, a plan or a change. review: which review it was,
    as the warning names it, with the goal's or the task's id. work: who the review is for and who pays."""
    kept = [of(finding.recorded, finding.evidence) for finding in findings]
    asks = [not lines.passed and bool(finding.evidence.strip()) for finding, lines in zip(findings, kept, strict=True)]
    if not any(asks) or not await asyncio.to_thread(writing.enabled):
        return [Worded(lines) for lines in kept]
    until = asyncio.get_running_loop().time() + writing.PASS_SECONDS

    async def one(finding: Finding, lines: Lines, asked: bool) -> Worded:
        return await _asked(finding, lines, spent, subject, work, until) if asked else Worded(lines)

    with work.run():
        spent = await asyncio.to_thread(writing.limit_spent)
        found = await asyncio.gather(*(one(*each) for each in zip(findings, kept, asks, strict=True)))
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
