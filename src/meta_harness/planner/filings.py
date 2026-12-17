"""One issue for each thing Muxxy files, however often the work that files it is cut short and tried again
(docs/technical-design.md, "Deploys").

A deploy restarts the planner while a sweep or an approval runs. A filing cut between the tracker's answer and the
record of it filed the same issue again on the next try. `once` records the filing's key before it asks the
tracker, and the issue's provenance line carries the key's mark (`Provenance.filing`, from `mark`). A try that
finds the key recorded with no issue looks for the mark among the repo's open issues, and files only when none
carries it.

An issue Muxxy files on its own, with no goal to take it in, goes to its project's pick-up status through `settle`,
so a person or a goal can pick it up: System health's issues, the security alerts' and a review's follow-ups alike.
A project that names no pick-up status leaves such an issue where the tracker put it, so `settle` lists that
project once in what needs the operator (fallback.unset) until an issue filed there moves again, or a trackers save
or rollback names the project's pick-up status (`pickup_saved`).

`settle` tries the move once, as the issue is filed. Each issue it could not move is recorded in the planner's
events (PICKUP_EVENT): the tracker refused, Muxxy could not ask, or the project named no pick-up status. `recheck`
looks at each again on a pace and tries the move again, so a fixed workflow or a pick-up status chosen later moves
the issue. Needs you lists each one the tracker refused or Muxxy could not ask (`unmoved`,
actions.for_unmoved) until it reaches its pick-up status or closes.

A key can also name a part of what an issue holds, such as one finding of a review's follow-ups. `hold` records
the keys against the issue, and `holding` finds the open issue that holds each one, so the same thing raised again
goes on that issue and is not filed twice. These records name no goal: a finding is the repo's, whichever goal's
pull request raised it, so every goal's sweep reads them.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from meta_harness import db, errors, fallback
from meta_harness.run_service import provenance
from meta_harness.trackers.base import MOVED, THERE, UNSET, Issue, Ready, TrackerError

log = logging.getLogger("meta_harness.planner")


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


# What became of an issue `settle` could not move to its project's pick-up status, one event each time that changes.
PICKUP_EVENT = "filed_issue_pickup"
# The tracker refused the move; Muxxy could not ask for it; the project names no pick-up status; the issue is in its
# pick-up status now; it is closed or gone.
REFUSED, UNTRIED, NO_PICKUP, READY, CLOSED = "refused", "untried", "unset", "ready", "closed"
# The ones Needs you asks a person about. A project with no pick-up status is one setting, listed once (`_listed`).
ASKED = (REFUSED, UNTRIED)
# The ones `recheck` looks at again.
WAITING = (REFUSED, UNTRIED, NO_PICKUP)
# Why an issue was not moved when Muxxy's own code failed before the tracker answered. The error is in the log.
UNASKED = "an error in Muxxy stopped it. System health lists the error"
# How often `recheck` runs, and how many PICKUP_EVENT events `unmoved` reads in one page.
RECHECK_SECONDS = 600.0
EVENTS_READ = 500

# Where `settle` records an issue it could not move: the planner's events, once it serves (`install`). None
# records nothing, as in a test that does not ask for it.
_events: Any = None


def install(events: Any) -> None:
    """Sets where `settle` records what it could not move, so every filer's issues reach Needs you without each
    one passing its events: System health's, the security alerts' and a review's follow-ups alike."""
    global _events
    _events = events


@dataclass(frozen=True)
class Tried:
    """One try to move an issue to its project's pick-up status. state: one of the states above, "" for a tracker
    with no statuses to move through. reason: the tracker's words, or what kept Muxxy from asking. error: what
    was raised. ready: what the tracker answered."""

    state: str
    reason: str = ""
    error: Exception | None = None
    ready: Ready | None = None


