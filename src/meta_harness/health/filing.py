"""Filing one of Muxxy's own defects as an issue, once for its signature (docs/technical-design.md).

A suggested defect is filed when a sysadmin presses File issue, or, with `file_issues` set to `automatic`, when a
sweep finds it high. `suggestions` off, or System health off (a setting that is not safe to default is bad or
unset), files nothing: the refusal says which setting and where to fix it.

Filing looks first for an open issue that already holds the signature: the one the problem was filed as, else one
carrying System health's label, or the one it carried while the label was a setting, whose body names the
signature, or, for an issue filed before signatures included the file, its template signature and its file. When it
finds one, it links the problem to it and comments with the new counts, and checks nothing. Otherwise it checks the
tracker can take the issue (its label, its issue type), then the problem's code is checked (health/assess.py): one
call says what the logging line reports, whether that is a fault in Muxxy, and, for a bug, drafts the title and the
Problem, Fix and Tests sections. Automatic filing files only a bug: a check that found no fault, or could not tell,
files nothing, and a pass leaves that problem alone until it is due for another check. A sysadmin's File issue always
files, and the issue says what the check found. Code writes what the line reports under "In short", the code the
check cites, the facts, one message as its template, and the `Paths:` and `Repo:` lines: the repo is Muxxy's own, so
a goal that watches the label places the issue there without asking a model. The check is kept on the problem, so a
retry never pays for another.

What the services logged may reach a public repo, so before the model or the issue sees it, credentials, email
addresses, addresses other than the code host's, and the titles of the goals and tasks it names are taken out,
and the issue quotes one message as its template, with quoted text and every word holding a digit masked but a
route or a file's path, which holds nothing private. Every text goes through `outbound.prepare` with redaction
forced on. The issue is created in the System health settings' tracker and project, as their issue type (Jira:
GitHub has no issue types, so it is not used there), through the issue builder (planner/issue_builder.py): once for
the problem's signature (filings.once), so a try whose answer from the tracker was lost files no second issue, then
moved to the project's pick-up status and assigned to their assignee. It carries System health's label
(settings.LABEL), which the Self-healing system goal watches and fixes, unless the problem waits for a sysadmin, as
store.labeled decides: such as one the health code logged, or one that came back after a deployed fix. A sysadmin's
press of "Send to the self-healing goal" (store.send) lifts that wait, and `send` gives the issue the label at once.

While a problem is filed, `follow` reads its issue and tells it what changed, whatever the settings say now:
at most once a day, only when the problem's priority changed or its counts rose by half, and once when it goes
quiet. An issue closed as work that will not be done, by a person and with no goal holding it, dismisses the
problem for good; reopened, the problem is filed again. Any other close keeps the problem filed with its issue
marked closed. The problem coming back is checked once for that close: a bug reopens the issue with a comment, and
any other answer leaves it closed, which a sysadmin's File issue opens again. An issue that cannot be read is
read once a day after that, and one that is gone is offered to be filed again. When what store.labeled decides
changes, the open issue gains the label or loses it, once for each change, so a label a person adds or takes off by
hand stays; an issue filed before the label was fixed gains it once, unless its problem is held.

A problem logged again after a plan of the Self-healing system goal left its issue out is checked again, once for
each leave-out (back_from_left_out): a bug has its issue written again and taken back into the goal; any other
answer leaves it out.

A problem's summary opens its issue's body under "In short": what its check says the line reports, else
health/summary.py's. One written or rewritten after the issue was filed rides on the next comment; the first one an
issue gets is posted by itself when no comment is due.
"""

import asyncio
import json
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import PurePosixPath
from typing import Any
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import charter, db, display, issue_text, outbound
from meta_harness import problems, prompts
from meta_harness.health import ask_audit, assess, authorization, decision_store, deploys, replay_guard, rules, store
from meta_harness.health.decisions import GENERATION, REASSESS, REGRESSION, Record
from meta_harness.health import settings as health_settings
from meta_harness.outbound import credentials
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import filings, issue_builder, own_edits
from meta_harness.planner import store as planner_store
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness.tasks import store as task_store
from meta_harness.trackers.base import CLOSED_WONT_DO, DONE, TODO, Issue, Source, TrackerError, scheme_of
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
# Who System health acts as when it takes an issue back into a goal.
MUXXY_HEALTH = "Muxxy Health"
MOST_PER_PASS = 3
# How long a filing under way holds the problem before another may start: longer than any filing takes.
FILING_HOLDS = timedelta(minutes=10)
# How often a filed problem's issue is read, and how often once a read failed or it was not found.
READ_EVERY = timedelta(hours=1)
READ_FAILED_EVERY = timedelta(days=1)
# How many lines of code on each side of the innermost frame in Muxxy's code the check reads (raised_code).
CODE_LINES = 20
TITLE_CHARS = 120
# The most of one message the issue quotes, as its template.
SAMPLE_CHARS = 200
# Who filed a problem when no sysadmin pressed File issue.
AUTOMATIC = "automatic"
# How a problem's filing key starts (filings.once): the signature follows.
FILING_KEY = authorization.PREFIX
# What dismisses a problem whose issue a person closed as work that will not be done.
CLOSED_REASON = "closed in the tracker"
# How filing is done for the Needs you list: by the File issue button, by the sweep, or not at all.
ASK, OFF = "ask", "off"
# What a comment on a filed issue says: linked to it, risen or changed, gone quiet, back after its close, its kind
# changed, or opened again by a sysadmin after its check left it closed.
LINKED, ROSE, QUIET, BACK, KIND, REOPENED = "linked", "rose", "quiet", "back", "kind", "reopened"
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
    f"Next: the goal that watches the {health_settings.LABEL} label fixes this issue. An issue without the label "
    "waits for a sysadmin."
)

# Where code may link to: the code host's own pages. Every other address in a message is taken out.
CODE_HOST = problems.CODE_HOST
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ADDRESS = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"<>]+")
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

# What the issue's description says above the frames.
RAISED_AT = "Where the exception was raised, the innermost frame last:"


class FilingError(errors.OutsideError, RuntimeError):
    """The problem could not be checked, or its issue could not be filed. The message says why and what to do. sent: whether a model call
    went out, so it may have been paid for."""

    def __init__(self, message: str, sent: bool = True) -> None:
        super().__init__(message)
        self.sent = sent


