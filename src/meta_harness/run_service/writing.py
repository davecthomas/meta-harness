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
    3. The result is kept when it lost no heading, link, code span, code block, number, name or line Muxxy
       reads back of the original (`kept_parts`), nor, in an engineer's text, a name of code or a path, and,
       for the writing skill, has fewer findings than before. With findings left, a second round rewrites the
       better text with what is left (`TRIES`). `ai.ask`'s check rejects a rewrite that is no use at all: it is
       empty, lost a part, or has no fewer findings than the text the round began with. It is then asked for again
       in the same round, with what was wrong. No ask starts once `SECOND_TRY_BY` has passed. The best text is
       kept, however a round ends. A call that fails before the model answers is made once more.
    4. The last step, by who reads the text (`_last_step`). An operator's text has each sentence that still
       breaks the rule for Muxxy's own pages left out (`said.checked`): those pages show no internals. The
       outcome counts them apart from a rewrite (`Outcome.left_out`). An engineer's text keeps every sentence.
       It names code, paths and errors on purpose, and Muxxy reads its Paths:, Depends on: and Repo: lines
       back. So the pass may rewrite such a sentence but never drops it, and a text that lost any part above
       goes out as it was written.

The pass never stops a post: a scanner that cannot run, a HTTP Gateway that does not answer, or a rewrite
that fails its checks all leave the original text, with the reason in the outcome. The task policy's
`writing_pass: false` turns the pass off, and Daily cap on the writing pass, on the Advanced settings, caps what a
day's rewrites may cost (`writing_pass.daily_max_usd` is its default). Only future text goes through it; nothing
posted is changed.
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
from pathlib import Path
from typing import Any

import httpx

from meta_harness import passes
from meta_harness import prompts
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

# How many rounds the pass gives one text, and how many seconds after its first ask another may still start: a later one
# could not finish inside the post's own limit.
TRIES = 2
SECOND_TRY_BY = PASS_SECONDS - REWRITE_SECONDS
# Who reads a text, which decides the skill that cleans it.
ENGINEER, OPERATOR = "engineer", "operator"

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
    # Findings the scanner decided in the original, and, once a rewrite was made, in the text the pass kept: the best
    # rewrite, or the original when none was better.
    findings: int = 0
    findings_after: int | None = None
    categories: dict[str, int] = field(default_factory=dict)
    rewritten: bool = False
    # The skill's rewrite is what is posted. A sentence the last step left out is no rewrite: it is `left_out`.
    kept: bool = False
    # Why the text was left as it was, or what a kept rewrite still has: empty for a text that needed nothing
    # and for one its skill left clean.
    reason: str = ""
    # The skill that cleaned it, or would have.
    skill: str = ""
    model: str = ""
    usd_cost: str = "0"
    before: str = ""
    # Every sentence of an operator's text broke the rule, so `said.checked` left nothing: `before` holds the text
    # as written. An engineer's text is never emptied.
    emptied: bool = False
    # How many sentences of an operator's text `said.checked` left out, after the rewrite or in place of one.
    left_out: int = 0


def left_out_note(count: int) -> str:
    """How a count of sentences the last step left out reads in a note or a record: empty for none."""
    if not count:
        return ""
    return f"{count} sentence{'' if count == 1 else 's'} left out"


def record(kind: str, outcomes: list[Outcome | None], **extra: Any) -> dict[str, Any] | None:
    """The `writing_checked` event's payload for the texts of one post: a pull request description, a review
    with its findings, a comment, an issue. None when the pass looked at none of them (it is off, or they
    were empty). The original and the rewrite are carried only for a text that changed, so a clean post
    records a line and not its body. `kept` counts the skill's rewrites alone: sentences the last step left out
    are counted among the reasons, so an admin tells a cut from a rewrite and still sees why a rewrite failed."""
    looked = [outcome for outcome in outcomes if outcome is not None]
    if not looked:
        return None
    categories: Counter = Counter()
    for outcome in looked:
        categories.update(outcome.categories)
    cost = sum((Decimal(outcome.usd_cost or "0") for outcome in looked), Decimal(0))
    reasons = [outcome.reason for outcome in looked if outcome.reason]
    reasons.append(left_out_note(sum(outcome.left_out for outcome in looked)))
    return {
        "kind": kind,
        "texts": len(looked),
        "findings": sum(outcome.findings for outcome in looked),
        "categories": dict(categories),
        "rewritten": sum(1 for outcome in looked if outcome.rewritten),
        "kept": sum(1 for outcome in looked if outcome.kept),
        "reasons": list(dict.fromkeys(reason for reason in reasons if reason)),
        "model": next((outcome.model for outcome in looked if outcome.model), ""),
        "usd_cost": str(cost),
        "changes": [
            {"before": outcome.before, "after": outcome.text} for outcome in looked if outcome.kept or outcome.left_out
        ],
        "skills": sorted({outcome.skill for outcome in looked if outcome.skill}),
        **extra,
    }


