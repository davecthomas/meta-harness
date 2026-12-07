"""The writing pass: the control plane's last look at text it is about to show or post for people to read.

Each text is cleaned by one skill, chosen by who reads it (`skill_for`):

    engineers   An issue, a pull request description, a review, a comment. The writing skill
                (`writing_pass.skill`, no-ai-slop2) takes out the habits that mark text as model-written
                and keeps the technical terms and the voice.
    operators   Text on Muxxy's own pages. The plain-language skill (`writing_pass.plain_skill`,
                speak-simply) rewrites it in plain words, in the reader's tone of voice.
    short text  A title, a commit's subject, a name. The writing skill, whoever reads it.

    1. For the writing skill, the skill's own scanner script runs here, with no model. A text with no
       finding is done.
    2. Otherwise one model call runs the skill: the model is given the shipped skill's own file (both
       skills are locked) and, for the writing skill, the scan's report.
    3. The result is kept when it lost no heading, link, code span, code block, number or name of the
       original and, for the writing skill, has fewer findings than before. With findings left, or after a
       failed call, the pass tries once more.

The pass never stops a post: a scanner that cannot run, a HTTP Gateway that does not answer, or a rewrite
that fails its checks all leave the original text, with the reason in the outcome. The task policy's
`writing_pass: false` turns the pass off, and `writing_pass.daily_max_usd` caps what a day's rewrites may
cost. Only future text goes through it; nothing posted is changed.
"""

import asyncio
import json
import logging
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import httpx

from meta_harness import passes
from meta_harness import said
from meta_harness.config import store as config_store
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import errors
from meta_harness import ai, work
from meta_harness import spend

log = logging.getLogger("meta_harness.run_service")
CONFIG_PATH = REPO_ROOT / "config" / "planner.json"
# The longest text the pass rewrites: a longer one is scanned, and posted as it is.
MAX_REWRITE_CHARS = 20_000
SCAN_SECONDS = 20
REWRITE_SECONDS = 45
# The longest the pass takes over the texts of one post, inside the activity that posts them: past it, the
# texts not yet done are posted as they were.
PASS_SECONDS = 70

# How often the pass asks for a rewrite of one text, and how long after the first ask a second may still start.
TRIES = 2
SECOND_TRY_BY = 30
# Who reads a text, which decides the skill that cleans it.
ENGINEER, OPERATOR = "engineer", "operator"

# What the model is told around the skill it runs. The rules for the words are the skill's own file.
JOB = (
    "You clean up one text that Muxxy, a software service, is about to show or post for people to read. Run the "
    "skill below on the text. Skip the skill's report: return only the text as the skill leaves it, whole."
)
SCANNED = (
    "The skill's scan has run, and its report comes before the text. A decided hit is a finding: fix it. "
    "A candidate is yours to confirm by the skill's own test, then fix or leave. A finding that counts "
    "a sentence's words quotes the sentence: make it two sentences, or cut a clause, so that no sentence you "
    "leave has more than 25 words."
)
SHORT = "The text is a title or a name: return one line, no longer than it was, with no full stop at its end."
READER = "The reader runs their work in Muxxy and may be no engineer. Tone: {tone}."
KEEP = (
    "Keep the meaning and every fact. Keep every heading, link, code span, code block, number, file path and "
    "name exactly as it is, and keep the Markdown structure. Keep each line that starts with Paths, Depends on, "
    "Closes, Fixes or Resolves, and each line under an Acceptance checks heading, exactly as it is. Add "
    "nothing: no preface and no closing remark."
)
REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


class WritingError(errors.OutsideError, RuntimeError):
    """The pass could not check or rewrite a text. The text is posted as it was."""


@dataclass
class Outcome:
    """What the pass did with one text. `text` is what to post: the rewrite when it was kept, else the original."""

    text: str
    # Findings the scanner decided in the original, and in the rewrite when one was made.
    findings: int = 0
    findings_after: int | None = None
    categories: dict[str, int] = field(default_factory=dict)
    rewritten: bool = False
    kept: bool = False
    # Why the text was left as it was, or what a kept rewrite still has: empty for a text that needed nothing
    # and for one its skill left clean.
    reason: str = ""
    # The skill that cleaned it, or would have.
    skill: str = ""
    model: str = ""
    usd_cost: str = "0"
    before: str = ""
    # Every sentence of the text broke the rule, so `said.checked` left nothing: `before` holds the text as written.
    emptied: bool = False


