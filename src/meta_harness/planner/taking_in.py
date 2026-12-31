"""What a goal does with an issue a person wrote as it takes it in: the issue builder's steps, in place
(docs/technical-design.md, "Taking in an issue").

An issue no plan of the goal decided on, in its pick-up status, is made ready before anything else happens to it, at
every autonomy level and with no button to press (`made_ready`): what it lacks (its outcome, acceptance checks or
`Paths:` line) is drafted and written into it, it is sized, and one too large for one run is split into parts the
builder files, each recorded on the goal before it is moved (issue_builder.take_in). The plan then takes in what is
ready, as it takes in any issue that joined after it. An issue a plan decided on was completed by its planning run,
and is only sized (`sized`).

An issue the builder could not complete or size goes on as it reads, and waits for a plan like any other: the
planning run decides on it and fills in what it lacks. So does one whose tracker did not accept a section, or whose
drafted text a check stopped. The builder then leaves it alone until its text changes (issue_builder.take_in).

One too large whose split failed, or that Muxxy may not split, waits (`size`) for a person's Split or Run as one task.
A split fails when the model cannot draft it, or when a part of it cannot be filed: the tracker did not accept it, or
a check stopped its text. The parts filed before that stay on the issue (splits.unfinished). Muxxy's next try (`finish`)
or a person's Split (`split_on`) files the ones that are missing.
Muxxy splits an issue itself at most the task policy's `remedies.auto_split` tries (supervisor/too_large.py), each one
recorded in the supervisor's ledger and as `remedy_applied`.

Left as written: an issue its author has no write access to (an operator read it as it is), and one a person ran
anyway or whose split they undid.
"""

import asyncio
import logging
from dataclasses import replace
from typing import Any

from meta_harness import db, outbound
from meta_harness.planner import (
    assignees,
    copies,
    filings,
    issue_builder,
    link_changes,
    remedy_permission,
    sizing,
    splits,
    store,
)
from meta_harness.planner.split_issue import SplitRefused, check_complete, record, recorder, told
from meta_harness.planner.tracker import Issue
from meta_harness.said import capped
from meta_harness.supervisor import too_large
from meta_harness.trackers.base import TrackerError

log = logging.getLogger("meta_harness.planner")

# What the builder keeps for an issue a goal took in is kept on a filing of this key's (issue_builder.take_in).
KEY = "taken-in"
# Who the builder's work on an issue a goal took in is by, in its events and the split's comment.
BY = "planner"


def key(goal_id: str, ref: str) -> str:
    """The filing key the builder keeps its work on the goal's issue REF under."""
    return f"{KEY}:{goal_id}:{ref}"


def builds(issue: Issue, link: dict | None, outside: bool) -> bool:
    """Whether the builder may change the issue as its goal takes it in: no person ran it as written or undid its
    split, and it is no outsider's (outside, as muxxy_devs.outsider says), so no operator approved it by its words."""
    link = link or {}
    return not link.get("run_anyway") and not outside


def edited_since(recorded: dict, issue: Issue) -> bool:
    """Whether the issue's own words changed since it was sized. By a hash of its title and body, not by when it was
    last updated: a comment moves that time, and the planner's own comment on a held issue would send it back to be
    sized, again and again. A record from before the hash was kept is judged by the time."""
    if recorded.get("text_hash"):
        return recorded["text_hash"] != copies.text_hash(issue.title, issue.body)
    return recorded.get("updated_at") != issue.updated_at


async def _no_size(_: Issue) -> sizing.Sized | None:
    """A sweep given no sizer sizes nothing: the issue goes on unsized."""
    return None


def _draft(goal: dict, issue: Issue, known: dict | None = None, by: str = BY) -> issue_builder.Draft:
    """The issue as the builder reads it. Its parts, if it is split, go where it is: under its parent, with the goal's
    label. KNOWN: the sizing the goal's link keeps for its words, which the builder uses rather than pay again. BY: who
    splits it."""
    return issue_builder.Draft(
        key(goal["id"], issue.ref),
        issue.repo,
        issue.title,
        issue.body,
        (goal["label"],) if goal.get("label") else (),
        parent=issue.parent or "",
        goal_id=goal["id"],
        by=by,
        where=issue.ref,
        goal=goal,
        sized=_sized_of(known),
        ref=issue.ref,
    )