async def _try(writer: Any, ref: str) -> Tried:
    """Asks the tracker to move the issue to its project's pick-up status. Never raises: an error that is not the
    tracker's refusal is what kept Muxxy from asking. Its kind goes to the log, where System health finds it, and
    the reason sends the operator there."""
    move = getattr(writer, "make_ready", None)
    if move is None:
        return Tried(UNTRIED, "this tracker gives Muxxy no way to move an issue")
    try:
        ready = await move(ref)
    except (TrackerError, ValueError) as err:
        return Tried(REFUSED, str(err).rstrip("."), err)
    except Exception as err:  # noqa: BLE001 - the issue is filed: said and tried again, never raised to the filer
        # No tracker refuses this way: the adapter or the code before it failed, so it is Muxxy's to fix.
        log.warning(
            "issue %s: Muxxy could not ask the tracker to move it: %s: %s",
            ref,
            type(err).__name__,
            err,
            extra={"problem": "defect"},
        )
        return Tried(UNTRIED, UNASKED, err)
    if ready.outcome == UNSET:
        return Tried(NO_PICKUP, ready.said, ready=ready)
    return Tried(READY if ready.outcome in (MOVED, THERE) else "", ready=ready)


def _record(events: Any, ref: str, state: str, reason: str) -> None:
    """Records what became of the issue's move. It names no goal: the issue is the deployment's, and only a
    sysadmin reads it."""
    if events is not None:
        events.emit(PICKUP_EVENT, {"ref": ref, "state": state, "reason": reason}, actor="planner")


def unmoved(events: Any, states: Sequence[str] = ASKED) -> list[dict[str, str]]:
    """Each issue whose last recorded state is one of STATES, newest first, with its state and reason. It reads
    every PICKUP_EVENT event, a page at a time: an issue still waiting stays listed and rechecked however many
    events came after its own.

    Raises:
        Exception: The events could not be read.
    """
    last: dict[str, dict[str, str]] = {}
    for event in _pickup_events(events):
        payload = event.get("payload") or {}
        if ref := str(payload.get("ref") or ""):
            last.pop(ref, None)
            last[ref] = {
                "ref": ref,
                "state": str(payload.get("state") or ""),
                "reason": str(payload.get("reason") or ""),
            }
    return [item for item in reversed(last.values()) if item["state"] in states]


def _pickup_events(events: Any) -> list[dict[str, Any]]:
    """Every PICKUP_EVENT event, oldest first, read forward a page at a time until a page comes back short."""
    found: dict[int, dict[str, Any]] = {}
    after = 0
    while True:
        page = events.read(after, EVENTS_READ, event_type=PICKUP_EVENT)["events"]
        for event in page:
            found[int(event.get("position") or 0)] = event
        newest = max((int(e.get("position") or 0) for e in page), default=after)
        if len(page) < EVENTS_READ or newest <= after:
            break
        after = newest
    return [found[position] for position in sorted(found)]


async def recheck(tracker: Any, events: Any) -> list[str]:
    """Looks again at each issue `settle` could not move, and tries the move again: the workflow or the pick-up
    status may have been fixed since. Records each one whose state changed, so Needs you drops one that reached
    its pick-up status or closed. TRACKER reads and moves any issue by its ref. Returns the refs recorded.

    Raises:
        Exception: The events could not be read. The next turn tries again.
    """
    changed = []
    for item in await asyncio.to_thread(unmoved, events, WAITING):
        ref = item["ref"]
        try:
            issue = await still_open(tracker, ref)
        except (TrackerError, ValueError):
            # Not read now; the next turn asks again.
            continue
        if issue is None:
            state, reason = CLOSED, ""
        else:
            tried = await _try(tracker, ref)
            if tried.ready is not None:
                _listed(tried.ready)
            state, reason = tried.state or READY, tried.reason
        if (state, reason) != (item["state"], item["reason"]):
            _record(events, ref, state, reason)
            changed.append(ref)
    return changed


@dataclass(frozen=True)
class Settled:
    """What the tracker refused when a new issue was settled: None for each step it took."""

    # What the tracker refused, or what kept Muxxy from asking it, for the move.
    moved: Exception | None = None
    assigned: Exception | None = None
    # The issue's project names no pick-up status, so the issue stays where the tracker put it: what that leaves
    # undone and where to set it, the first time this planner meets that project, for the caller to log once. ""
    # otherwise.
    unset: str = ""


