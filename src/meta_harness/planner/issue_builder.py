"""The one code that writes an issue to a tracker (docs/technical-design.md, "Filing an issue").

Every issue Muxxy files comes here as a `Draft`: a plan's tasks and its epic (planning.py), a split's parts
(split_issue.py), System health's issues (health/filing.py), a review's follow-ups (follow_ups.py), the security
alerts' issues (security_alerts.py), and a goal's own issues (goal_issue.py). `write` files each one the same way:

1. Signs it: its provenance line names the goal, the task, who filed it, the model, and the mark of its filing key.
2. Files it once for its key (filings.once), so a try cut short finds the issue an earlier try filed. Only when
   there is none does it make the issue ready and create it, so a retry pays for nothing:
   a. Completes it: what the draft lacks of its acceptance checks and its `Paths:` line (issue_text.lacking) is
      drafted as Fix with AI drafts it (completing.complete) and added as the sections the planner reads. A draft
      that lacks nothing makes no call.
   b. Sizes it (sizing.size_issue), recorded as `issue_sized`. A plan's task that draft_sizes sized carries that
      size. When the sizing says it lacks a testable outcome, that is drafted and added the same way, and it is
      not sized again. With sizing turned off, the issue is filed unsized.
   c. Splits it when it is too large for one run: one model call drafts its parts (splits.draft, at most
      split_rule.max_parts, from the titles the sizing suggests), recorded as `split_drafted` with its cost under
      the draft's goal. Each part is completed and sized as in (a) and (b), and filed as an issue of its own, under
      the draft's key and its number (`part_key`); the draft itself is never filed. A part says where it came from
      (splits.origin_line), so it is not split again, and its `Depends on:` line names what the draft waited for and
      the earlier parts it waits for, as the issues they became. Every part is ready before the first is filed:
      from then on the split is fixed, and a retry files the parts an earlier try did not, finding the rest by
      their keys. A part an earlier try filed is not filed again, even once it is closed.
   d. Prepares its title and body for the tracker (outbound.prepare): a model's words get the writing pass there,
      and each part drafted in (a) or (b) gets it before it is added. The model reads the draft with its
      credentials taken out wherever the tracker's text would have them taken out.
   A draft that cannot be made ready is not filed (`Incomplete`): what it lacked could not be drafted, the sizing
   or the split failed, a part is still too large, or the draft, a part of a split already, is too large. The next
   paid try is due no sooner than COMPLETE_WAIT after a failed one, doubled for each failed try in a row up to
   COMPLETE_WAIT_MOST, unless the draft's text changed. A part of a split that is too large is not split again.
   What it drafted, the sizing and the split are kept on the filing (filings.keep), with the words it sized and
   wrote. A retry uses the parts while the draft still lacks them, the sizing while the words are the same, and the
   split while the words it split are the same. The sweep uses that sizing for the issue while it says what was
   written (filings.sizing_of).
3. Lets the creator record each issue (`filed`) before it is moved. Once it is in its pick-up status, any goal that
   watches its label may take it in, so the goal that made it must hold it first.
4. Moves it to its project's pick-up status (filings.settle). A move that did not happen goes on the one retry
   list, which `filings.recheck` tries again. A refused move, and a project that names no pick-up status, are
   logged here, for every creator. An issue an earlier try filed whose task has started is left where it is.
5. Assigns it: to the person of the goal that holds it (assignees.assign_new), else to the person the creator
   names (System health's assignee).

An epic is filed the same way and is neither completed, sized, split, moved nor assigned: no goal takes one in as a
task (epics.without).

`take_in` runs the same steps, in place, on an issue a person wrote that a goal takes in (taking_in.py): what it
lacks is drafted as in (a) and written into the issue, it is sized as in (b), and one too large for one run is split
as in (c) into parts filed as above, each recorded by the caller before its move. Once it could not be completed or
sized, or a section could not be written into it, its goal's planning run fills in what it lacks, and `take_in` pays
for no other try and writes nothing into it while its text is the same. A split one of whose parts could not be filed
is a failed split, as one the model could not draft is: the parts filed before that stay, and `finish_split` files
the rest once the split goes on. `unfiled` gives them to a person who splits the issue, and `change_unfiled` keeps
what they made of them.
`take_in` with `complete=False` only sizes it, for an issue whose plan decided on it.

`write` raises only when no issue was made for the part it was at. Once the tracker has made one, nothing after raises
but what `filed` raises: a move or an assignment the tracker refuses is logged and recorded, and the person can
finish it in the tracker.

`checked` is the writing pass a creator runs on a model's words before it composes a draft from them, with the
pass's record. `parent_refused` records an issue the tracker filed without the parent its draft named.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness import ai, errors, issue_text, logins, outbound, retrying, spend
from meta_harness.health import authorization, settings as health_settings
from meta_harness.outbound import credentials
from meta_harness.planner import (
    assignees,
    completing,
    copies,
    filings,
    goal_types,
    muxxy_devs,
    own_edits,
    ready,
    remedy_permission,
    sizing,
    splits,
)
from meta_harness.planner.tracker import Issue, acceptance_checks, issue_paths
from meta_harness.run_service import provenance, writing
from meta_harness.trackers.base import TrackerError, has_section, with_section

log = logging.getLogger("meta_harness.planner")
# How long a draft the builder could not make ready waits before its next paid try, doubled for each failed try in
# a row up to the most. Passes run often, and each try may be paid for.
COMPLETE_WAIT = timedelta(minutes=10)
COMPLETE_WAIT_MOST = timedelta(hours=24)
OUTCOME = "testable_outcome"
# The size of a draft too large for one run, which is split.
LARGE = "large"
# Where a filing's `drafted` keeps the split of a draft too large for one run: the words it split, the model, and
# each part's title, body and what was kept as it was made ready; `filing` once its parts are being filed.
SPLIT = "split"
# The steps of making a draft ready, as a filing's `not_completed` names the one that failed.
COMPLETE, SIZE, SPLITTING, WRITE = "complete", "size", "split", "write"
# The filing keys of the issues whose parts this process files now, so a sweep that finds a split half filed does not
# file it a second time beside the work that is at it (`cut_short`).
_filing_now: dict[str, int] = {}


@contextmanager
def filing_here(key: str) -> Iterator[None]:
    """While this process claims and files the split on the filing KEY names, no sweep of its own takes it for one a
    planner that stopped left (`cut_short`). Counted, so one answer that loses the claim does not end another's."""
    _filing_now[key] = _filing_now.get(key, 0) + 1
    try:
        yield
    finally:
        _filing_now[key] -= 1
        if not _filing_now[key]:
            del _filing_now[key]


def begun(conn: psycopg.Connection, key: str) -> None:
    """Keeps that the split on the filing KEY names is being filed, on the connection that claims its issue: with the
    claim, or not at all. A planner that stops right after the claim so leaves a split the next sweep finishes
    (`cut_short`), never an issue that reads as split with parts missing and nothing to press."""
    filings.keep_with(conn, key, SPLIT, "filing", True)


