"""What a goal does with an issue a person wrote as it takes it in: the issue builder's steps, in place
(docs/technical-design.md, "Taking in an issue").

An issue no plan of the goal decided on, in its pick-up status, is made ready before anything else happens to it, at
every autonomy level and with no button to press (`made_ready`): what it lacks (its outcome, acceptance checks or
`Paths:` line) is drafted and written into it, it is sized, and one too large for one run is split into parts the
builder files, each recorded on the goal before it is moved (issue_builder.take_in). The plan then takes in what is
ready, as it takes in any issue that joined after it. An issue a plan decided on was completed by its planning run,
and is only sized (`sized`).

A step that fails holds the issue. One that could not be completed or sized waits (`gaps`) until the builder's next
paid try, which this says the time of; its author may edit it meanwhile, and an edit is tried at once. One too large
whose split failed, or that Muxxy may not split, waits (`size`) for a person's Split or Run as one task. Muxxy splits
an issue itself at most the task policy's `remedies.auto_split` tries (supervisor/too_large.py), each one recorded in
the supervisor's ledger and as `remedy_applied`.

Left as written: an issue its author has no write access to (an operator read it as it is), and one a person ran
anyway or whose split they undid.
"""

import asyncio
import logging
from typing import Any

from meta_harness import db, display, outbound
from meta_harness.planner import assignees, copies, filings, issue_builder, link_changes, sizing, splits, store
from meta_harness.planner.split_issue import record, recorder, told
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


