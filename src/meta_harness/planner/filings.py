"""One issue for each thing Muxxy files, however often the work that files it is cut short and tried again
(docs/technical-design.md, "Deploys"), and the one move of a filed issue to its project's pick-up status. The
issue builder (issue_builder.py) is the one caller of `once` and `settle`: every issue Muxxy files goes through it.

A deploy restarts the planner while a sweep or an approval runs. A filing cut between the tracker's answer and the
record of it filed the same issue again on the next try. `once` records the filing's key before it asks the
tracker, and the issue's provenance line carries the key's mark (`Provenance.filing`, from `mark`). A try that
finds the key recorded with no issue looks for the mark among the repo's open issues, and files only when none
carries it.

Every issue Muxxy files goes to its project's pick-up status through `settle`, so a person or a goal can pick it
up. A project that names no pick-up status leaves the issue where the tracker put it, so `settle` lists that
project once in what needs the operator (fallback.unset) until an issue filed there moves again, or a trackers save
or rollback names the project's pick-up status (`pickup_saved`).

`move` is the one try of that move, and records what became of it: `settle` as the issue is filed, `recheck` on a
pace, and a person's press on a stuck follow-up (stuck_follow_ups.py). Each issue that did not move is recorded in
the planner's events (PICKUP_EVENT): the tracker refused, Muxxy could not ask, or the project named no pick-up
status. That is the one retry list. `recheck` looks at each again on a pace and tries the move again, so a fixed
workflow or a pick-up status chosen later moves the issue, and leaves alone an issue whose task has started. A
goal's page asks its owner about the goal's own issues on the list (`unmoved_of`). Needs you asks a sysadmin about
the rest that the tracker refused or Muxxy could not ask (`unmoved`, actions.for_unmoved), until each reaches its
pick-up status or closes.

A key can also name a part of what an issue holds, such as one finding of a review's follow-ups. `hold` records
the keys against the issue, and `holding` finds the open issue that holds each one, so the same thing raised again
goes on that issue and is not filed twice. These records name no goal: a finding is the repo's, whichever goal's
pull request raised it, so every goal's sweep reads them.

A filing also keeps what the issue builder paid for to make its issue ready (`kept`, `keep`): the parts it drafted,
the sizing, the split of a draft too large for one run and the last paid try that failed, so a retry pays for nothing
twice. The sweep takes the sizing from it for an issue the builder filed (`sizing_of`) while the issue says what the
builder wrote.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from meta_harness import db, fallback, work
from meta_harness.health import authorization, settings as health_settings
from meta_harness.planner import copies
from meta_harness.run_service import provenance
from meta_harness.trackers.base import CHOSEN, MOVED, THERE, UNSET, Issue, Pickup, Ready, TrackerError

log = logging.getLogger("meta_harness.planner")


def mark(key: str) -> str:
    """The key's mark, for the provenance line: hex only, so every tracker keeps it as written."""
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def _marked(text: Any, key: str) -> bool:
    return any(line.get("filing") == mark(key) for line in provenance.parse(str(text)))


def belongs_to(issue: Issue, key: str) -> bool:
    """A marked draft or one of its parts can resume, even after a label edit or a lost create reply."""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT key,ref FROM planner.filing WHERE key=%s OR starts_with(key,%s)", (key, f"{key}:part ")
        )
        return any(ref == issue.ref or not ref and _marked(issue.body, part) for part, ref in rows)


def guarded(permit: authorization.Permit | None) -> bool:
    """After a switch in either direction, a retry must respect work already started or closed."""
    return permit is not None and (permit.record is not None or permit.run_id is not None)


