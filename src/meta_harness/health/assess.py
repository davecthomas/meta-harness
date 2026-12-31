"""Whether a problem System health found is a fault in Muxxy, checked from its code before an issue is filed or
opened again (docs/technical-design.md).

The line that logged a problem is the witness, not the suspect: what it reports is the problem. One call of the
`health_check` job reads what the line reports and the code behind it, and answers bug, not_a_bug or unsure
(rules.VERDICTS). For a bug it drafts the issue too: its title and its Problem, Fix and Tests sections, citing the
code that shows the fault. What the line reports (`reports`) is the problem's summary from then on, on its card and
under its issue's "In short" (store._shown).

The check runs only where System health decides something: before it files a problem (automatic filing, or a
sysadmin's File issue, once no open issue holds the signature), and before it opens a closed issue again when the
problem comes back (filing.follow, and a fix's regression in health/verifying.py), once for each close. A sighting
of a problem already checked, filed or being fixed never starts one. The answer is kept on the problem
(`assessment`), so a retry or a later pass pays for nothing. A kept not_a_bug or unsure answer is checked again only
when a file it read changed, the week's count reached AGAIN_AT times the count it was made at, or a plan of the
Self-healing system goal left the problem's issue out since (store.plan_left_out), whose reason it then reads.
A problem that is logged again after a plan left its issue out is checked again whatever its kept verdict, once for
each leave-out (filing.back_from_left_out): a bug has its issue written again and taken back into the goal.

Once decisions are live, only Muxxy's assessment can pay for a check. A linked issue needs a verdict for its
own episode. An inconclusive check waits for new evidence. A confirmed return after deployment needs its own
check. Filing and reopening cannot buy one.

What the call reads is built by code, each part fenced and labeled as untrusted data: the facts and the newest
messages scrubbed (filing.scrub) but not masked, the week's messages folded into shapes with their counts
(store.shapes), the whole file that logged it, numbered and cut around the line, the code that calls the function
holding the line, the tests that name its module or that function, the file's recent commits, and where an exception
was raised. The planner runs from a full clone (deploy/vm/services.sh), so git reads them from REPO_ROOT. A read that
fails leaves its part empty and never fails the check.

What each answer does is the caller's: a bug is filed, or its issue opened again, built from the check; not_a_bug
files nothing and leaves a closed issue closed, and the Health page shows why. Unsure does the same. Needs you
asks whether to file a high defect, but a normal suggestion stays optional (health/policy.py). A sysadmin's
File issue always files, and the issue says what the check found.

An answer with no known verdict, or without a part its verdict needs, is asked for again at once, told what was wrong
(ai.ask). A check that fails is not tried again for its problem for a day, and none is tried once FAILURES_PER_DAY
failed in the last day: each try may be paid for, and one try is up to ai.ASKS asks.
"""

import asyncio
import hashlib
import json
import re
import subprocess
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import PurePosixPath
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from meta_harness import db, outbound, prompts
from meta_harness.health import authorization, decisions, filing, model_permission, rules, store
from meta_harness.run_service.paths import REPO_ROOT