def worth_recording(record: dict[str, Any] | None) -> bool:
    """Whether a pass's record (`record`) goes on the event of what it cleaned: it found something, rewrote
    something or failed. The plain-language skill runs no scanner, so its findings are always 0: a pass is
    judged by what it did, never by the scanner alone."""
    return bool(record and (record["findings"] or record["rewritten"] or record["reasons"]))


def filed() -> dict[str, Any]:
    """config/planner.json's writing_pass, read on each use: its daily_max_usd is the default of Daily cap on the
    writing pass on the Advanced settings (config/advanced.py)."""
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))["writing_pass"]


def settings() -> dict[str, Any]:
    """config/planner.json's writing_pass, with the model the AI models configuration names for this job
    where services read configuration from the database (config/ai_models.py)."""
    from meta_harness.config import ai_models

    return ai_models.with_model("clean_up", filed())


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
    """A shipped skill's own file, without its frontmatter: what the model is given to run (config/skills.py's
    `shipped_text`)."""
    from meta_harness.config import skills

    try:
        return skills.shipped_text(name)
    except OSError as err:
        raise WritingError(f"the shipped skill {name} could not be read: {err}") from err


def tone() -> str:
    """The tone of voice of the person the work is for (the planning configuration's `voice`, or their own)."""
    from meta_harness import overrides
    from meta_harness.planner import voice

    try:
        return voice.of(overrides.planning(config_store.current_document("planning")))["tone"]
    except Exception:  # noqa: BLE001 - a voice that cannot be read is the shipped one
        return voice.DEFAULT["tone"]


def system_prompt(reader: str = ENGINEER, short: bool = False) -> prompts.Prompt:
    """What the model that cleans a text is told (config/prompts/clean-up.txt): its job, what the text must keep,
    and the skill to run. The rules for the words are the skill's own file."""
    skill = skill_for(reader, short)
    how = (
        prompts.render("clean-up-scanned")
        if skill == settings()["skill"]
        else prompts.render("clean-up-reader", tone=tone())
    )
    return prompts.render(
        "clean-up",
        how=how,
        short=" " + prompts.render("clean-up-short") if short else "",
        skill=skill,
        skill_text=skill_text(skill),
    )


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
# an issue's paths, dependencies, repo and the issue it was split from, what a pull request closes, and each line
# of an issue's acceptance checks (issue_text.py, trackers/*.py).
READ_BACK = re.compile(
    r"^[ \t]*(?:Paths|Depends on|Repo|Split from|Closes|Fixes|Resolves)\b.*$", re.MULTILINE | re.IGNORECASE
)
CHECKS_SECTION = re.compile(
    r"^#{1,6}[ \t]+(?:More )?Acceptance checks[ \t]*\n(.*?)(?=^#{1,6}[ \t]|\Z)",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)