class Incomplete(TrackerError):
    """The builder could not make the draft ready, so no issue was made for it. A TrackerError, so each creator goes
    on past it as it goes on past a tracker that refused the issue, and its next pass tries again. `what` says why;
    `do` is the failure's own next step (a setting, a spend limit) or "", and `later` when the next paid try is due,
    for a creator a person waits on to say its own next step.

    For an issue a goal took in (`take_in`), which says it its own way: `reason` is the failure's own words, and
    `paid` False when no try was paid for now, since none is due after the last one (`_waiting`)."""

    def __init__(self, what: str, do: str, later: str, reason: str = "", paid: bool = True) -> None:
        super().__init__(f"{what} {do or f'Muxxy tries again {later}.'}")
        self.what, self.do, self.later = what, do, later
        self.reason, self.paid = reason.strip().rstrip("."), paid


@dataclass(frozen=True)
class Draft:
    """One issue to file."""

    # The filing's key (filings.once): the same on every try of the work that files the issue.
    key: str
    # The code repo the issue's work is done in, owner/name.
    repo: str
    title: str
    body: str
    labels: tuple[str, ...] = ()
    # The ref of the issue to file it under (a Jira epic), "" for none.
    parent: str = ""
    # What the provenance line names: the goal, the task, who filed it, and the model that wrote it.
    goal_id: str = ""
    task: str = ""
    by: str = ""
    model: str = ""
    # Who wrote the body and the title: outbound.GENERATED for a model's words, which get the writing pass here;
    # outbound.FIXED for this code's words or words that had their pass already.
    written: str = outbound.FIXED
    title_written: str = outbound.FIXED
    # Redact credentials whatever the task policy says (outbound.Context.redact): for text made from what the
    # services logged.
    redact: bool = False
    # Where the text goes, a tracker's scheme or a ref of it, for a writer that names no scheme of its own.
    where: str = ""
    # What the work fixes is the repo's, whichever goal files it: its filing names no goal, so every goal's try
    # finds it (goal_issue.py).
    of_repo: bool = False
    # The goal that holds the issue: it is assigned to that goal's person. None for an issue no goal holds yet.
    goal: dict[str, Any] | None = None
    # Who to assign an issue no goal holds, as the tracker's `assign` takes them; "" for nobody.
    assignee: str = ""
    # An epic (the tracker's `create_epic`): neither moved nor assigned.
    epic: bool = False
    # More repos to search for an earlier try's issue (filings.once): a tracker lists an epic under no repo of its
    # own.
    look_in: tuple[str, ...] = ()
    # The sizing draft_sizes gave a plan's task: the issue is filed with it, not sized again.
    sized: sizing.Sized | None = None
    # The ref of the issue a goal took in, which `take_in` makes ready in place; "" for an issue to file.
    ref: str = ""
    # The ref of the issue whose words this one holds a part of, whose authors are then its own (muxxy_devs.keep_filed);
    # "" for one written from its goal. The parts of an issue a goal took in (`ref`) hold that issue's.
    split_from: str = ""
    # The stopped issue that needs this work first. Its review applies, but its authors do not transfer.
    prerequisite_for: str = ""


@dataclass(frozen=True)
class Part:
    """An issue's place among the parts the builder split its draft into."""

    # Its place, from 0, and how many parts there are.
    place: int
    of: int
    # The refs of the earlier parts it waits for, which its `Depends on:` line names.
    after: tuple[str, ...] = ()

    @property
    def last(self) -> bool:
        """Whether it is the draft's last part: what waited on the draft waits on it."""
        return self.place == self.of - 1


@dataclass(frozen=True)
class Written:
    """The issues filed for a draft, or the ones an earlier try filed: the one issue, or the parts the builder split
    it into, in order. Each with what its move and its assignment came to, in the same order."""

    issues: tuple[Any, ...]
    settled: tuple[filings.Settled, ...]


# What a creator records of each issue as it is filed, before its move: the issue, and its place among the parts of
# its draft (None for a draft filed whole).
Filed = Callable[[Any, Part | None], Awaitable[None]]


def part_key(key: str, place: int) -> str:
    """The filing key of the part at PLACE (from 0) of the draft KEY names."""
    return f"{key}:part {place + 1}"


async def _permit(draft: Draft) -> authorization.Permit | None:
    """Carry the original issue's authorization through intake and any further split."""
    parent = draft.split_from or draft.ref or draft.prerequisite_for
    health = not {health_settings.LABEL, health_settings.OLD_LABEL}.isdisjoint(
        draft.labels
    ) or goal_types.is_self_healing(draft.goal or {})
    if parent:
        if bound := remedy_permission.bound(parent):
            return bound
        return await asyncio.to_thread(filings.permit_for, parent, health=health)
    if health and not authorization.active() and not await asyncio.to_thread(authorization.legacy):
        raise authorization.Stale()
    return authorization.active()


async def write(
    draft: Draft, writer: Any, events: Any, filed: Filed | None = None, *, ensure_label: bool = False
) -> Written:
    """Files the draft's issue in WRITER's tracker, once for its key, complete, sized and ready to pick up: one
    issue, or the parts the draft was split into when it was too large for one run. FILED: what the creator records
    of each issue, awaited before the issue is moved. EVENTS: where the model calls that complete, size and split it
    are recorded with their costs, and a person the tracker would not assign (assignees.report), for a draft whose
    goal holds it.

    Raises:
        NoPickupStatus: The project has statuses and no pick-up status, so no issue there would be picked up.
            Nothing was made or paid for, and the next try looks again.
        Incomplete: The draft could not be made ready. No issue was made for it, and the next try makes it ready.
        TrackerError: The tracker refused an issue, or its open issues could not be read after a try that may have
            filed it. No issue was made for it, and the next try files it. Parts filed before it stay filed.
        ValueError: The tracker has no place for it.
        outbound.Blocked: The text could not be checked for credentials, so nothing was filed.
        Exception: Whatever FILED raises.
    """
    # Before anything is made or paid for. GitHub and Muxxy's own tracker have no statuses: an open issue is ready.
    permit = await _permit(draft)
    with authorization.working(permit) if permit else nullcontext():
        await authorization.before(draft.key)
        await ready.chosen(writer)
        if ensure_label and draft.labels:
            await authorization.before(draft.key)
            await writer.ensure_label(draft.repo, draft.labels[0])
        await authorization.before(draft.key)
        return await _write(draft, writer, events, filed)


@dataclass(frozen=True)
class _Made:
    """A draft made ready to file: its body, completed, and its sizing record as the filing keeps it (None for one
    filed unsized). Or, for a draft too large for one run, the parts it was split into in its place, each {title,
    body, sizing} made ready the same way, with the model that drafted them."""

    body: str
    sized: dict[str, Any] | None = None
    parts: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""