def _sized_of(record: dict | None) -> sizing.Sized | None:
    """A sizing record a link keeps, as the sizer answered it."""
    if not record or not record.get("size"):
        return None
    names = sizing.Sized.__dataclass_fields__
    return sizing.Sized(**{name: record[name] for name in names if name in record})


async def sized(
    goal: dict, issue: Issue, tracker: Any, events: Any, sizer: sizing.Sizer
) -> tuple[str | None, dict | None] | None:
    """Sizes an issue a plan decided on with the builder's sizing step, and keeps it on the goal's link. Returns its
    size and the record kept; None when another goal, or an operator's removal, took the link while it was sized.
    The sizing is recorded as `issue_sized` all the same, since it was paid for.

    Raises:
        issue_builder.Incomplete: It could not be sized.
    """
    taken = await issue_builder.take_in(_draft(goal, issue), tracker, events, _nothing_filed, sizer, complete=False)
    return await _saved(goal, issue, taken, events)


async def _nothing_filed(_: Any, __: issue_builder.Part | None) -> None:
    """An issue only sized files nothing."""


async def _saved(
    goal: dict, issue: Issue, taken: issue_builder.TakenIn, events: Any
) -> tuple[str | None, dict | None] | None:
    """Keeps the builder's sizing of the issue, as it reads now, on the goal's link, and records a sizing paid for now
    as `issue_sized`, after the save, so a page the event sends to read again finds it. (None, None) when sizing is
    off; None when nothing was saved."""
    if taken.sized is None:
        return None, None
    try:
        kept = await sizing.saved(events, goal["id"], issue.ref, issue.repo, issue, taken.sized)
    finally:
        if taken.paid is not None:
            sizing.emit_sized(events, issue.ref, goal["id"], taken.paid)
    return None if kept is None else (kept["size"], kept)


async def made_ready(
    goal: dict,
    issue: Issue,
    link: dict | None,
    tracker: Any,
    events: Any,
    sizer: sizing.Sizer | None,
    result: Any,
) -> Issue | None:
    """Makes ready an issue no plan of the goal decided on, as the module says. Returns the issue as it reads now,
    for the goal to go on with, also when it could not be completed or sized; None when it is held, split, or no
    longer the goal's, and its turn ends here. RESULT (sweep.SweepResult) gets the issue among those held or split."""
    link = link or {}
    known = link.get("sizing") if link.get("size") and not edited_since(link.get("sizing") or {}, issue) else None
    if known is not None and not await _split_due(link, issue):
        if known.get("size") == issue_builder.LARGE:
            # Too large, and Muxxy splits it no more: it waits for a person's Split or Run as one task.
            await _too_large(goal, issue, None, [], events)
            result.held.append(issue.ref)
            return None
        return issue
    if not link.get("size") and (
        filed := await asyncio.to_thread(filings.sizing_of, issue.ref, issue.title, issue.body)
    ):
        # The builder filed it and sized it then: it was ready, and is not paid for again.
        if await sizing.saved(events, goal["id"], issue.ref, issue.repo, issue, filed) is None:
            return None
        return issue
    if not link:
        await asyncio.to_thread(_link_to, goal, issue, events)
    may_split = not splits.is_part(issue.body) and await asyncio.to_thread(too_large.tries_left, issue.ref)
    created = list(link.get("split_into") or [])
    claimed: list[bool] = []

    async def claim() -> bool:
        claimed.append(await asyncio.to_thread(_claim, goal["id"], issue.ref))
        return claimed[-1]

    filed_by = recorder(goal, issue.ref, issue.repo, issue.parent or "", events, BY, created)
    try:
        taken = await issue_builder.take_in(
            _draft(goal, issue, known), tracker, events, filed_by, sizer or _no_size, claim if may_split else None
        )
    except issue_builder.Incomplete as err:
        # Its planning run fills in what it lacks, so it goes on to its plan as it reads.
        if err.paid:
            _not_ready(goal, issue, err)
        return issue
    except BaseException:
        # Any other stop, a planner's restart too: what was created is the split, and with none the claim is let go.
        await asyncio.shield(_let_go(goal, issue, bool(claimed and claimed[-1]), created, events))
        raise
    if taken.parts:
        await _split_done(goal, issue, created, tracker, events)
        result.split.append(issue.ref)
        result.held.append(issue.ref)
        return None
    if claimed and not claimed[-1]:
        # A person split it as the builder made its parts: theirs stands.
        result.held.append(issue.ref)
        return None
    if taken.unsplit is not None:
        await _let_go(goal, issue, bool(claimed), created, events)
    if taken.unwritten is not None:
        _not_ready(goal, issue, taken.unwritten)
    # What it says now: the sections it was given, as the tracker wrote them.
    issue = taken.now or issue
    saved = await _saved(goal, issue, taken, events)
    if saved is None:
        return None
    if taken.unsplit is not None or (taken.large and not may_split):
        await _too_large(goal, issue, taken.unsplit, created, events)
        result.held.append(issue.ref)
        return None
    return issue


