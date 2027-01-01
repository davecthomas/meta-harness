# Created by the meta-harness in run t-ab2c67f94b85:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""Fix with AI: the planner drafts what a goal's issue lacks, and writes it to the tracker once accepted.

A goal's board marks an issue with what its sizing found missing or doubted (sizing.py): acceptance checks, a
`Paths:` line, a testable outcome. These routes let an operator fill those in without writing them by hand:

    POST /v1/goals/{id}/issues/fix-draft   {ref}: one model call drafts each marked part. Nothing is written
    POST /v1/goals/{id}/issues/fix-accept  {ref, parts: [{part, text}]}: the operator's edited text, written

The draft reads the issue's text, its sizing, the paths the goal's other issues in the same repo name and the
repo registry's default checks, and the repo's files nearest the issue's words, and answers each part as the text of
a section (completing.complete, which the issue builder drafts with too). Its model and limits are
config/planner.json's `issue_fixing`; the call is recorded as `issue_fix_drafted` with its cost, a planning cost of
the goal (costs/call_source.py).

When the goal's plan added checks or paths to the issue that it does not hold yet (`plan_view.added`), fix-draft
offers those first with no model call, and asks the model only for the parts they leave. A path the model drafts that
is not in the repo's tree is dropped.

Accepting writes each part as a section at the end of the issue's description (`Tracker.add_section`): a
missing part under the heading the planner reads (`Acceptance checks`, `Paths`, `Outcome`), a doubted one, or one
whose heading the issue has already, under `More acceptance checks` or `More paths`. The text goes
through `outbound.prepare` as a person's words, with the goal and operator as its provenance. The issue is
then labeled as the meta-harness's and sized again, so its card shows what it lacks now.

An issue whose task has not ended is left as it is (409, `IssueInRun`) by both routes: its run read the issue
already, so a change would not reach it. An accept refused so keeps the operator's draft on the issue's link
(issue_fix.py), and once the task ends fix-draft offers that draft again with no model call, for the next run. An
accept that writes the issue clears it. A draft the model cannot give answers 502, and nothing changes.

Environment: GATEWAY_URL and GATEWAY_API_KEY, the HTTP Gateway the meta-harness calls.
"""

from meta_harness import spend, spoken
from meta_harness import shown
from meta_harness import inbound
import asyncio
import dataclasses
import logging
from typing import Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import passes
from meta_harness import access_levels, db, outbound
from meta_harness.planner import (
    completing,
    issue_builder,
    issue_fix,
    issue_words,
    plan_view,
    plans,
    sizing,
    store,
    taking_in,
)
from meta_harness.planner.sweep import goal_tracker
from meta_harness.planner.tracker import Issue
from meta_harness.run_service.provenance import Provenance
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError, check_section
from meta_harness import errors

log = logging.getLogger("meta_harness.planner")
# What to do when the model could not draft the parts.
AGAIN = "Try Fix with AI again, or write the parts in the tracker."


class IssueInRun(errors.NotNow):
    """The issue's task has not ended, so the issue is left as it is: its run read the issue already. A caller
    tells it from the routes' other 409s by its code (errors.code), never by its words, so the class keeps its
    name."""


def planned_parts(goal_id: str, issue: Issue, parts: dict[str, str]) -> dict[str, str]:
    """The marked parts the goal's plan already worked out for the issue and the issue lacks, as section text."""
    with db.session(autocommit=True) as conn:
        plan = plans.latest(conn, goal_id)
    offered: dict[str, str] = {}
    for item in plan_view.added(plan) if plan else []:
        if item["ref"] == issue.ref:
            adds = completing.plan_adds(issue, item["checks"], item["paths"])
            offered.update({part: text for part, text in adds.items() if part in parts})
    return offered


def written(added: list[str]) -> str:
    return f"; added before it stopped: {', '.join(added)}" if added else "; nothing was added"