async def once(
    key: str,
    writer: Any,
    repo: str,
    create: Callable[[], Awaitable[Any]],
    goal_id: str = "",
    label: str | None = None,
    parent: str = "",
    look_in: Sequence[str] = (),
    again: bool = True,
) -> Any:
    """Files the issue KEY names, once: CREATE makes it ready and asks the tracker for it, with a body whose
    provenance line carries the key's mark (`mark`). Returns the issue, or the open one an earlier try filed, and
    calls CREATE only when there is none: what it pays for is paid only for an issue about to be made. One an
    earlier try filed that is closed or gone now (a split undone, say) is filed again, unless AGAIN is False: then a
    closed one is returned as it is, and only one gone from the tracker is filed again. LABEL narrows the search of
    the open issues to the label the issue carries; the search is of REPO's and of each in LOOK_IN (a tracker that
    files an epic under no repo of its own lists it under another).

    CREATE returns None when it files no issue for the key: the issue builder split the draft into parts, each
    filed under a key of its own. None is returned then, and the key stays recorded with no issue.

    PARENT: the issue CREATE files it under. One an earlier try filed is returned as under it: a tracker reads
    no parent back on every issue (GitHub), and the caller would report a parent refused that was not.

    Raises:
        TrackerError: The tracker refused, or its open issues could not be read after a try that may have filed
            the issue. The key stays recorded, so the next try looks again.
        Exception: Whatever CREATE raises.
    """
    await authorization.before(key)
    row = await asyncio.to_thread(_row, key)
    protected = guarded(authorization.active())
    found = None
    if row is None:
        await asyncio.to_thread(_start, key, repo, goal_id)
    elif row["ref"]:
        found = await (still_open(writer, row["ref"]) if again and not protected else _still_there(writer, row["ref"]))
        if protected and not found:
            raise authorization.Stale()
    else:
        # A person may have removed the label after the tracker accepted a create whose reply was lost.
        found = await _marked_among(writer, [repo, *look_in], None if protected else label, key)
        if found is not None:
            await asyncio.to_thread(_filed, key, found.ref)
    if found is not None:
        return replace(found, parent=parent) if parent and isinstance(found, Issue) else found
    made = await create()
    if made is not None:
        await asyncio.to_thread(_filed, key, made.ref)
    return made


async def still_open(writer: Any, ref: str) -> Any:
    """The issue at REF while it is open; None once it is closed, or gone from the tracker.

    Raises:
        TrackerError: The tracker could not be read.
    """
    filed = await _still_there(writer, ref)
    return filed if filed is not None and filed.state == "open" else None


async def _still_there(writer: Any, ref: str) -> Any:
    """The issue at REF, open or closed; None once it is gone from the tracker.

    Raises:
        TrackerError: The tracker could not be read.
    """
    try:
        return await writer.read(ref)
    except TrackerError as err:
        if err.status in (404, 410):
            return None
        raise


# What became of an issue that did not move to its project's pick-up status, one event each time that changes.
PICKUP_EVENT = "filed_issue_pickup"
# The tracker refused the move; Muxxy could not ask for it; the project names no pick-up status; the issue is in its
# pick-up status now; it is closed or gone; its task has started, so Muxxy moves it through its statuses itself.
REFUSED, UNTRIED, NO_PICKUP, READY, CLOSED, STARTED = "refused", "untried", "unset", "ready", "closed", "started"
# The ones Needs you asks a person about. A project with no pick-up status is one setting, listed once (`_listed`).
ASKED = (REFUSED, UNTRIED)
# The ones `recheck` looks at again.
WAITING = (REFUSED, UNTRIED, NO_PICKUP)
# What `move` compares its try with when nobody knows what the retry list holds for the issue: it records any
# outcome, so a press that moved the issue takes it off the list.
UNKNOWN = ("", "")
# Why an issue was not moved when Muxxy's own code failed before the tracker answered. The error is in the log.
UNASKED = "an error in Muxxy stopped it. System health lists the error"
# How often `recheck` runs, and how many PICKUP_EVENT events `unmoved` reads in one page.
RECHECK_SECONDS = 600.0
EVENTS_READ = 500
# The retry list's events name no goal, and `recheck` reads every goal's links to them: both read as the deployment.
LIST_READER = work.Work.for_deployment("the issues that wait for their pick-up status")

