"""Filing one of Muxxy's own defects as an issue, once for its signature (docs/technical-design.md).

A suggested defect is filed when a sysadmin presses File issue, or, with `file_issues` set to `automatic`, when a
sweep finds it high. `suggestions` off, or System health off (a setting that is not safe to default is bad or
unset), files nothing: the refusal says which setting and where to fix it.

Filing looks first for an open issue that already holds the signature: the one the problem was filed as, else one
carrying System health's label, or the one it carried while the label was a setting, whose body names the
signature, or, for an issue filed before signatures included the file, its template signature and its file. When it
finds one, it links the problem to it and comments with the new counts. Otherwise it checks the tracker can take the
issue (its label, its issue type), then the `health_issue` job drafts the title and the Problem, Fix and Tests
sections from the facts the services logged and the code around the line that logged it. Code writes the facts, one
message as its template, and the `Paths:` and `Repo:` lines: the repo is Muxxy's own, so a goal that watches the
label places the issue there without asking a model. A draft is kept on the problem until the issue is filed, so a
retry never pays for another, and a draft that fails is not tried again for that problem for a day, nor at all once
DRAFT_FAILURES_PER_DAY failed.

What the services logged may reach a public repo, so before the model or the issue sees it, credentials, email
addresses, addresses other than the code host's, and the titles of the goals and tasks it names are taken out,
and the issue quotes one message as its template, with quoted text and every word holding a digit masked. Every
text goes through `outbound.prepare` with redaction forced on. The issue is created in the System health
settings' tracker and project, as their issue type (Jira: GitHub has no issue types, so it is not used there),
moved to the project's pick-up status and assigned to their assignee. It carries System health's label
(settings.LABEL), which a goal that watches it fixes, unless the problem waits for a sysadmin, as store.labeled
decides: such as one the health code logged, or one that came back after a deployed fix.

While a problem is filed, `follow` reads its issue and tells it what changed, whatever the settings say now:
at most once a day, only when the problem's priority changed or its counts rose by half, and once when it goes
quiet. An issue closed as work that will not be done, by a person and with no goal holding it, dismisses the
problem for good; reopened, the problem is filed again. Any other close keeps the problem filed with its issue
marked closed, and the problem coming back reopens the issue with a comment. An issue that cannot be read is
read once a day after that, and one that is gone is offered to be filed again. When what store.labeled decides
changes, the open issue gains the label or loses it, once for each change, so a label a person adds or takes off by
hand stays; an issue filed before the label was fixed gains it once, unless its problem is held.

A problem's summary (health/summary.py) opens its issue's body under "In short". One written or rewritten after the
issue was filed rides on the next comment; the first one an issue gets is posted by itself when no comment is due.
"""

import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import PurePosixPath
from typing import Any

import httpx
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from meta_harness import charter, db, outbound
from meta_harness import problems, prompts
from meta_harness.health import rules, spend, store
from meta_harness.health import settings as health_settings
from meta_harness.outbound import credentials
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import filings
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness.run_service.provenance import ISSUE, Provenance
from meta_harness.trackers.base import CLOSED_WONT_DO, TODO, Issue, Source, TrackerError, scheme_of
from meta_harness import errors
from meta_harness import work
from meta_harness import ai

log = logging.getLogger("meta_harness.health")

JOB = "health_issue"
PLANNER_CONFIG_PATH = REPO_ROOT / "config" / "planner.json"
# How often a filed problem's issue may be commented on, and how much its counts must rise first.
COMMENT_EVERY = timedelta(days=1)
CHANGED_BY = 0.5
# How long an automatic filing that failed waits before it is tried again.
RETRY_AFTER = timedelta(hours=1)
# How many problems one sweep files on its own: a sweep that finds many high at once spreads them over passes.
MOST_PER_PASS = 3
# A draft that failed is not tried again for its problem for a day, and no problem is drafted for once this many
# drafts failed in the last day: each try may be paid for.
DRAFT_FAILURE_WAIT = timedelta(days=1)
DRAFT_FAILURES_PER_DAY = 3
# How long a filing under way holds the problem before another may start: longer than any filing takes.
FILING_HOLDS = timedelta(minutes=10)
# How often a filed problem's issue is read, and how often once a read failed or it was not found.
READ_EVERY = timedelta(hours=1)
READ_FAILED_EVERY = timedelta(days=1)
# How many lines of code on each side of the logging line the model reads.
CODE_LINES = 20
TITLE_CHARS = 120
# The most of one message the issue quotes, as its template.
SAMPLE_CHARS = 200
# Who filed a problem when no sysadmin pressed File issue.
AUTOMATIC = "automatic"
# What dismisses a problem whose issue a person closed as work that will not be done.
CLOSED_REASON = "closed in the tracker"
# How filing is done for the Needs you list: by the File issue button, by the sweep, or not at all.
ASK, OFF = "ask", "off"
# What a comment on a filed issue says: linked to it, risen or changed, gone quiet, or back after its close.
LINKED, ROSE, QUIET, BACK, KIND = "linked", "rose", "quiet", "back", "kind"
# What an issue is told, once, when the sweep gives its problem another kind: an issue is filed for a defect, and
# a fix starts on a defect alone (store._buttons).
NOW_CALLED = {
    rules.OUTAGE: (
        "System health now calls this problem an outage: another system failed or did not answer. "
        "It starts no fix on this issue while that holds."
    ),
    rules.SETUP: (
        "System health now calls this a setup problem: a setting or a permission is wrong or missing, and a "
        "sysadmin fixes it. It starts no fix on this issue while that holds."
    ),
    rules.WORK: (
        "System health now calls this a problem of the work it names, which that work's own page handles. "
        "It starts no fix on this issue while that holds."
    ),
    rules.DEPLOY: (
        "System health now sees this problem only while a deploy restarts the services. "
        "It starts no fix on this issue while that holds."
    ),
    rules.DEFECT: "System health calls this problem a defect in Muxxy again, so a fix can start on this issue.",
}
# What opens an issue's body when the problem has a summary, and a comment that carries a new one.
SUMMARY_HEADING = "## In short"
IN_SHORT = "In short:"
# What an issue filed before summaries holds as the summary it was given: a summary rides on its next comment due,
# and is never posted by itself (migration 0080).
BEFORE_SUMMARIES = "(filed before summaries)"
# How long the tracker's refusal of a comment holds every comment on that issue back.
COMMENT_FAILED_WAIT = timedelta(days=1)
# The next step an issue's summary is followed by: the issue's own trail says the rest.
NEXT_FILED = (
    "Next: a sysadmin goal fixes this issue. A sysadmin starts it from the Health page, or Muxxy starts it on its own."
)