async def finish(goal: dict, issue: Issue, link: dict, tracker: Any, events: Any, result: Any) -> None:
    """Goes on with the builder's split of the goal's issue while parts of it are missing: one a restart cut short,
    and one a part of which could not be filed, while Muxxy has a try left on it (`_split_due`). Any other split is
    done, or waits for a person. The parts are filed as they were made, whatever the issue says now: with one filed,
    its split stands, as a finished one does when its issue is edited."""
    mine, unfinished = key(goal["id"], issue.ref), splits.unfinished(link)
    if not unfinished and not await issue_builder.cut_short(mine):
        return
    with issue_builder.filing_here(mine):
        if unfinished and not (
            await _split_due(link, issue) and await asyncio.to_thread(_claim_rest, goal["id"], link, events)
        ):
            return
        created, unsplit = await _file_rest(goal, issue, link, tracker, events, BY)
    if unsplit is not None:
        await _too_large(goal, issue, unsplit, created, events)
        return
    await _split_done(goal, issue, created, tracker, events)
    result.split.append(issue.ref)


async def unfiled(goal: dict, issue: Issue, link: dict) -> list[dict[str, str]]:
    """The parts of the builder's split of the issue that are still to file, {title, body} each, for a person's Split to
    go on with (`split_on`), so none is drafted, paid for or filed a second time. None when the builder has no split of
    it, or its text changed before any part was filed: it is split anew."""
    from meta_harness.supervisor import failures

    done = len(link.get("split_into") or [])
    if failures.hold_of(link) != "size" or (not done and edited_since(link.get("sizing") or {}, issue)):
        return []
    return await issue_builder.unfiled(key(goal["id"], issue.ref), done)


async def split_on(
    goal: dict, issue: Issue, link: dict, parts: list[tuple[str, str]], tracker: Any, events: Any, who: str
) -> list[str]:
    """A person's Split of an issue whose split the builder could not file: files PARTS, (title, body) each, in place of
    the ones that are missing (`unfiled`). Returns the refs of the parts filed now. It counts as no try of Muxxy's.

    Raises:
        SplitRefused: A part lacks what the planner needs, the issue was split meanwhile, or a part could not be filed
            again. The issue is then held as before, with the parts filed so far.
    """
    check_complete(parts)
    issue = replace(issue, repo=link["repo"])
    before = list(link.get("split_into") or [])
    mine = key(goal["id"], issue.ref)
    async with remedy_permission.remedy(issue.ref, goal):
        with issue_builder.filing_here(mine):
            if not await asyncio.to_thread(_claim_rest, goal["id"], link, events):
                raise SplitRefused(409, f"{issue.ref} was split already. Reload the page to see its parts")
            own = [(title.strip(), splits.with_origin(body, issue.ref)) for title, body in parts]
            await issue_builder.change_unfiled(mine, len(before), own)
            created, unsplit = await _file_rest(goal, issue, link, tracker, events, who)
        if unsplit is not None:
            await asyncio.to_thread(_hold_size, issue.ref, _why_unsplit(unsplit, created), False, created, events)
            raise SplitRefused(
                502,
                f"Muxxy could not file every part of {issue.ref}: {unsplit.reason}. Press Split again, or Run as one task",
            ) from unsplit
        await _announced(goal, issue, created, tracker, events, who)
    return [ref for ref in created if ref not in before]