# Names of code in prose, outside code spans, which an engineer's text keeps as written: a name with an underscore
# (renew_one, _checked, MH_DATABASE_URL), a dotted name (said.checked, store.py), a name in camel case
# (PostReviewRequest, useData), an error class (ValueError, HTTPException) and a placeholder in braces ({err}).
CODE_NAME = re.compile(
    r"\{[^{}\n]*\}"
    r"|\b(?=\w*_)(?=\w*[A-Za-z])\w+\b"
    r"|\b[A-Za-z_]\w+(?:\.[A-Za-z_]\w+)+(?:\(\))?"
    r"|\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b"
    r"|\b[a-z][a-z0-9]*[A-Z]\w*\b"
    r"|\b[A-Z]\w*(?:Error|Exception)\b"
)
# A path in prose: two slashes or more, or a file's name with its extension, with the line it names if any
# (src/meta_harness/said.py:1077, console/src/features, planner/store.py).
PATH = re.compile(r"(?<![\w/.:-])(?:[\w.-]+/)+[\w.-]*\w(?::\d+(?:-\d+)?)?")
MARKDOWN_LINK = re.compile(r"\]\([^)\s]+\)")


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


def read_back(text: str) -> list[str]:
    """The lines the control plane reads back from a text (READ_BACK, and each line under an Acceptance checks
    heading), outside code blocks, in order and stripped."""
    prose = FENCE.sub("", text)
    checks = [
        line.strip() for section in CHECKS_SECTION.findall(prose) for line in section.splitlines() if line.strip()
    ]
    return [line.strip() for line in READ_BACK.findall(prose)] + checks


def _prose(text: str) -> str:
    """A text without its links, its URLs and the marks round its code spans, for its names and paths to be read from."""
    return URL.sub(" ", MARKDOWN_LINK.sub("]", text.replace("`", " ")))


def paths(text: str) -> list[str]:
    """The paths a text names, in code spans or not, outside links and URLs (PATH)."""
    return [p for p in PATH.findall(_prose(text)) if p.count("/") >= 2 or "." in p.rsplit("/", 1)[-1]]


def named_in_code(text: str) -> list[str]:
    """The names of code in a text, in code spans or not, outside links, URLs and paths (CODE_NAME)."""
    return CODE_NAME.findall(PATH.sub(" ", _prose(text)))


def code_names(prose: str) -> list[str]:
    """The names of code and the paths in prose: what an engineer's text keeps as written. A name a rewrite puts in a
    code span is still kept."""
    return paths(prose) + named_in_code(prose)


# A <details> section of Markdown opens and closes on these.
DETAILS = re.compile(r"<(/?)details\b[^>]*>", re.IGNORECASE)
FENCE_MARK = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")


def closed(text: str) -> str:
    """The text with the code block and the <details> sections it leaves open closed at its end, so what comes after
    it is not drawn inside them. A text cut short leaves one open, and so may a model."""
    fence, sections = "", 0
    for line in text.splitlines():
        mark = FENCE_MARK.match(line)
        if fence:
            # A block ends on its own marks, as many or more, with nothing after them.
            if mark and mark.group(2).startswith(fence.strip()) and not mark.group(3).strip():
                fence = ""
        elif mark and not (mark.group(2)[0] == "`" and "`" in mark.group(3)):
            fence = mark.group(1) + mark.group(2)
        else:
            for found in DETAILS.finditer(CODE_SPAN.sub("", line)):
                sections = max(0, sections - 1) if found.group(1) else sections + 1
    ends = ([f"\n{fence}"] if fence else []) + ["\n\n</details>"] * sections
    return text.rstrip() + "".join(ends) if ends else text


def kept_parts(text: str, reader: str = ENGINEER) -> dict[str, Counter]:
    """The parts of a text a rewrite must keep, each with how often it occurs: the lines the control plane
    reads back, fenced code blocks, code spans, headings, link targets, and the numbers and this deployment's
    names outside code. An engineer's text keeps its names of code and its paths too; an operator's may lose
    them, since the plain-language skill writes them in plain words."""
    blocks = [match.group(0) for match in FENCE.finditer(text)]
    prose = FENCE.sub("", text)
    spans = CODE_SPAN.findall(prose)
    outside = CODE_SPAN.sub("", prose)
    parts = {
        "line Muxxy reads back": Counter(read_back(text)),
        "code block": Counter(blocks),
        "code span": Counter(spans),
        "heading": Counter(line.rstrip() for line in HEADING.findall(outside)),
        "link": Counter(LINK_TARGET.findall(outside) + [url.rstrip(".,;:") for url in URL.findall(outside)]),
        "number": Counter(NUMBER.findall(outside)),
        "name": Counter(word for word in WORD.findall(outside.lower()) if word in names()),
    }
    if reader != OPERATOR:
        parts["name of code"] = Counter(code_names(prose))
    return parts