async def _write(
    draft: Draft, writer: Any, events: Any, filed: Filed | None, part: Part | None = None, made: _Made | None = None
) -> Written:
    """`write`, for a draft or one part of it (PART). MADE: the part, made ready as its draft was split."""
    where = outbound.destination_of(getattr(writer, "scheme", "") or draft.where or "github")
    signed = provenance.Provenance(
        provenance.ISSUE,
        goal=draft.goal_id,
        task=draft.task,
        by=draft.by,
        model=draft.model,
        filing=filings.mark(draft.key),
    )
    labels = list(draft.labels)
    split: list[_Made] = []
    new = False

    async def create() -> Any:
        """Makes the issue ready and asks the tracker for it: called only when no earlier try filed it. None when the
        draft was split: its parts are filed apart, each under its own key."""
        nonlocal new
        ready = made or (_Made(draft.body) if draft.epic else await _ready(draft, where, events))
        if ready.parts:
            split.append(ready)
            return None
        await authorization.before(draft.key)
        body = await outbound.prepare(
            ready.body, outbound.Context(where, outbound.BODY, draft.written, signed, redact=draft.redact)
        )
        await authorization.before(draft.key)
        title = await outbound.prepare(
            draft.title, outbound.Context(where, outbound.TITLE, draft.title_written, redact=draft.redact)
        )
        if ready.sized is not None:
            # What the sweep compares the issue with once a goal takes it in: the words as the tracker has them.
            words = [str(title), str(body)]
            if where == outbound.GITHUB:
                await authorization.before(draft.key)
                words = await logins.on_repo(draft.repo, words)
            written = {**ready.sized, filings.WRITTEN_WORDS: copies.words_hash(*words)}
            await asyncio.to_thread(filings.keep, draft.key, sizing=written)
        await authorization.before(draft.key)
        if not await authorization.start(draft.key, "create"):
            raise authorization.Stale()
        try:
            if draft.epic:
                issue = await writer.create_epic(draft.repo, title, body, labels)
            else:
                under = {"parent": draft.parent} if draft.parent else {}
                issue = await writer.create_issue(draft.repo, title, body, labels, **under)
        except TrackerError as err:
            # A lost answer stays pending until filings.once finds the issue by its mark.
            if not err.retryable:
                await authorization.finish(draft.key, "create", done=False)
            raise
        new = True
        return issue

    issue = await filings.once(
        draft.key,
        writer,
        draft.repo,
        create,
        "" if draft.of_repo else draft.goal_id,
        labels[0] if labels else None,
        parent=draft.parent,
        look_in=draft.look_in,
        # A part an earlier try filed is not filed again once it is closed: its work is done, or a person ended it.
        again=part is None,
    )
    if issue is None:
        return await _write_parts(draft, split[0], writer, events, filed)
    try:
        await authorization.before(draft.key)
    except authorization.Stale:
        # The filing and its lineage are durable. Keep the result without starting another step.
        return Written((issue,), (filings.Settled(),))
    if new or await asyncio.to_thread(muxxy_devs.kept, issue.ref) is None:
        # Before any goal is told of it: who wrote the words it holds decides who approves the change that comes of it.
        await authorization.before(draft.key)
        await muxxy_devs.keep_filed(issue.ref, draft.goal_id, draft.split_from or draft.ref, writer)
    if filed is not None:
        await authorization.before(draft.key)
        await filed(issue, part)
    permit = authorization.active()
    if draft.epic or getattr(issue, "state", "open") != "open" or (filings.guarded(permit) and issue.in_progress):
        return Written((issue,), (filings.Settled(),))
    settled = await filings.settle(writer, issue.ref, "" if draft.goal is not None else draft.assignee, found=not new)
    _said(issue.ref, settled)
    if draft.goal is not None:
        await authorization.before(draft.key)
        if await authorization.start(issue.ref, "goal-assign"):
            try:
                assigned = await assignees.assign_new(draft.goal, writer, issue.ref, events, draft.by or "planner")
            except authorization.Stale:
                await authorization.finish(issue.ref, "goal-assign", done=False)
                raise
            await authorization.finish(issue.ref, "goal-assign", done=assigned)
    return Written((issue,), (settled,))


async def _write_parts(draft: Draft, made: _Made, writer: Any, events: Any, filed: Filed | None) -> Written:
    """Files each part the draft was split into, in order, each under its own key (`part_key`). A part's `Depends
    on:` line names what the draft waited for and the earlier parts it waits for, as the issues they became, so the
    tracker holds it until they close and the parts run in order. The last part waits for every earlier one, even
    those the split drafted to stand alone: what waited for the draft waits for its last part, so it waits for all."""
    waited = splits.take_depends(made.body)[1]
    issues: list[Any] = []
    settled: list[filings.Settled] = []
    for place, one in enumerate(made.parts):
        await authorization.before(draft.key)
        refs = [issue.ref for issue in issues]
        own, named = splits.take_depends(one["body"])
        if place == len(made.parts) - 1:
            named = [
                *(n for n in named if not splits.PART_ITEM.match(n)),
                *(f"{splits.PART} {n + 1}" for n in range(place)),
            ]
        after = [
            refs[int(m[1]) - 1] for item in named if (m := splits.PART_ITEM.match(item)) and int(m[1]) <= len(refs)
        ]
        body = splits.with_depends(own, list(dict.fromkeys([*waited, *splits.depends_names(named, refs)])))
        part = _part(draft, place, one["title"], body, made.model)
        wrote = await _write(
            part, writer, events, filed, Part(place, len(made.parts), tuple(after)), _Made(body, one["sizing"])
        )
        issues += wrote.issues
        settled += wrote.settled
    return Written(tuple(issues), tuple(settled))


@dataclass
class _Kept:
    """What the builder kept as it made one draft ready (filings.kept: drafted, sizing, not_completed), and where it
    keeps more: the draft's filing, or, for a part, its place in the split kept on its draft's filing."""

    values: dict[str, Any]
    save: Callable[[dict[str, Any]], Awaitable[None]]

    async def keep(self, **values: Any) -> None:
        self.values.update(values)
        await self.save(values)

    def of_part(self, part: dict[str, Any]) -> _Kept:
        """What is kept for one part of the split this keeps: on the part, saved with the split."""

        async def save(_: dict[str, Any]) -> None:
            await self.keep(drafted=self.values["drafted"])

        return _Kept(part.setdefault("kept", {"drafted": {}, "sizing": None, "not_completed": None}), save)


async def _kept(key: str) -> _Kept:
    """What the builder kept on the filing KEY names."""

    async def save(values: dict[str, Any]) -> None:
        await asyncio.to_thread(filings.keep, key, **values)

    return _Kept(await asyncio.to_thread(filings.kept, key), save)