# Where code may link to: the code host's own pages. Every other address in a message is taken out.
CODE_HOST = ("https://github.com/",)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ADDRESS = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"<>]+")
QUOTED = re.compile(r"'[^'\n]{1,300}'|\"[^\"\n]{1,300}\"|“[^”\n]{1,300}”")
# A word holding a digit: an id, a count, a time, an address. Masked in a quoted message, which keeps its shape.
DIGITS = re.compile(r"\S*\d\S*")
# A bare host name, with no scheme before it: a name ending in a common top-level domain. A file name (`a.py`) or a
# logger (`meta_harness.planner`) ends in none of them.
HOST = re.compile(
    r"(?<![\w@/.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+"
    r"(?:com|net|org|io|dev|app|ai|cloud|co|us|uk|de|eu|internal|local|lan|corp|gov|edu|info|biz|xyz|tech|site|run)"
    r"(?::\d+)?(?![\w-])",
    re.IGNORECASE,
)
# Host names a text may keep: the code host's.
KEPT_HOSTS = ("github.com",)

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "What goes wrong, in one sentence of at most 100 characters."},
        "problem": {"type": "string", "description": "What goes wrong and what it stops, from the facts."},
        "fix": {"type": "string", "description": "Where the fault likely is and what to change, from the code."},
        "tests": {"type": "string", "description": "The test that fails before the fix and passes after it."},
    },
    "required": ["title", "problem", "fix", "tests"],
    "additionalProperties": False,
}
# What the model drafts for a record that carried no exception: nothing it is shown says why the problem happens,
# so it writes no fix, and code writes that section (find_why).
NO_EXCEPTION_SCHEMA = {
    "type": "object",
    "properties": {
        "title": SCHEMA["properties"]["title"],
        "problem": {"type": "string", "description": "What goes wrong and what it stops, from the facts. No cause."},
        "tests": {"type": "string", "description": "The test that fails while it happens and passes once it is fixed."},
    },
    "required": ["title", "problem", "tests"],
    "additionalProperties": False,
}


# The prompts the issue is drafted from, filled by within: for a record that carried no exception, and for one
# that did, which adds where it was raised (problems.frames) and the code there.
INPUT = "health-issue-input"
EXCEPTION_INPUT = "health-issue-exception-input"
# The system prompts beside them.
SYSTEM, NO_EXCEPTION_SYSTEM = "health-issue", "health-issue-no-exception"
# Every prompt the draft is made from, picked by whether the record carried an exception.
PROMPTS = (INPUT, EXCEPTION_INPUT, SYSTEM, NO_EXCEPTION_SYSTEM)
# What the issue's description says above the frames.
RAISED_AT = "Where the exception was raised, the innermost frame last:"


class FilingError(errors.OutsideError, RuntimeError):
    """The issue could not be drafted or filed. The message says why and what to do. sent: whether a model call
    went out, so it may have been paid for."""

    def __init__(self, message: str, sent: bool = True) -> None:
        super().__init__(message)
        self.sent = sent


@dataclass(frozen=True)
class Draft:
    """What the model drafted, and what the drafting cost."""

    title: str
    problem: str
    fix: str
    tests: str
    model: str
    usd_cost: str


@cache
def _filed() -> dict[str, Any]:
    return json.loads(PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))[JOB]