# Where `move` records what became of an issue: the planner's events, once it serves (`install`). None records
# nothing, as in a test that does not ask for it.
_events: Any = None


def install(events: Any) -> None:
    """Sets where `move` records what became of an issue, so every issue Muxxy files reaches the retry list
    without each creator passing its events."""
    global _events
    _events = events


@dataclass(frozen=True)
class Tried:
    """One try to move an issue to its project's pick-up status. state: one of the states above, "" for a tracker
    with no statuses to move through. reason: the tracker's words, or what kept Muxxy from asking. error: what
    was raised. ready: what the tracker answered. unset: what a project with no pick-up status leaves undone, the
    first time this planner met that project, for the caller to log once; "" otherwise."""

    state: str
    reason: str = ""
    error: Exception | None = None
    ready: Ready | None = None
    unset: str = ""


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


async def move(writer: Any, ref: str, was: tuple[str, str] | None = None, events: Any = None) -> Tried:
    """Asks the tracker to move the issue to its project's pick-up status, and records on the retry list what
    became of it when that differs from WAS, the state and reason last recorded for it. None: the list does not
    hold the issue, so only a move that did not happen is recorded. UNKNOWN: any outcome is recorded. Lists a
    project that names no pick-up status in what needs the operator, once (`_listed`). Never raises. EVENTS: where
    to record, by default where the planner installed (`install`)."""
    try:
        permit = authorization.active()
        if was is not None and not permit:
            permit = await asyncio.to_thread(permit_for, ref)
        with authorization.working(permit) if permit else nullcontext():
            if await authorization.start(ref, "move"):
                tried = await _try(writer, ref)
                await authorization.finish(ref, "move", done=tried.state not in WAITING)
            else:
                tried = Tried(READY)
    except authorization.Stale as err:
        return Tried(UNTRIED, str(err), err)
    if tried.ready is not None:
        tried = replace(tried, unset=_listed(tried.ready))
    now = (tried.state or READY, tried.reason)
    changed = tried.state in WAITING if was is None else now != was
    if changed:
        _record(_events if events is None else events, ref, *now)
    return tried


def permit_for(ref: str, *, health: bool = False) -> authorization.Permit | None:
    """A legacy filing without a verified episode cannot move after the switch."""
    with db.session(LIST_READER) as conn:
        known = conn.execute(
            "SELECT 1 FROM planner.filing WHERE ref=%s AND starts_with(key, %s)", (ref, authorization.PREFIX)
        ).fetchone()
        return authorization.for_issue(conn, ref, health=health or bool(known))


def _record(events: Any, ref: str, state: str, reason: str) -> None:
    """Records what became of the issue's move. It names no goal: the retry list is the deployment's, and a goal's
    page reads it for the goal's own issues (`unmoved_of`)."""
    if events is not None:
        events.emit(PICKUP_EVENT, {"ref": ref, "state": state, "reason": reason}, actor="planner")