def lost(original: str, rewrite: str, reader: str = ENGINEER) -> str:
    """What a rewrite dropped that the original had, as a reason; empty when it kept everything."""
    before, after = kept_parts(original, reader), kept_parts(rewrite, reader)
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


def _finding(hit: dict[str, Any], fix: str = "", sentence: str = "") -> prompts.Prompt:
    """One line of the scan's report (config/prompts/clean-up-finding.txt)."""
    return prompts.render(
        "clean-up-finding",
        line=str(hit.get("line")),
        match=str(hit.get("match")),
        category=str(hit.get("category_name")),
        fix=" " + prompts.render("clean-up-finding-fix", fix=fix) if fix else "",
        sentence=" " + prompts.render("clean-up-finding-sentence", sentence=sentence) if sentence else "",
    )


def _prompt(text: str, hits: list[dict[str, Any]], maybe: list[dict[str, Any]] | None = None) -> prompts.Prompt:
    """What the model is given beside the skill (config/prompts/clean-up-input.txt): the scan's report when the
    skill has one, then the text."""
    sentences = long_sentences(text, hits)
    found = prompts.joined(
        "\n", (_finding(hit, hit.get("fix") or "", sentences.get(place, "")) for place, hit in enumerate(hits))
    )
    doubted = prompts.joined("\n", (_finding(hit) for hit in maybe or []))
    return prompts.render(
        "clean-up-input",
        findings=prompts.render("clean-up-findings", findings=found) + "\n" if hits else "",
        candidates=prompts.render("clean-up-candidates", candidates=doubted) + "\n" if maybe else "",
        text=text,
    )


async def rewrite(
    text: str,
    hits: list[dict[str, Any]],
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    check: ai.Check,
    again_within: float,
    maybe: list[dict[str, Any]] | None = None,
    reader: str = ENGINEER,
    short: bool = False,
) -> str:
    """One model call that runs the text's skill on it. hits, maybe: the scan's findings and candidates, for the
    writing skill. check, again_within: what makes a rewrite one the pass can use, and for how many seconds a rejected
    one may be asked for again (ai.ask). Returns the text as the skill left it.

    Raises:
        WritingError: The call failed, or the check rejected every rewrite. It then says what was wrong with the last.
    """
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
            check=check,
            again_within=again_within,
        )
    except ai.UnusableAnswer as err:
        raise WritingError(err.wrong) from err
    except errors.MuxxyError as err:
        raise WritingError(str(err)) from err
    written = _written(answer.data)
    if not written:
        raise WritingError("the model wrote nothing")
    return written


def _written(data: dict[str, Any]) -> str:
    """The rewrite in a model's answer."""
    return str(data.get("text") or "").strip()


def _last_step(outcome: Outcome, original: str, reader: str) -> Outcome:
    """The pass's last step, whatever came before it, by who reads the text. An operator's text, on Muxxy's own
    pages, has each sentence that still breaks the rule for those pages left out (`said.checked`). An engineer's
    text keeps every sentence: it names code, paths and errors on purpose, and Muxxy reads its structured lines
    back. Its rewrite was held to `lost` already; held to it again here, so a text that lost any part goes out
    as it was written, whatever step comes before this one. A sentence left out is counted in `left_out`, never
    as a rewrite: `kept` and the reason stay as the skill's step left them."""
    if reader == OPERATOR:
        text, outcome.left_out = said.checked_counted(outcome.text)
        if text != outcome.text:
            outcome.before = outcome.before or outcome.text
            outcome.text = text
            outcome.emptied = not text.strip()
        return outcome
    if outcome.text != original and (reason := lost(original, outcome.text, reader)):
        outcome.text, outcome.before, outcome.kept, outcome.reason = original, "", False, reason
    return outcome


# What the spend limits count a rewrite as (meta_harness/spend.py).
SPEND = "writing"