async def _ready(draft: Draft, where: str, events: Any) -> _Made:
    """The draft made ready to file: completed and sized, or split in its place when it is too large for one run.
    A draft whose parts the builder began to file is not made ready again: its parts are filed as they were made.

    Raises:
        Incomplete: The draft could not be made ready, now or on a try that failed less than its wait ago.
    """
    kept = await _kept(draft.key)
    if (split := kept.values["drafted"].get(SPLIT)) and split.get("filing"):
        return _Made(draft.body, None, _parts_of(split), split["model"])
    name = _named(draft)
    done = await _completed(draft, kept, where, events, name)
    if done.sized is None or done.sized["size"] != LARGE:
        return _Made(done.body, done.sized)
    if splits.is_part(draft.body):
        raise Incomplete(
            f"Muxxy did not file {name} because it is too large for one run. It is already a part of a split.",
            "Change it to do less, then try again.",
            "",
        )
    made = await _split(draft, done.body, done.sized, kept, where, events)
    await _filing(kept)
    return made


@dataclass(frozen=True)
class TakenIn:
    """What the builder made of an issue a goal took in (`take_in`)."""

    # Its sizing record as the goal's link keeps it (sizing.Sized's record, less the parts the builder added after
    # sizing it); None when sizing is off.
    sized: dict[str, Any] | None = None
    # The sizing paid for now, for the caller to record once the link keeps it (sizing.emit_sized); None when an
    # earlier try's was used.
    paid: sizing.Sized | None = None
    # The issue as it reads after the builder wrote into it; None when it wrote nothing, or could not read it again.
    now: Issue | None = None
    # What kept a section from being written into it now: the tracker did not accept it, or a check stopped its text.
    unwritten: TrackerError | outbound.Blocked | None = None
    # The issues it was split into, in order, when it was too large for one run.
    parts: tuple[Any, ...] = ()
    # Why an issue too large for one run was not split, when its split failed: in its drafting, or as its parts were
    # filed, some of which may be then.
    unsplit: Incomplete | None = None

    @property
    def large(self) -> bool:
        """Whether it is too large for one run."""
        return (self.sized or {}).get("size") == LARGE


async def take_in(
    draft: Draft,
    writer: Any,
    events: Any,
    filed: Filed,
    sizer: sizing.Sizer | None = None,
    claim: Callable[[], Awaitable[bool]] | None = None,
    complete: bool = True,
) -> TakenIn:
    """Makes the issue a goal took in (DRAFT, whose `ref` names it) ready in place, with the steps `write` makes a
    draft ready with: what it lacks is drafted and written into it as sections, through outbound.prepare, and it is
    sized. One too large for one run is split into parts filed as `write` files a split's, each recorded by FILED
    before its move, and nothing is written into it. CLAIM, called once every part is ready and before the first is
    filed, claims the split for the builder; with None it is not split, and a claim that answers False leaves it to
    whoever split it. A split that failed, as it was drafted or as its parts were filed, is returned (`unsplit`),
    with the sizing. The parts filed before that stay, and `finish_split` files the rest.
    SIZER sizes it (sizing.size_issue by default). With COMPLETE False it is only sized: a plan decided on it, and
    wrote into it what the plan added. What the builder paid for is kept on the draft's filing, so a later try pays
    for nothing twice.

    Once a step failed, nothing more is paid for or written while the issue's text is the same: its goal's planning
    run completes it, and reads the text the builder leaves alone. A section that could not be written is returned
    (`unwritten`), with the sizing. The ones before it stay.

    Raises:
        Incomplete: What the issue lacks could not be drafted, a check stopped the draft, or the issue could not be
            sized, now or on an earlier try. Nothing was written.
    """
    permit = await _permit(draft)
    with authorization.working(permit) if permit else nullcontext():
        return await _take_in(draft, writer, events, filed, sizer, claim, complete)


async def _take_in(
    draft: Draft,
    writer: Any,
    events: Any,
    filed: Filed,
    sizer: sizing.Sizer | None,
    claim: Callable[[], Awaitable[bool]] | None,
    complete: bool,
) -> TakenIn:
    await authorization.before(draft.key)
    await asyncio.to_thread(filings.begin, draft.key, draft.repo, draft.goal_id)
    kept = await _kept(draft.key)
    where = outbound.destination_of(getattr(writer, "scheme", "") or draft.where or "github")
    done = await _completed(draft, kept, where, events, _named(draft), sizer, complete)
    taken = TakenIn(None if done.sized is None else _as_linked(done.sized), done.paid)
    if done.sized is not None and taken.large and claim is not None:
        try:
            await _split(draft, done.body, done.sized, kept, where, events, sizer)
            await authorization.before(draft.key)
            with filing_here(draft.key):
                if not await claim():
                    return taken
                return replace(taken, parts=await _file_split(draft, kept, writer, events, filed))
        except (TrackerError, outbound.Blocked) as err:
            taken = replace(taken, unsplit=await _split_failed(draft, kept, err))
    return await _completed_in_place(draft, done.added, taken, kept, writer)


async def finish_split(draft: Draft, writer: Any, events: Any, filed: Filed) -> tuple[Any, ...]:
    """Files the parts that are missing of the split of an issue a goal took in (DRAFT, as `take_in` takes it), as each
    was made ready. Each has a key of its own, so none is filed twice. Its caller claimed the split. Returns every part
    of it, in order, each recorded by FILED before its move.

    Raises:
        Incomplete: A part could not be filed. The parts before it stay.
    """
    permit = await _permit(draft)
    with authorization.working(permit) if permit else nullcontext():
        await authorization.before(draft.key)
        kept = await _kept(draft.key)
        try:
            return await _file_split(draft, kept, writer, events, filed)
        except (TrackerError, outbound.Blocked) as err:
            raise await _split_failed(draft, kept, err) from err


async def cut_short(key: str) -> bool:
    """Whether a planner that stopped left the split on the filing KEY names with parts still to file. Not while this
    process files them."""
    split = (await _kept(key)).values["drafted"].get(SPLIT) or {}
    return bool(split.get("filing") and not split.get("filed")) and key not in _filing_now


async def unfiled(key: str, done: int) -> list[dict[str, str]]:
    """The parts still to file of the split the builder kept on the filing KEY names, {title, body} each, when its
    first DONE are filed. None when it kept no split, or not every part of it was made ready. None either when no part
    is filed and it is a split of other words than those last sized: those are split anew."""
    kept = (await _kept(key)).values
    split = kept["drafted"].get(SPLIT) or {}
    parts = split.get("parts") or []
    stale = split.get("words") != (kept["sizing"] or {}).get(filings.SIZED_WORDS)
    if split.get("filed") or (stale and not done) or not all("ready" in one for one in parts):
        return []
    return [{"title": one["title"], "body": one["ready"]["body"]} for one in parts[done:]]