JOB = "health_check"
# The event a kept check records, so the Health page and Needs you read the problem again.
CHECKED = "health_problem_checked"
# The system prompt and the prompt the check is asked with, and what a part with nothing in it says.
SYSTEM, INPUT, EMPTY = "health-check", "health-check-input", "health-check-empty"
PROMPTS = (SYSTEM, INPUT, EMPTY)
# How much a kept not_a_bug or unsure answer's week count must grow before the problem is checked again.
AGAIN_AT = 1.5
# A check that failed is not tried again for its problem for a day, and none is tried once this many failed in the
# last day.
FAILURE_WAIT = timedelta(days=1)
FAILURES_PER_DAY = 3
# What a failure's message ends with.
AGAIN = "Muxxy checks it again in a day"
# How long one git read may take, how many lines of callers and of tests the call reads, and how many commits.
GIT_SECONDS = 10
LINES = 40
COMMITS = 5
# How many places in the code one answer may cite, each as path:line.
CITES = 10
CITE = re.compile(r"^[\w./-]+\.\w+(?::\d+)?$")
TITLE_CHARS = 120
DEF = re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)")

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": list(rules.VERDICTS),
            "description": "bug when the code shows a fault in Muxxy, not_a_bug when it shows none, else unsure.",
        },
        "reports": {
            "type": "string",
            "description": "One plain sentence: what the log line reports, with the real names, such as which "
            "pages are slow.",
        },
        "reason": {"type": "string", "description": "Why that verdict, from the code."},
        "cites": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Each place in the code the reason rests on, as path:line.",
        },
        "title": {"type": "string", "description": "For a bug, what goes wrong in one sentence; else empty."},
        "problem": {"type": "string", "description": "For a bug, what goes wrong and what it stops; else empty."},
        "fix": {"type": "string", "description": "For a bug, where the fault is and what to change; else empty."},
        "tests": {
            "type": "string",
            "description": "For a bug, the test that fails before the fix and passes after it; else empty.",
        },
    },
    "required": ["verdict", "reports", "reason", "cites", "title", "problem", "fix", "tests"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Check:
    """What a check found, kept on the problem: its verdict, what the line reports, why, the code it cites, the
    issue it drafted for a bug, its model and cost, when (at), the week's count then, a digest of each file it read
    by path, and the issue close it was made for (None before any)."""

    verdict: str
    reports: str
    reason: str
    cites: list[str]
    title: str
    problem: str
    fix: str
    tests: str
    model: str
    usd_cost: str
    at: str
    week: int
    digests: dict[str, str]
    closed: str | None = None

    @classmethod
    def of(cls, kept: dict[str, Any] | None) -> "Check | None":
        """A kept check; None for none, or for one kept in another shape, which is checked again."""
        if not isinstance(kept, dict):
            return None
        try:
            found = cls(**{f.name: kept[f.name] for f in fields(cls) if f.name in kept})
        except TypeError:
            return None
        return found if found.verdict in rules.VERDICTS else None

    @property
    def bug(self) -> bool:
        return self.verdict == rules.BUG


@cache
def _file_settings() -> dict[str, Any]:
    return json.loads(filing.PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))[JOB]


def settings() -> dict[str, Any]:
    """config/planner.json's health_check, with the model the AI models configuration names for the job where
    services read configuration from the database (config/ai_models.py). The engine `none` turns checks off, and
    with them automatic filing, which files nothing it has not checked."""
    from meta_harness.config import ai_models

    return ai_models.with_model(JOB, _file_settings())


def off() -> bool:
    """Whether checks are off: the job's engine is `none`. Muxxy files only what it checked, so filing is off too
    (filing.mode), and no check is asked for or counted as failed."""
    return str(settings().get("engine") or "") == "none"


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's health_check. At startup: a bad one stops
    the planner, since a check with it would call the wrong model or none."""
    name = filing.PLANNER_CONFIG_PATH.name
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{name}: no health_check settings ({err})") from err
    if not isinstance(config.get("engine"), str) or not config["engine"]:
        raise RuntimeError(f"{name}: health_check.engine must name one, or none to turn checks off")
    if config["engine"] != "none" and (not isinstance(config.get("model"), str) or not config["model"]):
        raise RuntimeError(f"{name}: health_check.model must name one")
    for key in ("max_response_tokens", "evidence_chars"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{name}: health_check.{key} must be a positive whole number")


def source(path: str) -> str | None:
    """A file of the code the planner runs, by its path in the repo; None when the path leaves the repo or the file
    cannot be read. Tests replace it."""
    where = PurePosixPath(path)
    if not path or where.is_absolute() or ".." in where.parts:
        return None
    try:
        return (REPO_ROOT / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def git(*args: str) -> str:
    """What a git command that only reads prints, run in the repo the planner runs from; "" when it fails, finds
    nothing or takes longer than GIT_SECONDS. Tests replace it, so none reads this repo's history."""
    try:
        done = subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, timeout=GIT_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def numbered(text: str, line: int | None, chars: int) -> str:
    """The whole file, numbered, with the line that logged the problem marked (>), cut to the lines around it that
    fit in chars."""
    lines = text.splitlines()
    if not lines:
        return ""
    at = max(1, min(line or 1, len(lines)))
    shown = [f"{n:>5}{'>' if n == at else ' '} {lines[n - 1]}" for n in range(1, len(lines) + 1)]
    first = last = at - 1
    room = chars - len(shown[first])
    while True:
        grown = False
        if first > 0 and len(shown[first - 1]) + 1 <= room:
            first -= 1
            room -= len(shown[first]) + 1
            grown = True
        if last < len(shown) - 1 and len(shown[last + 1]) + 1 <= room:
            last += 1
            room -= len(shown[last]) + 1
            grown = True
        if not grown:
            return "\n".join(shown[first : last + 1])