def settings() -> dict[str, Any]:
    """config/planner.json's health_issue, with the model the AI models configuration names for the job where
    services read configuration from the database (config/ai_models.py). The engine `none` turns drafting off."""
    from meta_harness.config import ai_models

    return ai_models.with_model(JOB, _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's health_issue. At startup: a bad one
    stops the planner, since filing with it would call the wrong model or none."""
    name = PLANNER_CONFIG_PATH.name
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{name}: no health_issue settings ({err})") from err
    if not isinstance(config.get("engine"), str) or not config["engine"]:
        raise RuntimeError(f"{name}: health_issue.engine must name one, or none to turn drafting off")
    if config["engine"] != "none" and (not isinstance(config.get("model"), str) or not config["model"]):
        raise RuntimeError(f"{name}: health_issue.model must name one")
    for key in ("max_response_tokens", "body_chars"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{name}: health_issue.{key} must be a positive whole number")


def mode(health: health_settings.Settings) -> str:
    """How suggested defects are filed now: ASK (by the File issue button), AUTOMATIC (by the sweep, when high), or
    OFF (suggestions or System health are off, so nothing is)."""
    if not health.suggestions or not health.enabled:
        return OFF
    return AUTOMATIC if health.file_issues == AUTOMATIC else ASK


def refusal(health: health_settings.Settings) -> str | None:
    """Why nothing may be filed with these settings, saying what to fix; None when filing may go on."""
    if not health.suggestions:
        return "suggestions are off, so Muxxy files nothing. Turn them on under Configuration, System health"
    if not health.enabled:
        return f"System health is off: {health_settings.off_saying(health.off_because)}"
    return None


def titles(named: list[str], with_names: bool = False) -> dict[str, str]:
    """The title of each goal and task named, by its id, so text quoted from one is replaced by the id. Empty for
    those that cannot be read. with_names: a task's short name follows its title, for a search that finds it by
    either."""
    goals = [n for n in named if n.startswith("g-")]
    tasks = [n for n in named if n.startswith("t-")]
    found: dict[str, str] = {}
    try:
        with db.session(autocommit=True) as conn:
            if goals:
                found.update(
                    conn.execute(
                        "SELECT id, title FROM planner.goal WHERE id = ANY(%s) AND title IS NOT NULL", (goals,)
                    ).fetchall()
                )
            if tasks:
                column = "concat_ws(' · ', title, name)" if with_names else "title"
                found.update(
                    conn.execute(f"SELECT id, {column} FROM tasks.task WHERE id = ANY(%s)", (tasks,)).fetchall()
                )
    except psycopg.Error as err:
        log.info("system health could not read the titles of %s, so only their quoted text is masked: %s", named, err)
    return {k: str(v) for k, v in found.items() if v}


def scrub(text: str, named: dict[str, str] | None = None) -> str:
    """Text the services logged, fit for a model and a possibly public issue: credentials, email addresses, every
    address and bare host name but the code host's, and the title of each goal and task named (by its id) taken
    out."""
    text = credentials.redact(text)[0]
    for ident, title in sorted((named or {}).items(), key=lambda item: -len(item[1])):
        if len(title.strip()) >= 4:
            text = text.replace(title, ident)
    text = EMAIL.sub("[email]", text)
    text = ADDRESS.sub(lambda m: m.group(0) if m.group(0).startswith(CODE_HOST) else "[address]", text)
    return HOST.sub(lambda m: m.group(0) if m.group(0).lower() in KEPT_HOSTS else "[host]", text)


def template(text: str, named: dict[str, str] | None = None) -> str:
    """A message as its template, scrubbed: quoted text and every word holding a digit masked, cut to
    SAMPLE_CHARS. It says what the line logs, and nothing of whom or what it named."""
    text = QUOTED.sub("'…'", scrub(text, named))
    text = DIGITS.sub(lambda m: m.group(0) if m.group(0).startswith(CODE_HOST) else "#", text)
    text = " ".join(text.split())
    return text if len(text) <= SAMPLE_CHARS else text[: SAMPLE_CHARS - 1].rstrip() + "…"


def code_around(path: str, line: int | None) -> str:
    """The lines around the one that logged the problem, numbered, from the code the planner runs; "" when the
    file is not under src/ or cannot be read."""
    if not path.startswith("src/") or ".." in PurePosixPath(path).parts:
        return ""
    try:
        lines = (REPO_ROOT / path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    at = max(1, min(line or 1, len(lines)))
    first, last = max(1, at - CODE_LINES), min(len(lines), at + CODE_LINES)
    return "\n".join(f"{n:>5}{'>' if n == at else ' '} {lines[n - 1]}" for n in range(first, last + 1))


def _when(at: Any) -> str:
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    return at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if isinstance(at, datetime) else "unknown"


def templates(problem: dict[str, Any], named: dict[str, str]) -> list[str]:
    """The problem's newest different messages, as their templates, each once."""
    kept = list(problem["row"].get("samples") or []) or [problem["message"]]
    return list(dict.fromkeys(template(m, named) for m in kept))


def _fenced(text: str) -> list[str]:
    """Text as a fenced block of the issue's description, which its own fences cannot close."""
    return ["```text", text.replace("```", "'''"), "```"]


def facts(problem: dict[str, Any]) -> list[str]:
    """What the services logged of the problem, as the issue's list: written by code, never by the model."""
    counts = problem["counts"]
    where = f"{problem['path']}:{problem['line']}" if problem["path"] and problem["line"] else problem["path"]
    named = [*problem["tasks"], *problem["goals"]]
    lines = [
        f"- Signature: `{problem['signature']}`",
        f"- Logged by: the {problem['service']}, at {problem['level']}, logger `{problem['logger'] or 'unknown'}`",
    ]
    if where:
        lines.append(f"- Where: `{where}`")
    lines += [
        f"- Counts: {counts['hour']} in the last hour, {counts['day']} in the last day, {counts['week']} in the last "
        "week",
        f"- First seen {_when(problem['first_seen'])}, last seen {_when(problem['last_seen'])}",
        f"- Priority: {problem['priority']}",
        f"- Tasks and goals named: {', '.join(named) if named else 'none'}",
    ]
    return lines


def raised(problem: dict[str, Any]) -> list[str]:
    """Where the exception the problem's newest report carried was raised (problems.frames), the innermost frame
    last. Empty when no report carried one: nothing then says why the problem happens."""
    return [str(frame) for frame in (problem.get("row") or {}).get("frames") or []]


def raised_code(problem: dict[str, Any]) -> str:
    """The lines around the innermost frame in Muxxy's own code, where a fault in Muxxy most likely is; "" when
    no frame is in Muxxy's code or the file cannot be read."""
    place = problems.own_frame(raised(problem))
    return code_around(*place) if place else ""


def find_why(problem: dict[str, Any]) -> str:
    """The Fix section of an issue whose record carried no exception, written by code: the model is shown nothing
    that says why the problem happens, and a cause it named from the logging line alone was a guess."""
    where = f"{problem['path']}:{problem['line']}" if problem["path"] and problem["line"] else problem["path"]
    calls = f"the code that calls `{where}`" if where else "the code that logs this message"
    return (
        "The line that logged this only reports the failure, and its record carried no exception. "
        f"Find why it happens first, starting from {calls}."
    )


def prompt(
    problem: dict[str, Any], code: str, chars: int, named: dict[str, str] | None = None, at_raise: str = ""
) -> prompts.Prompt:
    """The model's prompt: the facts, the messages as templates and the code around the logging line, each fenced
    and labeled as data (config/prompts/health-issue-input.txt). For a record that carried an exception, also where
    it was raised and the code there, at_raise (health-issue-exception-input.txt). What is cut for length is cut
    from the end, so the logging line's code goes first."""
    parts: dict[str, prompts.Piece] = {
        "facts": "\n".join(facts(problem)),
        "messages": "\n".join(templates(problem, named or {})),
    }
    missing = prompts.render("health-issue-no-code")
    if frames := raised(problem):
        return within(
            EXCEPTION_INPUT, chars, **parts, frames="\n".join(frames), raised=at_raise or missing, code=code or missing
        )
    return within(INPUT, chars, **parts, code=code or missing)


def within(name: str, chars: int, **parts: prompts.Piece) -> prompts.Prompt:
    """The prompt of fenced parts, at most chars long: what is cut is the end of the last parts' text, inside its
    fence, so every fence closes. A part cannot close its fence: its own fences are written with quotes."""
    room = max(0, chars - len(prompts.render(name, **dict.fromkeys(parts, "")).text))
    cut: dict[str, prompts.Piece] = {}
    for key, given in parts.items():
        text = prompts.text_of(given).replace("```", "'''")[:room]
        # A part that is a prompt stays one, so the prompt's digest covers its file.
        cut[key] = replace(given, text=text) if isinstance(given, prompts.Prompt) else text
        room -= len(text)
    return prompts.render(name, **cut)


async def draft(
    problem: dict[str, Any],
    code: str,
    transport: httpx.AsyncBaseTransport | None = None,
    named: dict[str, str] | None = None,
    at_raise: str = "",
) -> Draft:
    """One call of the health_issue job that drafts the issue's title and its Problem, Fix and Tests sections. The
    model writes the fix only for a record that carried an exception, from where it was raised and the code there
    (at_raise). For any other record nothing shown says why, so the model names no cause and code writes the Fix
    section (find_why).

    Raises:
        FilingError: The job has no model, the gateway is not set, cannot be reached after its retries, refused,
            answered what is not JSON, or the model left a part empty.
    """
    config = settings()
    explained = bool(raised(problem))
    schema = SCHEMA if explained else NO_EXCEPTION_SCHEMA
    data, model, usd_cost = await structured(
        prompts.render(SYSTEM if explained else NO_EXCEPTION_SYSTEM),
        prompt(problem, code, int(config["body_chars"]), named, at_raise),
        schema,
        transport,
        "File the issue again",
    )
    parts = {name: " ".join(str(data.get(name) or "").split()) if name == "title" else str(data.get(name) or "").strip()
             for name in schema["required"]}  # fmt: skip
    if empty := [name for name, text in parts.items() if not text]:
        raise FilingError(f"the model left {', '.join(empty)} empty. File the issue again")
    return Draft(
        title=parts["title"][:TITLE_CHARS],
        problem=parts["problem"],
        fix=parts["fix"] if explained else find_why(problem),
        tests=parts["tests"],
        model=model,
        usd_cost=usd_cost,
    )


async def structured(
    system: prompts.Prompt,
    shown: prompts.Prompt,
    schema: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None,
    again: str,
) -> tuple[dict[str, Any], str, str]:
    """One call of the health_issue job through the HTTP Gateway, with the charter and the writing rules after its
    system prompt: what the issue draft and the summary (health/summary.py) both ask. Returns the model's data, the
    model as engine:model, and what the call cost. again: what to do after a failure, ending each message.

    Raises:
        FilingError: The job has no model, the gateway is not set, cannot be reached after its retries, refused,
            answered what is not JSON, or the model did not finish.
    """
    config = settings()
    try:
        answer = await ai.ask(
            work.current(),
            "health_issue",
            f"{config.get('engine')}:{config.get('model')}",
            writing_rules.after(charter.after(system)),
            shown,
            schema,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
        )
    except errors.MuxxyError as err:
        # One error for every way the call fails (meta_harness/ai.py), said as this feature's with what to do.
        raise FilingError(ai.then(err, again), sent=getattr(err, "sent", True)) from err
    return answer.data, answer.model, answer.usd


def body(problem: dict[str, Any], drafted: Draft, repo: str, named: dict[str, str] | None = None) -> str:
    """The issue's description: the problem's summary when it has one (health/summary.py), the Problem, Fix and
    Tests sections, then what code writes: the facts, the newest message as its template, where the exception was
    raised when the record carried one, the `Paths:` line, the directories of the logging file and of the
    innermost frame in Muxxy's code, where the fault most likely is, and the `Repo:` line naming Muxxy's own repo,
    which a goal that watches the label reads as the issue's repo (jira.repos_named)."""
    places = [problem["path"], *(place[0] for place in [problems.own_frame(raised(problem))] if place)]
    directories = list(dict.fromkeys(str(PurePosixPath(path).parent) for path in places if path))
    directories = [directory for directory in directories if directory != "."]
    summary = str(problem.get("summary") or "")
    lines = [
        *([SUMMARY_HEADING, "", summary, "", NEXT_FILED, ""] if summary else []),
        "## Problem",
        "",
        drafted.problem,
        "",
        "## Fix",
        "",
        drafted.fix,
        "",
        "## Tests",
        "",
        drafted.tests,
        "",
        "## What the services logged",
        "",
        *facts(problem),
        "",
        *_fenced(templates(problem, named or {})[0]),
    ]
    if frames := raised(problem):
        lines += ["", RAISED_AT, "", *_fenced("\n".join(frames))]
    if directories:
        lines += ["", f"Paths: {', '.join(directories)}"]
    return "\n".join([*lines, "", f"Repo: {repo}"])


def _noted(problem: dict[str, Any], quiet: bool = False) -> dict[str, Any]:
    """What the issue is told of the problem, kept to compare the next sighting with. quiet: the issue was told it
    went quiet, which is said once."""
    return {"priority": problem["priority"], **problem["counts"], "quiet": quiet, "kind": problem["kind"]}


def news(then: dict[str, Any] | None, now: dict[str, Any]) -> str | None:
    """What the issue is to be told of the problem since it was last told: KIND when the sweep gave it another
    kind, ROSE when its priority changed or its day's or week's count rose by half or more, QUIET once when it is
    seen no more in a day, else None. An issue told before kinds were kept was filed for a defect."""
    if then and now.get("kind") in NOW_CALLED and now["kind"] != (then.get("kind") or rules.DEFECT):
        return KIND
    if not then or then.get("priority") != now["priority"]:
        return ROSE
    for count in ("day", "week"):
        was = int(then.get(count) or 0)
        if now[count] - was >= CHANGED_BY * max(was, 1):
            return ROSE
    if now["day"] == 0 and int(then.get("day") or 0) > 0 and not then.get("quiet"):
        return QUIET
    return None


def update_text(problem: dict[str, Any], then: dict[str, Any] | None, what: str = ROSE, summary: str = "") -> str:
    """A comment on the issue with the problem's counts now, and what they were when the issue was last told.
    summary: the problem's summary the issue was not yet given, which the comment opens with."""
    counts = problem["counts"]
    opening = {
        LINKED: "System health saw this problem again and linked it to this issue, which already names its signature.",
        ROSE: "System health sees more of this problem.",
        QUIET: "System health has not seen this problem in the last day.",
        BACK: "This problem came back after this issue was closed, so System health opened it again.",
        KIND: NOW_CALLED.get(str(problem.get("kind")), ""),
    }[what]
    lines = [
        *([f"{IN_SHORT} {summary}", ""] if summary else []),
        opening,
        "",
        f"- Counts: {counts['hour']} in the last hour, {counts['day']} in the last day, {counts['week']} in the last "
        "week",
        f"- Priority: {problem['priority']}",
        f"- Last seen {_when(problem['last_seen'])}",
    ]
    if then:
        lines.append(
            f"- At this issue's last update: {then.get('day', 0)} in a day, {then.get('week', 0)} in a week, "
            f"{then.get('priority', 'normal')} priority"
        )
    return "\n".join(lines)


def _writer(tracker: Any, health: health_settings.Settings) -> Any:
    """The System health settings' tracker, bound to their repo, project and issue type. GitHub has no issue
    types, so its adapter does not read `issue_type`.

    Raises:
        FilingError: Muxxy has no such tracker.
    """
    wanted = {"project": health.project, "issue_type": health.issue_type}
    source = Source((health.repo,), {k: v for k, v in wanted.items() if v})
    try:
        adapter = tracker.named(health.tracker, "System health's tracker") if hasattr(tracker, "named") else tracker
    except TrackerError as err:
        raise FilingError(str(err)) from err
    return adapter.bound(source) if hasattr(adapter, "bound") else adapter


def _by_ref(tracker: Any, ref: str) -> Any:
    """The tracker a filed issue's ref names, which may differ from the one the settings name now."""
    return tracker.named(scheme_of(ref), ref) if hasattr(tracker, "named") else tracker


def _url(tracker: Any, ref: str) -> str:
    try:
        return str(tracker.url(ref) or "")
    except Exception:  # noqa: BLE001 - a ref with no address is shown by itself
        return ""


async def _comment(tracker: Any, ref: str, text: str) -> None:
    """Posts a comment on the issue, redacted. Its text is code's lines and, at most, a summary that already went
    through the writing pass (health/summary.py), so it is fixed text and is not written again."""
    said = await outbound.prepare(
        text, outbound.Context(outbound.destination_of(ref), outbound.COMMENT, outbound.FIXED, redact=True)
    )
    await tracker.comment(ref, said)


async def _label(writer: Any, ref: str, labeled: bool, issue: Issue | None = None) -> None:
    """Gives the issue System health's label, or takes it off. issue: as just read, so one that has the label, or
    lacks it, is left alone; None when it was not read, since adding a label an issue has, or taking off one it
    lacks, changes nothing.

    Raises:
        TrackerError, ValueError: The tracker refused the change, or the ref is not one of its own.
    """
    if issue is not None and (health_settings.LABEL in issue.labels) is labeled:
        return
    if labeled:
        await writer.add_label(ref, health_settings.LABEL)
    else:
        await writer.remove_label(ref, health_settings.LABEL)


async def _try_label(writer: Any, signature: str, ref: str, labeled: bool, issue: Issue | None = None) -> bool | None:
    """_label, saying what to keep as the label the issue was given: labeled, or None when the tracker refused,
    so the next read of the issue tries again. A refusal is logged and never stops what called it."""
    try:
        await _label(writer, ref, labeled, issue)
    except (TrackerError, ValueError) as err:
        log.warning(
            "system health could not change the label on %s, the issue of problem %s: %s. It tries again when it "
            "next reads the issue",
            ref,
            signature,
            err,
            extra={"problem": "outside"},
        )
        return None
    return labeled


async def _relabel(writer: Any, row: dict[str, Any], issue: Issue | None = None) -> None:
    """Gives the problem's issue the label, or takes it off, when what store.labeled decides differs from what the
    issue was given last (issue_labeled). So it changes once for each change of the problem, as when it comes back
    after its fix, and a label a person added or took off in the tracker stays. An issue filed before the label was
    fixed was given nothing: it gains the label once, unless its problem is held. row: the problem's row as kept,
    updated here."""
    labeled = store.labeled(row)
    if row.get("issue_labeled") is labeled:
        return
    signature = str(row["signature"])
    given = await _try_label(writer, signature, str(row["issue_ref"]), labeled, issue)
    if given is not None:
        await asyncio.to_thread(_set, signature, issue_labeled=given)
        row["issue_labeled"] = given


async def _existing(writer: Any, health: health_settings.Settings, problem: dict[str, Any]) -> Issue | None:
    """An open issue that holds the problem's signature: the one it was filed as, else one carrying the label, or the
    one System health's issues carried while the label was a setting, whose body names it, else one filed before
    signatures included the file that names its template signature and its file. None when there is none.

    Raises:
        FilingError: The tracker's open issues could not be read, so a second issue for the signature could be
            filed by mistake.
    """
    signature = problem["signature"]
    kept = problem["row"].get("issue_ref")
    if kept:
        try:
            if (issue := await writer.read(kept)).state == "open":
                return issue
        except (TrackerError, ValueError) as err:
            log.info("system health could not read %s, the issue %s was filed as: %s", kept, signature, err)
    found: list[Issue] = []
    try:
        for label in (health_settings.LABEL, health_settings.OLD_LABEL):
            found += await writer.list_open(health.repo, label)
    except (TrackerError, ValueError) as err:
        raise FilingError(
            f"the tracker's open issues could not be read, so Muxxy cannot tell whether one already holds this "
            f"problem: {err}. File it again once the tracker answers"
        ) from err
    named = next((issue for issue in found if signature in (issue.body or "")), None)
    if named is None:
        named = next((issue for issue in found if _filed_before(problem, issue.body or "")), None)
    return named


def _filed_before(problem: dict[str, Any], body: str) -> bool:
    """Whether an issue filed before signatures included the file holds this problem: its body names the problem's
    template signature and, as where it was logged, the problem's file. Another file's problem from the same
    template files its own issue: its row took the moved row's dismissal for good, so a dismissed one files none."""
    row = problem["row"]
    template, path = str(row.get("template_signature") or ""), str(row.get("path") or "")
    if not template or template == problem["signature"] or not path:
        return False
    return f"`{template}`" in body and (f"- Where: `{path}:" in body or f"- Where: `{path}`" in body)


async def _check_tracker(writer: Any, health: health_settings.Settings) -> None:
    """Checks, before any draft is paid for, that the tracker takes the label and lists the issue type. The
    project was read by the search for an issue that holds the signature. Whether the tracker's account may write
    there is known only once it writes.

    Raises:
        FilingError: The tracker refused the label, or its project lists other issue types.
    """
    try:
        await writer.ensure_label(health.repo, health_settings.LABEL)
    except (TrackerError, ValueError) as err:
        raise FilingError(f"the tracker would not take the label {health_settings.LABEL}: {err}") from err
    choices = getattr(writer, "choices", None)
    if not health.issue_type or choices is None:
        return
    try:
        listed = {str(c.get("value")) for c in await choices("issue_type", {"project": health.project}) or []}
    except (ValueError, KeyError):
        return  # This tracker lists no issue types (GitHub has none).
    except TrackerError as err:
        raise FilingError(f"the tracker's issue types could not be read: {err}. File it again later") from err
    if listed and health.issue_type not in listed:
        raise FilingError(
            f"{health.project or health.tracker} has no issue type {health.issue_type} (it has: "
            f"{', '.join(sorted(listed))}). Pick one under Configuration, System health"
        )


def _claim(signature: str, now: datetime) -> None:
    """Holds the problem for one filing, so a second press or a sweep never files it twice. A filed problem whose
    issue is gone may be filed again.

    Raises:
        store.NotFound: No problem has that signature.
        store.Refused: It is not suggested, or a filing of it is under way.
    """
    with db.session(autocommit=True) as conn:
        # A pattern across tasks is filed only by a sysadmin's press, for a person to fix: no sweep files one.
        held = conn.execute(
            "UPDATE planner.health_problem SET filing_since = %s WHERE signature = %s "
            "AND (state = %s OR (state = %s AND issue_missing_at IS NOT NULL)) AND applies AND kind = %s "
            "AND (filing_since IS NULL OR filing_since < %s) RETURNING signature",
            (now, signature, rules.SUGGESTED, rules.FILED, rules.DEFECT, now - FILING_HOLDS),
        ).fetchone()
        if held:
            return
        row = conn.execute(
            "SELECT state, applies, applies_reason, kind, issue_missing_at FROM planner.health_problem "
            "WHERE signature = %s",
            (signature,),
        ).fetchone()
    if row is None:
        raise store.NotFound(signature)
    if row[3] != rules.DEFECT and (row[0] == rules.SUGGESTED or (row[0] == rules.FILED and row[4] is not None)):
        # Its state would let it be filed, and the sweep no longer calls it a defect.
        raise store.Refused(store.not_a_defect(row[3], "an issue is filed"))
    if not row[1]:
        why = f" ({row[2]})" if row[2] else ""
        raise store.Refused(
            f"the problem no longer applies{why}, so no issue is filed for it. "
            "Read the Muxxy Health page again for its state"
        )
    if row[0] != rules.SUGGESTED:
        raise store.Refused(
            f"the problem is {row[0]}, and only a suggested one is filed. Read the Muxxy Health page again for its state"
        )
    raise store.Refused("a filing of this problem is under way. Read the Health page again in a minute")


def _release(signature: str, claimed: datetime, failed: str) -> str | None:
    """Ends this filing's hold, and records why it failed. A hold another filing took since is left alone. Returns
    the problem's state when this hold ended, None when another filing held it."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE planner.health_problem SET filing_since = NULL, filing_tried_at = %s, filing_error = %s "
            "WHERE signature = %s AND filing_since = %s RETURNING state",
            (claimed, failed, signature, claimed),
        ).fetchone()
    return str(row[0]) if row else None


def _changed(events: Any, row: dict[str, Any], reason: str, state: str | None = None) -> None:
    """Records a change to a problem that Needs you reads (verifying.record), so Needs you and every open page read
    it again at once. row: the problem's row before the change. state: the one it moved to; None when it kept its
    state and something else changed, such as its issue's."""
    from meta_harness.health import verifying  # it imports this module

    was = str(row["state"])
    goal = str(row.get("goal_id") or "") or None
    verifying.record(events, str(row["signature"]), state or was, was, reason, goal)


def _record(
    signature: str,
    ref: str,
    url: str,
    by: str,
    noted: dict[str, Any],
    now: datetime,
    labeled: bool | None,
    told: str | None = None,
) -> None:
    """Keeps the issue on the problem, which is filed now, unless a sysadmin dismissed it meanwhile. labeled:
    whether the issue was given the label; None when the tracker refused the change, so the next read tries it
    again. told: the summary the issue was given, if any."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_problem SET state = CASE WHEN state = %s THEN %s ELSE state END, issue_ref = %s, "
            "issue_url = %s, filed_at = %s, filed_by = %s, noted = %s, noted_at = %s, issue_read_at = %s, "
            "filing_since = NULL, filing_tried_at = NULL, filing_error = NULL, draft = NULL, draft_failed_at = NULL, "
            "auto_seen_at = NULL, issue_closed_at = NULL, issue_closed_as = NULL, issue_missing_at = NULL, "
            "issue_read_error = NULL, summary_told = %s, summary_told_at = %s, comment_failed_at = NULL, "
            "issue_labeled = %s, updated_at = now() WHERE signature = %s",
            (
                rules.SUGGESTED,
                rules.FILED,
                ref,
                url,
                now,
                by,
                Jsonb(noted),
                now,
                now,
                told,
                now if told else None,
                labeled,
                signature,
            ),  # fmt: skip
        )


def _back_since(signature: str, closed: datetime) -> bool:
    """Whether the problem was logged since its issue closed, outside a deploy's restarts (store.seen_after)."""
    with db.session(autocommit=True) as conn:
        return bool(store.seen_after(conn, signature, closed))


def _set(signature: str, **values: Any) -> None:
    columns = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in values)
    with db.session(autocommit=True) as conn:
        conn.execute(
            sql.SQL("UPDATE planner.health_problem SET {} WHERE signature = %s").format(columns),
            (*[Jsonb(v) if isinstance(v, dict) else v for v in values.values()], signature),
        )


