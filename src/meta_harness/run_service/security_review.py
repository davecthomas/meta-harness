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
from dataclasses import dataclass, field
from pathlib import Path
from string import Template
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from meta_harness.tasks.workflow_changes import MAX_DIFF_CHARS, plainly

TEMPLATE = "security-v1"
MAX_FINDINGS = 10
# GitHub lists this many of a pull request's files at most, so a longer list may be cut short.
MAX_FILES = 3000


class ReviewError(RuntimeError):
    """The change cannot be reviewed, so it has not passed. The message says why."""


@dataclass
class Verdict:
    """What the review said. reviewer is the model pair that made it."""

    passed: bool
    summary: str
    findings: list[dict[str, Any]] = field(default_factory=list)
    reviewer: str = ""


def kept(conn: psycopg.Connection, task_id: str, subject: str) -> Verdict | None:
    """What was said of exactly this subject before; None when it was not reviewed."""
    row = conn.execute(
        "SELECT passed, summary, findings, reviewer FROM tasks.security_review WHERE task_id = %s AND subject = %s",
        (task_id, subject),
    ).fetchone()
    return Verdict(bool(row[0]), row[1], list(row[2]), row[3]) if row else None


def keep(conn: psycopg.Connection, task_id: str, subject: str, verdict: Verdict) -> None:
    """Keeps a verdict. The first one for a subject stands: asking again until one passes is no review."""
    conn.execute(
        "INSERT INTO tasks.security_review (task_id, subject, passed, summary, findings, reviewer) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (task_id, subject, verdict.passed, verdict.summary, Jsonb(verdict.findings), verdict.reviewer),
    )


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


def prompt(prompts: Path, repo: str, title: str, description: str, change: str) -> str:
    """The review run's prompt. Its markers are made new for each prompt, so no text in the change or the task
    can be one of them, and every line of the change is shown.

    Raises:
        ReviewError: There is no change to read, or it is too long to read whole.
    """
    shown = plainly(change)
    if not shown.strip():
        raise ReviewError("there is no change to review")
    if len(shown) > MAX_DIFF_CHARS:
        raise ReviewError(
            f"the change is {len(shown):,} characters, and a review reads all of it: {MAX_DIFF_CHARS:,} at most. "
            "Split the task"
        )
    template = (prompts / f"{TEMPLATE}.txt").read_text(encoding="utf-8")
    task = plainly(f"{title}\n\n{description}")[:20_000]
    values = {"repo": repo, "mark": secrets.token_hex(8), "task": task, "change": shown}
    return Template(template).substitute(values).strip()


def _whole(f: dict[str, Any]) -> bool:
    """Whether GitHub shows all of this file's change: it leaves out or cuts a large or a binary file's."""
    lines = (f.get("patch") or "").split("\n")
    shown = (sum(line.startswith("+") for line in lines), sum(line.startswith("-") for line in lines))
    counted = (int(f.get("additions") or 0), int(f.get("deletions") or 0))
    return shown == counted and (bool(f.get("patch")) or f.get("status") == "renamed")


def pull_change(files: list[dict[str, Any]], held: tuple[str, ...]) -> tuple[str, str]:
    """A pull request's change as (subject, text): a digest of every file's name and contents, and the text a
    review reads. What is under held comes first and is always whole. Every other file comes after, since what
    is held may run it. One that cannot be shown, or does not fit, is named.

    The subject is of the contents, so it stands when the base comes in and changes none of these files.

    Raises:
        ReviewError: A held file's change is not shown whole, or the list of files may be cut short.
    """
    if len(files) >= MAX_FILES:
        raise ReviewError(f"it changes {MAX_FILES:,} files or more, and GitHub lists no more than that")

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
    exact = [
        [f["path"], f.get("previous_path"), f.get("status"), f.get("sha"), f.get("patch")]
        for f in sorted(files, key=lambda f: f["path"])
    ]
    return "pull:" + hashlib.sha256(json.dumps(exact).encode()).hexdigest(), "\n\n".join(parts)