def enclosing(text: str, line: int | None) -> str:
    """The name of the function that holds the line, read up the file by indentation; "" for a line outside any."""
    lines = text.splitlines()
    if not line or line > len(lines):
        return ""
    target = lines[line - 1]
    threshold = len(target) - len(target.lstrip())
    for above in reversed(lines[: line - 1]):
        if not above.strip():
            continue
        indent = len(above) - len(above.lstrip())
        if indent >= threshold:
            continue
        if found := DEF.match(above):
            return found.group(2)
        # A block that opens around the line (a class, an if, a with): the function, if any, is further out.
        threshold = indent
    return ""


def callers(name: str) -> str:
    """Each line under src/ that names the function, but its own definition: the code that calls it."""
    if not name:
        return ""
    found = git("grep", "-n", "-w", "-e", name, "--", "src/").splitlines()
    own = re.compile(rf"\bdef\s+{re.escape(name)}\b")
    return "\n".join([line for line in found if not own.search(line)][:LINES])


def tests_of(path: str, name: str) -> str:
    """The test files that import the file's module, and each line under tests/ that names the function."""
    found: list[str] = []
    if path.startswith("src/") and path.endswith(".py"):
        module = ".".join(PurePosixPath(path).with_suffix("").parts[1:])
        parent, _, leaf = module.rpartition(".")
        importing = git("grep", "-l", "-F", "-e", module, "-e", f"{parent} import {leaf}", "--", "tests/")
        found += [f"{test}: imports {module}" for test in importing.splitlines()]
    if name:
        found += git("grep", "-n", "-w", "-e", name, "--", "tests/").splitlines()
    return "\n".join(list(dict.fromkeys(found))[:LINES])


def commits(path: str) -> str:
    """The newest commits that changed the file: what changed there lately."""
    return git("log", f"-{COMMITS}", "--format=%h %ad %s", "--date=short", "--", path) if path else ""


def digest(text: str | None) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text is not None else ""


def digests(paths: Iterable[str]) -> dict[str, str]:
    """A digest of each file's contents now, by path: "" for one that cannot be read."""
    return {path: digest(source(path)) for path in dict.fromkeys(paths) if path}


def _shapes(problem: dict[str, Any], named: dict[str, str], now: datetime) -> str:
    """The week's messages by shape, the most logged first, each after how many times it was logged. A problem
    whose sightings were all read before shapes were kept shows its newest different messages' shapes alone."""
    with db.session(autocommit=True) as conn:
        found, unshaped = store.shapes(conn, problem["signature"], now)
    if not found:
        kept = problem["row"].get("samples") or [problem["message"]]
        return filing.scrub("\n".join(dict.fromkeys(store.shape(m) for m in kept)), named)
    lines = [f"{times:>6}  {text}" for text, times in found]
    if unshaped:
        lines.append(f"{unshaped:>6}  (logged before shapes were kept)")
    return filing.scrub("\n".join(lines), named)