class Fixer:
    """What Fix with AI and an approved plan share to change an issue: read it, leave it when its task has not
    ended, write sections to it, and size it again so its card shows what it lacks now."""

    def __init__(self, tracker: Any, tasks: Any, events: Any, sizer: sizing.Sizer | None) -> None:
        self.tracker, self.tasks, self.events, self.sizer = tracker, tasks, events, sizer

    async def running(self, link: dict) -> str | None:
        """Why the issue is left as it is when its task has not ended (its run read the issue already), else
        None. 502 when the task cannot be read."""
        task_id = link.get("task_id")
        if not task_id:
            return None
        try:
            task = await asyncio.to_thread(self.tasks.get, task_id)
        except TaskApiError as err:
            if err.status == 404:
                return None
            raise errors.OutsideError(f"could not read task {task_id}: {err}. Try again") from err
        if task.get("status") in shown.OVER:
            return None
        return (
            f"{link['ref']}'s task {task_id} is {task.get('status')}, and its run has the issue's text already, "
            "so the issue is left as it is"
        )

    async def open_issue(self, goal: dict, ref: str) -> Issue:
        """The issue as the tracker has it now. 502 when it cannot be read, 409 when it is closed."""
        with inbound.reading(ref, "Try again"):
            issue = await goal_tracker(self.tracker, goal).read(ref)
        if issue.state != "open":
            raise errors.NotNow(
                f"{ref} is closed, and only an open issue can be changed. Reopen it in its tracker first"
            )
        return issue

    async def write(
        self, goal: dict, ref: str, sections: list[tuple[str, str]], source: str, signed: Provenance
    ) -> list[str]:
        """Add each (heading, text) section to the issue, then label it as the meta-harness's. Returns the
        headings added. Raises YoursToFix when the writing pass blocks one and OutsideError when the tracker
        refuses; each says what was added before it stopped."""
        added: list[str] = []
        try:
            await issue_builder.write_sections(goal_tracker(self.tracker, goal), ref, sections, signed, source, added)
        except outbound.Blocked as err:
            raise errors.YoursToFix(f"{err}{written(added)}") from err
        except TrackerError as err:
            raise errors.OutsideError(f"the tracker refused the change: {err}{written(added)}") from err
        return added

    async def add_planned(self, goal: dict, item: dict[str, Any]) -> list[str]:
        """Write the checks and paths a plan's kept issue carries to the issue, as Muxxy's words with the goal as
        provenance, then size it again. Returns the headings added; empty when the issue is left as it is: its
        task has not ended, it is closed or gone from the goal, or it holds what the plan adds already."""
        ref = item["ref"]

        def read() -> dict | None:
            with db.session(autocommit=True) as conn:
                return store.link(conn, ref)

        link = await asyncio.to_thread(read)
        if link is None or link["goal_id"] != goal["id"] or link.get("dropped") or link["state"] != "open":
            return []
        if await self.running(link):
            return []
        issue = await self.open_issue(goal, ref)
        sections: list[tuple[str, str]] = []
        try:
            for part, text in completing.plan_adds(issue, item.get("checks") or [], item.get("paths") or []).items():
                heading = completing.heading_for(part, issue)
                check_section(ref, issue.body, heading)
                sections.append((heading, completing.section_text(part, text)))
        except (ValueError, TrackerError) as err:
            log.warning("could not add the plan's parts to %s: %s", ref, err, extra={"problem": "outside"})
            return []
        if not sections:
            return []
        added = await self.write(goal, ref, sections, outbound.GENERATED, issue_builder.signed_in(goal["id"]))
        await self.size_again(goal, link, ref)
        return added

    async def size_again(self, goal: dict, link: dict, ref: str) -> tuple[dict | None, str | None]:
        """Size the changed issue with the issue builder's sizing step and record it on its link, with `issue_sized`
        (taking_in.sized). Returns the new sizing, or None with why; a sizing that fails leaves the one the link
        had. A sizing of an issue that left the goal meanwhile is not saved, and its `issue_sized` is recorded all
        the same, since it was paid for."""
        if self.sizer is None:
            return None, None
        writer = goal_tracker(self.tracker, goal)
        try:
            issue = await writer.read(ref)
            found = await taking_in.sized(goal, issue, writer, self.events, self.sizer)
        except Exception as err:  # noqa: BLE001 - the sections are written; the old sizing stays, saying so
            # Most often the tracker read or the sizer's model call failed.
            why = err.reason if isinstance(err, issue_builder.Incomplete) else err
            log.warning(
                "could not size %s again after its fix: %s", ref, why, exc_info=err, extra={"problem": "outside"}
            )
            return None, f"the sections were added, but Muxxy could not check the issue's size again: {why}"
        if found is not None and found[1] is None:
            return None, None
        record = None if found is None else found[1]
        if record is None:
            return (
                None,
                "the sections were added, but the issue is no longer in the goal, so its earlier size check stays",
            )
        return record, None


