"""The held-issue routes of the planner's API: an operator's answer to an issue the sweep held (sizing.py).

    POST /v1/goals/{id}/issues/run-anyway   {ref}: make the held issue a task whatever its size and gaps
    POST /v1/goals/{id}/issues/split-drafts {ref}: the parts a model drafts for the held issue, to edit
    POST /v1/goals/{id}/issues/split        {ref, issues: [{title, body}]}: create the smaller issues
    POST /v1/goals/{id}/issues/fix-draft, /fix-accept: draft and write what a marked issue lacks (fix_issue.py)
    POST /v1/goals/{id}/issues/undo-split   {ref}: take back a split issue's parts and run it as one (undo_split.py)

The two split routes also take an open issue whose failed task stopped larger than one run with no pull request
(auto_split.splittable), whatever Muxxy's own split tries: its task closes once its parts exist.

A split creates each issue in the held issue's repo with the goal's label, so
the goal's next sweep takes them in; a goal with no label holds them by ref
instead. Each one is a complete issue (planner/splits.py): its body has
acceptance checks and a `Paths:` line, or the split is refused naming the part
and what it lacks, and it ends with a `Split from` line and its provenance line
(run_service/provenance.py). The held issue gets a
comment naming its parts, needs nothing more from anyone, and closes when its
parts are done. The split is recorded on its link
(split_into), with its issue_split event (and issue_added for a labelless
goal) even when GitHub refuses an issue partway: what was created is the
split. So later sweeps keep that reason, and an issue split once is
not split again (409); Run anyway still makes it a task. While a split is
creating its issues (split_into is empty), Run anyway is refused (409) until
the split ends. An issue whose own split Muxxy could not finish filing is the
exception (taking_in.py): its split gives and files the parts that are missing,
and Run anyway takes back the ones it has (undo_split.py).

Registered by the planner service's create_app, which hands over what the routes share with the rest.
"""

from meta_harness import spend, spoken
from meta_harness import inbound
from meta_harness import errors
import asyncio
from typing import Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import passes
from meta_harness import access_levels, db
from meta_harness.planner import (
    actions,
    auto_split,
    copies,
    fix_issue,
    issue_words,
    link_changes,
    ready,
    sizing,
    splits,
    store,
    taking_in,
    undo_split,
)
from meta_harness.supervisor import failures
from meta_harness.planner.split_issue import close_replaced, split_issue
from meta_harness.planner.sweep import goal_tracker

MAX_SPLIT_ISSUES = 20

RUN_ANYWAY_SPOKEN = spoken.Spoken(
    "Makes the held issue a task, whatever its size and gaps. Name the issue by its number or its title.",
    ("run the held issue {words} anyway", "run anyway the issue {words}", "make the held issue {words} a task"),
    takes={"goal_id": spoken.Input.goal(), "words": spoken.Input.words()},
)
SPLIT_DRAFTS_SPOKEN = spoken.Spoken(
    "Drafts the smaller issues a held issue could split into, for you to edit. Name the issue by its number or its title.",
    ("draft a split of the issue {words}", "draft the parts of the held issue {words}", "suggest how to split {words}"),
    takes={"goal_id": spoken.Input.goal(), "words": spoken.Input.words()},
)
SPLIT_UNSPOKEN = spoken.Unspoken(
    "A split sends the text of each smaller issue, which no one says. Edit the drafts and split on the Work tab of the Goal page."
)


class HeldIn(issue_words.Named):
    pass


class SplitIssueIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=60000)