async def settle(writer: Any, ref: str, assignee: str = "") -> Settled:
    """Moves an issue Muxxy filed on its own to its project's pick-up status (the tracker's `make_ready`), and
    assigns it when an assignee is named. Never raises: the issue is filed, and a person can do the rest in the
    tracker, so each refusal is returned for the caller to log in its own words, and so is a project with no
    pick-up status, the first time. An issue it could not move is recorded (`install`), for Needs you and for
    `recheck` to try again."""
    assigned = None
    tried = await _try(writer, ref)
    unset = _listed(tried.ready) if tried.ready is not None else ""
    if tried.state in WAITING:
        _record(_events, ref, tried.state, tried.reason)
    if assignee:
        try:
            await writer.assign(ref, assignee)
        except (TrackerError, ValueError) as err:
            assigned = err
    return Settled(tried.error, assigned, unset)


def _listed(ready: Ready) -> str:
    """Lists a project that names no pick-up status in what needs the operator, one entry for each project, and
    drops it once an issue there reaches its pick-up status. Returns what to log when it is newly listed."""
    if ready.outcome == UNSET:
        return ready.said if fallback.unset(ready.setting, ready.said) else ""
    if ready.outcome in (MOVED, THERE) and ready.setting:
        fallback.clear(ready.setting)
    return ""


def pickup_saved(kind: str, document: dict[str, Any]) -> None:
    """Drops each project `settle` listed for naming no pick-up status once the trackers configuration made active
    names one, so what needs the operator stops listing it at the save, not at the next issue filed there or the
    next restart. The configuration API calls it after each save and rollback of any kind (config/api.py)."""
    if kind != "trackers":
        return
    for name, entry in list(fallback.DEFAULTED.items()):
        if entry.get("default") == fallback.NOT_SET and _filled(document, name):
            fallback.clear(name)


def _filled(document: dict[str, Any], setting: str) -> bool:
    """Whether the document gives the setting a value, reading its name as its place in the trackers
    configuration, as `make_ready` names it (Ready.setting: `trackers.jira.projects.VL.pickup_status`)."""
    found: Any = document
    for part in setting.split("."):
        found = found.get(part) if isinstance(found, dict) else None
    return isinstance(found, str) and bool(found.strip())


async def holding(reader: Any, keys: Sequence[str]) -> dict[str, str]:
    """For each of the keys recorded against an issue that is still open, that issue's ref. READER reads any
    issue by its ref. An issue closed or gone since holds nothing.

    Raises:
        TrackerError: The tracker could not be read.
    """
    recorded = await asyncio.to_thread(_refs, list(dict.fromkeys(keys)))
    still: dict[str, bool] = {}
    for ref in dict.fromkeys(recorded.values()):
        still[ref] = await still_open(reader, ref) is not None
    return {key: ref for key, ref in recorded.items() if still[ref]}


async def hold(keys: Sequence[str], repo: str, ref: str) -> None:
    """Records the keys against the issue at REF: from now on it holds what they name, in place of any issue
    that held them before."""
    await asyncio.to_thread(_hold, list(dict.fromkeys(keys)), repo, ref)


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


def _refs(keys: list[str]) -> dict[str, str]:
    if not keys:
        return {}
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT key, ref FROM planner.filing WHERE key = ANY(%s) AND ref IS NOT NULL", (keys,)
        ).fetchall()
    return {row[0]: row[1] for row in rows}


def _hold(keys: list[str], repo: str, ref: str) -> None:
    with db.session(autocommit=True) as conn:
        for key in keys:
            conn.execute(
                "INSERT INTO planner.filing (key, repo, ref, filed_at) VALUES (%s, %s, %s, now()) "
                "ON CONFLICT (key) DO UPDATE SET ref = EXCLUDED.ref, repo = EXCLUDED.repo, filed_at = now()",
                (key, repo, ref),
            )