def _draft(goal: dict, issue: Issue, known: dict | None = None) -> issue_builder.Draft:
    """The issue as the builder reads it. Its parts, if it is split, go where it is: under its parent, with the goal's
    label. KNOWN: the sizing the goal's link keeps for its words, which the builder uses rather than pay again."""
    return issue_builder.Draft(
        key(goal["id"], issue.ref),
        issue.repo,
        issue.title,
        issue.body,
        (goal["label"],) if goal.get("label") else (),
        parent=issue.parent or "",
        goal_id=goal["id"],
        by=BY,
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
    for the goal to go on with; None when it is held, split, or no longer the goal's, and its turn ends here. RESULT
    (sweep.SweepResult) gets the issue among those held or split, and an error that stopped it."""
    link = link or {}
    known = link.get("sizing") if link.get("size") and not edited_since(link.get("sizing") or {}, issue) else None
    if known is not None and not await _split_due(link, issue):
        if known.get("size") == issue_builder.LARGE:
            # Too large, and Muxxy splits it no more: it waits for a person's Split or Run as one task.
            await _too_large(goal, issue, None, events, result)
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
        if claimed[-1] and goal.get("label"):
            await tracker.ensure_label(issue.repo, goal["label"])
        return claimed[-1]

    filed_by = recorder(goal, issue.ref, issue.repo, issue.parent or "", events, BY, created)
    try:
        taken = await issue_builder.take_in(
            _draft(goal, issue, known), tracker, events, filed_by, sizer or _no_size, claim if may_split else None
        )
    except issue_builder.Incomplete as err:
        await _not_ready(goal, issue, link, err, events, result)
        return None
    except (TrackerError, outbound.Blocked) as err:
        await _let_go(goal, issue, claimed, created, events)
        log.warning(
            "could not make %s ready as goal %s took it in: %s",
            issue.ref,
            goal["id"],
            err,
            extra={"problem": "outside"},
        )
        result.errors.append(f"{issue.ref}: {err}")
        return None
    except BaseException:
        # Any other stop, a planner's restart too: what was created is the split, and with none the claim is let go.
        await asyncio.shield(_let_go(goal, issue, claimed, created, events))
        raise
    if taken.parts:
        await _split_done(goal, issue, created, tracker, events, result)
        result.held.append(issue.ref)
        return None
    if claimed and not claimed[-1]:
        # A person split it as the builder made its parts: theirs stands.
        result.held.append(issue.ref)
        return None
    if taken.added:
        # What it says now: the sections it was given, as the tracker wrote them.
        issue = await tracker.read(issue.ref)
    saved = await _saved(goal, issue, taken, events)
    if saved is None:
        return None
    if taken.unsplit is not None or (taken.large and not may_split):
        await _too_large(goal, issue, taken.unsplit, events, result)
        return None
    return issue


async def finish(goal: dict, issue: Issue, link: dict, tracker: Any, events: Any, result: Any) -> None:
    """Files the rest of a split the builder began on the goal's issue, whose parts are recorded as its split so far:
    a tracker that refused a part, or a restart, cut it short. Nothing when the builder began none."""
    kept = await asyncio.to_thread(filings.kept, key(goal["id"], issue.ref))
    split = kept["drafted"].get(issue_builder.SPLIT) or {}
    if not split.get("filing") or split.get("filed"):
        return
    created = list(link.get("split_into") or [])

    async def held() -> bool:
        return True

    filed_by = recorder(goal, issue.ref, issue.repo, issue.parent or "", events, BY, created)
    try:
        taken = await issue_builder.take_in(_draft(goal, issue), tracker, events, filed_by, claim=held)
    except (TrackerError, outbound.Blocked) as err:
        told(events, goal["id"], issue.ref, created, BY)
        log.warning(
            "could not make %s ready as goal %s took it in: %s",
            issue.ref,
            goal["id"],
            err,
            extra={"problem": "outside"},
        )
        result.errors.append(f"{issue.ref}: {err}")
        return
    if taken.parts:
        await _split_done(goal, issue, created, tracker, events, result)


async def _split_due(link: dict, issue: Issue) -> bool:
    """Whether the issue, too large for one run and held for it, is split again: Muxxy has a try left on it."""
    from meta_harness.supervisor import failures

    if failures.hold_of(link) != "size" or splits.is_part(issue.body):
        return False
    return await asyncio.to_thread(too_large.tries_left, issue.ref)


async def _not_ready(
    goal: dict, issue: Issue, link: dict, err: issue_builder.Incomplete, events: Any, result: Any
) -> None:
    """Holds an issue the builder could not complete or size, saying why and when it tries again. The reason is
    written again only for a paid try, so the issue's tracker is told once for each, not at every sweep."""
    result.held.append(issue.ref)
    if err.paid:
        log.warning(
            "could not make %s ready as goal %s took it in: %s",
            issue.ref,
            goal["id"],
            err.reason,
            extra={"problem": "outside"},
        )
    held = link.get("held_reason") and link.get("held_kind") == "gaps"
    if held and not err.paid:
        return
    if err.step == issue_builder.SIZE:
        why, then = "check its size", f"It tries again at {_at(err.due)}"
    else:
        why, then = "fill in what it lacks", f"It tries again at {_at(err.due)}, or you can add it yourself"
    # A failure that names its own next step (a setting, a spend limit) says that instead.
    reason = f"Muxxy could not {why}: {err.reason}. {err.do.rstrip('.') if err.do else then}"
    await asyncio.to_thread(_hold, issue.ref, reason, "gaps", events)


async def _too_large(
    goal: dict, issue: Issue, unsplit: issue_builder.Incomplete | None, events: Any, result: Any
) -> None:
    """Holds an issue too large for one run that the builder did not split, with Split and Run as one task: its
    split failed, Muxxy has no try left on it, or it is a part of a split already. A failed try is recorded."""
    result.held.append(issue.ref)
    if unsplit is None:
        why = "it is a part of a split already" if splits.is_part(issue.body) else "Muxxy splits an issue only so often"
        reason = f"it is too large for one run, and {why}. Press Split, or Run as one task"
    else:
        reason = f"it is too large for one run, and Muxxy could not split it: {unsplit.reason}. Press Split, or Run as one task"
    if unsplit is not None and unsplit.paid:
        log.warning(
            "could not make %s ready as goal %s took it in: %s",
            issue.ref,
            goal["id"],
            unsplit.reason,
            extra={"problem": "outside"},
        )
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
    await asyncio.to_thread(_hold_size, issue.ref, reason, unsplit is None or not unsplit.paid, events)


async def _split_done(goal: dict, issue: Issue, created: list[str], tracker: Any, events: Any, result: Any) -> None:
    """Tells the goal and the original's readers of a split the builder finished, assigns the original, and records
    the try. The original stays held as split (splits.reason)."""
    told(events, goal["id"], issue.ref, created, BY)
    await splits.announce(tracker, issue.ref, created, goal_id=goal["id"], by=BY)
    await assignees.assign_original(goal, tracker, issue.ref, events, BY)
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
    result.split.append(issue.ref)


async def _let_go(goal: dict, issue: Issue, claimed: list[bool], created: list[str], events: Any) -> None:
    """After a split cut short: what was created is the split, and with none the claim is let go, so the issue may be
    split again. Left claimed, it never could be."""
    if created:
        told(events, goal["id"], issue.ref, created, BY)
    elif claimed and claimed[-1]:
        await asyncio.to_thread(record, goal, issue.ref, issue.repo, [], events, BY)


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


def _at(due: str) -> str:
    """When the builder's next paid try is due, as a person reads it. The issue's tracker is told, and its reader
    may be in any time zone, so the zone is named."""
    return display.time(due, zone_name=True) if due else "its next look"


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
    with db.session(autocommit=True) as conn:
        return store.claim_split(conn, goal_id, ref, taken_in=True)


def _hold(ref: str, reason: str, kind: str, events: Any) -> None:
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        store.set_link_held(conn, ref, reason, kind, None, changed=changed)
    link_changes.record(events, changed, BY)


def _hold_size(ref: str, reason: str, keep: bool, events: Any) -> None:
    """Holds the issue for its size with REASON, unless it is held so already. KEEP: a hold for its size with another
    reason stays too."""
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        found = store.link(conn, ref) or {}
        if found.get("held_kind") == "size" and (
            found.get("held_reason") == reason or keep and found.get("held_reason")
        ):
            return
        store.set_link_held(conn, ref, reason, "size", None, changed=changed)
    link_changes.record(events, changed, BY)