FIX_DRAFT_SPOKEN = spoken.Spoken(
    "Drafts what the issue's size check found missing or unclear, for you to edit. Writes nothing to the tracker. "
    "Name the issue by its number or its title.",
    ("fix the issue {words} with AI", "draft what the issue {words} lacks", "draft the missing parts of {words}"),
    takes={"goal_id": spoken.Input.goal(), "words": spoken.Input.words()},
)
FIX_ACCEPT_UNSPOKEN = spoken.Unspoken(
    "Accepting a fix sends the text of each part, which no one says. Edit the drafts and accept them on the Work tab of the Goal page."
)


class FixDraftIn(issue_words.Named):
    # True: draft again with the model, past a draft kept while the issue's task ran.
    fresh: bool = False


class FixPartIn(BaseModel):
    part: str = Field(pattern="^(acceptance_checks|paths|testable_outcome)$")
    text: str = Field(min_length=1, max_length=20000)


class FixAcceptIn(issue_words.Named):
    parts: list[FixPartIn] = Field(min_length=1, max_length=len(completing.PARTS))


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    tracker: Any,
    tasks: Any,
    sizer: sizing.Sizer | None,
    swept: Callable[[dict], Any],
) -> None:
    """Adds the Fix with AI routes. sizer sizes the issue again once it is changed; swept(goal) sweeps an active
    goal at once, so the issue's task, or its next one, reads what was added."""

    fixer = Fixer(tracker, tasks, events, sizer)
    running, open_issue, size_again = fixer.running, fixer.open_issue, fixer.size_again

    def held_link(goal_id: str, ref: str) -> tuple[dict, dict]:
        """The open goal and its link for ref, for whoever is asking to change it. 404 when the goal does not hold it,
        409 when it is not open."""
        goal = load(goal_id, access_levels.CHANGE)
        if goal["status"] in ("met", "canceled"):
            raise errors.NotNow(f"the goal is {goal['status']}: reopen it first")
        with db.session(autocommit=True) as conn:
            link = store.link(conn, ref)
        if link is None or link["goal_id"] != goal_id or link.get("dropped"):
            raise errors.NotThere(f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
        if link["state"] != "open":
            raise errors.NotNow(
                f"{ref} is {link['state']}, and only an open issue can be changed. Reopen it in its tracker first"
            )
        return goal, link

    @app.post("/v1/goals/{goal_id}/issues/fix-draft", openapi_extra=spoken.route(FIX_DRAFT_SPOKEN))
    @spend.records("issue_fix_drafted")
    async def fix_draft(goal_id: str, body: FixDraftIn, who: str = Depends(operator)) -> dict:
        """Each part the issue's sizing marks missing or doubted, as a model drafts it, for the operator to edit.
        Writes nothing to the tracker."""
        ref = await issue_words.ref_of(goal_id, body.ref, body.words)
        goal, link = await asyncio.to_thread(held_link, goal_id, ref)
        parts = completing.marked_parts(link.get("sizing"))
        kept = await asyncio.to_thread(issue_fix.kept, goal_id, ref)
        if not parts and not (kept and not body.fresh):
            raise errors.NotNow(
                f"Muxxy found nothing missing or unclear in {ref}, so there is nothing to fix. Reload the page"
            )
        if why := await running(link):
            later = "Its kept draft is offered once the task ends" if kept else "Fix with AI once the task ends"
            raise IssueInRun(f"{why}. {later}")
        issue = await open_issue(goal, ref)
        if kept and not body.fresh:
            return {
                "ref": ref,
                "kept": True,
                "drafts": [
                    {
                        "part": given["part"],
                        "heading": completing.heading_for(given["part"], issue),
                        "doubted": bool(parts.get(given["part"])),
                        "reason": parts.get(given["part"], ""),
                        "text": given["text"],
                    }
                    for given in kept["parts"]
                    if given.get("part") in completing.HEADINGS
                ],
            }
        offered = await asyncio.to_thread(planned_parts, goal_id, issue, parts)
        drafts = dict(offered)
        if asked := {part: reason for part, reason in parts.items() if part not in offered}:
            asking = dataclasses.replace(issue, ref=ref, repo=issue.repo or link["repo"])
            try:
                more = await completing.complete(asking, asked, goal_id, events, who)
            except completing.FixError as err:
                raise completing.FixError(err.what, err.do or AGAIN) from err
            drafts.update(more)
            drafts = {part: drafts[part] for part in parts if part in drafts}
        return {
            "ref": ref,
            "kept": False,
            "drafts": [
                {
                    "part": part,
                    "heading": completing.heading_for(part, issue),
                    "doubted": bool(parts[part]),
                    "reason": parts[part],
                    "text": text,
                }
                for part, text in drafts.items()
            ],
        }

    @app.post("/v1/goals/{goal_id}/issues/fix-accept", openapi_extra=spoken.route(FIX_ACCEPT_UNSPOKEN))
    async def fix_accept(goal_id: str, body: FixAcceptIn, who: str = Depends(operator)) -> dict:
        """Write each part the operator accepted to the issue, label it as the meta-harness's and size it again."""
        ref = await issue_words.ref_of(goal_id, body.ref, body.words)
        goal, link = await asyncio.to_thread(held_link, goal_id, ref)
        if len({p.part for p in body.parts}) != len(body.parts):
            raise errors.YoursToFix("each part may be given once")
        try:
            for given in body.parts:
                completing.section_text(given.part, given.text)
        except ValueError as err:
            raise errors.YoursToFix(str(err)) from err
        if why := await running(link):
            parts = [{"part": p.part, "text": p.text} for p in body.parts]
            await asyncio.to_thread(issue_fix.keep, goal_id, ref, parts, who)
            raise IssueInRun(
                f"{why}. The draft is kept: once the task ends, Fix with AI offers it again and you can accept it"
            )
        issue = await open_issue(goal, ref)
        sections: list[tuple[str, str]] = []
        try:
            for given in body.parts:
                heading = completing.heading_for(given.part, issue)
                check_section(ref, issue.body, heading)
                sections.append((heading, completing.section_text(given.part, given.text)))
        except ValueError as err:
            raise errors.YoursToFix(str(err)) from err
        except TrackerError as err:
            raise errors.NotNow(str(err)) from err
        added = await fixer.write(goal, ref, sections, outbound.PERSON, issue_builder.signed_in(goal_id, who))
        await asyncio.to_thread(issue_fix.clear, goal_id, ref)
        sized, error = await size_again(goal, link, ref)
        if goal["status"] == "active":
            passes.once("sweep of one goal", swept(goal))
        return {"goal_id": goal_id, "ref": ref, "added": added, "sizing": sized, "sizing_error": error}
