"""Another model reads a change for its security, where a person approved it before.

A workflow runs with the repo's secrets as soon as it is pushed, and what is under `deploy/` runs with the
deployment's own authority once merged. At Chill and Standard a person decides on each such change. Assertive
and YOLO are the goal's owner saying not to be asked, so at those levels a model other than the one that wrote
the change reads it first. What it passes goes on. What it does not goes to a fix run.

It is a review run like any other (RunTask._security), so the task's spend limit, its goal's budget and the
owner's keys all hold. It runs on the repo's default branch, never on the branch it judges: nothing the author
wrote, such as a changed AGENTS.md, can tell it what to do. The change itself is in its prompt.

It fails closed. A change that cannot be shown whole, and a run that ends with no verdict, are no pass. A
verdict is for exactly what was read (its subject), kept once (`tasks.security_review`), and read again by the
push and the merge themselves.
"""

import hashlib
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from meta_harness.tasks.workflow_changes import MAX_DIFF_CHARS, plainly
from meta_harness import display, errors, prompts

TEMPLATE = "security-v2"
# How many fix runs a task gets for what a security review refused, until a person acts on the task. A second
# refusal is a person's: sent back again and again, one task was refused through 13 runs on 2026-12-05.
FIX_RUNS = 1
MAX_FINDINGS = 10
# How the subject of a whole pull request's review starts. A workflow change's is its digest (workflow_changes.py).
PULL = "pull:"
# GitHub lists this many of a pull request's files at most, so a longer list may be cut short.
MAX_FILES = 3000


class ReviewError(errors.OutsideError, RuntimeError):
    """The change cannot be reviewed, so it has not passed. The message says why."""

    # Why is the task's own change (too big, cut short, a new commit): that task's to settle, not Muxxy's code.
    marks = "work"


@dataclass
class Verdict:
    """What the review said. reviewer is the model pair that made it."""

    passed: bool
    summary: str
    findings: list[dict[str, Any]] = field(default_factory=list)
    reviewer: str = ""


def kept(conn: psycopg.Connection, task_id: str, subject: str) -> Verdict | None:
    """What this prompt's review said of exactly this subject before; None when it has not read it. A verdict
    belongs to the prompt that gave it, so a change an earlier prompt judged is read once more."""
    row = conn.execute(
        "SELECT passed, summary, findings, reviewer FROM tasks.security_review WHERE task_id = %s AND subject = %s "
        "AND template = %s",
        (task_id, subject, TEMPLATE),
    ).fetchone()
    return Verdict(bool(row[0]), row[1], list(row[2]), row[3]) if row else None


def verdicts(conn: psycopg.Connection, task_id: str) -> list[dict[str, Any]]:
    """Every verdict kept for the task, oldest first, each with what it read (its subject)."""
    rows = conn.execute(
        "SELECT subject, passed, summary, findings, reviewer, reviewed_at FROM tasks.security_review "
        "WHERE task_id = %s ORDER BY reviewed_at",
        (task_id,),
    ).fetchall()
    names = ("subject", "passed", "summary", "findings", "reviewer", "reviewed_at")
    return [dict(zip(names, row, strict=True)) for row in rows]


def for_page(verdicts: list[dict[str, Any]], files: Sequence[dict[str, Any]] | None) -> dict[str, Any] | None:
    """The verdict a task's page shows: the one on the pull request as it is now, or else the newest. `current` says
    whether it is about the pull request as it is now. It is None when nothing says: GitHub did not answer (files is
    None), or the review read a workflow change before it was pushed."""
    if not verdicts:
        return None
    now = pull_subject(files) if files is not None else ""
    found = next((verdict for verdict in verdicts if now and verdict["subject"] == now), verdicts[-1])
    comparable = bool(now) and found["subject"].startswith(PULL)
    shown = {name: value for name, value in found.items() if name != "subject"}
    return shown | {"current": found["subject"] == now if comparable else None}


def keep(conn: psycopg.Connection, task_id: str, subject: str, verdict: Verdict) -> None:
    """Keeps a verdict. The first one this prompt gives a subject stands: asking again until one passes is no
    review. It takes the place of an earlier prompt's."""
    conn.execute(
        "INSERT INTO tasks.security_review AS kept (task_id, subject, passed, summary, findings, reviewer, template) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (task_id, subject) DO UPDATE SET passed = EXCLUDED.passed, "
        "summary = EXCLUDED.summary, findings = EXCLUDED.findings, reviewer = EXCLUDED.reviewer, "
        "template = EXCLUDED.template, reviewed_at = now() WHERE kept.template IS DISTINCT FROM EXCLUDED.template",
        (task_id, subject, verdict.passed, verdict.summary, Jsonb(verdict.findings), verdict.reviewer, TEMPLATE),
    )


