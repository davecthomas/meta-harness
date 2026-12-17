"""The one code that writes an issue to a tracker (docs/technical-design.md, "Filing an issue").

Every issue Muxxy files comes here as a `Draft`: a plan's tasks and its epic (planning.py), a split's parts
(split_issue.py), System health's issues (health/filing.py), a review's follow-ups (follow_ups.py), the security
alerts' issues (security_alerts.py), and a goal's own issues (goal_issue.py). `write` files each one the same way:

1. Signs it: its provenance line names the goal, the task, who filed it, the model, and the mark of its filing key.
2. Prepares its title and body for the tracker (outbound.prepare): a model's words get the writing pass there.
3. Files it once for its key (filings.once), so a try cut short finds the issue an earlier try filed.
4. Lets the creator record the issue (`filed`) before it is moved. Once it is in its pick-up status, any goal that
   watches its label may take it in, so the goal that made it must hold it first.
5. Moves it to its project's pick-up status (filings.settle). A move that did not happen goes on the one retry
   list, which `filings.recheck` tries again. A refused move, and a project that names no pick-up status, are
   logged here, for every creator.
6. Assigns it: to the person of the goal that holds it (assignees.assign_new), else to the person the creator
   names (System health's assignee).

An epic is filed the same way and is neither moved nor assigned: no goal takes one in as a task (epics.without).

`write` raises only when no issue was made. Once the tracker has made it, nothing after raises but what `filed`
raises: a move or an assignment the tracker refuses is logged and recorded, and the person can finish it in the
tracker.

`checked` is the writing pass a creator runs on a model's words before it composes a draft from them, with the
pass's record. `parent_refused` records an issue the tracker filed without the parent its draft named.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from meta_harness import outbound, spend
from meta_harness.planner import assignees, filings
from meta_harness.run_service import provenance, writing

log = logging.getLogger("meta_harness.planner")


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


@dataclass(frozen=True)
class Written:
    """The issue filed, or the open one an earlier try filed, and what the move and the assignment came to."""

    issue: Any
    settled: filings.Settled


async def write(
    draft: Draft,
    writer: Any,
    events: Any = None,
    filed: Callable[[Any], Awaitable[None]] | None = None,
) -> Written:
    """Files the draft's issue in WRITER's tracker, once for its key, and makes it ready to pick up. FILED: what
    the creator records of the issue, awaited before the issue is moved. EVENTS: where a person the tracker would
    not assign is recorded (assignees.report), for a draft whose goal holds it.

    Raises:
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
    body = await outbound.prepare(
        draft.body, outbound.Context(where, outbound.BODY, draft.written, signed, redact=draft.redact)
    )
    title = await outbound.prepare(
        draft.title, outbound.Context(where, outbound.TITLE, draft.title_written, redact=draft.redact)
    )
    labels = list(draft.labels)
    if draft.epic:
        create = functools.partial(writer.create_epic, draft.repo, title, body, labels)
    else:
        under = {"parent": draft.parent} if draft.parent else {}
        create = functools.partial(writer.create_issue, draft.repo, title, body, labels, **under)
    issue = await filings.once(
        draft.key,
        writer,
        draft.repo,
        body,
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