def record(kind: str, outcomes: list[Outcome | None], **extra: Any) -> dict[str, Any] | None:
    """The `writing_checked` event's payload for the texts of one post: a pull request description, a review
    with its findings, a comment, an issue. None when the pass looked at none of them (it is off, or they
    were empty). The original and the rewrite are carried only for a text that changed, so a clean post
    records a line and not its body."""
    looked = [outcome for outcome in outcomes if outcome is not None]
    if not looked:
        return None
    categories: Counter = Counter()
    for outcome in looked:
        categories.update(outcome.categories)
    cost = sum((Decimal(outcome.usd_cost or "0") for outcome in looked), Decimal(0))
    return {
        "kind": kind,
        "texts": len(looked),
        "findings": sum(outcome.findings for outcome in looked),
        "categories": dict(categories),
        "rewritten": sum(1 for outcome in looked if outcome.rewritten),
        "kept": sum(1 for outcome in looked if outcome.kept),
        "reasons": list(dict.fromkeys(outcome.reason for outcome in looked if outcome.reason)),
        "model": next((outcome.model for outcome in looked if outcome.model), ""),
        "usd_cost": str(cost),
        "changes": [{"before": outcome.before, "after": outcome.text} for outcome in looked if outcome.kept],
        "skills": sorted({outcome.skill for outcome in looked if outcome.skill}),
        **extra,
    }


def worth_recording(record: dict[str, Any] | None) -> bool:
    """Whether a pass's record (`record`) goes on the event of what it cleaned: it found something, rewrote
    something or failed. The plain-language skill runs no scanner, so its findings are always 0: a pass is
    judged by what it did, never by the scanner alone."""
    return bool(record and (record["findings"] or record["rewritten"] or record["reasons"]))


@cache
def _filed() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))["writing_pass"]