async def change_unfiled(key: str, done: int, parts: list[tuple[str, str]]) -> None:
    """Keeps PARTS, (title, body) each as a person left them, as what is still to file of the split on the filing KEY
    names, after its first DONE. One they changed is filed unsized, and sized as its goal takes it in."""
    kept = await _kept(key)
    split = kept.values["drafted"][SPLIT]
    made = {(one["title"], one["ready"]["body"]): one for one in split["parts"][done:]}
    rest = [
        made.get((title, body)) or {"title": title, "body": body, "ready": {"body": body, "sizing": None}}
        for title, body in parts
    ]
    # Its caller claimed the issue, which kept the split as being filed (`begun`): that stays.
    split = {**split, "parts": [*split["parts"][:done], *rest]}
    await kept.keep(drafted={**kept.values["drafted"], SPLIT: split})


async def _completed_in_place(draft: Draft, parts: dict[str, str], taken: TakenIn, kept: _Kept, writer: Any) -> TakenIn:
    """TAKEN, once the PARTS drafted for the issue a goal took in are written into it as sections. After a section that
    could not be written, none is written again while the issue's text is the same (`_waiting`), and its sizing says
    it lacks the part. One whose split failed is held for its size and has no plan to come: that try is what its
    filing keeps, so a section is tried again with it."""
    sections = _sections(draft.body, parts)
    if not sections:
        return taken
    planned = taken.unsplit is None
    text, when = copies.text_hash(draft.title, draft.body), datetime.now(UTC)
    if planned and _waiting(kept, WRITE, text, when, planned):
        return replace(taken, sized=_lacking(taken.sized, sections, draft.body))
    stopped = None
    try:
        await write_sections(writer, draft.ref, sections, signed_in(draft.goal_id))
    except (TrackerError, outbound.Blocked) as err:
        stopped = err
    now = await _reads(writer, draft.ref)
    if stopped is None:
        return replace(taken, now=now)
    # Kept for the text as it reads now: the tracker may have taken a section before the one that failed.
    left = now or draft
    if planned:
        text = copies.text_hash(left.title, left.body)
        await _failed(kept, WRITE, text, stopped.what, stopped.do, when)
    return replace(taken, sized=_lacking(taken.sized, sections, left.body), now=now, unwritten=stopped)


def _lacking(sized: dict[str, Any] | None, sections: list[tuple[str, str]], body: str) -> dict[str, Any] | None:
    """A sizing of an issue with SECTIONS in it, as one of the issue whose BODY has not got them all: the part of each
    it has not is among what it lacks."""
    if sized is None:
        return None
    absent = {heading for heading, _ in sections if not has_section(body, heading)}
    lacks = {part for part, headings in completing.HEADINGS.items() if absent & set(headings)} | set(sized["missing"])
    return {**sized, "missing": [part for part in completing.PARTS if part in lacks]}


async def _reads(writer: Any, ref: str) -> Issue | None:
    """The issue as its tracker has it once the builder wrote into it. None when it cannot be read: its goal goes on
    with the text it had, and the next sweep reads it."""
    try:
        return await writer.read(ref)
    except TrackerError as err:
        log.warning("could not read %s again after writing into it: %s", ref, err, extra={"problem": "outside"})
        return None


async def _filing(kept: _Kept) -> None:
    """Keeps the split as it is from here on: its parts are being filed."""
    split = kept.values["drafted"][SPLIT]
    await kept.keep(drafted={**kept.values["drafted"], SPLIT: {**split, "filing": True}}, not_completed=None)


async def _file_split(draft: Draft, kept: _Kept, writer: Any, events: Any, filed: Filed) -> tuple[Any, ...]:
    """Files the parts of the issue a goal took in, as `write` files a split's, and keeps that they all were. While it
    does, the split is kept as being filed, so one a restart cuts short is found (`cut_short`)."""
    with filing_here(draft.key):
        await _filing(kept)
        split = kept.values["drafted"][SPLIT]
        if draft.labels:
            await authorization.before(draft.key)
            await writer.ensure_label(draft.repo, draft.labels[0])
        made = _Made(draft.body, None, _parts_of(split), split["model"])
        written = await _write_parts(draft, made, writer, events, filed)
        await kept.keep(drafted={**kept.values["drafted"], SPLIT: {**split, "filed": True}})
        return written.issues


async def _split_failed(draft: Draft, kept: _Kept, err: TrackerError | outbound.Blocked) -> Incomplete:
    """The failed split of an issue a goal took in, for its caller: the one a step before kept (`Incomplete`), or one a
    part of which the tracker did not accept or a check stopped, kept now. The split stays kept, no longer as being
    filed: it goes on when its goal or a person splits the issue again."""
    if isinstance(err, Incomplete):
        return err
    drafted, now = dict(kept.values["drafted"]), datetime.now(UTC)
    if split := drafted.get(SPLIT):
        drafted[SPLIT] = {**split, "filing": False}
    text = copies.text_hash(draft.title, draft.body)
    failed = await _failed(kept, SPLITTING, text, err.what, err.do, now, drafted=drafted)
    unsplit = _not_filed(_named(draft), _unsplit(err.what), err.do, failed["next_at"], now, err.what)
    unsplit.__cause__ = err
    return unsplit


def _as_linked(record: dict[str, Any]) -> dict[str, Any]:
    """A sizing record the builder kept, as a goal's link keeps one: without the words it sized, and without what it
    added after sizing among what the issue lacks (filings.sizing_of reads a filed issue's the same way)."""
    added = set(record.get(filings.ADDED) or [])
    kept = {k: v for k, v in record.items() if k not in (filings.SIZED_WORDS, filings.WRITTEN_WORDS, filings.ADDED)}
    return {**kept, "missing": [m for m in kept.get("missing") or [] if m not in added]}


def _sections(body: str, added: dict[str, str]) -> list[tuple[str, str]]:
    """Each part the builder drafted as a section to add to an issue's body: under the heading the planner reads it
    from, or its other heading when the body has that one already. A part whose headings it has both is left out."""
    sections = []
    for part in completing.PARTS:
        if not (text := added.get(part)):
            continue
        heading = next((h for h in dict.fromkeys(completing.HEADINGS[part]) if not has_section(body, h)), None)
        if heading is not None:
            sections.append((heading, text))
            body = with_section(body, heading, text)
    return sections


def signed_in(goal_id: str, by: str = "") -> provenance.Provenance:
    """The provenance line of a section Muxxy writes into an issue it did not file, for the goal GOAL_ID: a
    comment's, so the issue is never taken for one the goal created (cancel_issues.signed_by) and offered to close.
    BY: the person who accepted the words, when one did."""
    return provenance.Provenance(provenance.COMMENT, goal=goal_id, by=by)