class SplitIn(issue_words.Named):
    issues: list[SplitIssueIn] = Field(min_length=1, max_length=MAX_SPLIT_ISSUES)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    tracker: Any,
    swept: Callable[[dict], Any],
    tasks: Any = None,
    sizer: sizing.Sizer | None = None,
) -> None:
    """Adds the held-issue routes. swept(goal) sweeps an active goal at once, so its answer takes effect now.
    With tasks, the Fix with AI routes too (fix_issue.py), which size a changed issue again with sizer."""
    if tasks is not None:
        fix_issue.register(app, operator, load, events, tracker, tasks, sizer, swept)
        undo_split.register(app, operator, load, events, tracker, tasks, swept)

    def open_link(goal_id: str, ref: str) -> tuple[dict, dict]:
        """The open goal and its open link for ref, for whoever is asking to change it. 404 when the goal does not
        hold it, 409 when it is closed."""
        goal = load(goal_id, access_levels.CHANGE)
        if goal["status"] in ("met", "canceled"):
            raise errors.NotNow(f"the goal is {goal['status']}: reopen it first")
        with db.session(autocommit=True) as conn:
            link = store.link(conn, ref)
        # A removed issue is the goal's no longer, whatever its row still says.
        if link is None or link["goal_id"] != goal_id or link.get("dropped"):
            raise errors.NotThere(f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
        if link["state"] != "open":
            raise errors.NotNow(
                f"{ref} is {link['state']}, and only an open issue becomes a task. Reopen it in its tracker first"
            )
        return goal, link

    def held_only(ref: str, link: dict, goal: dict | None = None) -> None:
        """409 unless the issue waits for a person's decision: held, and not for a plan. One with a task waits for one
        only when an outsider changed its words since."""
        if not link["held_reason"] or (link["task_id"] and link["held_kind"] != "reread"):
            raise errors.NotNow(
                f"{ref} is not waiting for your decision: it has a task already, or nothing keeps it from starting. Reload the page"
            )
        if failures.hold_of(link) == "after_plan":
            # No plan, no start: the plan decides on it first, and splitting it would run its parts unplanned.
            if goal and actions.lifts_itself(goal, link):
                raise errors.NotNow(f"{ref} joined after the plan was approved. Muxxy is planning it")
            raise errors.NotNow(f"{ref} joined after the plan was approved. Press Plan again to take it into the plan")

    def held(goal_id: str, ref: str) -> tuple[dict, dict]:
        """The open goal and its held link for ref. 404 when the goal does not hold it, 409 when it is not held."""
        goal, link = open_link(goal_id, ref)
        held_only(ref, link, goal)
        return goal, link

    async def still_open(ref: str) -> Any:
        """The issue as the tracker has it now. Refuse (409) one closed on the tracker since the last sweep, recording
        it closed; 502 when the tracker cannot be read. The sweep makes no task of a closed issue, so neither answer would take effect."""
        with inbound.reading(ref, "Try again"):
            issue = await tracker.read(ref)
        if issue.state != "open":

            def closed() -> None:
                changed: list[link_changes.Change] = []
                with db.session(autocommit=True) as conn:
                    store.set_link_state(conn, ref, "closed", changed)
                link_changes.record(events, changed, "planner")

            await asyncio.to_thread(closed)
            raise errors.NotNow(
                f"{ref} is closed, and only an open issue becomes a task. Reopen it in its tracker first"
            )
        return issue

    async def held_open(goal_id: str, ref: str) -> tuple[dict, dict, Any]:
        """held(), then still_open(): the goal holds ref, held, and the tracker still has it open."""
        goal, link = await asyncio.to_thread(held, goal_id, ref)
        return goal, link, await still_open(ref)

    def outgrown(goal_id: str, ref: str) -> tuple[dict, dict, str | None]:
        """For a split: the goal and its link for ref when the issue is held, or when its failed task stopped larger
        than one run with no pull request (auto_split.splittable), with that task's id. 409 for any other issue."""
        goal, link = open_link(goal_id, ref)
        if not link["task_id"] or tasks is None:
            held_only(ref, link, goal)
            return goal, link, None
        with inbound.reading(link["task_id"], "Try Split again"):
            task = tasks.get(link["task_id"])
        if not auto_split.splittable(link, task, events):
            raise errors.NotNow(
                f"{ref} already has a task. Split takes an issue only when its task ran out of turns or time "
                "without a pull request. Open the task to retry or cancel it"
            )
        return goal, link, link["task_id"]

    async def to_split(goal_id: str, ref: str) -> tuple[dict, dict, str | None, Any]:
        """outgrown(), then still_open(): the issue may be split, and the tracker still has it open."""
        goal, link, failed_task = await asyncio.to_thread(outgrown, goal_id, ref)
        return goal, link, failed_task, await still_open(ref)

    def sweep_if_active(goal: dict) -> None:
        if goal["status"] == "active":
            passes.once("sweep of one goal", swept(goal))

    @app.post("/v1/goals/{goal_id}/issues/run-anyway", openapi_extra=spoken.route(RUN_ANYWAY_SPOKEN))
    async def run_anyway(goal_id: str, body: HeldIn, who: str = Depends(operator)) -> dict:
        """Make a held issue a task at the goal's next sweep, which an active goal runs at once. One the goal's plan
        did not take in goes to its pick-up status first (ready.move_in): one that did not move stays held, and the
        error says why. The task of one that has a task takes the issue's words as they are now."""
        ref = await issue_words.ref_of(goal_id, body.ref, body.words)
        goal, link, issue = await held_open(goal_id, ref)
        read = copies.text_hash(issue.title, issue.body)
        if not any(link.get(key) for key in ready.SETTLED):
            await ready.move_in(goal_tracker(tracker, goal), ref)
        await undo_split.run_as_one(goal, link, tracker, tasks, events, who, read)
        sweep_if_active(goal)
        return {"goal_id": goal_id, "ref": ref, "run_anyway": True}

    @app.post("/v1/goals/{goal_id}/issues/split", status_code=201, openapi_extra=spoken.route(SPLIT_UNSPOKEN))
    async def split(goal_id: str, body: SplitIn, who: str = Depends(operator)) -> dict:
        """Create the smaller issues a held one splits into, each a complete issue with the goal's label. An issue
        whose failed task outgrew one run is split the same way, and its task closes once the parts exist. One whose
        parts Muxxy could not file gets the ones that are missing."""
        ref = await issue_words.ref_of(goal_id, body.ref, body.words)
        goal, link, failed_task, issue = await to_split(goal_id, ref)
        parts = [(i.title, i.body) for i in body.issues]
        if await taking_in.unfiled(goal, issue, link):
            created = await taking_in.split_on(goal, issue, link, parts, goal_tracker(tracker, goal), events, who)
        else:
            created = await split_issue(goal, link, parts, tracker, events, who, failed_task)
        if failed_task:
            await close_replaced(tasks, goal_id, ref, failed_task, created)
        sweep_if_active(goal)
        return {"goal_id": goal_id, "ref": ref, "created": created}

    @app.post("/v1/goals/{goal_id}/issues/split-drafts", openapi_extra=spoken.route(SPLIT_DRAFTS_SPOKEN))
    @spend.records("split_drafted")
    async def split_drafts(goal_id: str, body: HeldIn, who: str = Depends(operator)) -> dict:
        """The parts of a held issue as a model drafts them, each a complete issue to edit before splitting. For one
        whose parts Muxxy could not file, the ones that are missing, with no model call.
        502 when the issue cannot be read or the model cannot draft them, saying what to do."""
        ref = await issue_words.ref_of(goal_id, body.ref, body.words)
        goal, link, _, now = await to_split(goal_id, ref)
        if left := await taking_in.unfiled(goal, now, link):
            return {"ref": ref, "drafts": left}
        with inbound.reading(ref, "Try Split again"):
            issue = await goal_tracker(tracker, goal).read(ref)
            titles = list(((link.get("sizing") or {}).get("split")) or [])
            drafts, model, cost = await splits.draft(issue, titles)
        events.emit(
            "split_drafted",
            {"goal_id": goal_id, "ref": ref, "parts": len(drafts), "model": model, "usd_cost": cost},
            actor=who,
            tags={"goal_id": goal_id},
        )
        return {"ref": ref, "drafts": drafts}