def settings() -> dict[str, Any]:
    """config/planner.json's writing_pass, with the model the AI models configuration names for this job
    where services read configuration from the database (config/ai_models.py)."""
    from meta_harness.config import ai_models

    return ai_models.with_model("clean_up", _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's writing_pass."""
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{CONFIG_PATH.name}: no writing_pass settings ({err})") from err
    if not isinstance(config, dict):
        raise RuntimeError(f"{CONFIG_PATH.name}: writing_pass must be an object")
    for key in ("skill", "plain_skill", "scanner", "rules", "engine", "model"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise RuntimeError(f"{CONFIG_PATH.name}: writing_pass.{key} must name one")
    names = config.get("names", [])
    if not isinstance(names, list) or not all(isinstance(name, str) and name.strip() for name in names):
        raise RuntimeError(
            f"{CONFIG_PATH.name}: writing_pass.names must be a list of names the scanner should not count as findings; use [] for none"
        )
    # Nothing spends without a limit: a day's rewrites have a cap, and the file says what it is.
    try:
        capped = Decimal(str(config.get("daily_max_usd"))) > 0
    except ArithmeticError:
        capped = False
    if not capped:
        raise RuntimeError(
            f'{CONFIG_PATH.name}: writing_pass.daily_max_usd must be an amount above 0, such as "20.00": the '
            "most a day's rewrites may cost"
        )
    tokens = config.get("max_response_tokens")
    if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens <= 0:
        raise RuntimeError(f"{CONFIG_PATH.name}: writing_pass.max_response_tokens must be a positive whole number")


def enabled() -> bool:
    """Whether the pass runs: on unless the task policy says `writing_pass: false`. A policy that cannot be
    read leaves it on, since the pass never stops a post."""
    try:
        return config_store.current_document("task_policy").get("writing_pass") is not False
    except Exception:  # noqa: BLE001 - an unreadable policy must not fail a post
        return True


def skill_for(reader: str, short: bool) -> str:
    """The one skill that cleans a text: the plain-language skill for an operator's reading, the writing skill
    for an engineer's and for any title or name, which is too short to carry a tone."""
    config = settings()
    return config["plain_skill"] if reader == OPERATOR and not short else config["skill"]


def skill_text(name: str) -> str:
    """A shipped skill's own file, without its frontmatter: what the model is given to run. Never the stored
    copy: the control plane puts this in a prompt, so a pull request decides what it says (the skill is locked)."""
    from meta_harness.config import skills

    path = skills.skills_dir() / name / "SKILL.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise WritingError(f"the shipped skill {name} could not be read: {err}") from err
    return re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.DOTALL).strip()


def tone() -> str:
    """The tone of voice of the person the work is for (the planning configuration's `voice`, or their own)."""
    from meta_harness import overrides
    from meta_harness.planner import voice

    try:
        return voice.of(overrides.planning(config_store.current_document("planning")))["tone"]
    except Exception:  # noqa: BLE001 - a voice that cannot be read is the shipped one
        return voice.DEFAULT["tone"]


def system_prompt(reader: str = ENGINEER, short: bool = False) -> str:
    """What the model that cleans a text is told: its job, what the text must keep, and the skill to run."""
    skill = skill_for(reader, short)
    scanned = skill == settings()["skill"]
    said = [JOB, *([SCANNED] if scanned else [READER.format(tone=tone())]), *([SHORT] if short else []), KEEP]
    return f'{" ".join(said)}\n\n<skill name="{skill}">\n{skill_text(skill)}\n</skill>'


def scanner_source() -> str:
    """The scanner script's text, from the shipped skill: config/skills/<skill>/<scanner>. Never from the
    stored `skills` configuration: this process runs the script, so what it holds is decided by a pull
    request, and the skill is locked (config/skills.py)."""
    from meta_harness.config import skills

    config = settings()
    path = skills.skills_dir() / config["skill"] / config["scanner"]
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as err:
        raise WritingError(f"the shipped scanner could not be read: {err}") from err
    if not source.strip():
        raise WritingError(f"the shipped scanner {path} is empty")
    return source


def scan(text: str, source: str | None = None) -> dict[str, Any]:
    """The scanner's report on text. The script runs as a child process with no model, isolated from this
    process's Python path and given none of its environment, so it holds no credential. It is given the
    text on standard input."""
    with tempfile.TemporaryDirectory(prefix="mh-writing-") as folder:
        script = Path(folder) / "scan.py"
        script.write_text(source if source is not None else scanner_source(), encoding="utf-8")
        try:
            done = subprocess.run(  # noqa: S603 - the script is the deployment's own configuration
                [sys.executable, "-I", "-X", "utf8", str(script), "--compact"],
                input=text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=SCAN_SECONDS,
                cwd=folder,
                env={},
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise WritingError(f"the scanner did not run: {err}") from err
    try:
        report = json.loads(done.stdout)
    except ValueError as err:
        raise WritingError(f"the scanner printed no report (exit {done.returncode})") from err
    if done.returncode != 0 or not isinstance(report, dict) or "error" in report:
        raise WritingError(f"the scanner failed: {report.get('error') if isinstance(report, dict) else report}")
    return report


def names() -> set[str]:
    """The words that are names in this deployment (`writing_pass.names`), in lower case. The scanner's word
    lists hold `harness`, which a model overuses as a verb and which is this product's name: counted as a
    finding, it sent every text that names the meta-harness to a rewrite that could only fail its check or
    rename the product."""
    return {str(name).strip().lower() for name in settings().get("names") or []}


def decided(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The hits the scanner decides by itself. A candidate, which needs a reader to confirm, is not a finding
    here, and neither is a hit the scanner says cannot be applied, nor a word that is a name here."""
    named = names()
    return [
        hit
        for hit in report.get("hits") or []
        if isinstance(hit, dict)
        and hit.get("decides")
        and not hit.get("in_unterminated_region")
        and str(hit.get("match") or "").strip().lower() not in named
    ]


FENCE = re.compile(r"^(`{3,}|~{3,}).*?^\1[ \t]*$", re.MULTILINE | re.DOTALL)
CODE_SPAN = re.compile(r"`[^`\n]+`")
HEADING = re.compile(r"^#{1,6}[ \t]+.*$", re.MULTILINE)
LINK_TARGET = re.compile(r"\]\(([^)\s]+)")
URL = re.compile(r"https?://[^\s)>\]]+")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
WORD = re.compile(r"[a-z][a-z0-9]*")
# Lines the control plane reads back from an issue or a pull request, which a rewrite must leave as they are:
# an issue's paths and dependencies, what a pull request closes, and each line of an issue's acceptance checks.
READ_BACK = re.compile(r"^(?:Paths|Depends on|Closes|Fixes|Resolves)\b.*$", re.MULTILINE | re.IGNORECASE)
CHECKS_SECTION = re.compile(r"^#{1,6}[ \t]+Acceptance checks[ \t]*\n(.*?)(?=^#{1,6}[ \t]|\Z)", re.MULTILINE | re.DOTALL)


def read_back_lines(text: str) -> set[int]:
    """The numbers of the lines the control plane reads back (READ_BACK, and each line under an Acceptance
    checks heading), counted from 1. A rewrite must keep them as they are, so the scanner's hit on one, such
    as a long check counted as a long sentence, is no finding: no rewrite could clear it."""
    found = {text.count("\n", 0, match.start()) + 1 for match in READ_BACK.finditer(text)}
    for section in CHECKS_SECTION.finditer(text):
        first = text.count("\n", 0, section.start(1)) + 1
        found.update(first + offset for offset, line in enumerate(section.group(1).splitlines()) if line.strip())
    return found


# The most candidates the model is shown: the scanner's first ones, which is its order of weight.
MAX_CANDIDATES = 30


def scanned(text: str, source: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One scan of a text: its findings (the scanner's decided hits), and the candidates a reader confirms by
    the skill's own tests. Neither holds a hit on a line a rewrite must keep, or a word that is a name here."""
    kept, named = read_back_lines(text), names()
    report = scan(text, source)
    maybe = [
        hit
        for hit in report.get("hits") or []
        if isinstance(hit, dict)
        and not hit.get("decides")
        and not hit.get("in_unterminated_region")
        and hit.get("line") not in kept
        and str(hit.get("match") or "").strip().lower() not in named
    ]
    return [hit for hit in decided(report) if hit.get("line") not in kept], maybe[:MAX_CANDIDATES]


def findings(text: str, source: str | None = None) -> list[dict[str, Any]]:
    """The scanner's findings in a text: its decided hits, but for those on a line a rewrite must keep."""
    return scanned(text, source)[0]


def kept_parts(text: str) -> dict[str, Counter]:
    """The parts of a text a rewrite must keep, each with how often it occurs: the lines the control plane
    reads back, fenced code blocks, code spans, headings, link targets, and the numbers and this deployment's
    names outside code."""
    blocks = [match.group(0) for match in FENCE.finditer(text)]
    prose = FENCE.sub("", text)
    spans = CODE_SPAN.findall(prose)
    outside = CODE_SPAN.sub("", prose)
    checks = [
        line.strip() for section in CHECKS_SECTION.findall(prose) for line in section.splitlines() if line.strip()
    ]
    return {
        "line the control plane reads": Counter([line.strip() for line in READ_BACK.findall(prose)] + checks),
        "code block": Counter(blocks),
        "code span": Counter(spans),
        "heading": Counter(line.rstrip() for line in HEADING.findall(outside)),
        "link": Counter(LINK_TARGET.findall(outside) + [url.rstrip(".,;:") for url in URL.findall(outside)]),
        "number": Counter(NUMBER.findall(outside)),
        "name": Counter(word for word in WORD.findall(outside.lower()) if word in names()),
    }


def lost(original: str, rewrite: str) -> str:
    """What a rewrite dropped that the original had, as a reason; empty when it kept everything."""
    before, after = kept_parts(original), kept_parts(rewrite)
    for name, parts in before.items():
        missing = parts - after[name]
        if missing:
            example = next(iter(missing))
            return f"the rewrite lost a {name}: {example[:80]}"
    return ""


LONG_SENTENCE = re.compile(r"^sentence of (\d+) words$")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
SENTENCE_COUNT_SLACK = 4


def long_sentences(text: str, hits: list[dict[str, Any]]) -> dict[int, str]:
    """The sentence each long-sentence finding is about, by the finding's place in hits. The scanner reports
    such a finding as a line number and a word count, and a line of a description is a whole paragraph: told
    only that, the model rewriting it has to count lines and guess which of several sentences is meant. So
    the sentence is found here: on that line, the one not yet named whose word count is nearest."""
    lines = text.splitlines()
    taken: dict[int, set[int]] = {}
    found: dict[int, str] = {}
    for place, hit in enumerate(hits):
        counted = LONG_SENTENCE.match(str(hit.get("match") or ""))
        number = hit.get("line")
        if not counted or not isinstance(number, int) or not 0 < number <= len(lines):
            continue
        parts = [part.strip() for part in SENTENCE_END.split(lines[number - 1]) if part.strip()]
        used = taken.setdefault(number, set())
        # The scanner counts words after it masks code, so its count and this one may differ by a few.
        words = int(counted.group(1))
        near = [(abs(len(part.split()) - words), i) for i, part in enumerate(parts) if i not in used]
        if near and min(near)[0] <= SENTENCE_COUNT_SLACK:
            used.add(min(near)[1])
            found[place] = parts[min(near)[1]]
    return found


def _prompt(text: str, hits: list[dict[str, Any]], maybe: list[dict[str, Any]] | None = None) -> str:
    """What the model is given beside the skill: the scan's report when the skill has one, then the text."""
    sentences = long_sentences(text, hits)
    lines = []
    if hits:
        lines.append("--- findings ---")
        for place, hit in enumerate(hits):
            fix = f" Fix: {hit['fix']}." if hit.get("fix") else ""
            which = f' The sentence: "{sentences[place]}"' if place in sentences else ""
            lines.append(f'line {hit.get("line")}: "{hit.get("match")}" ({hit.get("category_name")}).{fix}{which}')
        lines.append("--- end of findings ---")
    if maybe:
        lines.append("--- candidates ---")
        lines += [f'line {hit.get("line")}: "{hit.get("match")}" ({hit.get("category_name")}).' for hit in maybe]
        lines.append("--- end of candidates ---")
    return "\n".join([*lines, "--- text ---", text, "--- end of text ---"])


async def rewrite(
    text: str,
    hits: list[dict[str, Any]],
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    maybe: list[dict[str, Any]] | None = None,
    reader: str = ENGINEER,
    short: bool = False,
) -> tuple[str, str]:
    """One model call that runs the text's skill on it. hits, maybe: the scan's findings and candidates, for the
    writing skill. Returns (the text as the skill left it, what the call cost)."""
    config = settings()
    try:
        answer = await ai.ask(
            work.current(),
            "clean_up",
            f"{config['engine']}:{config['model']}",
            system_prompt(reader, short),
            _prompt(text, hits, maybe),
            REWRITE_SCHEMA,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
            timeout=REWRITE_SECONDS,
            purpose=SPEND,
        )
    except errors.MuxxyError as err:
        raise WritingError(str(err)) from err
    result = answer.raw
    data = result.get("data")
    if result.get("finish_reason") != "complete" or not isinstance(data, dict):
        raise WritingError(f"the model did not finish ({result.get('finish_reason')})")
    written = str(data.get("text") or "").strip()
    if not written:
        raise WritingError("the model wrote nothing")
    return written, str(result.get("usd_cost") or "0")


def _checked(outcome: Outcome) -> Outcome:
    """The outcome with `said.checked` run on its text: the last step of the pass, whatever came before."""
    text = said.checked(outcome.text)
    if text != outcome.text:
        outcome.before = outcome.before or outcome.text
        outcome.text, outcome.kept = text, True
        outcome.emptied = not text.strip()
    return outcome


# What the spend limits count a rewrite as (meta_harness/spend.py).
SPEND = "writing"


def _daily_most() -> Decimal | None:
    limit = settings().get("daily_max_usd")
    return Decimal(str(limit)) if limit is not None else None


# The day's limit on rewrites: `writing_pass.daily_max_usd`, when it is set.
spend.limit(
    spend.Limit(
        name="writing pass",
        says="the writing pass",
        window_says="today (UTC)",
        raise_it="Raise daily_max_usd under Configuration, Writing pass.",
        purposes=(SPEND,),
        since=spend.day,
        most=_daily_most,
    )
)


def limit_spent() -> bool:
    """Whether the day's limit on rewrites is spent. No limit set, or costs that cannot be read, leave the
    rewrite on, since the pass never stops a post."""
    try:
        return spend.over(work.current(), SPEND) is not None
    except Exception:  # noqa: BLE001 - an unreadable limit must not fail a post
        return False


async def check(
    text: str, transport: httpx.AsyncBaseTransport | None = None, *, reader: str = ENGINEER, short: bool = False
) -> Outcome | None:
    """Run the pass on one text, ending with `said.checked`. reader: who reads it. short: it is a title or a
    name. Returns None when the pass is off or the text is empty: nothing to record. Never raises: whatever
    goes wrong, the outcome carries the original text and the reason."""
    if not text.strip() or not enabled():
        return None
    return _checked(await _rewritten(text, transport, reader, short))


async def _rewritten(text: str, transport: httpx.AsyncBaseTransport | None, reader: str, short: bool) -> Outcome:
    """The text after its skill, before the last step."""
    outcome = Outcome(text=text)
    try:
        config = settings()
        outcome.skill = skill_for(reader, short)
        checks = outcome.skill == config["skill"]
        hits: list[dict[str, Any]] = []
        maybe: list[dict[str, Any]] = []
        source = None
        if checks:
            # The writing skill's scanner decides, with no model, whether the text needs the skill at all.
            source = await asyncio.to_thread(scanner_source)
            hits, maybe = await asyncio.to_thread(scanned, text, source)
            outcome.findings = len(hits)
            outcome.categories = dict(Counter(str(hit.get("category_name") or hit.get("category")) for hit in hits))
            if not hits:
                return outcome
        if len(text) > MAX_REWRITE_CHARS:
            outcome.reason = f"the text is over {MAX_REWRITE_CHARS} characters, too long to rewrite"
            return outcome
        if await asyncio.to_thread(limit_spent):
            outcome.reason = "the daily limit for rewrites is spent, so the text was not rewritten"
            return outcome
        outcome.model = f"{config['engine']}:{config['model']}"
        started, cost, best, left = time.monotonic(), Decimal(0), text, hits
        for attempt in range(TRIES):
            # A second try starts only while there is time to finish it inside the post's own limit.
            if attempt and time.monotonic() - started > SECOND_TRY_BY:
                break
            try:
                written, usd = await rewrite(best, left, transport, maybe=maybe, reader=reader, short=short)
            except WritingError as err:
                outcome.reason = str(err)
                continue
            outcome.rewritten, cost = True, cost + Decimal(usd or "0")
            if reason := lost(text, written):
                outcome.reason = reason
                continue
            if not checks:
                best, outcome.reason = written, ""
                break
            after = await asyncio.to_thread(findings, written, source)
            outcome.findings_after = len(after)
            if len(after) < len(left):
                # Fewer findings and nothing lost is a better text, whether or not it is a clean one yet.
                best, left, maybe = written, after, []
            if not after:
                outcome.reason = ""
                break
            # Which ones, so a record shows what the model could not clear.
            named = ", ".join(dict.fromkeys(str(hit.get("match"))[:40] for hit in after[:3]))
            outcome.reason = f"the rewrite still has {len(after)} of the scanner's findings ({named})"
        outcome.usd_cost = str(cost)
        if best != text:
            outcome.before, outcome.text, outcome.kept = text, best, True
    except WritingError as err:
        outcome.reason = str(err)
    except Exception as err:  # noqa: BLE001 - the pass never stops a post
        # An exception the pass does not expect is a defect in Muxxy: the text is still posted as it was.
        log.warning("the writing pass failed: %s: %s", type(err).__name__, err, extra={"problem": "defect"})
        outcome.reason = f"the writing pass failed: {err or 'no detail'}; the text is posted as it was"
    return outcome


async def check_all(
    texts: list[str],
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    reader: str = ENGINEER,
    short: bool = False,
) -> list[Outcome | None]:
    """Run the pass on the texts of one post, at once, within PASS_SECONDS in all. A text the pass did not
    finish in time is posted as it was, and its outcome says so."""
    jobs = [passes.awaited("writing pass", check(text, transport, reader=reader, short=short)) for text in texts]
    if not jobs:
        return []
    _, late = await asyncio.wait(jobs, timeout=PASS_SECONDS)
    outcomes: list[Outcome | None] = []
    for text, job in zip(texts, jobs, strict=True):
        if job in late:
            job.cancel()
            outcomes.append(_checked(Outcome(text=text, reason=f"the writing pass took over {PASS_SECONDS} seconds")))
        else:
            outcomes.append(job.result())
    return outcomes