def take_fix(conn: psycopg.Connection, task_id: str, subject: str) -> bool:
    """Whether the task has its fix run for this refused change: FIX_RUNS, until a person retries, starts over
    or merges the task. The first refused change takes it, and keeps it each time it is asked about again, so a
    retried activity, or a merge asked for again at the same commit, still gets its fix run. False for a later
    change, which is then a person's to decide."""
    row = conn.execute(
        "UPDATE tasks.task SET security_fixes = security_fixes + 1, security_fix_subject = %s "
        "WHERE id = %s AND security_fixes < %s RETURNING id",
        (subject, task_id, FIX_RUNS),
    ).fetchone()
    if row is not None:
        return True
    taken = conn.execute("SELECT security_fix_subject FROM tasks.task WHERE id = %s", (task_id,)).fetchone()
    return taken is not None and taken[0] == subject


def judged(review: dict[str, Any], reviewer: str) -> Verdict:
    """The verdict of a review run. Only a clean one that found nothing at all is a pass."""
    summary = str(review.get("summary") or "").strip()[:1000]
    found = review.get("findings") or []
    passed = review.get("verdict") == "clean" and not found
    findings = [
        {"path": str(f.get("path") or ""), "body": str(f["body"]).strip()[:1000]}
        for f in found[:MAX_FINDINGS]
        if isinstance(f, dict) and str(f.get("body") or "").strip()
    ]
    if not passed and not findings:
        findings = [{"path": "", "body": summary or "The security review did not pass this change."}]
    return Verdict(passed, summary, findings, reviewer)


def prompt(repo: str, title: str, description: str, change: str, held: dict[str, str]) -> str:
    """The review run's prompt. Its markers are made new for each prompt, so no text in the change or the task
    can be one of them, and every line of the change is shown. held is the paths that run with the control
    plane's own authority, each with what it holds: the prompt lists them, so the list has one source.

    Raises:
        ReviewError: There is no change to read, or it is too long to read whole.
    """
    shown = plainly(change)
    if not shown.strip():
        raise ReviewError("there is no change to review")
    if len(shown) > MAX_DIFF_CHARS:
        raise ReviewError(
            f"the change is {display.number(len(shown))} characters, and a review reads all of it: "
            f"{display.number(MAX_DIFF_CHARS)} at most. Split the task"
        )
    task = plainly(f"{title}\n\n{description}")[:20_000]
    controls = "\n".join(f"- {path}: {what}." for path, what in held.items())
    return prompts.render(
        TEMPLATE, repo=repo, mark=secrets.token_hex(8), task=task, change=shown, controls=controls
    ).text


def _whole(f: dict[str, Any]) -> bool:
    """Whether GitHub shows all of this file's change: it leaves out or cuts a large or a binary file's."""
    lines = (f.get("patch") or "").split("\n")
    shown = (sum(line.startswith("+") for line in lines), sum(line.startswith("-") for line in lines))
    counted = (int(f.get("additions") or 0), int(f.get("deletions") or 0))
    return shown == counted and (bool(f.get("patch")) or f.get("status") == "renamed")


def pull_subject(files: Sequence[dict[str, Any]]) -> str:
    """What a review of this pull request is about: a digest of every file's name and contents. It is of the contents,
    so it stands when the base comes in and changes none of these files."""
    exact = [
        [f["path"], f.get("previous_path"), f.get("status"), f.get("sha"), f.get("patch")]
        for f in sorted(files, key=lambda f: f["path"])
    ]
    return PULL + hashlib.sha256(json.dumps(exact).encode()).hexdigest()


def pull_change(files: list[dict[str, Any]], held: tuple[str, ...]) -> tuple[str, str]:
    """A pull request's change as (subject, text): what the review is about (pull_subject), and the text it reads. What
    is under held comes first and is always whole. Every other file comes after, since what is held may run it. One
    that cannot be shown, or does not fit, is named.

    Raises:
        ReviewError: A held file's change is not shown whole, or the list of files may be cut short.
    """
    if len(files) >= MAX_FILES:
        raise ReviewError(f"it changes {display.number(MAX_FILES)} files or more, and GitHub lists no more than that")

    def is_held(f: dict[str, Any]) -> bool:
        return any(p.startswith(held) for p in (f["path"], f.get("previous_path")) if p)

    parts, left_out, size = [], [], 0
    for f in sorted(files, key=lambda f: (not is_held(f), f["path"])):
        was = f" (was {f['previous_path']})" if f.get("previous_path") else ""
        part = f"=== {f['path']}{was}: {f.get('status')} ===\n{f.get('patch') or '(moved, with the same contents)'}"
        length = len(plainly(part))
        if is_held(f):
            if not _whole(f) or not f.get("sha"):
                raise ReviewError(f"GitHub does not show all of the change to {f['path']}, so it cannot be reviewed")
        elif not _whole(f) or size + length > MAX_DIFF_CHARS * 9 // 10:
            left_out.append(f"{f['path']}{was}: {f.get('status')}")
            continue
        parts.append(part)
        size += length
    if left_out:
        parts.append("=== changed, and not shown ===\n" + "\n".join(left_out))
    return pull_subject(files), "\n\n".join(parts)