async def write_sections(
    writer: Any,
    ref: str,
    sections: list[tuple[str, str]],
    signed: provenance.Provenance,
    source: str = outbound.FIXED,
    added: list[str] | None = None,
) -> list[str]:
    """Adds each (heading, text) section to the end of the issue's description, each through outbound.prepare,
    then marks the issue as Muxxy's. SOURCE: who wrote the texts (outbound.FIXED for words that had their writing
    pass). Returns the headings added, kept in ADDED as each is, so a caller knows what was written before a
    failure. Fix with AI writes what a person accepts this way too (fix_issue.py).

    Raises:
        TrackerError: The tracker refused a section. The ones before it stay added.
        outbound.Blocked: A text could not be checked for credentials.
    """
    added = [] if added is None else added
    if not sections:
        return added
    if whose := await asyncio.to_thread(muxxy_devs.people, [signed.by]):
        # The tracker names Muxxy as who changed the issue, so the person whose words these are is kept here.
        await asyncio.to_thread(muxxy_devs.keep, ref, whose)
    async with own_edits.edit(writer, ref, source) as issue:
        for heading, text in sections:
            title = await outbound.for_tracker(heading, ref, outbound.TITLE, outbound.FIXED)
            await authorization.before()
            said = await outbound.for_tracker(text, ref, outbound.BODY, source, provenance=signed)
            await authorization.before()
            await issue.add_section(title, said)
            added.append(heading)
    await authorization.before()
    await writer.mark(ref)
    return added


@dataclass(frozen=True)
class _Completed:
    """A draft completed: its body with what it lacked, its sizing record as the filing keeps it (None for one
    unsized), each part drafted for it by name, and the sizing paid for now for an issue a goal took in, which its
    caller records (None when none was, or the builder recorded it itself)."""

    body: str
    sized: dict[str, Any] | None
    added: dict[str, str]
    paid: sizing.Sized | None = None


async def _completed(
    draft: Draft,
    kept: _Kept,
    where: str,
    events: Any,
    name: str,
    sizer: sizing.Sizer | None = None,
    complete: bool = True,
) -> _Completed:
    """The draft completed and sized. NAME: the draft as the error names it. SIZER: as `take_in` says. With COMPLETE
    False it is only sized.

    Raises:
        Incomplete: What the draft lacks could not be drafted, or it could not be sized. A sizing paid for before
            that is recorded here, since no caller is given it.
    """
    lacks = issue_text.lacking(acceptance_checks(draft.body), issue_paths(draft.body)) if complete else []
    added = await _drafted(draft, draft.body, lacks, kept, where, events, name)
    body = _with(draft.body, added)
    sized, paid = await _sized(draft, body, kept, events, name, sizer, planned=complete and bool(draft.ref))
    if complete and sized is not None and OUTCOME in sized.get("missing", []):
        try:
            outcome = await _drafted(draft, body, [OUTCOME], kept, where, events, name)
        except BaseException:
            if paid is not None:
                sizing.emit_sized(events, draft.ref, draft.goal_id, paid)
            raise
        body, added = _with(body, outcome), {**added, **outcome}
    return _Completed(body, None if sized is None else {**sized, filings.ADDED: list(added)}, added, paid)


async def _drafted(
    draft: Draft, body: str, lacks: list[str], kept: _Kept, where: str, events: Any, name: str
) -> dict[str, str]:
    """The text of each part in LACKS: the one an earlier try drafted, else drafted now, and kept. What the model
    drafted gets the writing pass a model's words get.

    Raises:
        Incomplete: The model could not draft them, or a check stopped a part drafted for an issue a goal took in, now
            or on a failed try after which none is due (`_waiting`).
        outbound.Blocked: A check stopped a part drafted for any other draft.
    """
    have = kept.values["drafted"]
    parts = {part: have[part] for part in lacks if part in have}
    asked = [part for part in lacks if part not in parts]
    if not asked:
        return parts
    lacking = " and ".join(sizing.MISSING_WORDS.get(part, part) for part in asked)
    because = f"it could not write what the issue lacks: {lacking}."
    text, now = copies.text_hash(draft.title, body), datetime.now(UTC)
    # Only an issue a goal took in has a ref here, and its planning run fills in what it lacks.
    if failed := _waiting(kept, COMPLETE, text, now, planned=bool(draft.ref)):
        raise _not_filed(
            name, f"{because} {failed['reason']}", failed["do"], failed["next_at"], now, failed["reason"], False
        )
    await authorization.before(draft.key)
    try:
        with spend.recorded_on("issue_fix_drafted"):
            read = await _read_for(draft, body, kept, COMPLETE, name, lambda why: f"{because} {why}")
            drafted = await completing.complete(
                read, dict.fromkeys(asked, ""), draft.goal_id, events, draft.by or "planner"
            )
    except completing.FixError as err:
        failed = await _failed(kept, COMPLETE, text, err.what, err.do, now)
        # An issue a goal took in is logged by its caller (taking_in.py), which says what it was doing.
        if not draft.ref:
            log.warning(
                "the planner did not file the issue %s: it could not draft what the issue lacks: %s",
                draft.key,
                err,
                extra={"problem": "outside"},
            )
        raise _not_filed(name, f"{because} {err.what}", err.do, failed["next_at"], now, err.what) from err
    stopped = None
    for part, said in drafted.items():
        # A model's words get the writing pass. A draft of a model's words gets it as a whole when it is prepared.
        generated = draft.written == outbound.GENERATED
        if not generated:
            await authorization.before(draft.key)
        try:
            parts[part] = said if generated else str(await checked(said, where, draft.goal_id, events))
        except outbound.Blocked as err:
            if not draft.ref:
                raise
            stopped = err
    if stopped is not None:
        # The parts that passed are kept, since they were paid for. The words stopped may hold a credential.
        passed = {**kept.values["drafted"], **parts}
        failed = await _failed(kept, COMPLETE, text, stopped.what, stopped.do, now, drafted=passed)
        raise _not_filed(
            name, f"{because} {stopped.what}", stopped.do, failed["next_at"], now, stopped.what
        ) from stopped
    await kept.keep(drafted={**kept.values["drafted"], **parts}, not_completed=None)
    return parts