def _drafts_failed(now: datetime) -> int:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM planner.health_problem WHERE draft_failed_at > %s", (now - DRAFT_FAILURE_WAIT,)
        ).fetchone()
    return int(row[0]) if row else 0


async def _drafted(
    problem: dict[str, Any], named: dict[str, str], transport: httpx.AsyncBaseTransport | None, now: datetime
) -> tuple[Draft, bool]:
    """The problem's kept draft, or a new one, which is kept at once. Returns it and whether it was paid for now.

    Raises:
        FilingError: A draft for the problem failed in the last day, too many failed today, or this one failed.
    """
    kept = problem["row"].get("draft")
    if isinstance(kept, dict):
        try:
            return Draft(**kept), False
        except TypeError:
            pass  # A draft kept in another shape is drafted again.
    failed_at = problem["row"].get("draft_failed_at")
    if failed_at is not None and now - failed_at < DRAFT_FAILURE_WAIT:
        raise FilingError(
            f"drafting this issue failed at {_when(failed_at)}, so it is not drafted again before "
            f"{_when(failed_at + DRAFT_FAILURE_WAIT)}. Read the planner's log for why"
        )
    if await asyncio.to_thread(_drafts_failed, now) >= DRAFT_FAILURES_PER_DAY:
        raise FilingError(
            f"{DRAFT_FAILURES_PER_DAY} drafts failed in the last day, so none is tried until a day after the first. "
            "Read the planner's log for why, and check the job Write a System health issue under AI models"
        )
    code = await asyncio.to_thread(code_around, problem["path"], problem["line"])
    at_raise = await asyncio.to_thread(raised_code, problem)
    try:
        drafted = await draft(problem, code, transport, named, at_raise)
    except FilingError:
        await asyncio.to_thread(_set, problem["signature"], draft_failed_at=now)
        # Counted against the month's budget at a fixed margin: the gateway gives no cost for a failed draft.
        await asyncio.to_thread(spend.record, problem["signature"], spend.FAILED, spend.FAILED_DRAFT_USD, now)
        raise
    await asyncio.to_thread(_set, problem["signature"], draft=asdict(drafted), draft_failed_at=None)
    # Paid now, whether or not its issue is ever filed.
    await asyncio.to_thread(spend.record, problem["signature"], spend.DRAFT, drafted.usd_cost, now)
    return drafted, True