def evidence(
    problem: dict[str, Any], named: dict[str, str], chars: int, now: datetime, closed: datetime | None
) -> dict[str, prompts.Piece]:
    """What the check reads, part by part, scrubbed and never masked, the most needed first: what is cut for length
    is cut from the end (filing.within). The file that logged it takes at most half the room. A part with nothing
    in it, or that could not be read, says so (EMPTY)."""
    missing = prompts.render(EMPTY)
    row, path, line = problem["row"], str(problem["path"] or ""), problem["line"]
    facts = filing.facts(problem)
    permit = authorization.active()
    if permit and permit.verification and permit.record:
        facts.append(
            f"- {permit.record.key} failed again after task {row['fix_task_id']}'s fix "
            f"{row['fix_sha']} deployed at {filing.when(row['deployed_at'])}"
        )
    if closed is not None:
        facts.append(
            f"- Its issue {row.get('issue_ref')} was closed as {row.get('issue_closed_as') or 'done'} at "
            f"{filing.when(closed)}, and the problem was logged again since"
        )
    left = row.get("plan_left_out") if isinstance(row.get("plan_left_out"), dict) else {}
    text = source(path) or ""
    name = enclosing(text, line)
    raised = "\n".join(filing.raised(problem))
    if at_raise := filing.raised_code(problem):
        raised = f"{raised}\n\n{at_raise}"
    parts: dict[str, str] = {
        "facts": "\n".join(facts),
        "left_out": str(left.get("reason") or ""),
        "messages": "\n".join(dict.fromkeys(row.get("samples") or [problem["message"]])),
        "shapes": _shapes(problem, named, now),
        "code": numbered(text, line, chars // 2) if text else "",
        "raised": raised,
        "callers": callers(name),
        "tests": tests_of(path, name),
        "commits": commits(path),
    }
    return {key: filing.scrub(value, named) if value else missing for key, value in parts.items()}


def _said(data: dict[str, Any], named: dict[str, str]) -> dict[str, str]:
    """The words of the model's answer, scrubbed, by part; "" for an empty one. Its check (_unusable) and what is kept
    (_answer) both read them."""
    lines = {key: " ".join(str(data.get(key) or "").split()) for key in ("reports", "reason", "title")}
    texts = {key: str(data.get(key) or "").strip() for key in ("problem", "fix", "tests")}
    return {key: filing.scrub(text, named) for key, text in (lines | texts).items()}


def _unusable(data: dict[str, Any], named: dict[str, str]) -> str | None:
    """What is wrong with the model's answer (ai.Check): a verdict Muxxy does not know, or an empty part that its
    verdict needs."""
    verdict = str(data.get("verdict") or "")
    if verdict not in rules.VERDICTS:
        return f"Its verdict is {verdict[:40]!r}, which is not one of {', '.join(rules.VERDICTS)}."
    said = _said(data, named)
    needed = ["reports", "reason", *(["title", "problem", "fix", "tests"] if verdict == rules.BUG else [])]
    left = [key for key in needed if not said[key]]
    return f"It left these parts empty: {', '.join(left)}." if left else None


async def _answer(
    problem: dict[str, Any], named: dict[str, str], data: dict[str, Any], model: str, usd: str, now: datetime,
    closed: datetime | None,
) -> Check:  # fmt: skip
    """The model's answer, one Muxxy can use (_unusable), as a check: its words scrubbed, what it reports and why
    through the writing pass, a cite kept only when it reads as path:line, and a digest of each file it read."""
    verdict, said = str(data["verdict"]), _said(data, named)
    cites = [cite for cite in (str(c).strip() for c in data.get("cites") or []) if CITE.match(cite)][:CITES]
    reports, reason = await outbound.plain([said["reports"], said["reason"]], reader=outbound.ENGINEER)
    read = await asyncio.to_thread(digests, [str(problem["path"] or ""), *(c.split(":")[0] for c in cites)])
    return Check(
        verdict=verdict,
        reports=str(reports),
        reason=str(reason),
        cites=cites,
        title=said["title"][:TITLE_CHARS] if verdict == rules.BUG else "",
        problem=said["problem"] if verdict == rules.BUG else "",
        fix=said["fix"] if verdict == rules.BUG else "",
        tests=said["tests"] if verdict == rules.BUG else "",
        model=model,
        usd_cost=usd,
        at=now.isoformat(),
        week=int(problem["counts"]["week"]),
        digests=read,
        closed=closed.isoformat() if closed is not None else None,
    )


def left_out_since(kept: Check, row: dict[str, Any]) -> bool:
    """Whether a plan of the Self-healing system goal left the problem's issue out after the check was made, so
    its reason has not been read yet. Any verdict, a bug included. row: the problem's row as kept."""
    left = row.get("plan_left_out")
    try:
        return isinstance(left, dict) and datetime.fromisoformat(str(left.get("at"))) > datetime.fromisoformat(kept.at)
    except ValueError:
        return False


def due_again(kept: Check, row: dict[str, Any], week: int) -> bool:
    """Whether a kept answer is to be checked again: a not_a_bug or unsure one whose problem's issue a plan left out
    since, whose week count reached AGAIN_AT times the count it was made at, or a file it read changed. A bug is
    never checked again: it is filed. row: the problem's row as kept."""
    if kept.bug:
        return False
    if left_out_since(kept, row):
        return True
    if week >= AGAIN_AT * max(kept.week, 1):
        return True
    return digests(kept.digests) != kept.digests


def waits(row: dict[str, Any], week: int) -> bool:
    """Whether automatic filing leaves the problem alone: its kept check found no fault, or could not tell, and it is
    not due again. So a pass claims nothing, releases nothing and records nothing for it."""
    kept = Check.of(store.checked(row))
    return kept is not None and not kept.bug and not due_again(kept, row, week)


def recheck(record: decisions.Record, row: dict[str, Any], week: int) -> bool:
    """A recheck can spend only on a material change to its own inconclusive answer."""
    answer = store.checked(row)
    permit = authorization.Permit(record.signature, "assess", record)
    kept = Check.of(answer) if model_permission.matches(permit, answer) else None
    return kept is not None and due_again(kept, row, week)


def _set_failed(permit: authorization.Permit, now: datetime) -> None:
    with db.session() as conn:
        model_permission.require(conn, permit)
        conn.execute(
            "UPDATE planner.health_problem SET check_failed_at = %s WHERE signature = %s", (now, permit.signature)
        )


def _failed_today(now: datetime) -> int:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM planner.health_problem WHERE check_failed_at > %s", (now - FAILURE_WAIT,)
        ).fetchone()
    return int(row[0]) if row else 0


