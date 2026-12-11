"""One issue for each thing Muxxy files, however often the work that files it is cut short and tried again
(docs/technical-design.md, "Deploys").

A deploy restarts the planner while a sweep or an approval runs. A filing cut between the tracker's answer and the
record of it filed the same issue again on the next try. `once` records the filing's key before it asks the
tracker, and the issue's provenance line carries the key's mark (`Provenance.filing`, from `mark`). A try that
finds the key recorded with no issue looks for the mark among the repo's open issues, and files only when none
carries it.

An issue Muxxy files on its own, with no goal to take it in, goes to its project's pick-up status through `settle`,
so a person or a goal can pick it up: System health's issues and the security alerts' alike.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from meta_harness import db, errors
from meta_harness.run_service import provenance
from meta_harness.trackers.base import Issue, TrackerError


class Unmarked(errors.Fault):
    """An issue was to be filed without its filing's mark: a second try could not find it."""


def mark(key: str) -> str:
    """The key's mark, for the provenance line: hex only, so every tracker keeps it as written."""
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def _marked(text: Any, key: str) -> bool:
    return any(line.get("filing") == mark(key) for line in provenance.parse(str(text)))


def _signed(text: Any, key: str) -> bool:
    """Whether the text was prepared to carry the key's mark. A text prepared with no context (outbound.trusted)
    says nothing either way."""
    context = getattr(text, "context", None)
    if context is None:
        return True
    return getattr(context.provenance, "filing", "") == mark(key)


async def once(
    key: str,
    writer: Any,
    repo: str,
    text: Any,
    create: Callable[[], Awaitable[Any]],
    goal_id: str = "",
    label: str | None = None,
    parent: str = "",
    look_in: Sequence[str] = (),
) -> Any:
    """Files the issue KEY names, once: CREATE asks the tracker for it, with TEXT as its body. Returns the issue,
    or the open one an earlier try filed. One an earlier try filed that is closed or gone now (a split undone, say)
    is filed again. LABEL narrows the search of the open issues to the label the issue carries; the search is of
    REPO's and of each in LOOK_IN (a tracker that files an epic under no repo of its own lists it under another).

    PARENT: the issue CREATE files it under. One an earlier try filed is returned as under it: a tracker reads
    no parent back on every issue (GitHub), and the caller would report a parent refused that was not.

    Raises:
        Unmarked: TEXT was prepared with a provenance that lacks the key's mark.
        TrackerError: The tracker refused, or its open issues could not be read after a try that may have filed
            the issue. The key stays recorded, so the next try looks again.
    """
    if not _signed(text, key):
        raise Unmarked(
            f"the issue for {key} has no filing mark in its provenance line, so a second try could not find it"
        )
    row = await asyncio.to_thread(_row, key)
    found = None
    if row is None:
        await asyncio.to_thread(_start, key, repo, goal_id)
    elif row["ref"]:
        found = await still_open(writer, row["ref"])
    else:
        found = await _marked_among(writer, [repo, *look_in], label, key)
        if found is not None:
            await asyncio.to_thread(_filed, key, found.ref)
    if found is not None:
        return replace(found, parent=parent) if parent and isinstance(found, Issue) else found
    made = await create()
    await asyncio.to_thread(_filed, key, made.ref)
    return made


async def still_open(writer: Any, ref: str) -> Any:
    """The issue at REF while it is open; None once it is closed, or gone from the tracker.

    Raises:
        TrackerError: The tracker could not be read.
    """
    try:
        filed = await writer.read(ref)
    except TrackerError as err:
        if err.status in (404, 410):
            return None
        raise
    return filed if filed.state == "open" else None


@dataclass(frozen=True)
class Settled:
    """What the tracker refused when a new issue was settled: None for each step it took."""

    moved: Exception | None = None
    assigned: Exception | None = None


async def settle(writer: Any, ref: str, assignee: str = "") -> Settled:
    """Moves an issue Muxxy filed on its own to its project's pick-up status (the tracker's `make_ready`), and
    assigns it when an assignee is named. Never raises: the issue is filed, and a person can do the rest in the
    tracker, so each refusal is returned for the caller to log in its own words."""
    moved = assigned = None
    move = getattr(writer, "make_ready", None)
    if move is not None:
        try:
            await move(ref)
        except (TrackerError, ValueError) as err:
            moved = err
    if assignee:
        try:
            await writer.assign(ref, assignee)
        except (TrackerError, ValueError) as err:
            assigned = err
    return Settled(moved, assigned)


async def _marked_among(writer: Any, repos: list[str], label: str | None, key: str) -> Any:
    """The open issue that carries the key's mark, in any of the repos; None when none does."""
    for repo in dict.fromkeys(repos):
        for issue in await writer.list_open(repo, label):
            if _marked(getattr(issue, "body", "") or "", key):
                return issue
    return None


def _row(key: str) -> dict[str, Any] | None:
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT ref FROM planner.filing WHERE key = %s", (key,)).fetchone()
    return {"ref": row[0]} if row else None


def _start(key: str, repo: str, goal_id: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.filing (key, repo, goal_id) VALUES (%s, %s, %s) ON CONFLICT (key) DO NOTHING",
            (key, repo, goal_id or None),
        )


def _filed(key: str, ref: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.filing SET ref = %s, filed_at = now() WHERE key = %s", (ref, key))