async def _settle(writer: Any, ref: str, health: health_settings.Settings) -> None:
    """Moves the new issue to its project's pick-up status and assigns it (`filings.settle`, the security alerts'
    way too). Either one refused is logged, and so is a project with no pick-up status, once: the issue is filed,
    and a person can do the rest in the tracker."""
    settled = await filings.settle(writer, ref, health.assignee)
    if settled.moved is not None:
        log.warning(
            "system health filed %s but could not move it to its project's pick-up status: %s", ref, settled.moved,
            extra={"problem": "setup", "fix_at": "config:system_health"},
        )  # fmt: skip
    if settled.unset:
        log.warning(
            "system health filed %s and could not move it to a pick-up status. %s",
            ref,
            settled.unset,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
    if settled.assigned is not None:
        log.warning(
            "system health filed %s but could not assign it to %s: %s. Pick another assignee under Configuration, "
            "System health",
            ref,
            health.assignee,
            settled.assigned,
            extra={"problem": "setup", "fix_at": "config:system_health"},
        )


async def file(
    signature: str,
    tracker: Any,
    events: Any,
    by: str,
    health: health_settings.Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Files a suggested problem as an issue, or links it to the open issue that already holds its signature.
    Returns the issue's ref, its address, and whether it was linked rather than made.

    Raises:
        store.NotFound: No problem has that signature.
        store.Refused: Suggestions or System health are off, or the problem is not suggested; the message says
            what to do.
        FilingError: It could not be drafted, or the tracker refused it.
        outbound.Blocked: The text could not be checked for credentials, so it was not posted.
    """
    now = now or datetime.now(UTC)
    health = health or await asyncio.to_thread(health_settings.current)
    if why := refusal(health):
        raise store.Refused(why)
    await asyncio.to_thread(_claim, signature, now)
    try:
        filed = await _file(signature, tracker, health, by, transport, now)
    except BaseException as err:
        state = await asyncio.to_thread(
            _release, signature, now, str(err) or "it failed in a way Muxxy did not foresee: the planner's log says why"
        )
        if state:
            # Needs you says why the filing failed.
            _changed(events, {"signature": signature, "state": state}, "its filing failed")
        raise
    events.emit("health_issue_filed", {"signature": signature, "by": by, **filed}, actor=by)
    return filed


async def _file(
    signature: str,
    tracker: Any,
    health: health_settings.Settings,
    by: str,
    transport: httpx.AsyncBaseTransport | None,
    now: datetime,
) -> dict[str, Any]:
    def read() -> dict[str, Any]:
        with db.session(autocommit=True) as conn:
            return store.one(conn, signature, now)

    problem = await asyncio.to_thread(read)
    writer = _writer(tracker, health)
    summary = str(problem.get("summary") or "") or None
    labeled = store.labeled(problem["row"])
    if issue := await _existing(writer, health, problem):
        found, told = issue.ref, None
        # The issue gains the label, or loses it, as the problem it now holds decides.
        given = await _try_label(writer, signature, found, labeled, issue)
        try:
            text = update_text(problem, problem["row"].get("noted"), LINKED, summary or "")
            await _comment(writer, found, text)
            told = summary
        except (TrackerError, ValueError, outbound.Blocked) as err:
            # Linked all the same: the issue holds the signature, and the next comment carries the counts.
            log.warning(
                "system health linked %s to %s but could not comment on it: %s",
                signature,
                found,
                err,
                extra={"problem": "outside"},
            )
        url = _url(writer, found)
        await asyncio.to_thread(_record, signature, found, url, by, _noted(problem), now, given, told)
        return {"ref": found, "url": url, "linked": True, "model": "", "usd_cost": "0"}
    await _check_tracker(writer, health)
    named = await asyncio.to_thread(titles, [*problem["tasks"], *problem["goals"]])
    drafted, paid = await _drafted(problem, named, transport, now)
    where = outbound.destination_of(health.tracker)
    title = await outbound.prepare(
        scrub(drafted.title, named), outbound.Context(where, outbound.TITLE, outbound.GENERATED, redact=True)
    )
    text = await outbound.prepare(
        scrub(body(problem, drafted, health.repo, named), named),
        outbound.Context(
            where, outbound.BODY, outbound.GENERATED, Provenance(ISSUE, model=drafted.model, by=by), redact=True
        ),
    )
    await asyncio.to_thread(spend.record, signature, spend.WRITING, spend.writing([title, text]), now)
    try:
        made = await writer.create_issue(health.repo, title, text, [health_settings.LABEL] if labeled else [])
    except (TrackerError, ValueError) as err:
        cost = (
            f" Its draft cost ${drafted.usd_cost} and is kept, so filing it again pays for no new draft."
            if paid
            else ""
        )
        raise FilingError(f"the tracker refused the issue: {err}.{cost}") from err
    await _settle(writer, made.ref, health)
    url = _url(writer, made.ref)
    await asyncio.to_thread(_record, signature, made.ref, url, by, _noted(problem), now, labeled, summary)
    # The draft's cost is recorded once, with the filing it was paid for, whichever try that was.
    return {"ref": made.ref, "url": url, "linked": False, "model": drafted.model, "usd_cost": drafted.usd_cost}


def _due(now: datetime) -> list[str]:
    """The suggested high defects a sweep files on its own, newest first, past any automatic try that failed
    within the hour, at most MOST_PER_PASS of them."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT signature FROM planner.health_problem WHERE state = %s AND kind = %s AND priority = %s "
            # One that no longer applies is filed by nobody (rules.applies).
            "AND applies AND (filing_tried_at IS NULL OR filing_tried_at < %s) "
            # A pattern across tasks (store.pattern) is never filed.
            "AND (shared_work IS NOT TRUE OR kind_chosen IS NOT NULL) ORDER BY last_seen DESC LIMIT %s",
            (rules.SUGGESTED, rules.DEFECT, rules.HIGH, now - RETRY_AFTER, MOST_PER_PASS),
        ).fetchall()
    return [row[0] for row in rows]


def _left(now: datetime) -> list[str]:
    """Marks each high defect a pass left suggested, so Needs you asks the sysadmin to file it. Returns the problems
    marked now."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "UPDATE planner.health_problem SET auto_seen_at = %s WHERE state = %s AND kind = %s AND priority = %s "
            "AND applies AND auto_seen_at IS NULL AND (shared_work IS NOT TRUE OR kind_chosen IS NOT NULL) "
            "RETURNING signature",
            (now, rules.SUGGESTED, rules.DEFECT, rules.HIGH),
        ).fetchall()
    return [str(row[0]) for row in rows]


async def file_due(
    tracker: Any,
    events: Any,
    health: health_settings.Settings,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> list[str]:
    """With `file_issues` automatic, files each suggested high defect. Returns the refs filed. One that fails is
    logged and tried again after RETRY_AFTER; each left unfiled is marked and recorded, for Needs you."""
    now = now or datetime.now(UTC)
    if mode(health) != AUTOMATIC:
        return []
    refs: list[str] = []
    for signature in await asyncio.to_thread(_due, now):
        try:
            filed = await file(signature, tracker, events, AUTOMATIC, health, transport, now)
        except store.Refused:
            continue  # It changed since it was read: a sysadmin dismissed it, or a filing is under way.
        except (store.NotFound, FilingError, outbound.Blocked) as err:
            log.error(
                "system health could not file problem %s: %s. It is tried again in an hour",
                signature,
                err,
                extra={"problem": "outside"},
            )
            continue
        except Exception as err:  # noqa: BLE001 - one problem's failure never ends the pass
            log.error(
                "system health failed filing problem %s: %s: %s. It is tried again in an hour",
                signature,
                type(err).__name__,
                err,
                extra={"problem": "defect"},
            )
            continue
        refs.append(filed["ref"])
    for signature in await asyncio.to_thread(_left, now):
        _changed(events, {"signature": signature, "state": rules.SUGGESTED}, "automatic filing left it unfiled")
    return refs


def _followed() -> list[str]:
    """The problems whose issue is read: each filed or fixing one, and each dismissed because its issue was closed,
    which its reopening brings back."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT signature FROM planner.health_problem WHERE issue_ref IS NOT NULL AND (state = ANY(%s) OR "
            "(state = %s AND dismissed_reason = %s AND dismissed_until IS NULL))",
            ([rules.FILED, rules.FIXING], rules.DISMISSED, CLOSED_REASON),
        ).fetchall()
    return [row[0] for row in rows]