def unmoved_of(events: Any, links: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """The open issues among a goal's LINKS that are on the retry list for a person to act on (`unmoved`), newest
    first, each with why: what the goal's page asks its owner. Read as the deployment, whoever asks: the list's
    events name no goal, and the page shows the goal's own issues alone. An issue the retry moved since, or that
    closed, has left the list. Empty when the events cannot be read: the page shows the rest."""
    open_refs = {link["ref"] for link in links if link.get("state") != "closed"}
    if not open_refs:
        return []
    try:
        with LIST_READER.run():
            found = unmoved(events)
    except Exception as err:  # noqa: BLE001 - the page goes on without them
        log.warning("could not read the issues Muxxy could not move: %s", err, extra={"problem": "outside"})
        return []
    return [{"ref": item["ref"], "reason": item["reason"]} for item in found if item["ref"] in open_refs]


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
    waiting = [item for item in reversed(last.values()) if item["state"] in states]
    if not waiting or states != ASKED:
        return waiting
    repairs = _repairs([item["ref"] for item in waiting])
    return [item for item in waiting if item["ref"] not in repairs]


def _repairs(refs: list[str]) -> set[str]:
    """A health move has to follow its own decision, not the generic move button."""
    from meta_harness.health import repair_inventory

    with db.session(LIST_READER) as conn:
        repairs = authorization.repair_refs(conn, refs)
        if repairs is None:
            return set()
        repairs.update(
            ref
            for (ref,) in conn.execute(
                "SELECT ref FROM planner.filing WHERE ref=ANY(%s) AND starts_with(key, %s)",
                (refs, authorization.PREFIX),
            )
        )
        return {ref for ref in repairs if not repair_inventory.unrelated(conn, ref=ref)}


def waiting_refs(events: Any) -> set[str]:
    """The refs on the retry list: issues Muxxy filed and could not move to their pick-up status, that no try since
    moved. Read as the deployment, whoever asks: the list's events name no goal.

    Raises:
        Exception: The events could not be read.
    """
    with LIST_READER.run():
        return {item["ref"] for item in unmoved(events, WAITING)}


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
    """Looks again at each issue on the retry list, and tries the move again: the workflow or the pick-up status
    may have been fixed since. Records each one whose state changed, so Needs you drops one that reached its
    pick-up status or closed. An issue whose task has started is not moved: Muxxy moves it through its statuses as
    it works, and a tracker moves an issue to its pick-up status from any status, In Progress too. It leaves the
    list as started. One the tracker cannot read now stays on it. TRACKER reads and moves any issue by its ref.
    Returns the refs recorded.

    Raises:
        Exception: The events or the goals' links could not be read. The next turn tries again.
    """
    waiting = await asyncio.to_thread(unmoved, events, WAITING)
    begun = await asyncio.to_thread(_begun, [item["ref"] for item in waiting])
    changed = []
    for item in waiting:
        ref, was = item["ref"], (item["state"], item["reason"])
        if ref in begun:
            _record(events, ref, STARTED, "")
            changed.append(ref)
            continue
        try:
            permit = await asyncio.to_thread(permit_for, ref)
            issue = await still_open(tracker, ref)
            if issue and not permit and not {health_settings.LABEL, health_settings.OLD_LABEL}.isdisjoint(issue.labels):
                # A label alone needs review. A confirmed unrelated issue keeps its ordinary retry.
                permit = await asyncio.to_thread(permit_for, ref, health=True)
        except (authorization.Stale, TrackerError, ValueError):
            # Not read now; the next turn asks again.
            continue
        if issue is None:
            _record(events, ref, CLOSED, "")
            changed.append(ref)
            continue
        if guarded(permit) and issue.in_progress:
            continue
        with authorization.working(permit) if permit else nullcontext():
            tried = await move(tracker, ref, was, events)
        if isinstance(tried.error, authorization.Stale):
            continue
        if (tried.state or READY, tried.reason) != was:
            changed.append(ref)
    for ref in await asyncio.to_thread(authorization.retries, "assign"):
        try:
            permit = await asyncio.to_thread(permit_for, ref)
            if not permit or not permit.config or not permit.config.assignee:
                continue
            issue = await still_open(tracker, ref)
            if issue and not issue.in_progress:
                with authorization.working(permit):
                    await _assign(tracker, ref, permit.config.assignee)
        except (authorization.Stale, TrackerError, ValueError):
            continue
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


async def settle(writer: Any, ref: str, assignee: str = "", found: bool = False) -> Settled:
    """Moves an issue Muxxy just filed to its project's pick-up status (`move`), and assigns it when an assignee
    is named. Never raises: the issue is filed, and a person can do the rest in the tracker, so each refusal is
    returned for the caller to log, and so is a project with no pick-up status, the first time. An issue it could
    not move goes on the retry list, for `recheck` to try again.

    FOUND: an earlier try filed the issue, so its task may have started. One whose task has started is left where
    it is, as `recheck` leaves it: a tracker moves an issue to its pick-up status from any status."""
    assigned = None
    if found and ref in await asyncio.to_thread(_begun, [ref]):
        tried = Tried(STARTED)
    else:
        tried = await move(writer, ref)
    if assignee and not isinstance(tried.error, authorization.Stale):
        assigned = await _assign(writer, ref, assignee)
    return Settled(tried.error, assigned, tried.unset)


async def _assign(writer: Any, ref: str, assignee: str) -> Exception | None:
    """The tracker assigns only unassigned issues. Keep a refusal for the next authorized pass."""
    try:
        if not await authorization.start(ref, "assign"):
            return None
    except authorization.Stale:
        return None
    try:
        await writer.assign(ref, assignee)
    except Exception as err:  # noqa: BLE001 - a refused assignment does not undo the filing
        await authorization.finish(ref, "assign", done=False)
        return err
    await authorization.finish(ref, "assign")
    return None


def _listed(ready: Ready) -> str:
    """Lists a project that names no pick-up status in what needs the operator, one entry for each project, and
    drops it once an issue there reaches its pick-up status. Returns what to log when it is newly listed."""
    if ready.outcome == UNSET:
        return ready.said if fallback.unset(ready.setting, ready.said) else ""
    if ready.outcome in (MOVED, THERE) and ready.setting:
        fallback.clear(ready.setting)
    return ""


def pickup_read(found: Pickup) -> str:
    """Lists a project whose pick-up status is not chosen in what needs the operator, the one entry `move` lists for
    it (`_listed`), wherever Muxxy reads its pick-up state (ready.pickup). Drops it once one is chosen. Returns what
    to log when it is newly listed."""
    if found.state == UNSET:
        return found.said if fallback.unset(found.setting, found.said) else ""
    if found.state == CHOSEN and found.setting:
        fallback.clear(found.setting)
    return ""


async def move_chosen(writer: Any, ref: str) -> Tried:
    """One try to move an issue a person chose (Include, a pick by hand, Run as written) to its project's pick-up
    status (ready.move_in). Never raises. A move that happened takes the issue off the retry list, in case it was
    on it. One that did not is said beside the control the person pressed, and the issue waits: the retry list
    holds only the issues Muxxy filed."""
    permit = authorization.active() or await asyncio.to_thread(permit_for, ref)
    with authorization.working(permit) if permit else nullcontext():
        if not await authorization.start(ref, "return-move"):
            return Tried(READY)
        tried = await _try(writer, ref)
        await authorization.finish(ref, "return-move", done=tried.state not in WAITING)
    if tried.ready is not None:
        tried = replace(tried, unset=_listed(tried.ready))
    if tried.state == READY:
        _record(_events, ref, READY, "")
    return tried


def pickup_saved(kind: str, document: dict[str, Any]) -> None:
    """Drops each project `move` listed for naming no pick-up status once the trackers configuration made active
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


def _begun(refs: list[str]) -> set[str]:
    """The refs that some goal's link has a task for, whichever goal: work on the issue has begun."""
    if not refs:
        return set()
    with db.session(LIST_READER, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT DISTINCT ref FROM planner.issue_link WHERE ref = ANY(%s) AND task_id IS NOT NULL", (refs,)
        ).fetchall()
    return {row[0] for row in rows}


def kept(key: str) -> dict[str, Any]:
    """What the issue builder kept on the filing KEY names: the parts it drafted (`drafted`, with the split of a draft
    too large for one run under issue_builder.SPLIT), the sizing (`sizing`) and the last paid try that failed
    (`not_completed`), each {} or None when there is none."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT drafted, sizing, not_completed FROM planner.filing WHERE key = %s", (key,)
        ).fetchone()
    drafted, sized, failed = row if row else (None, None, None)
    return {"drafted": drafted or {}, "sizing": sized, "not_completed": failed}


def keep(key: str, **values: Any) -> None:
    """Keeps what the issue builder paid for on the filing KEY names: any of drafted, sizing and not_completed."""
    columns = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in values)
    with db.session(autocommit=True) as conn:
        conn.execute(
            sql.SQL("UPDATE planner.filing SET {} WHERE key = %s").format(columns),
            (*[None if value is None else Jsonb(value) for value in values.values()], key),
        )


def keep_with(conn: psycopg.Connection, key: str, part: str, name: str, value: Any) -> None:
    """Keeps one value (NAME) of one drafted PART on the filing KEY names, on the caller's connection: it is kept with
    what the caller writes there, or not at all. A filing with no such part keeps nothing."""
    conn.execute(
        "UPDATE planner.filing SET drafted = jsonb_set(drafted, %s, %s) WHERE key = %s AND drafted ? %s",
        ([part, name], Jsonb(value), key, part),
    )


# The sizing kept on a filing names no goal, or another goal than the one that takes the issue in: read as the
# deployment, as the retry list is.
SIZING_READER = work.Work.for_deployment("the sizing of an issue Muxxy filed")
# What a kept sizing holds for the builder alone: the words it sized and wrote, and the parts added after it.
SIZED_WORDS, WRITTEN_WORDS, ADDED = "sized_words", "written_words", "added"


def sizing_of(ref: str, title: str, body: str) -> dict[str, Any] | None:
    """The sizing the issue builder kept as it filed the issue at REF, as a goal's link keeps one (sizing.Sized's
    record): what it lacks less what the builder added after sizing it. None when it kept none, or the issue's
    TITLE and BODY no longer say what it wrote (copies.words_hash): it was edited since."""
    with db.session(SIZING_READER, autocommit=True) as conn:
        row = conn.execute(
            "SELECT sizing FROM planner.filing WHERE ref = %s AND sizing IS NOT NULL ORDER BY filed_at DESC NULLS LAST "
            "LIMIT 1",
            (ref,),
        ).fetchone()
    found = dict(row[0]) if row and row[0] else None
    if found is None or found.get(WRITTEN_WORDS) != copies.words_hash(title, body):
        return None
    added = set(found.get(ADDED) or [])
    record = {k: v for k, v in found.items() if k not in (SIZED_WORDS, WRITTEN_WORDS, ADDED)}
    return {**record, "missing": [m for m in record.get("missing") or [] if m not in added]}


def begin(key: str, repo: str, goal_id: str) -> None:
    """Records the filing KEY names, with no issue, unless it is recorded: where the issue builder keeps what it
    paid for to make ready an issue a goal took in (issue_builder.take_in), which it never files."""
    _start(key, repo, goal_id)


def _row(key: str) -> dict[str, Any] | None:
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT ref FROM planner.filing WHERE key = %s", (key,)).fetchone()
    return {"ref": row[0]} if row else None


def filed_as(ref: str, start: str) -> bool:
    """Whether Muxxy filed the issue, or the one it is a part of, under a key that starts so: what it was filed for."""
    with db.session(autocommit=True) as conn:
        found = conn.execute(
            "SELECT 1 FROM planner.filing WHERE starts_with(key, %(start)s) AND (ref = %(ref)s OR ref IN "
            "(SELECT ref FROM planner.issue_link WHERE %(ref)s = ANY(split_into))) LIMIT 1",
            {"start": start, "ref": ref},
        ).fetchone()
    return found is not None


def _start(key: str, repo: str, goal_id: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.filing (key, repo, goal_id) VALUES (%s, %s, %s) ON CONFLICT (key) DO NOTHING",
            (key, repo, goal_id or None),
        )


def _filed(key: str, ref: str) -> None:
    with db.session() as conn:
        authorization.attach(conn, key, ref)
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
