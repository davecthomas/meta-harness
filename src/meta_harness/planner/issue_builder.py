"""The one code that writes an issue to a tracker (docs/technical-design.md, "Filing an issue").

Every issue Muxxy files comes here as a `Draft`: a plan's tasks and its epic (planning.py), a split's parts
(split_issue.py), System health's issues (health/filing.py), a review's follow-ups (follow_ups.py), the security
alerts' issues (security_alerts.py), and a goal's own issues (goal_issue.py). `write` files each one the same way:

1. Signs it: its provenance line names the goal, the task, who filed it, the model, and the mark of its filing key.
2. Files it once for its key (filings.once), so a try cut short finds the issue an earlier try filed. Only when
   there is none does it make the issue ready and create it, so a retry pays for nothing:
   a. Completes it: what the draft lacks of its acceptance checks and its `Paths:` line (issue_text.lacking) is
      drafted as Fix with AI drafts it (completing.complete) and added as the sections the planner reads. A draft
      that lacks nothing makes no call. One that cannot be completed is not filed (`Incomplete`); the next try is
      paid for no sooner than COMPLETE_WAIT after it, doubled for each failed try in a row up to COMPLETE_WAIT_MOST,
      unless the draft's text changed.
   b. Sizes it (sizing.size_issue), recorded as `issue_sized`. A plan's task that draft_sizes sized carries that
      size. When the sizing says it lacks a testable outcome, that is drafted and added the same way, and it is
      not sized again. A sizing that fails is logged and the issue is filed unsized; one too large is filed with
      its size. The sweep and auto_split deal with both, as they deal with any issue.
   c. Prepares its title and body for the tracker (outbound.prepare): a model's words get the writing pass there,
      and each part drafted in (a) or (b) gets it before it is added. The model reads the draft with its
      credentials taken out wherever the tracker's text would have them taken out.
   What it drafted and the sizing are kept on the filing (filings.keep), with the words it sized and wrote. A retry
   uses the parts while the draft still lacks them, and the sizing while the words are the same. The sweep uses
   that sizing for the issue while it says what was written (filings.sizing_of).
3. Lets the creator record the issue (`filed`) before it is moved. Once it is in its pick-up status, any goal that
   watches its label may take it in, so the goal that made it must hold it first.
4. Moves it to its project's pick-up status (filings.settle). A move that did not happen goes on the one retry
   list, which `filings.recheck` tries again. A refused move, and a project that names no pick-up status, are
   logged here, for every creator.
5. Assigns it: to the person of the goal that holds it (assignees.assign_new), else to the person the creator
   names (System health's assignee).

An epic is filed the same way and is neither completed, sized, moved nor assigned: no goal takes one in as a task
(epics.without).

`write` raises only when no issue was made. Once the tracker has made it, nothing after raises but what `filed`
raises: a move or an assignment the tracker refuses is logged and recorded, and the person can finish it in the
tracker.

`checked` is the writing pass a creator runs on a model's words before it composes a draft from them, with the
pass's record. `parent_refused` records an issue the tracker filed without the parent its draft named.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from meta_harness import issue_text, outbound, spend
from meta_harness.outbound import credentials
from meta_harness.planner import assignees, completing, copies, filings, sizing
from meta_harness.planner.tracker import Issue, acceptance_checks, issue_paths
from meta_harness.run_service import provenance, writing
from meta_harness.trackers.base import TrackerError, with_section

log = logging.getLogger("meta_harness.planner")
# How long a draft the builder could not complete waits before its next paid try, doubled for each failed try in a
# row up to the most. Passes run often, and each try may be paid for.
COMPLETE_WAIT = timedelta(minutes=10)
COMPLETE_WAIT_MOST = timedelta(hours=24)
OUTCOME = "testable_outcome"


class Incomplete(TrackerError):
    """The builder could not draft what the draft lacked, so no issue was made. A TrackerError, so each creator goes
    on past it as it goes on past a tracker that refused the issue, and its next pass tries again. `what` says why;
    `do` is the failure's own next step (a setting, a spend limit) or "", and `later` when the next paid try is due,
    for a creator a person waits on to say its own next step."""

    def __init__(self, what: str, do: str, later: str) -> None:
        super().__init__(f"{what} {do or f'Muxxy tries again {later}.'}")
        self.what, self.do, self.later = what, do, later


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


@dataclass(frozen=True)
class Written:
    """The issue filed, or the open one an earlier try filed, and what the move and the assignment came to."""

    issue: Any
    settled: filings.Settled


async def write(
    draft: Draft,
    writer: Any,
    events: Any,
    filed: Callable[[Any], Awaitable[None]] | None = None,
) -> Written:
    """Files the draft's issue in WRITER's tracker, once for its key, complete, sized and ready to pick up. FILED:
    what the creator records of the issue, awaited before the issue is moved. EVENTS: where the model calls that
    complete and size it are recorded with their costs, and a person the tracker would not assign
    (assignees.report), for a draft whose goal holds it.

    Raises:
        Incomplete: The draft lacked what the model could not draft. No issue was made, and the next try drafts it.
        TrackerError: The tracker refused the issue, or its open issues could not be read after a try that may
            have filed it. No issue was made, and the next try files it.
        ValueError: The tracker has no place for it.
        outbound.Blocked: The text could not be checked for credentials, so nothing was filed.
        Exception: Whatever FILED raises.
    """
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

    async def create() -> Any:
        """Makes the issue ready and asks the tracker for it: called only when no earlier try filed it."""
        made, sized = (draft.body, None) if draft.epic else await _ready(draft, where, events)
        body = await outbound.prepare(
            made, outbound.Context(where, outbound.BODY, draft.written, signed, redact=draft.redact)
        )
        title = await outbound.prepare(
            draft.title, outbound.Context(where, outbound.TITLE, draft.title_written, redact=draft.redact)
        )
        if sized is not None:
            # What the sweep compares the issue with once a goal takes it in: the words as the tracker has them.
            written = {**sized, filings.WRITTEN_WORDS: copies.words_hash(title, body)}
            await asyncio.to_thread(filings.keep, draft.key, sizing=written)
        if draft.epic:
            return await writer.create_epic(draft.repo, title, body, labels)
        under = {"parent": draft.parent} if draft.parent else {}
        return await writer.create_issue(draft.repo, title, body, labels, **under)

    issue = await filings.once(
        draft.key,
        writer,
        draft.repo,
        create,
        "" if draft.of_repo else draft.goal_id,
        labels[0] if labels else None,
        parent=draft.parent,
        look_in=draft.look_in,
    )
    if filed is not None:
        await filed(issue)
    if draft.epic:
        return Written(issue, filings.Settled())
    settled = await filings.settle(writer, issue.ref, "" if draft.goal is not None else draft.assignee)
    _said(issue.ref, settled)
    if draft.goal is not None:
        await assignees.assign_new(draft.goal, writer, issue.ref, events, draft.by or "planner")
    return Written(issue, settled)


async def _ready(draft: Draft, where: str, events: Any) -> tuple[str, dict[str, Any] | None]:
    """The draft's body, completed, and its sizing record as the filing keeps it; None for an issue filed unsized.

    Raises:
        Incomplete: What the draft lacks could not be drafted.
    """
    kept = await asyncio.to_thread(filings.kept, draft.key)
    lacks = issue_text.lacking(acceptance_checks(draft.body), issue_paths(draft.body))
    added = await _parts(draft, draft.body, lacks, kept, where, events)
    body = _with(draft.body, added)
    sized = await _sized(draft, body, kept, events)
    if sized is not None and OUTCOME in sized.get("missing", []):
        outcome = await _parts(draft, body, [OUTCOME], kept, where, events)
        body, added = _with(body, outcome), {**added, **outcome}
    return body, None if sized is None else {**sized, filings.ADDED: list(added)}


async def _parts(
    draft: Draft, body: str, lacks: list[str], kept: dict[str, Any], where: str, events: Any
) -> dict[str, str]:
    """The text of each part in LACKS: the one an earlier try drafted, else drafted now, and kept on the filing.
    What the model drafted gets the writing pass a model's words get.

    Raises:
        Incomplete: The model could not draft them, now or on a try that failed less than its wait ago.
    """
    parts = {part: kept["drafted"][part] for part in lacks if part in kept["drafted"]}
    asked = [part for part in lacks if part not in parts]
    if not asked:
        return parts
    text = copies.text_hash(draft.title, body)
    failed = kept["not_completed"] if (kept["not_completed"] or {}).get("text") == text else None
    now = datetime.now(UTC)
    if failed and now < datetime.fromisoformat(failed["next_at"]):
        raise _incomplete(draft, asked, failed["reason"], failed["do"], failed["next_at"], now)
    try:
        drafted = await completing.complete(
            _for_model(draft, body), dict.fromkeys(asked, ""), draft.goal_id, events, draft.by or "planner"
        )
    except completing.FixError as err:
        tries = int(failed["tries"]) + 1 if failed else 1
        due = (now + min(COMPLETE_WAIT * 2 ** (tries - 1), COMPLETE_WAIT_MOST)).isoformat()
        kept["not_completed"] = {"reason": err.what, "do": err.do, "tries": tries, "text": text, "next_at": due}
        await asyncio.to_thread(filings.keep, draft.key, not_completed=kept["not_completed"])
        log.warning(
            "the planner did not file the issue %s: it could not draft what the issue lacks: %s",
            draft.key,
            err,
            extra={"problem": "outside"},
        )
        raise _incomplete(draft, asked, err.what, err.do, due, now) from err
    for part, said in drafted.items():
        # A model's words get the writing pass. A draft of a model's words gets it as a whole when it is prepared.
        generated = draft.written == outbound.GENERATED
        parts[part] = said if generated else str(await checked(said, where, draft.goal_id, events))
    kept["drafted"], kept["not_completed"] = {**kept["drafted"], **parts}, None
    await asyncio.to_thread(filings.keep, draft.key, drafted=kept["drafted"], not_completed=None)
    return parts


async def _sized(draft: Draft, body: str, kept: dict[str, Any], events: Any) -> dict[str, Any] | None:
    """The sizing of the completed body: the one an earlier try kept while the words it sized are the same, the
    size draft_sizes gave a plan's task, else one sizing call, recorded as `issue_sized` and kept on the filing.
    None when sizing is off or failed: the issue is filed unsized, and the sweep sizes it as a goal takes it in."""
    words = copies.words_hash(draft.title, body)
    if (known := kept["sizing"]) and known.get(filings.SIZED_WORDS) == words:
        return known
    issue = _for_model(draft, body)
    sized = draft.sized
    if sized is None:
        try:
            sized = await sizing.size_issue(issue)
        except Exception as err:  # noqa: BLE001 - the issue is filed unsized, and the sweep sizes it
            # Most often the sizer's model call failed.
            log.warning(
                "the planner filed %s unsized: it could not size it first: %s",
                draft.key,
                err,
                extra={"problem": "outside"},
            )
            return None
        if sized is None:
            return None
        sizing.emit_sized(events, issue.ref, draft.goal_id, sized)
    record = {**sized.record(issue), filings.SIZED_WORDS: words}
    await asyncio.to_thread(filings.keep, draft.key, sizing=record)
    return record


def _for_model(draft: Draft, body: str) -> Issue:
    """The draft as a model reads it to complete or size it, by the ref a draft goes by until it is an issue
    (`draft:`, as draft_sizes names a plan's task). Its credentials are taken out wherever outbound's redact stage
    takes them out of the tracker's text: System health's text, made from what the services logged, always."""
    title = draft.title
    if draft.redact or credentials.enabled():
        title, body = credentials.redact(title)[0], credentials.redact(body)[0]
    return Issue(
        ref=f"draft:{draft.key}",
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


def _incomplete(draft: Draft, asked: list[str], reason: str, do: str, due: str, now: datetime) -> Incomplete:
    """Why the draft was not filed, with the failure's own next step, and when the next paid try is due."""
    lacks = " and ".join(sizing.MISSING_WORDS.get(part, part) for part in asked)
    minutes = max(1, math.ceil((datetime.fromisoformat(due) - now).total_seconds() / 60))
    later = f"in {minutes} minutes" if minutes < 120 else f"in {round(minutes / 60)} hours"
    what = f'Muxxy did not file the issue "{draft.title}" because it could not write what the issue lacks: {lacks}.'
    return Incomplete(f"{what} {reason}", do, later)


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