def _held_by_goal(ref: str) -> bool:
    """Whether a goal holds the issue: its close is that goal's work, not a person's choice."""
    from meta_harness.planner import store as planner_store

    with db.session(autocommit=True) as conn:
        return planner_store.link(conn, ref) is not None


def dismiss_closed(events: Any, signature: str, now: datetime, goal_id: str | None = None) -> bool:
    """Dismisses for good a problem whose issue a person closed as won't do, and records the move. goal_id: the
    goal the record names when the row no longer names one. False when the problem is gone or may not be
    dismissed, so nothing moved. Filing's reading of an issue and a fix's regression both close this way."""
    with db.session(autocommit=True) as conn:
        try:
            moved = store.dismiss(conn, signature, "good", CLOSED_REASON, "the tracker", now)
        except (store.NotFound, store.Refused):
            return False
    row = {"signature": moved.signature, "state": moved.was, "goal_id": goal_id or moved.goal_id}
    _changed(events, row, "a person closed its issue as won't do", rules.DISMISSED)
    return True


def _reopened(signature: str) -> bool:
    """A problem dismissed because a person closed its issue, which is open again: filed again. Returns whether it
    moved."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE planner.health_problem SET state = %s, dismissed_for = NULL, dismissed_until = NULL, "
            "dismissed_reason = NULL, dismissed_by = NULL, dismissed_at = NULL, issue_closed_at = NULL, "
            "issue_closed_as = NULL, updated_at = now() WHERE signature = %s AND state = %s RETURNING signature",
            (rules.FILED, signature, rules.DISMISSED),
        ).fetchone()
    return row is not None


async def _read(writer: Any, problem: dict[str, Any], now: datetime, events: Any = None) -> str | None:
    """Reads the problem's issue when it is due, and records what it found. Each change Needs you reads, such as a
    close, a reopening or an issue gone from the tracker, is recorded on `events`. Returns what follow does next:
    None to go on, or "stop" when the issue is not to be told anything this pass."""
    row, signature, ref = problem["row"], problem["signature"], str(problem["row"]["issue_ref"])
    failed = row.get("issue_read_error") or row.get("issue_missing_at")
    every = READ_FAILED_EVERY if failed else READ_EVERY
    if row.get("issue_read_at") is not None and now - row["issue_read_at"] < every:
        return "stop" if row["state"] != rules.FILED or row.get("issue_missing_at") else None
    try:
        issue = await writer.read(ref)
    except (TrackerError, ValueError) as err:
        gone = isinstance(err, TrackerError) and err.status == 404
        missing = row.get("issue_missing_at") or (now if gone else None)
        await asyncio.to_thread(_set, signature, issue_read_at=now, issue_read_error=str(err), issue_missing_at=missing)
        if missing and not row.get("issue_missing_at"):
            _changed(events, row, "its issue is gone from the tracker")
        log.warning(
            "system health could not read %s, the issue of problem %s: %s. It reads it again in a day",
            ref,
            signature,
            err,
            extra={"problem": "outside"},
        )
        return "stop"
    await asyncio.to_thread(_set, signature, issue_read_at=now, issue_read_error=None, issue_missing_at=None)
    if row.get("issue_missing_at"):
        _changed(events, row, "its issue is in the tracker again")
    row.update(issue_missing_at=None, issue_read_error=None)
    if issue.state == "open":
        # Read now, so the change is made only when its labels differ from what the problem decides.
        await _relabel(writer, row, issue)
    if row["state"] == rules.DISMISSED:
        if issue.state == "open" and await asyncio.to_thread(_reopened, signature):
            _changed(events, row, "a person opened its issue again", rules.FILED)
        return "stop"
    if issue.state == "open":
        if row.get("issue_closed_at"):
            # A person opened it again: it is told what changes, as before.
            await asyncio.to_thread(_set, signature, issue_closed_at=None, issue_closed_as=None)
            row.update(issue_closed_at=None, issue_closed_as=None)
            _changed(events, row, "a person opened its issue again")
        return None
    if not row.get("issue_closed_at"):
        if issue.closed_as == CLOSED_WONT_DO and not await asyncio.to_thread(_held_by_goal, ref):
            await asyncio.to_thread(dismiss_closed, events, signature, now)
            return "stop"
        # Closed as done, or by a goal's work: the problem stays filed, and its coming back reopens the issue.
        closed_as = issue.closed_as or "done"
        await asyncio.to_thread(_set, signature, issue_closed_at=now, issue_closed_as=closed_as)
        row.update(issue_closed_at=now, issue_closed_as=closed_as)
        _changed(events, row, f"its issue was closed as {closed_as}")
    return None


async def _told(writer: Any, problem: dict[str, Any], text: str, summary: str, now: datetime) -> None:
    """Posts a comment on the problem's issue, and keeps the summary it carried as the one the issue was given."""
    signature, ref = problem["signature"], str(problem["row"]["issue_ref"])
    await _comment(writer, ref, text)
    told = {"summary_told": summary, "summary_told_at": now} if summary else {}
    await asyncio.to_thread(_set, signature, comment_failed_at=None, **told)