async def _file_rest(
    goal: dict, issue: Issue, link: dict, tracker: Any, events: Any, who: str
) -> tuple[list[str], issue_builder.Incomplete | None]:
    """Files the parts still missing of the issue's split, whose claim the caller holds. Returns every part it has, and
    what kept the others from being filed; the claim is then let go when it has none. A planner's restart leaves the
    split to the next sweep (`finish`)."""
    created = list(link.get("split_into") or [])
    filed_by = recorder(goal, issue.ref, issue.repo, issue.parent or "", events, who, created)
    try:
        await issue_builder.finish_split(_draft(goal, issue, by=who), tracker, events, filed_by)
    except issue_builder.Incomplete as err:
        await _let_go(goal, issue, True, created, events, who)
        return created, err
    return created, None


def _not_ready(goal: dict, issue: Issue, err: TrackerError | outbound.Blocked) -> None:
    """Logs why the builder did not make the issue ready. The record carries the error, so System health reads from it
    whether another system failed, a setting is wrong or Muxxy is."""
    log.warning(
        "could not make %s ready as goal %s took it in: %s",
        issue.ref,
        goal["id"],
        err.reason if isinstance(err, issue_builder.Incomplete) else err,
        exc_info=err,
        extra={"problem": "outside"},
    )


async def _split_due(link: dict, issue: Issue) -> bool:
    """Whether the issue, too large for one run and held for it, is split again: Muxxy has a try left on it."""
    from meta_harness.supervisor import failures

    if failures.hold_of(link) != "size" or splits.is_part(issue.body):
        return False
    return await asyncio.to_thread(too_large.tries_left, issue.ref)


async def _too_large(
    goal: dict, issue: Issue, unsplit: issue_builder.Incomplete | None, created: list[str], events: Any
) -> None:
    """Holds an issue too large for one run that the builder did not split, with Split and Run as one task: its
    split failed, Muxxy has no try left on it, or it is a part of a split already. A failed try is recorded. CREATED:
    the parts that were filed before its split failed, which it keeps."""
    if unsplit is None:
        why = "it is a part of a split already" if splits.is_part(issue.body) else "Muxxy splits an issue only so often"
        reason = f"it is too large for one run, and {why}. Press Split, or Run as one task"
    else:
        reason = _why_unsplit(unsplit, created)
    if unsplit is not None and unsplit.paid:
        _not_ready(goal, issue, unsplit)
        remedy = _remedy(goal, issue, await asyncio.to_thread(_tried, issue.ref))
        last = remedy["try"] >= remedy["of"]
        await too_large.recorded(
            events,
            {
                **remedy,
                "outcome": "failed",
                "did": "could not split it",
                "next": "split it, or run it as one, from the goal's page" if last else "I try again later",
                "error": capped(unsplit.reason),
            },
        )
    # A hold that says it already stays as it is, unless a try failed now: its tracker is told once for each.
    keep = unsplit is None or not unsplit.paid
    await asyncio.to_thread(_hold_size, issue.ref, reason, keep, created, events)


def _why_unsplit(unsplit: issue_builder.Incomplete, created: list[str]) -> str:
    """Why an issue too large for one run waits after its split failed, with what a person does. CREATED: its parts
    that were filed."""
    large = "it is too large for one run, and Muxxy could not"
    if not created:
        return f"{large} split it: {unsplit.reason}. Press Split, or Run as one task"
    names = ", ".join(splits.short(ref) for ref in created)
    return (
        f"{large} file all its parts, only {names}: {unsplit.reason}. Press Split to file the rest, or Run as one task "
        f"to take back {names}"
    )


async def _split_done(goal: dict, issue: Issue, created: list[str], tracker: Any, events: Any) -> None:
    """Tells of a split the builder finished (`_announced`), and records the try. The original stays held as split
    (splits.reason)."""
    await _announced(goal, issue, created, tracker, events, BY)
    names = ", ".join(splits.short(r) for r in created)
    await too_large.recorded(
        events,
        {
            **_remedy(goal, issue, await asyncio.to_thread(_tried, issue.ref)),
            "outcome": "done",
            "did": f"split it into {len(created)} smaller issues: {names}",
            "next": "they run in its place, and it closes once they are all done",
            "error": None,
        },
    )