def _keep(permit: authorization.Permit, found: Check) -> dict[str, Any]:
    assessment = {**asdict(found), **model_permission.identity(permit)}
    if permit.verification:
        assessment["deployed_at"] = permit.verification["deployed_at"].isoformat()
    with db.session() as conn:
        model_permission.require(conn, permit)
        conn.execute(
            "UPDATE planner.health_problem SET assessment = %s, check_failed_at = NULL, updated_at = now() "
            "WHERE signature = %s",
            (Jsonb(assessment), permit.signature),
        )
    return assessment


async def checked(
    problem: dict[str, Any],
    named: dict[str, str],
    events: Any,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
    closed: datetime | None = None,
    left_out: bool = False,
) -> tuple[Check, bool]:
    """The problem's kept check while it holds, else a new one, kept at once and recorded on `events` (when given).
    closed: the issue close the problem came back after, which a check is made for once; None before filing, which
    reuses any check kept. left_out: a plan left the problem's issue out, so a check made before that, a bug
    included, is made again once (left_out_since). Returns the check and whether it was paid for now. problem: as store.one gives it, with
    its row.

    Raises:
        authorization.Stale: The caller's selection no longer permits this check or its answer.
        filing.FilingError: A check of the problem failed in the last day, too many failed in the last day, or this
            one failed.
    """
    now = now or datetime.now(UTC)
    row, signature = problem["row"], str(problem["signature"])
    # An unversioned caller can only be a legacy caller. Never look up today's episode on its behalf.
    permit = authorization.active() or authorization.Permit(signature, "assess", None)
    if permit.signature != signature or row["signature"] != signature:
        raise authorization.Stale()
    await asyncio.to_thread(model_permission.check, permit)
    answer = store.checked(row, closed, any_close=closed is None)
    kept = Check.of(answer) if model_permission.matches(permit, answer) else None
    if permit.record:
        if permit.action == "file" and permit.record.step.action == "file" and kept and kept.bug:
            return kept, False
        if permit.action != "assess" or (permit.record.step.owner, permit.record.step.claim) != ("muxxy", "assess"):
            raise authorization.Stale()
        if permit.record.issue and (not permit.claimed or row["issue_ref"] != permit.record.issue):
            raise authorization.Stale()
        if permit.record.step == decisions.CHECK_ISSUE and kept:
            # A later sweep may still see the original decision before it sees this check's result.
            raise authorization.Stale()
        if permit.record.step == decisions.REASSESS and (not kept or kept.bug):
            raise authorization.Stale()
        if (
            permit.verification
            and kept
            and (kept.bug or (answer or {}).get("deployed_at") != permit.verification["deployed_at"].isoformat())
        ):
            # The verification gate already ruled out a usable bug. Do not reuse the original filing's answer.
            kept = None
    if kept is not None and not (left_out and left_out_since(kept, row)):
        if not await asyncio.to_thread(due_again, kept, row, int(problem["counts"]["week"])):
            await asyncio.to_thread(model_permission.check, permit)
            return kept, False
    if await asyncio.to_thread(off):
        # Not a failure: nothing was asked, so nothing counts toward the day's failures.
        raise filing.FilingError(filing.CHECKS_OFF, sent=False)
    failed_at = row.get("check_failed_at")
    if failed_at is not None and now - failed_at < FAILURE_WAIT:
        raise filing.FilingError(
            f"checking this problem failed at {filing.when(failed_at)}, so it is not checked again before "
            f"{filing.when(failed_at + FAILURE_WAIT)}. Read the planner's log for why",
            sent=False,
        )
    if await asyncio.to_thread(_failed_today, now) >= FAILURES_PER_DAY:
        raise filing.FilingError(
            f"{FAILURES_PER_DAY} checks failed in the last day, so none is tried until a day after the first. Read "
            "the planner's log for why, and check the job Check a System health problem under AI models",
            sent=False,
        )
    config = settings()
    try:
        parts = await asyncio.to_thread(evidence, problem, named, int(config["evidence_chars"]), now, closed)
        system = prompts.render(SYSTEM)
        shown = filing.within(INPUT, int(config["evidence_chars"]), **parts)
        await asyncio.to_thread(model_permission.check, permit)
        data, model, usd = await filing.structured(
            system, shown, SCHEMA, transport, AGAIN, job=JOB, config=config, check=lambda data: _unusable(data, named)
        )
        # The writing pass over a response can itself spend money.
        await asyncio.to_thread(model_permission.check, permit)
        found = await _answer(problem, named, data, model, usd, now, closed)
    except filing.FilingError:
        await asyncio.to_thread(_set_failed, permit, now)
        raise
    row["assessment"] = await asyncio.to_thread(_keep, permit, found)
    if events is not None:
        events.emit(
            CHECKED,
            {"signature": signature, "verdict": found.verdict, "model": found.model, "usd_cost": found.usd_cost},
            actor="planner",
        )
    return found, True


def found_text(found: Check) -> list[str]:
    """What an issue or a comment says of a check that found no fault, or could not tell: the verdict, why, and the
    code it cites. Code's words around the reason, which already had the writing pass."""
    said = (
        "Muxxy checked the code and found no fault in Muxxy"
        if found.verdict == rules.NOT_A_BUG
        else "Muxxy checked the code and could not tell whether this is a fault in Muxxy"
    )
    return [f"{said}: {found.reason}", *(["", "Code the check cites:", "", *cited(found)] if found.cites else [])]


def cited(found: Check) -> list[str]:
    """The code a check cites, as a list: written by code from the cites the answer kept."""
    return [f"- `{cite}`" for cite in found.cites]