async def follow(tracker: Any, now: datetime | None = None, events: Any = None) -> int:
    """For each filed problem: reads its issue (hourly, or daily once a read failed), and tells it what changed,
    with a summary it was not yet given. Each change to a problem that Needs you reads is recorded on `events`.
    Returns how many comments it posted. One that fails is logged and tried at the next sweep."""
    now = now or datetime.now(UTC)
    posted = 0
    for signature in await asyncio.to_thread(_followed):

        def read(signature: str = signature) -> dict[str, Any]:
            with db.session(autocommit=True) as conn:
                return store.one(conn, signature, now)

        try:
            problem = await asyncio.to_thread(read)
        except store.NotFound:
            continue
        row = problem["row"]
        ref = str(row["issue_ref"])
        writer = _by_ref(tracker, ref)
        try:
            if await _read(writer, problem, now, events) == "stop" or row["state"] == rules.FIXING:
                # A fixing problem's issue is read, so a close or a deletion is seen, and told nothing: its goal
                # is working it.
                continue
            refused = row.get("comment_failed_at")
            if refused is not None and now - refused < COMMENT_FAILED_WAIT:
                # The tracker refused its last comment: none is tried again for a day.
                continue
            # A summary the issue was not given yet (one that qualifies now) rides on the next comment, at most one
            # a day. One an issue filed before summaries lacks only rides; any other is posted by itself (IN_SHORT)
            # when no comment is due.
            summary, told = str(problem.get("summary") or ""), row.get("summary_told")
            told_at = row.get("summary_told_at")
            fresh = told_at is None or now - told_at >= COMMENT_EVERY
            untold = summary if summary and summary != told and fresh else ""
            closed = row.get("issue_closed_at")
            if closed is not None:
                if problem["row"]["last_seen"] <= closed or not await asyncio.to_thread(_back_since, signature, closed):
                    continue
                # It came back after its issue closed: the issue opens again and says so, with the label its
                # problem decides on first, so a goal that watches the label never takes up a held one.
                await _relabel(writer, row)
                await writer.set_status(ref, TODO)
                await _told(writer, problem, update_text(problem, row.get("noted"), BACK, untold), untold, now)
                await asyncio.to_thread(
                    _set, signature, issue_closed_at=None, issue_closed_as=None, noted=_noted(problem), noted_at=now
                )
                _changed(events, row, "it came back, so its issue was opened again")
                posted += 1
                continue
            noted_at = row.get("noted_at")
            recent = noted_at is not None and now - noted_at < COMMENT_EVERY
            what = None if recent else news(row.get("noted"), _noted(problem))
            if what is None:
                if untold and told != BEFORE_SUMMARIES:
                    await _told(writer, problem, f"{IN_SHORT} {untold}", untold, now)
                    posted += 1
                continue
            await _told(writer, problem, update_text(problem, row.get("noted"), what, untold), untold, now)
            await asyncio.to_thread(_set, signature, noted=_noted(problem, quiet=what == QUIET), noted_at=now)
            posted += 1
        except (TrackerError, ValueError, outbound.Blocked) as err:
            # Every comment on the issue waits a day, so a refusing tracker costs nothing each sweep.
            await asyncio.to_thread(_set, signature, comment_failed_at=now)
            log.warning(
                "system health could not tell %s of problem %s: %s. It tries again in a day",
                ref,
                signature,
                err,
                extra={"problem": "outside"},
            )
    return posted