def _daily_most() -> Decimal:
    """Daily cap on the writing pass, on the Advanced settings: config/planner.json's writing_pass.daily_max_usd
    unless a sysadmin saved another."""
    from meta_harness.config import advanced

    return advanced.value("writing_pass_day_usd")


# The day's limit on rewrites: Daily cap on the writing pass.
spend.limit(
    spend.Limit(
        name="writing pass",
        says="the writing pass",
        window_says="today (UTC)",
        raise_it="It frees up tomorrow (UTC). A sysadmin can raise Daily cap on the writing pass.",
        purposes=(SPEND,),
        since=spend.day,
        most=_daily_most,
        fix_at="config:advanced",
        fix_field="writing_pass_day_usd",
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
    """Run the pass on one text, ending with the last step for its reader (`_last_step`). reader: who reads it,
    the outbound Context's `audience`. short: it is a title or a name. Returns None when the pass is off or the
    text is empty: nothing to record. Never raises: whatever goes wrong, the outcome carries the original text
    and the reason."""
    if not text.strip() or not enabled():
        return None
    return _last_step(await _rewritten(text, transport, reader, short), text, reader)


def _still_has(left: list[dict[str, Any]]) -> str:
    """What a rewrite did not clear: which findings, so a record shows them and the model is told what to clear."""
    named = ", ".join(dict.fromkeys(str(hit.get("match"))[:40] for hit in left[:3]))
    return f"the rewrite still has {len(left)} of the scanner's findings ({named})"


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
        # The best text so far with its findings, those of the last rewrite scanned, whether the model has answered, and
        # the rewrite the check last let through.
        best, left, after, answered, passed = text, hits, [], False, None

        async def unusable(data: dict[str, Any]) -> str | None:
            """Why a rewrite is no use at all (ai.Check), or None. One with fewer findings is of use, clean or not."""
            nonlocal after, answered, passed
            answered = True
            written = _written(data)
            if not written:
                return "the model wrote nothing"
            outcome.rewritten = True
            if reason := lost(text, written, reader):
                return reason
            if checks:
                after = await asyncio.to_thread(findings, written, source)
                if len(after) >= len(left):
                    return _still_has(after)
            passed = written
            return None

        started = time.monotonic()
        with spend.counted() as tries:
            for _ in range(TRIES):
                within = SECOND_TRY_BY - (time.monotonic() - started)
                if within < 0:
                    break
                try:
                    written = await rewrite(
                        best,
                        left,
                        transport,
                        check=unusable,
                        again_within=within,
                        maybe=maybe,
                        reader=reader,
                        short=short,
                    )
                    if written != passed:
                        # Only a rewrite the check let through is kept. `ai.ask` runs the check on every answer.
                        raise WritingError("the rewrite was not checked")
                    best = written
                except WritingError as err:
                    # A kept rewrite's reason says what that text still has, then what the later try did.
                    outcome.reason = f"{_still_has(left)}, and the next try failed: {err}" if best != text else str(err)
                    if answered:
                        # `ai.ask` did the asking again. Only a call that failed before any answer is made again.
                        break
                    continue
                left, maybe = after, []
                outcome.reason = _still_has(left) if left else ""
                if not left:
                    break
        if checks and outcome.rewritten:
            outcome.findings_after = len(left)
        # What every answer cost, whether or not the call then failed.
        outcome.usd_cost = str(sum((tried.usd for tried in tries if tried.status == spend.ANSWERED), Decimal(0)))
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
    # A check of text that changes nothing shared: it runs in any copy, inside the work that posts it.
    jobs = [
        passes.awaited("writing pass", check(text, transport, reader=reader, short=short), everywhere=True)
        for text in texts
    ]
    if not jobs:
        return []
    _, late = await asyncio.wait(jobs, timeout=PASS_SECONDS)
    outcomes: list[Outcome | None] = []
    for text, job in zip(texts, jobs, strict=True):
        if job in late:
            job.cancel()
            late_one = Outcome(text=text, reason=f"the writing pass took over {PASS_SECONDS} seconds")
            outcomes.append(_last_step(late_one, text, reader))
        else:
            outcomes.append(job.result())
    return outcomes