async def _sized(
    draft: Draft,
    body: str,
    kept: _Kept,
    events: Any,
    name: str,
    sizer: sizing.Sizer | None = None,
    planned: bool = False,
) -> tuple[dict[str, Any] | None, sizing.Sized | None]:
    """The sizing of the completed body: the one an earlier try kept while the words it sized are the same, the
    size draft_sizes gave a plan's task, else one sizing call (SIZER, sizing.size_issue by default), recorded as
    `issue_sized` and kept. None when sizing is off: the issue is filed unsized, and the sweep sizes it as a goal
    takes it in. With it, the sizing paid for now when the draft is an issue a goal took in: its caller records it
    once its link keeps it. PLANNED: as `_waiting` says.

    Raises:
        Incomplete: The sizing failed, now or on a failed try after which none is due (`_waiting`).
    """
    words = copies.words_hash(draft.title, body)
    if (known := kept.values["sizing"]) and known.get(filings.SIZED_WORDS) == words:
        return known, None
    issue = await _read_for(draft, body, kept, SIZE, name, _unsized, planned)
    sized = draft.sized
    paid = None
    if sized is None:
        text, now = copies.text_hash(draft.title, body), datetime.now(UTC)
        if failed := _waiting(kept, SIZE, text, now, planned):
            raise _not_filed(
                name, _unsized(failed["reason"]), failed["do"], failed["next_at"], now, failed["reason"], False
            )
        await authorization.before(draft.key)
        try:
            sized = await (sizer or sizing.size_issue)(issue)
        except Exception as err:  # noqa: BLE001 - the draft is not filed, and its creator tries again later
            reason, do = _why(err)
            failed = await _failed(kept, SIZE, text, reason, do, now)
            # Most often the sizer's model call failed.
            if not draft.ref:
                log.warning(
                    "the planner did not file the issue %s: it could not size it: %s",
                    draft.key,
                    err,
                    extra={"problem": "outside"},
                )
            raise _not_filed(name, _unsized(reason), do, failed["next_at"], now, reason) from err
        if sized is None:
            return None, None
        if draft.ref:
            paid = sized
        else:
            sizing.emit_sized(events, issue.ref, draft.goal_id, sized)
    record = {**sized.record(issue), filings.SIZED_WORDS: words}
    await kept.keep(sizing=record, not_completed=None)
    return record, paid


async def _split(
    draft: Draft,
    body: str,
    sized: dict[str, Any],
    kept: _Kept,
    where: str,
    events: Any,
    sizer: sizing.Sizer | None = None,
) -> _Made:
    """The parts of a draft too large for one run, each completed and sized, in its place. The split an earlier try
    kept while the words it split are the same, else one model call (`_drafted_split`). Every part is made ready
    before any is filed; its caller keeps the split as it is from then on (`_filing`). A part still too large leaves
    the draft unfiled, and the next paid try drafts the split again.

    Raises:
        Incomplete: The split, or a part, could not be made ready.
    """
    split = kept.values["drafted"].get(SPLIT)
    if not split or split.get("words") != sized[filings.SIZED_WORDS]:
        split = await _drafted_split(draft, body, sized, kept, events)
    for place, one in enumerate(split["parts"]):
        part = _part(draft, place, one["title"], one["body"], split["model"])
        name = f'the part "{one["title"]}" of {_named(draft)}'
        done = await _completed(part, kept.of_part(one), where, events, name, sizer)
        if done.sized is not None and done.sized["size"] == LARGE:
            reason = f'its part "{one["title"]}" is still too large for one run.'
            now = datetime.now(UTC)
            rest = {k: v for k, v in kept.values["drafted"].items() if k != SPLIT}
            text = copies.text_hash(draft.title, body)
            failed = await _failed(kept, SPLITTING, text, reason, "", now, drafted=rest)
            if not draft.ref:
                log.warning(
                    "the planner did not file the issue %s: a part of its split is still too large: %s",
                    draft.key,
                    one["title"],
                    extra={"problem": "outside"},
                )
            raise _not_filed(_named(draft), _unsplit(reason), "", failed["next_at"], now, reason)
        one["ready"] = {"body": done.body, "sizing": done.sized}
    await kept.keep(drafted={**kept.values["drafted"], SPLIT: split}, not_completed=None)
    return _Made(body, sized, _parts_of(split), split["model"])


async def _drafted_split(draft: Draft, body: str, sized: dict[str, Any], kept: _Kept, events: Any) -> dict[str, Any]:
    """The draft's parts as one model call drafts them (splits.draft), from the titles its sizing suggests,
    recorded as `split_drafted` with its cost under the draft's goal, and kept on its filing.

    Raises:
        Incomplete: The model could not draft them, now or on a try that failed less than its wait ago.
    """
    text, now = copies.text_hash(draft.title, body), datetime.now(UTC)
    if failed := _waiting(kept, SPLITTING, text, now):
        raise _not_filed(
            _named(draft), _unsplit(failed["reason"]), failed["do"], failed["next_at"], now, failed["reason"], False
        )
    # What the draft waits for is not the parts' to divide: each part waits for it (`_write_parts`).
    issue = _for_model(draft, splits.take_depends(body)[0])
    # A part names the issue it was split from; a draft never filed has no ref, so its part names its title.
    origin = splits.origin_of(draft.ref) if draft.ref else splits.origin_line(draft.title)
    await authorization.before(draft.key)
    try:
        with spend.recorded_on("split_drafted"):
            drafts, model, cost = await splits.draft(issue, list(sized.get("split") or []), origin=origin)
    except splits.SplitError as err:
        reason, do = _why(err)
        failed = await _failed(kept, SPLITTING, text, reason, do, now)
        if not draft.ref:
            log.warning(
                "the planner did not file the issue %s: it could not split it: %s",
                draft.key,
                err,
                extra={"problem": "outside"},
            )
        raise _not_filed(_named(draft), _unsplit(reason), do, failed["next_at"], now, reason) from err
    events.emit(
        "split_drafted",
        {"goal_id": draft.goal_id, "ref": issue.ref, "parts": len(drafts), "model": model, "usd_cost": cost},
        actor=draft.by or "planner",
        tags={"goal_id": draft.goal_id},
    )
    split = {
        "words": sized[filings.SIZED_WORDS],
        "model": model,
        "parts": [{"title": one["title"], "body": one["body"]} for one in drafts],
    }
    # A failed try stays kept until every part is ready: a split whose part is still too large waits longer each time.
    await kept.keep(drafted={**kept.values["drafted"], SPLIT: split})
    return split


def _part(draft: Draft, place: int, title: str, body: str, model: str) -> Draft:
    """The part at PLACE (from 0) of a draft too large for one run. The model wrote its words, and the writing pass
    reads them for the tracker; its title had the pass as the parts were drafted (splits.draft)."""
    return replace(
        draft,
        key=part_key(draft.key, place),
        title=title,
        body=body,
        model=model,
        written=outbound.GENERATED,
        title_written=outbound.FIXED,
        sized=None,
        ref="",
    )


def _parts_of(split: dict[str, Any]) -> list[dict[str, Any]]:
    """Each part of a split made ready, as `_write_parts` files it: {title, body, sizing}."""
    return [{"title": one["title"], **one["ready"]} for one in split["parts"]]


def _waiting(kept: _Kept, step: str, text: str, now: datetime, planned: bool = False) -> dict[str, Any] | None:
    """The paid try of STEP for TEXT that failed last, while no other is due; None to pay now. Another is due once its
    wait is over. PLANNED: the draft is an issue a goal is taking in, whose planning run fills in what it lacks, so no
    other is due while its text is the same. A try of one step holds back no other step: an issue that could not be
    completed is sized as soon as its plan decided on it. A record with no step, which an earlier release kept, holds
    back every step."""
    failed = kept.values["not_completed"]
    if not failed or failed.get("text") != text or failed.get("step", step) != step:
        return None
    return failed if planned or now < datetime.fromisoformat(failed["next_at"]) else None