async def sweep(tracker: Any, events: Any, host: Any = None) -> None:
    """System health's filing pass (`_sweep`), as the deployment's own work: its keys pay for the drafts and the
    summaries the pass writes. With no payer named, each of those model calls was refused (user_keys.NoPayer), so
    production wrote no summary at all (2026-12-05)."""
    with work.Work.for_deployment("Muxxy Health").run():
        await _sweep(tracker, events, host)


async def _sweep(tracker: Any, events: Any, host: Any = None) -> None:
    """System health's filing pass, after the problems are worked out: moves each problem on by the work on its
    issue, and each merged fix toward verified or regressed (health/verifying.py), files what `file_issues` automatic
    files, starts what `auto_start` starts (health/starting.py), writes the summaries due (health/summary.py), then
    tells each filed issue what changed, whatever
    the settings say now. host: the code host the deploys are read from. Never raises: a failure is logged and tried at the next pass."""
    from meta_harness.health import verifying

    try:
        # A goal that takes in a problem's issue moves it to fixing, its issue's task's merge to fix merged, and a
        # task that ended with none back to filed, held for a sysadmin, before the issue is read below.
        await asyncio.to_thread(verifying.follow_tasks, events)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error(
            "system health could not close out its ended goals this pass: %s. It tries at the next",
            err,
            extra={"problem": "defect"},
        )
    try:
        await verifying.advance(tracker, events, host)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error(
            "system health could not move its merged fixes on this pass: %s. It tries at the next",
            err,
            extra={"problem": "defect"},
        )
    try:
        health = await asyncio.to_thread(health_settings.current)
        if not refusal(health):
            await file_due(tracker, events, health)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        # Every failure a filing can meet is caught where it happens: one reaching here is Muxxy's.
        log.error(
            "system health could not file its issues this pass: %s. It tries at the next",
            err,
            extra={"problem": "defect"},
        )
    try:
        # Then a sysadmin goal on each filed high defect the automatic start's limits let start (health/starting.py).
        from meta_harness.health import starting

        health = await asyncio.to_thread(health_settings.current)
        await asyncio.to_thread(starting.run, events, health)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error(
            "system health could not start its fixes on its own this pass: %s. It tries at the next",
            err,
            extra={"problem": "defect"},
        )
    try:
        # Then the summaries due (health/summary.py), before the issues are told what changed, so a new one rides
        # on the comment.
        from meta_harness.health import summary

        health = await asyncio.to_thread(health_settings.current)
        await summary.run(events, health)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error(
            "system health could not write its summaries this pass: %s. It tries at the next",
            err,
            extra={"problem": "defect"},
        )
    try:
        await follow(tracker, events=events)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error(
            "system health could not follow its issues this pass: %s. It tries at the next",
            err,
            extra={"problem": "defect"},
        )