async def _announced(goal: dict, issue: Issue, created: list[str], tracker: Any, events: Any, who: str) -> None:
    """Tells the goal and the original's readers of a split whose parts are all filed, and assigns the original."""
    told(events, goal["id"], issue.ref, created, who)
    await splits.announce(tracker, issue.ref, created, goal_id=goal["id"], by=who)
    await assignees.assign_original(goal, tracker, issue.ref, events, who)


async def _let_go(goal: dict, issue: Issue, claimed: bool, created: list[str], events: Any, who: str = BY) -> None:
    """After a split that stopped before its last part: tells the goal of the parts that were filed, which stay the
    issue's. With none, the claim is let go, so the issue may be held and split again. Left claimed, it never could be."""
    if created:
        told(events, goal["id"], issue.ref, created, who)
    elif claimed:
        await asyncio.to_thread(record, goal, issue.ref, issue.repo, [], events, who)


def _remedy(goal: dict, issue: Issue, tried: int) -> dict[str, Any]:
    """The ledger's record of one of Muxxy's splits of the issue, its outcome to come."""
    from meta_harness.config.kinds import remedy_tries
    from meta_harness.run_service import routing

    return {
        "ref": issue.ref,
        "goal_id": goal["id"],
        "situation": "held_large",
        "remedy": too_large.REMEDY,
        "try": tried + 1,
        "of": remedy_tries(routing.task_policy(), too_large.REMEDY),
        "because": "the issue is too large for one pull request",
    }


def _tried(ref: str) -> int:
    from meta_harness.supervisor import ledger

    return ledger.tries_for_issue(ref, too_large.REMEDY)


def _link_to(goal: dict, issue: Issue, events: Any) -> None:
    """Links the issue to the goal, so its hold, sizing and split have a row to be kept on."""
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        store.save_link(
            conn,
            issue.ref,
            goal["id"],
            issue.repo,
            "open",
            issue.depends_on,
            None,
            None,
            issue.title[:300],
            list(dict.fromkeys(issue.labels)),
            changed,
        )
    link_changes.record(events, changed, BY)


def _claim(goal_id: str, ref: str) -> bool:
    """Claims the issue for the builder's split of it. The same step keeps that its parts are being filed
    (issue_builder.begun): a planner that stops right after it leaves a split the next sweep finishes (`finish`)."""
    with db.session(autocommit=True) as conn, conn.transaction():
        claimed = store.claim_split(conn, goal_id, ref, taken_in=True)
        if claimed:
            issue_builder.begun(conn, key(goal_id, ref))
    return claimed


def _claim_rest(goal_id: str, link: dict, events: Any) -> bool:
    """Claims the issue for the parts of its split that are missing: all of them, or the rest of an unfinished one.
    Claimed, it reads as split, so the same step keeps that the rest is being filed, as `_claim` does."""
    if not splits.unfinished(link):
        return _claim(goal_id, link["ref"])
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn, conn.transaction():
        claimed = store.claim_rest(conn, goal_id, link["ref"], splits.reason(link["split_into"]), changed)
        if claimed:
            issue_builder.begun(conn, key(goal_id, link["ref"]))
    link_changes.record(events, changed, BY)
    return claimed


def _hold_size(ref: str, reason: str, keep: bool, created: list[str], events: Any) -> None:
    """Holds the issue for its size with REASON, unless it is held so already. KEEP: a hold for its size with another
    reason stays too. CREATED: the parts of its split that were filed, which it is held with (splits.unfinished)."""
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        found = store.link(conn, ref) or {}
        if found.get("held_kind") == "size" and (
            found.get("held_reason") == reason or keep and found.get("held_reason")
        ):
            return
        if created:
            store.record_split(conn, ref, created, reason, changed, unfinished=True)
        else:
            store.set_link_held(conn, ref, reason, "size", None, changed=changed)
    link_changes.record(events, changed, BY)