async def _failed(
    kept: _Kept, step: str, text: str, reason: str, do: str, now: datetime, **more: Any
) -> dict[str, Any]:
    """Keeps a paid try of STEP for TEXT that failed, with when the next is due: COMPLETE_WAIT after it, doubled for
    each failed try in a row for the same text, up to COMPLETE_WAIT_MOST. MORE: what else to keep with it."""
    before = kept.values["not_completed"]
    tries = int(before["tries"]) + 1 if before and before.get("text") == text else 1
    due = (now + retrying.wait_after(tries, COMPLETE_WAIT, COMPLETE_WAIT_MOST)).isoformat()
    failed = {"step": step, "reason": reason, "do": do, "tries": tries, "text": text, "next_at": due}
    await kept.keep(not_completed=failed, **more)
    return failed


def _why(err: BaseException) -> tuple[str, str]:
    """What a failed model call says went wrong, and the next step it names for itself (a setting, a spend limit),
    "" for a failure Muxxy tries again on its own."""
    cause = err.__cause__
    if isinstance(cause, errors.MuxxyError):
        return cause.what, "" if isinstance(cause, ai.CALL_FAILED) else cause.do
    return (err.what if isinstance(err, errors.MuxxyError) else str(err)), ""


def _named(draft: Draft) -> str:
    """The draft as an error names it."""
    return f'the issue "{draft.title}"'


def _unsized(reason: str) -> str:
    return f"it could not check its size: {reason.rstrip('.')}."


def _unsplit(reason: str) -> str:
    return f"it is too large for one run. Muxxy could not split it: {reason.rstrip('.')}."


async def _read_for(
    draft: Draft, body: str, kept: _Kept, step: str, name: str, because: Callable[[str], str], planned: bool = True
) -> Issue:
    """The draft as a model reads it for STEP (`_for_model`). An issue a goal took in whose own text could not be
    checked for credentials fails the step, kept as a failed model call is: its goal sends it on to its plan and logs
    it once, and takes in its other issues. BECAUSE: the step's sentence for the failure's words. PLANNED: as `_waiting`
    says.

    Raises:
        outbound.Blocked: The text of any other draft could not be checked, so it is not filed.
        Incomplete: The text of an issue a goal took in could not be checked, now or on the try kept for its words.
    """
    try:
        return _for_model(draft, body)
    except outbound.Blocked as err:
        if not draft.ref:
            raise
        text, now = copies.text_hash(draft.title, body), datetime.now(UTC)
        if failed := _waiting(kept, step, text, now, planned):
            raise _not_filed(
                name, because(failed["reason"]), failed["do"], failed["next_at"], now, failed["reason"], False
            ) from err
        failed = await _failed(kept, step, text, err.what, err.do, now)
        raise _not_filed(name, because(err.what), err.do, failed["next_at"], now, err.what) from err


def _for_model(draft: Draft, body: str) -> Issue:
    """The draft as a model reads it to complete, size or split it, by the ref a draft goes by until it is an issue
    (`draft:`, as draft_sizes names a plan's task), or the ref of the issue a goal took in. Its credentials are
    taken out wherever outbound's redact stage takes them out of the tracker's text: System health's text, made from
    what the services logged, always.

    Raises:
        outbound.Blocked: The text could not be checked for credentials, so no model is given it.
    """
    title = draft.title
    if draft.redact or credentials.enabled():
        try:
            title, body = credentials.redact(title)[0], credentials.redact(body)[0]
        except Exception as err:  # noqa: BLE001 - as outbound.prepare stops a text its check fails on
            raise outbound.Blocked(
                "Muxxy could not check the text for credentials, so no model read it.",
                "Try again. If it keeps failing, read the service's log for the check's error",
            ) from err
    return Issue(
        ref=draft.ref or f"draft:{draft.key}",
        repo=draft.repo,
        number=0,
        title=title,
        body=body,
        labels=list(draft.labels),
        state="open",
        checks=acceptance_checks(body),
        paths=issue_paths(body),
    )


def _with(body: str, parts: dict[str, str]) -> str:
    """The body with each part at its end, under the heading the planner reads it from (completing.HEADINGS)."""
    for part in completing.PARTS:
        if text := parts.get(part):
            body = with_section(body, completing.HEADINGS[part][0], text)
    return body


def _not_filed(
    name: str, because: str, do: str, due: str, now: datetime, reason: str = "", paid: bool = True
) -> Incomplete:
    """Why the draft NAME was not filed, with the failure's own next step, and when the next paid try is due. REASON:
    the failure's own words. PAID: False when this try paid for nothing, since none is due (`_waiting`)."""
    later = ""
    if due:
        minutes = max(1, math.ceil((datetime.fromisoformat(due) - now).total_seconds() / 60))
        later = f"in {minutes} minutes" if minutes < 120 else f"in {round(minutes / 60)} hours"
    return Incomplete(f"Muxxy did not file {name} because {because}", do, later, reason, paid)


def _said(ref: str, settled: filings.Settled) -> None:
    """Logs a move to the pick-up status that did not happen, for every creator alike. The issue is on the retry
    list, and Needs you says what to change."""
    if settled.moved is not None:
        # Most often the project's workflow has no move to its pick-up status, a tracker setting.
        log.warning(
            "the planner filed %s but could not move it to its project's pick-up status: %s",
            ref,
            settled.moved,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
    if settled.unset:
        log.warning(
            "the planner filed %s and could not move it to a pick-up status. %s",
            ref,
            settled.unset,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )


def parent_refused(events: Any, goal_id: str, ref: str, parent: str, from_ref: str, action: str) -> None:
    """Records that the tracker filed REF without PARENT, the parent its draft named, which it refused, as
    `issue_parent_refused`. FROM_REF: the issue REF was split from, "" for none. ACTION: what a person does about
    it, in the creator's words."""
    events.emit(
        "issue_parent_refused",
        {"ref": ref, "parent": parent, "from_ref": from_ref, "goal_id": goal_id, "action": action},
        actor="planner",
        tags={"goal_id": goal_id},
    )


@spend.records("writing_checked")
async def checked(
    text: str, where: str, goal_id: str, events: Any, kind: str = outbound.BODY, **extra: str
) -> outbound.Checked:
    """A model's words for a tracker after the writing pass, with the pass's record (`writing_checked`) under the
    goal, whose cost is recorded on that event. KIND: outbound.BODY for an issue's words, recorded as an issue's,
    or outbound.COMMENT. EXTRA: more the record names, such as the plan's draft."""
    said = await outbound.for_tracker(text, where, kind, outbound.GENERATED)
    recorded = "comment" if kind == outbound.COMMENT else "issue"
    if payload := writing.record(recorded, outbound.writing_outcomes([said]), goal_id=goal_id, **extra):
        events.emit("writing_checked", payload, actor="planner", tags={"goal_id": goal_id})
    return said