@cache
def _filed() -> dict[str, Any]:
    return json.loads(PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))[JOB]


def settings() -> dict[str, Any]:
    """config/planner.json's health_issue, the job that writes System health's summaries (health/summary.py), with
    the model the AI models configuration names for the job where services read configuration from the database
    (config/ai_models.py). The engine `none` turns summaries off."""
    from meta_harness.config import ai_models

    return ai_models.with_model(JOB, _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's health_issue. At startup: a bad one
    stops the planner, since a summary written with it would call the wrong model or none."""
    name = PLANNER_CONFIG_PATH.name
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{name}: no health_issue settings ({err})") from err
    if not isinstance(config.get("engine"), str) or not config["engine"]:
        raise RuntimeError(f"{name}: health_issue.engine must name one, or none to turn summaries off")
    if config["engine"] != "none" and (not isinstance(config.get("model"), str) or not config["model"]):
        raise RuntimeError(f"{name}: health_issue.model must name one")
    for key in ("max_response_tokens", "body_chars"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{name}: health_issue.{key} must be a positive whole number")


# Why nothing is filed while the check has no model: Muxxy files only a problem it checked (health/assess.py).
CHECKS_OFF = (
    "the job Check a System health problem has no model, and Muxxy files only problems it has checked. Pick a model "
    "for it under Configuration, AI models"
)


def mode(health: health_settings.Settings) -> str:
    """How suggested defects are filed now: ASK (by the File issue button), AUTOMATIC (by the sweep, when high), or
    OFF (suggestions or System health are off, or checks are, so nothing is: Muxxy files only what it checked)."""
    if not health.suggestions or not health.enabled or assess.off():
        return OFF
    return AUTOMATIC if health.file_issues == AUTOMATIC else ASK


def refusal(health: health_settings.Settings) -> str | None:
    """Why nothing may be filed with these settings, saying what to fix; None when filing may go on."""
    if not health.suggestions:
        return "suggestions are off, so Muxxy files nothing. Turn them on under Configuration, System health"
    if not health.enabled:
        return f"System health is off: {health_settings.off_saying(health.off_because)}"
    if assess.off():
        return CHECKS_OFF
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
                found.update(planner_store.titles(conn, goals))
            if tasks:
                found.update(task_store.titles(conn, tasks, with_names))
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
    """A message as its template, scrubbed: quoted text and every word holding a digit masked, but a route or a
    file's path (problems.KEPT_WORD), cut to SAMPLE_CHARS. It says what the line logs and which code it names, and
    nothing of whom or what it named. A problem's signature is made from the same masking (problems.masked)."""
    text = problems.masked(scrub(text, named))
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


def when(at: Any) -> str:
    """A time as System health's issues, notes and reasons write it: in the display setting's time zone, which it
    names, since a tracker's reader may be in any time zone. "unknown" for none."""
    return display.date_time(at, zone_name=True) if isinstance(at, str | datetime) and at else "unknown"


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
        f"- First seen {when(problem['first_seen'])}, last seen {when(problem['last_seen'])}",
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


async def structured(
    system: prompts.Prompt,
    shown: prompts.Prompt,
    schema: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None,
    again: str,
    job: str = JOB,
    config: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, str]:
    """One call of a System health job through the HTTP Gateway, with the charter and the writing rules after its
    system prompt: what the check of a problem's code (health/assess.py, the health_check job, with its config) and
    the summary (health/summary.py, this module's health_issue job) both ask. Returns the model's data, the model as
    engine:model, and what the call cost. again: what to do after a failure, ending each message.

    Raises:
        FilingError: The job has no model, the gateway is not set, cannot be reached after its retries, refused,
            answered what is not JSON, or the model did not finish.
    """
    config = config or settings()
    try:
        answer = await ai.ask(
            work.current(),
            job,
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


# What an issue a sysadmin filed after a check that found no fault, or could not tell, asks for in place of a fix
# and a test the check did not write.
FIND_FIRST = "Find out first whether this is a fault in Muxxy, starting from the code the check cites."
TEST_ONCE_KNOWN = "Once the fault is known, write the test that fails before the fix and passes after it."


def body(problem: dict[str, Any], found: "assess.Check", repo: str, named: dict[str, str] | None = None) -> str:
    """The issue's description, built from the check of its code (health/assess.py): what the line reports under
    "In short" (the problem's summary, store._shown) with the next step, the code the check cites, then the
    Problem, Fix and Tests sections it drafted for a bug. For a check that found no fault, or could not tell, which a
    sysadmin filed all the same: what it found, then a Fix and a Tests section code writes. Then what code writes:
    the facts, the newest message as its template, where the exception was raised when the record carried one, the
    `Paths:` line, the directories of the logging file, of the innermost frame in Muxxy's code and of the code a bug's
    check cites, where the fault most likely is, and the `Repo:` line naming Muxxy's own repo, which a goal that
    watches the label reads as the issue's repo (jira.repos_named)."""
    places = [problem["path"], *(place[0] for place in [problems.own_frame(raised(problem))] if place)]
    if found.bug:
        places += [cite.split(":")[0] for cite in found.cites]
    directories = list(dict.fromkeys(str(PurePosixPath(path).parent) for path in places if path))
    directories = [directory for directory in directories if directory != "."]
    summary = str(problem.get("summary") or found.reports)
    lines = [SUMMARY_HEADING, "", summary, "", NEXT_FILED, ""]
    if found.bug:
        lines += ["## Code the check cites", "", *assess.cited(found), ""] if found.cites else []
        lines += ["## Problem", "", found.problem, "", "## Fix", "", found.fix, "", "## Tests", "", found.tests]
    else:
        lines += ["## What Muxxy's check found", "", *assess.found_text(found), "", "## Fix", "", FIND_FIRST, ""]
        lines += ["## Tests", "", TEST_ONCE_KNOWN]
    lines += ["", "## What the services logged", "", *facts(problem), "", *_fenced(templates(problem, named or {})[0])]
    if frames := raised(problem):
        lines += ["", RAISED_AT, "", *_fenced("\n".join(frames))]
    if directories:
        lines += ["", issue_text.paths_line(directories)]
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
        REOPENED: "This problem came back after this issue was closed, and a sysadmin opened it again.",
    }[what]
    lines = [
        *([f"{IN_SHORT} {summary}", ""] if summary else []),
        opening,
        "",
        f"- Counts: {counts['hour']} in the last hour, {counts['day']} in the last day, {counts['week']} in the last "
        "week",
        f"- Priority: {problem['priority']}",
        f"- Last seen {when(problem['last_seen'])}",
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


def _returned(ref: str, goal_id: str) -> bool:
    with db.session() as conn:
        link = planner_store.link(conn, ref)
        return bool(link and link["goal_id"] == goal_id and not link["dropped"])


async def _filing_found(tracker: Any, request: authorization.Pending) -> bool:
    """Find the original filing, even if a person removed its label or the decision expired."""
    lookup = request.lookup
    if not lookup.get("tracker"):
        return False
    writer = tracker.named(lookup["tracker"]) if hasattr(tracker, "named") else tracker
    if request.step == "ensure-label":
        return await writer.label_ready(request.target, health_settings.LABEL)
    repo = lookup["repo"]
    if hasattr(writer, "bound"):
        writer = writer.bound(Source((repo,), {"project": lookup["project"]}))
    matches = [issue for issue in await writer.list_open(repo, None) if filings._marked(issue.body, request.target)]
    if len(matches) != 1:
        return False
    # The builder saves the filing and the repair link together. No new work runs under this identity.
    await asyncio.to_thread(authorization.recover_create, request, matches[0].ref)
    return True


async def _confirmed(tracker: Any, request: authorization.Pending) -> bool:
    """Only positive evidence settles a lost reply. Absence can mean a delayed write or a person's edit."""
    ref, step = request.target, request.step
    if step in ("create", "ensure-label"):
        return await _filing_found(tracker, request)
    if step.startswith("return:"):
        return await asyncio.to_thread(_returned, ref, step.split(":")[1])
    writer = _by_ref(tracker, ref)
    if step.startswith("comment:"):
        marker = request.lookup.get("marker")
        return bool(marker) and await writer.has_comment(ref, marker) is True
    if step in ("assign", "goal-assign"):
        expected = request.lookup.get("assignee")
        return bool(expected) and await writer.assignee(ref) == expected
    issue = await writer.read(ref)
    if issue.ref != ref:
        return False
    if step == "label":
        return health_settings.LABEL in issue.labels
    if step.startswith("unlabel:"):
        return health_settings.LABEL not in issue.labels
    if step.startswith(f"verification:{DONE}:"):
        return issue.state == "closed" and issue.closed_as != CLOSED_WONT_DO
    if step.startswith(f"verification:{TODO}:"):
        return issue.state == "open"
    return step in ("move", "return-move") and issue.state == "open" and not issue.awaits_status


async def reconcile(tracker: Any) -> None:
    """Check the original requests before selecting new work. Never send from this pass."""
    for request in await asyncio.to_thread(authorization.pending):
        try:
            confirmed = await _confirmed(tracker, request)
        except Exception:  # noqa: BLE001 - one unreadable issue cannot hide another lost reply
            confirmed = False
        if await asyncio.to_thread(authorization.checked, request, confirmed):
            log.error(
                "System health cannot confirm the %s request for %s. Check the tracker before making another change.",
                request.step.partition(":")[0],
                request.target,
                extra={"problem": "outside"},
            )


async def _comment(tracker: Any, ref: str, text: str) -> None:
    """Posts a comment on the issue, redacted. Its text is code's lines and, at most, a summary that already went
    through the writing pass (health/summary.py), so it is fixed text and is not written again."""
    step = f"comment:{assess.digest(text)}"
    marker = ""
    if (permit := authorization.active()) and permit.record:
        marker = f"Health update: {uuid4()}"
        text = f"{text}\n\n{marker}"
    said = await outbound.prepare(
        text, outbound.Context(outbound.destination_of(ref), outbound.COMMENT, outbound.FIXED, redact=True)
    )
    if await authorization.start(ref, step, marker=marker):
        try:
            await tracker.comment(ref, said)
        except TrackerError as err:
            if not err.retryable:
                await authorization.finish(ref, step, done=False)
            raise
        await authorization.finish(ref, step)


async def _label(writer: Any, ref: str, labeled: bool, issue: Issue | None = None) -> None:
    """Gives the issue System health's label, or takes it off. issue: as just read, so one that has the label, or
    lacks it, is left alone; None when it was not read, since adding a label an issue has, or taking off one it
    lacks, changes nothing.

    Raises:
        TrackerError, ValueError: The tracker refused the change, or the ref is not one of its own.
    """
    permit = authorization.active()
    if permit and permit.record and issue is None:
        await authorization.before()
        issue = await writer.read(ref)
    if permit and permit.record and (issue is None or issue.ref != ref or (labeled and issue.state != "open")):
        raise authorization.Stale()
    step = "label" if labeled else "unlabel"
    if not await authorization.start(ref, step):
        if issue and (health_settings.LABEL in issue.labels) != labeled:
            raise authorization.Stale()
        return
    try:
        if issue is None or (health_settings.LABEL in issue.labels) != labeled:
            if labeled:
                await writer.add_label(ref, health_settings.LABEL)
            else:
                await writer.remove_label(ref, health_settings.LABEL)
    except TrackerError as err:
        if not err.retryable:
            await authorization.finish(ref, step, done=False)
        raise
    await authorization.finish(ref, step)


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


async def send(tracker: Any, row: dict[str, Any]) -> None:
    """Gives a sent problem's issue System health's label now (store.send), rather than at its next read, and keeps
    that it did (issue_labeled). row: the problem's row as send left it.

    Raises:
        FilingError: The tracker refused the label. The row still says the issue is to have it, so the next read of
            the issue gives it (_relabel).
    """
    ref = str(row["issue_ref"])
    permit = authorization.active() or await asyncio.to_thread(
        authorization.obtain, row["signature"], "send", manual=True
    )
    if permit.record and (permit.action != "send" or permit.record.issue != ref or not store.labeled(row)):
        raise authorization.Stale()
    try:
        with authorization.working(permit):
            await _label(_by_ref(tracker, ref), ref, True)
    except (TrackerError, ValueError) as err:
        if permit.record and (not isinstance(err, TrackerError) or err.retryable):
            raise FilingError(f"Muxxy will check whether the tracker added the label to {ref}.") from err
        raise FilingError(
            f"the tracker refused the label on {ref}: {err}. Muxxy adds it when it next reads the issue"
        ) from err
    await asyncio.to_thread(_set, str(row["signature"]), issue_labeled=True)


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
            await authorization.before()
            if (issue := await writer.read(kept)).state == "open":
                return issue
        except (TrackerError, ValueError) as err:
            log.info("system health could not read %s, the issue %s was filed as: %s", kept, signature, err)
    found: list[Issue] = []
    try:
        for label in (health_settings.LABEL, health_settings.OLD_LABEL):
            await authorization.before()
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
    """Checks, before any check of the problem's code is paid for, that the tracker takes the label and lists the
    issue type. The project was read by the search for an issue that holds the signature. Whether the tracker's
    account may write there is known only once it writes.

    Raises:
        FilingError: The tracker refused the label, or its project lists other issue types.
    """
    try:
        if await authorization.start(health.repo, "ensure-label"):
            try:
                await writer.ensure_label(health.repo, health_settings.LABEL)
            except TrackerError as err:
                if not err.retryable:
                    await authorization.finish(health.repo, "ensure-label", done=False)
                raise
            await authorization.finish(health.repo, "ensure-label")
    except (TrackerError, ValueError) as err:
        raise FilingError(f"the tracker would not take the label {health_settings.LABEL}: {err}") from err
    choices = getattr(writer, "choices", None)
    if not health.issue_type or choices is None:
        return
    await authorization.before()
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


def _claim(
    signature: str,
    now: datetime,
    by: str = "",
    config: health_settings.Settings | None = None,
    expected: Record | None = None,
) -> authorization.Permit:
    """Holds the problem for one filing, so a second press or a sweep never files it twice. A filed problem whose
    issue is gone may be filed again, and so may one whose closed issue came back and its check left it closed
    (store.reopens), which opens that issue again.

    Raises:
        store.NotFound: No problem has that signature.
        store.Refused: It is not suggested, or a filing of it is under way.
    """
    with db.session() as conn:
        action = "assess" if expected and expected.step.claim == "assess" else "file"
        permit = authorization.claim(conn, signature, action, manual=by != AUTOMATIC, config=config, expected=expected)
        # A pattern across tasks is filed only by a sysadmin's press, for a person to fix: no sweep files one.
        held = conn.execute(
            "UPDATE planner.health_problem SET filing_since = %s WHERE signature = %s "
            "AND (state = ANY(%s) OR (state = %s AND (issue_missing_at IS NOT NULL OR (issue_closed_at IS NOT NULL "
            "AND assessment->>'closed' IS NOT NULL AND assessment->>'verdict' <> %s)))) AND (applies OR %s) AND kind = %s "
            "AND (filing_since IS NULL OR filing_since < %s) RETURNING signature",
            (
                now,
                signature,
                [rules.FILED, rules.FIXING] if permit.issue_to_check else [rules.SUGGESTED],
                rules.FILED,
                rules.BUG,
                bool(permit.record),
                rules.DEFECT,
                now - FILING_HOLDS,
            ),
        ).fetchone()
        if held:
            if permit.record is None and permit.run_id is None:
                ask_audit.filing_claim(conn, signature, now, automatic=by == AUTOMATIC)
            return replace(permit, claimed=now)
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


def _release(signature: str, claimed: datetime, failed: str | None, *, tried: bool = True) -> str | None:
    """Ends this filing's hold, and records why it failed: None for a filing its check stopped, which did not fail.
    A hold another filing took since is left alone. Returns the problem's state when this hold ended, None when
    another filing held it."""
    with db.session() as conn:
        row = conn.execute(
            "UPDATE planner.health_problem SET filing_since = NULL, filing_tried_at = %s, filing_error = %s "
            "WHERE signature = %s AND filing_since = %s RETURNING state",
            (claimed if tried else None, failed, signature, claimed),
        ).fetchone()
        if row:
            ask_audit.filing_finished(
                conn, signature, claimed, "failed" if failed else "no_issue" if tried else "withdrawn"
            )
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
    permit = authorization.active()
    guarded = bool(permit and (permit.record or permit.rollback))
    original_issue = permit.rollback.issue if permit and permit.rollback else None
    with db.session() as conn:
        updated = conn.execute(
            "UPDATE planner.health_problem SET state = CASE WHEN state = %s THEN %s ELSE state END, issue_ref = %s, "
            "issue_url = %s, filed_at = %s, filed_by = %s, noted = %s, noted_at = %s, issue_read_at = %s, "
            "filing_since = NULL, filing_tried_at = NULL, filing_error = NULL, "
            "auto_seen_at = NULL, issue_closed_at = NULL, issue_closed_as = NULL, issue_missing_at = NULL, "
            "issue_read_error = NULL, summary_told = %s, summary_told_at = %s, comment_failed_at = NULL, "
            "issue_labeled = %s, updated_at = now() WHERE signature = %s "
            "AND (%s OR (filing_since = %s AND issue_ref IS NOT DISTINCT FROM %s))",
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
                not guarded,
                now,
                original_issue,
            ),  # fmt: skip
        )
        if updated.rowcount:
            ask_audit.filing_finished(conn, signature, now, "filed")
        elif guarded:
            # The builder kept the receipt; another claim owns the problem now.
            raise authorization.Stale()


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


async def file(
    signature: str,
    tracker: Any,
    events: Any,
    by: str,
    health: health_settings.Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
    *,
    expected: Record | None = None,
) -> dict[str, Any]:
    """Files a suggested problem as an issue, or links it to the open issue that already holds its signature, once
    its code is checked (health/assess.py). Returns the issue's ref, its address, and whether it was linked rather
    than made. Automatic filing files only a bug: for any other answer it files nothing, ends its hold with no error,
    and returns no ref.

    Raises:
        store.NotFound: No problem has that signature.
        store.Refused: Suggestions or System health are off, or the problem is not suggested; the message says
            what to do.
        FilingError: It could not be checked, or the tracker refused it.
        outbound.Blocked: The text could not be checked for credentials, so it was not posted.
    """
    now = now or datetime.now(UTC)
    health = health or await asyncio.to_thread(health_settings.current)
    if why := refusal(health):
        raise store.Refused(why)
    try:
        permit = await asyncio.to_thread(_claim, signature, now, by, health, expected)
    except authorization.Stale as err:
        raise store.Refused(str(err)) from err
    try:
        with authorization.working(permit):
            filed = await _file(signature, tracker, events, health, by, transport, now)
    except authorization.Stale as err:
        await asyncio.to_thread(_release, signature, now, None, tried=False)
        raise store.Refused(str(err)) from err
    except BaseException as err:
        state = await asyncio.to_thread(
            _release, signature, now, str(err) or "it failed in a way Muxxy did not foresee: the planner's log says why"
        )
        if state:
            # Needs you says why the filing failed.
            _changed(events, {"signature": signature, "state": state}, "its filing failed")
        raise
    if not filed["ref"]:
        # Its check found no fault, or could not tell: nothing was filed, and nothing failed.
        await asyncio.to_thread(_release, signature, now, None, tried=not permit.record)
        return filed
    events.emit("health_issue_filed", {"signature": signature, "by": by, **filed}, actor=by)
    return filed


async def _file(
    signature: str,
    tracker: Any,
    events: Any,
    health: health_settings.Settings,
    by: str,
    transport: httpx.AsyncBaseTransport | None,
    now: datetime,
) -> dict[str, Any]:
    def read() -> dict[str, Any]:
        with db.session(autocommit=True) as conn:
            return store.one(conn, signature, now)

    problem = await asyncio.to_thread(read)
    permit = authorization.active()
    if not permit or problem["signature"] != signature:
        raise authorization.Stale()
    await authorization.before()
    if ref := permit.issue_to_check:
        # A backfilled issue has no episode-specific filing mark. Verify its exact ref without searching for a new one.
        writer = _by_ref(tracker, ref)
        try:
            existing = await writer.read(ref)
        except (TrackerError, ValueError) as err:
            raise FilingError(str(err), sent=False) from err
        if existing.ref != ref or existing.state != "open":
            raise authorization.Stale()
        issue = None
    else:
        writer = _writer(tracker, health)
        issue = await _existing(writer, health, problem)
    summary = str(problem.get("summary") or "") or None
    labeled = store.labeled(problem["row"])
    if issue and permit.record:
        # Let the builder reconcile a lost create by its filing mark, without undoing a label edit.
        # An otherwise matching issue prevents a duplicate but does not prove repair lineage.
        if not await asyncio.to_thread(filings.belongs_to, issue, permit.filing_key):
            raise authorization.Stale()
        issue = None
    if issue:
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
    if store.reopens(problem["row"]):
        return await _reopen(writer, problem, by, now)
    if permit.action == "file":
        await _check_tracker(writer, health)
    named = await asyncio.to_thread(titles, [*problem["tasks"], *problem["goals"]])
    found, paid = await assess.checked(problem, named, events, transport, now)
    if permit.action == "assess" or (not found.bug and by == AUTOMATIC):
        return {"ref": "", "url": "", "linked": False, "model": found.model, "usd_cost": found.usd_cost}
    # The issue opens with what the line reports, the problem's summary from now on (store._shown).
    problem["summary"] = summary = found.reports
    # Filed once for its signature (filings.once): a try whose answer from the tracker was lost finds the issue by
    # its mark, the label or none, and files no second one. The builder moves it to its project's pick-up status and
    # assigns it to System health's assignee.
    draft = issue_builder.Draft(
        permit.filing_key,
        health.repo,
        scrub(found.title or found.reports, named)[:TITLE_CHARS],
        scrub(body(problem, found, health.repo, named), named),
        (health_settings.LABEL,) if labeled else (),
        by=by,
        model=found.model,
        written=outbound.GENERATED,
        title_written=outbound.GENERATED,
        redact=True,
        where=health.tracker,
        assignee=health.assignee,
    )
    try:
        written = await issue_builder.write(draft, writer, events)
    except (TrackerError, ValueError) as err:
        cost = (
            f" Its check cost {display.money_small(found.usd_cost)} and is kept, so filing it again pays for no new check."
            if paid
            else ""
        )
        if isinstance(err, issue_builder.Incomplete):
            press = "Muxxy tries again" if by == AUTOMATIC else "Press File issue again"
            raise FilingError(f"{err.what} {err.do or f'{press} {err.later}.'}{cost}") from err
        raise FilingError(f"the tracker refused the issue: {err}.{cost}") from err
    for issue, settled in zip(written.issues, written.settled, strict=True):
        if settled.assigned is not None:
            log.warning(
                "system health filed %s but could not assign it to %s: %s. Pick another assignee under "
                "Configuration, System health",
                issue.ref,
                health.assignee,
                settled.assigned,
                extra={"problem": "setup", "fix_at": "config:system_health"},
            )
    # A problem has one issue. Of an issue the builder split for being too large for one run, it is the last part,
    # which finishes the fix; the earlier parts carry the problem's label too.
    made = written.issues[-1]
    url = _url(writer, made.ref)
    await asyncio.to_thread(_record, signature, made.ref, url, by, _noted(problem), now, labeled, summary)
    # The check's cost is recorded once, with the filing it was paid for, whichever try that was.
    return {"ref": made.ref, "url": url, "linked": False, "model": found.model, "usd_cost": found.usd_cost}


async def _reopen(writer: Any, problem: dict[str, Any], by: str, now: datetime) -> dict[str, Any]:
    """A sysadmin's File issue on a problem whose closed issue came back and whose check left it closed
    (store.reopens): the issue opens again, with the label its problem decides on first, and a comment that says
    what the check found. No second check is paid for: the press decides.

    Raises:
        FilingError: The tracker refused to open the issue or to comment on it.
    """
    # The legacy press overrides an inconclusive verdict. It is never regression evidence.
    if not (permit := authorization.active()) or permit.record or not permit.manual:
        raise authorization.Stale()
    row, signature = problem["row"], str(problem["signature"])
    ref = str(row["issue_ref"])
    found = assess.Check.of(store.checked(row))
    summary = str(problem.get("summary") or "")
    untold = summary if summary and summary != row.get("summary_told") else ""
    lines = [update_text(problem, row.get("noted"), REOPENED, untold)]
    if found is not None:
        lines += ["", *assess.found_text(found)]
    try:
        await _relabel(writer, row)
        await authorization.before()
        await own_edits.move(writer, ref, TODO)
        await _comment(writer, ref, "\n".join(lines))
    except (TrackerError, ValueError) as err:
        raise FilingError(f"the tracker would not open {ref} again: {err}. Press File issue again later") from err
    url = _url(writer, ref)
    await asyncio.to_thread(
        _record,
        signature,
        ref,
        url,
        by,
        _noted(problem),
        now,
        row.get("issue_labeled"),
        untold or row.get("summary_told"),
    )
    return {"ref": ref, "url": url, "linked": True, "model": "", "usd_cost": "0"}


def _deployed(conn: psycopg.Connection, now: datetime) -> datetime:
    """When the newest deploy's window ended: a problem last seen before it came from code the deploy replaced,
    so it waits until it shows up again. The epoch when no deploy is kept, so nothing waits."""
    ends = [w.end for w in deploys.windows(conn, now - store.WEEK)]
    return max(ends, default=datetime(1970, 1, 1, tzinfo=UTC))


def _due(now: datetime, how: str) -> list[tuple[str, Record | None]]:
    """The suggested high defects a sweep files on its own, newest first, past any automatic try that failed
    within the hour, at most MOST_PER_PASS of them. One whose kept check found no fault, or could not tell, waits
    until it is due for another check (assess.waits): a pass claims nothing for it."""
    with db.session(autocommit=True) as conn:
        generation = decision_store.generation(conn)
        if generation.live != "legacy":
            if generation.live != GENERATION or how == OFF:
                return []
            records = decision_store.load(conn)
            waiting = {
                signature
                for (signature,) in conn.execute(
                    "SELECT signature FROM planner.health_problem WHERE filing_tried_at >= %s OR filing_since >= %s",
                    (now - RETRY_AFTER, now - FILING_HOLDS),
                )
            }
            actions = ("assess", "file") if how == AUTOMATIC else ("assess",)
            candidates = [
                item
                for item in sorted(records.values(), key=lambda item: item.key)
                if item.signature
                and item.signature not in waiting
                and item.step.owner == "muxxy"
                and item.step != REGRESSION  # verifying.advance holds the deployment claim.
                and replay_guard.fresh(item, generation)
                and item.current(now, generation.completed_at).step.claim in actions
            ]
            again = [item.signature for item in candidates if item.step == REASSESS]
            if not again:
                return [(item.signature, item) for item in candidates]
            with conn.cursor(row_factory=dict_row) as cur:
                checks = cur.execute(
                    "SELECT signature, assessment, plan_left_out FROM planner.health_problem WHERE signature = ANY(%s)",
                    (again,),
                ).fetchall()
            by_signature = {row["signature"]: row for row in checks}
            week = store.week_counts(conn, now)
            return [
                (item.signature, item)
                for item in candidates
                if item.step != REASSESS
                or assess.recheck(item, by_signature.get(item.signature, {}), week.get(item.signature, 0))
            ]
        if how != AUTOMATIC:
            return []
        deployed = _deployed(conn, now)
        with conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(
                "SELECT signature, assessment, plan_left_out FROM planner.health_problem WHERE state = %s "
                "AND kind = %s AND priority = %s "
                # One that no longer applies is filed by nobody (rules.applies).
                "AND applies AND (filing_tried_at IS NULL OR filing_tried_at < %s) "
                # One last seen before the newest deploy ended came from the code it replaced.
                "AND last_seen >= %s "
                # A pattern across tasks (store.pattern) is never filed.
                "AND (shared_work IS NOT TRUE OR kind_chosen IS NOT NULL) ORDER BY last_seen DESC",
                (rules.SUGGESTED, rules.DEFECT, rules.HIGH, now - RETRY_AFTER, deployed),
            ).fetchall()
        if (eligible := replay_guard.eligible(conn, generation)) is not None:
            rows = [row for row in rows if row["signature"] in eligible]
        week = store.week_counts(conn, now) if any(row["assessment"] for row in rows) else {}
    due = [str(row["signature"]) for row in rows if not assess.waits(row, week.get(str(row["signature"]), 0))]
    return [(signature, None) for signature in due[:MOST_PER_PASS]]


def _left(now: datetime) -> list[str]:
    """Record high defects still in the automatic queue. A pass can leave one without ever trying it.
    Return only newly marked problems, excluding checks that ruled out a fault or could not tell."""
    with db.session() as conn:
        generation = decision_store.generation(conn, lock=True)
        if generation.live != "legacy":
            return []
        eligible = replay_guard.eligible(conn, generation)
        rows = conn.execute(
            "UPDATE planner.health_problem SET auto_seen_at = %s WHERE state = %s AND kind = %s AND priority = %s "
            "AND applies AND auto_seen_at IS NULL AND last_seen >= %s AND (shared_work IS NOT TRUE OR kind_chosen IS NOT NULL) "
            # A check that found no fault or could not tell waits for new evidence (assess.due_again).
            "AND (assessment IS NULL OR assessment->>'verdict' = %s) "
            "AND (%s OR signature = ANY(%s)) RETURNING signature",
            (
                now,
                rules.SUGGESTED,
                rules.DEFECT,
                rules.HIGH,
                _deployed(conn, now),
                rules.BUG,
                eligible is None,
                list(eligible or ()),
            ),
        ).fetchall()
    return [str(row[0]) for row in rows]


async def file_due(
    tracker: Any,
    events: Any,
    health: health_settings.Settings,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> list[str]:
    """With `file_issues` automatic, files each suggested high defect its check calls a bug (health/assess.py).
    Returns the refs filed. One that fails is logged and tried again after RETRY_AFTER. The Health page
    tracks what remains in the queue separately from failures."""
    now = now or datetime.now(UTC)
    how = mode(health)
    if how == OFF:
        return []
    refs: list[str] = []
    attempted = 0
    for signature, expected in await asyncio.to_thread(_due, now, how):
        if attempted >= MOST_PER_PASS:
            break
        try:
            attempted += 1
            filed = await file(signature, tracker, events, AUTOMATIC, health, transport, now, expected=expected)
        except store.Refused:
            attempted -= 1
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
        if filed["ref"]:
            refs.append(filed["ref"])
    if how == AUTOMATIC:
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
    await authorization.before()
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
        permit = authorization.active()
        if not permit or not permit.record:
            await _relabel(writer, row, issue)
        elif retry := await asyncio.to_thread(authorization.retry_label, permit, ref):
            # A refused Send may retry. A missing label alone can be a person's edit.
            with authorization.working(retry):
                if await _try_label(writer, signature, ref, True, issue):
                    await asyncio.to_thread(_set, signature, issue_labeled=True)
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
    with authorization.working(problem["permit"]):
        await _comment(writer, ref, text)
    told = {"summary_told": summary, "summary_told_at": now} if summary else {}
    await asyncio.to_thread(_set, signature, comment_failed_at=None, **told)


async def follow(
    tracker: Any,
    now: datetime | None = None,
    events: Any = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """For each filed problem: reads its issue (hourly, or daily once a read failed), and tells it what changed,
    with a summary it was not yet given. A problem that came back after its issue closed is checked once for that
    close (health/assess.py), and its issue opens again only for a bug. Each change to a problem that Needs you
    reads is recorded on `events`. Returns how many comments it posted. One that fails is logged and tried at the
    next sweep."""
    now = now or datetime.now(UTC)
    posted = 0
    for signature in await asyncio.to_thread(_followed):

        def read(signature: str = signature) -> dict[str, Any]:
            with db.session() as conn:
                permit = authorization.claim(conn, signature, "follow")
                return {**store.one(conn, signature, now), "permit": permit}

        try:
            problem = await asyncio.to_thread(read)
        except (store.NotFound, authorization.Stale):
            continue
        row = problem["row"]
        ref = str(row["issue_ref"])
        writer = _by_ref(tracker, ref)
        try:
            with authorization.working(problem["permit"]):
                result = await _read(writer, problem, now, events)
            if result == "stop" or row["state"] == rules.FIXING:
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
                if problem["permit"].record:
                    # Following a ticket does not authorize a regression check or a reopen.
                    continue
                if problem["row"]["last_seen"] <= closed or not await asyncio.to_thread(_back_since, signature, closed):
                    continue
                # It came back after its issue closed: checked once for this close before the issue opens again.
                with authorization.working(problem["permit"]):
                    found = await _checked_back(problem, closed, events, transport, now)
                if found is None or not found.bug:
                    continue
                summary = found.reports
                untold = summary if summary != told else ""
                # A bug: the issue opens again and says so, with the label its problem decides on first, so a goal
                # that watches the label never takes up a held one.
                with authorization.working(problem["permit"]):
                    await _relabel(writer, row)
                    await authorization.before()
                    await own_edits.move(writer, ref, TODO)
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
        except authorization.Stale:
            continue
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


async def _checked_back(
    problem: dict[str, Any],
    closed: datetime,
    events: Any,
    transport: httpx.AsyncBaseTransport | None,
    now: datetime,
) -> "assess.Check | None":
    """The check of a problem that came back after its issue closed, made once for that close (health/assess.py):
    kept, or new. A new one that found no fault, or could not tell, is recorded, so Needs you and the Health page
    read the problem again. None while no check can be had: one that failed is logged once, and tried again a day
    later. Health/verifying.py checks a fix's regression the same way."""
    signature = str(problem["signature"])
    try:
        named = await asyncio.to_thread(titles, [*problem["tasks"], *problem["goals"]])
        found, paid = await assess.checked(problem, named, events, transport, now, closed)
    except FilingError as err:
        if err.sent:
            # A check that waits after a failure sends nothing, and says nothing again.
            log.warning(
                "system health could not check problem %s, which came back after its issue closed: %s",
                signature,
                err,
                extra={"problem": "outside"},
            )
        return None
    if paid and not found.bug:
        _changed(events, problem["row"], "it came back after its issue closed, and its check left the issue closed")
    return found


def _logged_after_left_out() -> list[str]:
    """The filed problems with an open issue that was logged again after a plan of the Self-healing system goal
    left the issue out, newest first, at most MOST_PER_PASS of them. One whose kept check was made after the
    leave-out and found no fault, or could not tell, was checked for it already: it is left as it is."""
    with db.session(autocommit=True) as conn:
        generation = decision_store.generation(conn)
        if generation.live != "legacy":
            return []
        eligible = replay_guard.eligible(conn, generation)
        rows = conn.execute(
            "SELECT signature, assessment, plan_left_out FROM planner.health_problem WHERE state = %s "
            "AND issue_ref IS NOT NULL AND issue_closed_at IS NULL AND issue_missing_at IS NULL "
            "AND plan_left_out IS NOT NULL AND last_seen > (plan_left_out->>'at')::timestamptz "
            "ORDER BY last_seen DESC",
            (rules.FILED,),
        ).fetchall()
    due = []
    for signature, kept, left in rows:
        if eligible is not None and signature not in eligible:
            continue
        found = assess.Check.of(kept)
        if found is None or found.bug or assess.left_out_since(found, {"plan_left_out": left}):
            due.append(str(signature))
    return due[:MOST_PER_PASS]


def _left_out_goal(goal_id: str, ref: str) -> tuple[dict[str, Any], str] | None:
    """The goal a plan left the issue out of, and the repo its link names, while the goal is open and the issue
    is still listed as removed from it (planner/membership.py); None otherwise."""
    from meta_harness.planner import membership

    with db.session(autocommit=True) as conn:
        try:
            goal = planner_store.get(conn, goal_id)
        except planner_store.NotFound:
            return None
    if goal["status"] in ("met", "canceled"):
        return None
    removed = {link["ref"]: link for link in membership.removed(goal_id)}
    return (goal, str(removed[ref]["repo"])) if ref in removed else None


async def _rewrite_and_take_back(
    tracker: Any,
    events: Any,
    problem: dict[str, Any],
    found: "assess.Check",
    named: dict[str, str],
    now: datetime,
) -> bool:
    """Writes the issue again from a check that found a bug, and takes it back into the goal whose plan left it
    out, so it is the goal's again and no longer listed under Removed. Returns whether it was taken back."""
    from meta_harness.planner import take_back

    row, signature = problem["row"], str(problem["signature"])
    ref, goal_id = str(row["issue_ref"]), str(row["plan_left_out"].get("goal_id") or "")
    held = await asyncio.to_thread(_left_out_goal, goal_id, ref)
    if held is None:
        return False
    goal, repo = held
    health = await asyncio.to_thread(health_settings.current)
    writer = _by_ref(tracker, ref)
    problem["summary"] = found.reports
    title = scrub(found.title or found.reports, named)[:TITLE_CHARS]
    text = scrub(body(problem, found, health.repo, named), named)
    await authorization.before()
    new_title = await outbound.for_tracker(title, ref, outbound.TITLE, outbound.GENERATED)
    await authorization.before()
    new_body = await outbound.for_tracker(text, ref, outbound.BODY, outbound.GENERATED)
    await authorization.before()
    async with own_edits.edit(writer, ref, outbound.GENERATED) as issue:
        await authorization.before()
        await issue.rewrite(new_title, new_body)
    await asyncio.to_thread(_set, signature, summary_told=found.reports, summary_told_at=now)
    await authorization.before()
    added = await take_back.take_back(goal, MUXXY_HEALTH, [(ref, repo)], events, tracker)
    if added:
        _changed(
            events, row, f"its check, made after the plan left its issue out, found a bug, so {goal_id} has it again"
        )
    return bool(added)


async def take_back_sent(tracker: Any, events: Any, row: dict[str, Any]) -> bool:
    """A sysadmin sent a problem whose issue a plan of the Self-healing system goal left out: the issue goes back
    into that goal, so it is no longer listed under Removed. False when it is not left out of an open goal.
    row: the problem's row as store.send gives it."""
    from meta_harness.planner import take_back

    left = row.get("plan_left_out")
    ref, goal_id = str(row.get("issue_ref") or ""), str(left.get("goal_id") or "") if isinstance(left, dict) else ""
    if not ref or not goal_id:
        return False
    permit = authorization.active() or await asyncio.to_thread(
        authorization.obtain, row["signature"], "send", manual=True
    )
    if permit.record and (permit.action != "send" or permit.record.issue != ref):
        raise authorization.Stale()
    held = await asyncio.to_thread(_left_out_goal, goal_id, ref)
    if held is None:
        return False
    goal, repo = held
    with authorization.working(permit):
        step = f"return:{goal_id}:{permit.record.revision if permit.record else 0}"
        if not await authorization.start(ref, step):
            return False
        try:
            added = await take_back.take_back(goal, MUXXY_HEALTH, [(ref, repo)], events, tracker)
        except (TrackerError, ValueError, planner_store.GoalError) as err:
            if isinstance(err, TrackerError) and err.retryable and permit.record:
                raise FilingError(f"Muxxy will check whether {ref} went back into goal {goal_id}.") from err
            await authorization.finish(ref, step, done=False)
            raise FilingError(
                f"{ref} could not go back into goal {goal_id}: {err}. Press Send again", sent=False
            ) from err
        await authorization.finish(ref, step)
    if added:
        _changed(events, row, f"a sysadmin sent it, so {goal_id} has its issue again")
    return bool(added)


async def back_from_left_out(
    tracker: Any,
    events: Any,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> list[str]:
    """For each filed problem logged again after a plan of the Self-healing system goal left its issue out: runs
    the code check again, once for each leave-out (health/assess.py), which reads the plan's reason. A bug has its
    issue's title and body written again from the check, and the issue goes back into the goal. A check that finds
    no fault leaves the issue out, and the Health card says why. An unsure one leaves the problem as it is, with
    the verdict kept. Returns the signatures taken back. One that fails is logged and tried at the next pass."""
    now = now or datetime.now(UTC)
    taken: list[str] = []
    # A repeated log alone cannot override an exclusion or overwrite a person's issue edits.
    for signature in await asyncio.to_thread(_logged_after_left_out):

        def read(signature: str = signature) -> dict[str, Any]:
            with db.session() as conn:
                permit = authorization.claim(conn, signature, "return")
                return {**store.one(conn, signature, now), "permit": permit}

        try:
            problem = await asyncio.to_thread(read)
            named = await asyncio.to_thread(titles, [*problem["tasks"], *problem["goals"]])
            with authorization.working(problem["permit"]):
                found, paid = await assess.checked(problem, named, events, transport, now, left_out=True)
                if not found.bug:
                    if paid:
                        _changed(events, problem["row"], "its check, made after the plan left its issue out, was kept")
                    continue
                if await _rewrite_and_take_back(tracker, events, problem, found, named, now):
                    taken.append(signature)
        except (store.NotFound, authorization.Stale):
            continue
        except FilingError as err:
            if err.sent:
                log.warning(
                    "system health could not check problem %s, whose issue a plan left out: %s",
                    signature,
                    err,
                    extra={"problem": "outside"},
                )
        except (TrackerError, ValueError, outbound.Blocked, planner_store.GoalError) as err:
            log.warning(
                "system health could not take the issue of problem %s back into its goal: %s. It tries again at "
                "the next pass",
                signature,
                err,
                extra={"problem": "outside"},
            )
    return taken


async def sweep(tracker: Any, events: Any, host: Any = None) -> None:
    """System health's filing pass (`_sweep`), as the deployment's own work: its keys pay for the checks and the
    summaries the pass writes. With no payer named, each of those model calls was refused (user_keys.NoPayer), so
    production wrote no summary at all (2026-12-05)."""
    with work.Work.for_deployment(MUXXY_HEALTH).run():
        await _sweep(tracker, events, host)


async def _sweep(tracker: Any, events: Any, host: Any = None) -> None:
    """System health's filing pass, after the problems are worked out: moves each problem on by the work on its
    issue, and each merged fix toward verified or regressed (health/verifying.py), files what `file_issues` automatic
    files, writes the summaries due (health/summary.py), then tells each filed issue what changed, whatever the
    settings say now. host: the code host the deploys are read from. Never raises: a failure is logged and tried at
    the next pass."""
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
        await back_from_left_out(tracker, events)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error(
            "system health could not check the problems a plan left out this pass: %s. It tries again at the next pass",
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
        # Then the summaries due (health/summary.py), before the issues are told what changed, so a new one rides
        # on the comment.
        from meta_harness.health import summary

        await summary.run()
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
