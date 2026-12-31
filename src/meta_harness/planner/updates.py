"""The planner's updates on a goal: what it tells the operator, in plain language, as the goal moves.

The planner is how an operator understands a goal: what is happening, where it is going, and how it is going.
Each time something that matters changes, it writes a short update for the top of the goal's page: where the
goal stands, what is running and what is next, what needs the operator, and whether it is on course.

An update is written from facts, never from memory: `facts` gathers what the planner's own records say of the
goal (where it stands as the banner beside the update says it, its plan, each issue and its task, what is held and
why, what it has spent), and one model call turns them into a few sentences. `digest` is those facts reduced to what
matters, so nothing is written, and nothing spent, while the goal stands still. The model is told to say only what the
facts say, and an update that says the goal is done before it is, is never posted (`written_true`).

Settings are the planning configuration's `updates`: whether they are written, the model (goal drafting's
when it names none), how many a goal may have, and the least time between two (an update that asks something of the operator does not wait: it is
replaced as soon as the goal moves). A call that fails is logged and tried again at the next pass: the page
keeps the update before it.
"""

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import httpx
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness.config import ai_models
from meta_harness import spend
from meta_harness import db, outbound, owners, said, shown
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import (
    actions,
    assignees,
    board,
    document_fix,
    document_review,
    drafting,
    filings,
    goal_moves,
    goal_standing,
    goal_types,
    issue_standing,
    left_out,
    plan_pass,
    planning,
    plans,
    ready,
    review_run,
    splits,
    stages,
    store,
    users,
)
from meta_harness.planner import membership, voice, yolo
from meta_harness.planner.actions import ACTIONS, STATE_ACTIONS, actionable  # noqa: F401 - the names an update's callers use
from meta_harness.run_service import writing
from meta_harness.supervisor import ledger
from meta_harness.supervisor import failures
from meta_harness.supervisor.rules import OPEN_STATUSES
from meta_harness.said import capped
from meta_harness import errors
from meta_harness import ai, prompts, work

log = logging.getLogger("meta_harness.planner")

# What the planning configuration's `updates` is when it leaves a setting out.
DEFAULTS = {
    "enabled": True,
    "max_response_tokens": 700,
    "max_per_goal": 60,
}
# How many of a goal's issues an update is told of, each in a line.
MAX_ISSUES = 60
COLUMNS = "goal_id, number, digest, headline, body, needs_you, next, model, usd_cost, created_at, plan_version"
SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string", "description": "Where the goal stands, in one short sentence."},
        "body": {
            "type": "string",
            "description": "What happened since the last update, what is running now, and whether the goal is on "
            "course, at the length and in the voice the instructions give.",
        },
        "needs_you": {
            "type": "array",
            "description": "What the operator must do for the goal to go on, most urgent first. Empty when nothing.",
            "items": {
                "type": "object",
                "properties": {
                    "what": {"type": "string", "description": "What to do, in one short sentence."},
                    "ref": {"type": "string", "description": "The issue's ref it is about, exactly as given, or ''."},
                    "action": {
                        "type": "string",
                        "enum": list(ACTIONS),
                        "description": "What resolves it: approve_plan (a plan waits for approval), accept_fix "
                        "(the planner drafted a fix to the plan for the operator to accept), merge (a pull "
                        "request passed review and waits to be merged), review (look at a pull request's changes), "
                        "open_task (a task waits on an answer, failed, or needs a look), raise_budget (the goal "
                        "reached its budget), open_issue (an issue is held or refused).",
                    },
                },
                "required": ["what", "ref", "action"],
                "additionalProperties": False,
            },
        },
        "next": {"type": "string", "description": "What happens next without the operator, in one sentence, or ''."},
    },
    "required": ["headline", "body", "needs_you", "next"],
    "additionalProperties": False,
}

# An update that says all of its goal's work is done. One written while the goal has open issues is not posted
# (written_true).
CLAIMS_ALL = re.compile(
    r"\ball (?:\w+ ){0,3}(?:tasks|issues|work) "
    r"(?:are |have |are now |is |is now )?(?:merged|done|complete|completed|finished|in)\b",
    re.IGNORECASE,
)
# One that says the goal itself is done. Less what a goal under way did finish, its review or its planning, and what it
# met, such as its spending limit.
CLAIMS_DONE = re.compile(
    r"\bgoal(?:\Ws done| (?:(?:is|was|has|been|now) ){0,3}"
    r"(?:done|complete|completed|finished|met(?! (?:its|the|a|an)\b)))\b"
    r"(?! (?:with )?(?:its|the) (?:\w+ ){0,2}(?:review|planning|stage)\b)",
    re.IGNORECASE,
)
# One that says the goal is about to be done, or nearly is, in one sentence that names no plan and nothing to build.
_NEARLY = r"(?:nearly|almost|all but|just about|practically|virtually|close to(?: being)?|about to be)"
CLAIMS_SOON = re.compile(
    r"\bgoal will (?:\w+ )?be (?:done|complete|completed|finished|met)\b|\b(?:finish|complete)(?:s|es)? the goal\b"
    rf"|\bgoal(?:\Ws| (?:is|was|has|been|now)(?: (?:is|was|has|been|now)){{0,2}}) {_NEARLY} "
    r"(?:done|complete|completed|finished|met)\b"
    r"(?! (?:with )?(?:its|the) (?:\w+ ){0,2}(?:review|planning|stage)\b)",
    re.IGNORECASE,
)
_LATER_WORK = re.compile(r"\b(?:plan|plans|planned|planning|build|builds|building|built)\b", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
# A sentence of what comes next that names what must happen first: "once it merges, the goal is done".
_CONDITION = re.compile(r"\b(?:once|when|after|as soon as|if|then|until)\b", re.IGNORECASE)


def from_facts(found: dict[str, Any], model: str = "", usd_cost: str = "0", request_id: str = "") -> "Written":
    """An update written from the facts alone, with no model: how many issues are left and where each stands, and for
    a goal with none left to list, where the goal stands as its banner says it. Used when the model's update twice says
    the goal is done while it is not, so the operator still reads where the goal is, and never an error about the
    model."""
    left = [i for i in found.get("issues") or [] if i.get("state") != "closed" and not i.get("replaced_by")]
    if not left:
        left = [i for i in found.get("issues") or [] if i.get("state") != "closed"]
    count = int((found.get("goal") or {}).get("open_issues") or len(left))
    headline = f"{count} issue{'s' if count != 1 else ''} still open."
    body = " ".join(f"{i.get('title') or i['ref']}: {str(i.get('where_it_stands') or '').rstrip('.')}." for i in left)
    if not count and (stands := found.get("standing")):
        headline = stands["says"]
        body = " ".join(part for part in (stands["step"], stands.get("after")) if part)
    set_out = " ".join(
        f"Left out of the plan: {each.get('title')}"
        + (f", because {str(each['why']).rstrip('.')}" if each.get("why") else "")
        + (f" (it waits on {', '.join(each['waits_on'])})" if each.get("waits_on") else "")
        + "."
        for each in found.get("left_out_of_plan") or []
    )
    body = " ".join(part for part in (body, set_out) if part)
    return Written(headline=headline, body=body or headline, model=model, usd_cost=usd_cost, request_id=request_id)


def written_true(written: "Written", found: dict[str, Any]) -> None:
    """Raises UpdateError for an update that calls its goal done while the facts say it is not. The update is then not
    posted, and the next one is written from the facts as they stand. Only a met goal is done: one with no open issue
    may still be reviewed, planned or built. A goal that ended with work set aside (aside.py) is done, and all of its
    work is not.

    A goal that works on its document has a review ahead of it whatever its fix does, so an update of one also says
    nowhere, `next` included, that the goal will soon be done or nearly is. A sentence that names its plan or its build
    may. Past its document, "when it merges, the goal will be done" may be true, and is posted.

    What comes next (`next`) is read like the rest at every stage. Past the document, one sentence of it is left out:
    the one that names what must happen first ("once it merges, the goal is done"). "The goal is done." names
    nothing, so it says the goal is done now."""
    goal = found.get("goal") or {}
    left, done = int(goal.get("open_issues") or 0), bool(goal.get("done"))
    on_document = not done and goal.get("stage") in goal_types.KEPT_STAGES
    then = (
        written.next if on_document else " ".join(s for s in _SENTENCE.split(written.next) if not _CONDITION.search(s))
    )
    says = f"{written.headline} {written.body} {then}"
    aside = any(i.get("set_aside") for i in found.get("issues") or [])
    says_done = bool(CLAIMS_DONE.search(says)) and not (done and (aside or not left))
    if left and (says_done or CLAIMS_ALL.search(says)):
        raise UpdateError(
            f"the update said the goal was done while {left} of its issues {'is' if left == 1 else 'are'} open, "
            "so it was not posted. The next update is written from the same facts"
        )
    if says_done:
        raise UpdateError(
            "the update said the goal was done, and it is not, so it was not posted. The next update is written from "
            "the same facts"
        )
    if on_document and any(CLAIMS_SOON.search(s) and not _LATER_WORK.search(s) for s in _SENTENCE.split(says)):
        raise UpdateError(
            "the update said the goal was nearly done while Muxxy still works on its document, so it was not "
            "posted. The next update is written from the same facts"
        )


class UpdateError(errors.OutsideError, RuntimeError):
    """An update could not be written. The message says why."""


class UpdateLimitReached(errors.SettingError):
    """The goal has had all the updates the configuration allows. A person raises the limit to have more, so
    Muxxy Health shows it as a setting to change, never as a fault in Muxxy."""

    fix_at = "config:planning"


@dataclass
class Written:
    headline: str
    body: str
    needs_you: list[dict[str, str]] = field(default_factory=list)
    next: str = ""
    model: str = ""
    usd_cost: str = "0"
    # The model call that cost it (ai.Answer.call).
    request_id: str = ""


# Writes an update from the facts and the update before it.
Writer = Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[Written]]


def settings() -> dict[str, Any]:
    """The planning configuration's `updates`, with what it leaves out, and `min_seconds`, Least time between two
    planner updates on a goal on the Advanced settings (config/advanced.py), read now. With no model of its own, an
    update is written by the model that drafts and names goals (config/planner.json's goal_drafting)."""
    from meta_harness.config import advanced

    config = {**DEFAULTS, **(planning.settings().get("updates") or {})}
    config["min_seconds"] = advanced.value("updates_min_seconds")
    if not config.get("model"):
        drafter = drafting.settings()
        config["model"] = f"{drafter['engine']}:{drafter['model']}"
    # The first of the job's models the payer has a key for (config/ai_models.py).
    config["model"] = ai_models.first_model("report", config["model"])
    return config


# The statuses of a goal that ended: one that closed in the last day may be written an update, for its last word.
CLOSED_STATUSES = ("met", "canceled")


def goals() -> list[dict]:
    """The goals a pass looks at: every open one that is not paused, one that only planned and waits for Build
    this plan, and each closed in the last day that has had an update, so the goal's page ends on what became of
    it."""
    with db.session(autocommit=True) as conn:
        found = store.list_goals(conn, [*store.OPEN_GOAL_STATUSES, *CLOSED_STATUSES])
        told = {goal_id for (goal_id,) in conn.execute("SELECT DISTINCT goal_id FROM planner.goal_update").fetchall()}
    day_ago = datetime.now(UTC).timestamp() - 86400
    return [
        goal
        for goal in found
        if goal["status"] in store.RUNNING_GOAL_STATUSES
        or goal_moves.stopped_after_stage(goal)
        or (goal["id"] in told and goal.get("closed_at") and _when(goal["closed_at"]).timestamp() >= day_ago)
    ]


def _when(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def stage(link: dict, task: dict | None, auto_merge: bool, standing: issue_standing.Standing | None = None) -> str:
    """Where an issue's work stands, and whether it waits on the operator, in words: a task's status alone
    does not say that a running task with a pull request is still being checked and reviewed by the
    meta-harness itself, which no one need act on. standing: what moves an issue with no task next (issue_standing.of)."""
    if link["state"] != "open":
        return "done: its issue is closed"
    if link.get("set_aside"):
        return f"set aside: {link['set_aside']}. The goal goes on without it. Nothing is needed from the operator now"
    if splits.is_replaced(link):
        return (
            f"split into {', '.join(splits.short(p) for p in link['split_into'])}, which run in its place. It closes "
            "by itself once they are done. Nothing is needed from the operator"
        )
    if task is None:
        if standing is None:
            return "not started yet. Nothing is needed from the operator"
        waits = standing.mover == issue_standing.PERSON
        return f"not started: {standing.said['text']} {'It waits on the operator' if waits else 'Nothing is needed from the operator'}"
    status = task.get("status")
    if waits := shown.waits_on_person(task):
        return f"waits on the operator: {waits}"
    if task.get("waiting_on") == shown.FOR_SANDBOX:
        return "its next run starts by itself when a task sandbox is free. Nothing is needed from the operator"
    if status == "queued":
        return "queued: it starts when its turn comes. Nothing is needed from the operator"
    if status == "taken_over":
        return "a person took over the work from the agent. Nothing is needed from the operator"
    where = shown.stage(task)
    if where == shown.RUNNING:
        return "an agent is writing the change. Nothing is needed from the operator"
    if where == shown.REVIEW and shown.of_task(task) == "merged":
        return (
            "its pull request merged, and Muxxy waits for the checks on the default branch. "
            "Nothing is needed from the operator"
        )
    if where == shown.REVIEW and status != "ready":
        return (
            "its pull request is open, and Muxxy is running its checks and its own review. "
            "Nothing is needed from the operator yet"
        )
    if status == "ready" and (hold := shown.review_hold(task)):
        if hold == failures.CHANGES_ASKED:
            return (
                "a reviewer asked for changes to its pull request on GitHub. It waits on the operator to have them made"
            )
        return (
            "its pull request waits for an approving review on GitHub before it merges. Muxxy goes on by itself once "
            "it is approved"
        )
    if status == "ready":
        if failures.of(task).unreviewed:
            return "no model could review its pull request. It waits on the operator to review and merge it"
        if auto_merge:
            return "its pull request passed review and merges itself. Nothing is needed from the operator"
        return "its pull request passed checks and review. It waits on the operator to merge it"
    if status in ("failed", "canceled"):
        return f"{status}. It waits on the operator to retry it or leave it"
    return str(status)


def facts(
    goal: dict,
    links: list[dict],
    tasks: list[dict],
    plan: dict | None,
    suggestion: dict | None = None,
    unstuck: list[dict] | None = None,
    applied: dict | None = None,
    review: dict | None = None,
    acting: str = "",
    document: dict | None = None,
    standing: dict | None = None,
    records: issue_standing.Records | None = None,
) -> dict[str, Any]:
    """What the planner's records say of the goal now, for an update to be written from. unstuck: what the
    supervisor and the planner did to unstick its work since the last update (supervisor/ledger.py). applied:
    the fix the planner applied itself to make the plan's latest version (suggestions.applied). acting: the
    plan's step Muxxy is taking itself at YOLO (yolo.acting), "" when none. document: the outcome of the goal's
    document review while it waits on its owner (`document_outcome`), None otherwise. standing: where the goal stands as
    its page's banner says it (`_standing`), None for a caller that tells no update. records: what the goal's records
    say of its planning (issue_standing.read), for where each issue with no task stands."""
    by_id = {task["id"]: task for task in tasks}
    by_ref = {link["ref"]: link for link in links}
    records = records or issue_standing.Records(by_ref)
    set_out = _left_out_by_plan(plan)
    planning_task = by_id.get(goal.get("plan_task_id") or "")
    issues = []
    for link in links[:MAX_ISSUES]:
        task = by_id.get(link.get("task_id") or "")
        issues.append(
            {
                "ref": link["ref"],
                "title": link.get("title") or link["ref"],
                "state": link["state"],
                "task": (task or {}).get("status"),
                "where_it_stands": stage(
                    link, task, bool(goal.get("auto_merge")), None if task else issue_standing.of(goal, link, records)
                ),
                "task_reason": capped((task or {}).get("status_reason") or "") or None,
                "waiting_on_operator_for": shown.waits_on_person(task or {}) or None,
                "pull_request": (task or {}).get("pr_url"),
                "held": None if splits.is_replaced(link) or link.get("set_aside") else link.get("held_reason"),
                # Why the goal goes on without it, for its report.
                "set_aside": link.get("set_aside") if link["state"] == "open" else None,
                "refused": link.get("refused_reason"),
                "waits_on": store.waits_of(link.get("depends_on") or [], link),
                "replaced_by": link.get("split_into") or None,
            }
        )
    return {
        "goal": {
            "title": goal.get("title") or "",
            "statement": (goal.get("statement") or "")[:1500],
            "status": goal["status"],
            # The stage the goal is in and the one it stops after, so an update says nothing of a plan for a goal
            # that stops before it (config/prompts/goal-update-v4.txt).
            "stage": goal_types.stage_from(goal, goal_types.kept_in(goal)),
            "stops_after": goal_types.stop_of(goal),
            # Whether the goal is done, and how many of its issues are not: an update says done only when it is.
            # Each is counted as the Board counts it (board.counts): a split issue's parts count in its place.
            "done": goal["status"] == "met",
            "open_issues": sum(
                1
                for link in links
                if link["state"] != "closed"
                and not splits.replaced_done(link, by_ref)
                and board.counts(link, by_id.get(link.get("task_id") or ""))
            ),
            "auto_merge": bool(goal.get("auto_merge")),
            "budget_usd": None if goal.get("max_usd") is None else str(goal["max_usd"]),
            "spent_usd": None if goal.get("spent_usd") is None else str(goal["spent_usd"]),
        },
        "plan": {
            "planning_task": (planning_task or {}).get("status") if goal.get("plan_task_id") else None,
            "version": (plan or {}).get("version"),
            # The planner is writing a new version itself: this one is not the operator's to fix or approve.
            "replanning": bool(plan and goal.get("plan_task_id") and plan_pass.planning(goal)),
            # The plan's step Muxxy takes itself at YOLO, in words: said as done by Muxxy, never asked of anyone.
            "muxxy_is_taking": yolo.DOING.get(acting) if acting else None,
            "approved": bool(goal.get("plan_approved_at")) and not plan_pass.planning(goal),
            # The person asked for a plan only: its tasks are written, and nothing is built until Build this plan.
            "only_planned": goal_moves.planned_only(goal),
            # In a person's words: the plan's own reasons are written for the planning model, with its ids.
            "cannot_be_approved_because": plans.said(plan, list(goal.get("repos") or [])),
            "summary": (plan or {}).get("summary") or "",
            "gaps": (plan or {}).get("gaps") or [],
            "new_tasks": len((plan or {}).get("drafts") or []),
            # A fix the planner drafted for the plan's gaps, waiting for the operator to accept it.
            "suggested_fix": {"fixes": suggestion["fixes"], "changes": suggestion["changes"]} if suggestion else None,
            # The plan's adversarial review (plan_review.current): whether a second model is reading it now, and
            # how many problems it found, the planner fixed and are still open.
            # No model id: a person reads what the review found, not which model read the plan.
            "review": {"state": review["state"], **review["counts"]} if review else None,
            # A fix the planner already applied to make this version: said as done, never asked about.
            "applied_fix": {"fixes": applied["fixes"], "changes": applied["changes"]} if applied else None,
        }
        if goal.get("planned")
        else None,
        "issues": issues,
        "issues_not_shown": max(0, len(links) - MAX_ISSUES),
        # What was done, by rule, to unstick the goal's work since the last update: told to the operator in a
        # few words, never asked of them.
        "unstuck": [
            {
                "task": next((t.get("name") or t["title"] for t in tasks if t["id"] == r.get("task_id")), None)
                or r.get("ref"),
                "why": r["because"],
                "did": r["did"],
                "outcome": r["outcome"],
                "next": r["next"],
            }
            for r in unstuck or []
        ],
        # The issues the plan's own decisions leave out, with why (left_out.of_plan). Only when there are some.
        **({"left_out_of_plan": set_out} if set_out else {}),
        # Where the document's review stands while the goal waits on it: a goal with no issues yet is not done.
        **({"document_review": document} if document else {}),
        # Where the goal stands, in the banner's words, so an update never says the goal is further on than it is.
        **({"standing": _banner(goal, standing)} if standing else {}),
    }


def _banner(goal: dict, standing: dict[str, Any]) -> dict[str, Any]:
    """The goal's standing (goal_standing.of_goal) as an update is told it: its state, the sentence and the step the
    banner shows, the action it asks its owner for, and `after`, what a goal working on its document has ahead of it
    once that is done (said.AFTER_REVIEW)."""
    told = {
        "state": standing["state"],
        "stage": standing["stage"],
        "says": said.standing_served(standing["reason"])["text"],
        "step": standing["ask"],
        "asks_for": (standing["need"] or {}).get("action"),
    }
    if goal_types.stage_of(goal) is not None:
        told["after"] = said.AFTER_REVIEW[goal_types.stop_of(goal)]
    return told


def _standing(goal: dict, tasks: list[dict]) -> dict[str, Any]:
    """The goal's standing as its owner's page shows it, whoever reads the goal now. One update serves every reader, so
    who asks never changes its digest: an admin reading another person's goal, whom it asks nothing, would otherwise
    find the update out of date, and the owner's next read would find theirs so. A goal Muxxy runs on itself has no
    owner's page, and is read whole. tasks: every task of the goal."""
    owner = "" if owners.for_sysadmin(goal) else owners.owner_of(goal)
    role = ""
    if owner:
        with db.session(autocommit=True) as conn:
            role = users.role_of(conn, owner)
    open_now = membership.current([task for task in tasks if task.get("status") in OPEN_STATUSES])
    with work.current().seen_by(owner or None, role).run():
        return goal_standing.of_goal(goal, open_now)


def document_outcome(goal: dict) -> dict[str, Any] | None:
    """The outcome of the goal's document review, for an update's facts while the goal is in Review or Improve:
    the round, how many findings block, whether they are questions for the author, whether a fix is open or
    merged, why the review did not finish, and what the owner can press. None when the review asks nothing."""
    if goal_types.stage_of(goal) not in (goal_types.REVIEW, goal_types.IMPROVE):
        return None
    of_review = (actions.REVIEW_DOCUMENT, actions.ANSWER_DOCUMENT)
    asked = next((a for a in stages.asks(goal) if a.get("action") in of_review), None)
    if asked is None:
        return None
    fix = document_fix.newest(goal["id"])
    fix_state = None
    if fix is not None and fix.state == document_fix.LANDED:
        fix_state = "merged"
    elif fix is not None and fix.state in (document_fix.FILING, document_fix.RUNNING):
        fix_state = "open"
    outcome: dict[str, Any] = {
        "round": review_run.rounds_of(document_review.rows(goal["id"])),
        "blocking": int(asked.get("blocking") or 0),
        "questions": bool(asked.get("questions")),
        "fix": fix_state,
        "why": capped(str(asked.get("why") or "")),
        "owner_can_press": [name for name in ("improve", "review", "accept") if name in (asked.get("buttons") or {})],
    }
    if question := asked.get("question"):
        outcome["question"] = capped(str(question["says"]))
        outcome["owner_can_press"].insert(0, "answer")
    if fix_state == "open":
        # Where the owner merges and what follows, so an update does not invent either. Not in the digest.
        outcome["merge_on"] = "goal page"
        outcome["after_merge"] = f"Muxxy reviews the document again. {said.AFTER_REVIEW[goal_types.stop_of(goal)]}"
        outcome["then_review_again"] = True
        outcome["stops_after"] = goal_types.stop_of(goal)
    return outcome


def _left_out_by_plan(plan: dict | None) -> list[dict[str, Any]]:
    """The issues the goal's latest plan leaves out: each with its title (the ref when it has none), its reason
    as `why`, and what it waits on when anything. Said in updates and narratives so the goal's end is not silent
    about them."""
    if not plan:
        return []
    found = []
    for each in left_out.of_plan(plan):
        entry: dict[str, Any] = {"title": each.title, "why": each.reason}
        if each.waits_on:
            entry["waits_on"] = list(each.waits_on)
        found.append(entry)
    return found


def digest(found: dict[str, Any]) -> str:
    """The facts reduced to what an update is worth writing for: the goal's status, where its plan stands, and
    for each issue whether it is open, where its task is, and whether it is held or needs the operator, and what
    was done to unstick its work since the last update. With a goal's next steps, its follow-ups and the issues
    it left, by ref. Spend, and the words of a reason, change without the goal moving, and are left out."""
    plan = found.get("plan") or {}
    key = {
        "status": found["goal"]["status"],
        "plan": [
            plan.get("planning_task"),
            plan.get("version"),
            plan.get("approved"),
            bool(plan.get("cannot_be_approved_because")),
            bool(plan.get("suggested_fix")),
        ],
        "issues": sorted(
            [
                i["ref"],
                i["state"],
                i["task"],
                bool(i["pull_request"]),
                bool(i["held"]),
                bool(i["refused"]),
                i["waiting_on_operator_for"],
            ]
            for i in found["issues"]
        ),
        # Something done to unstick the goal's work since the last update is news, said once.
        "unstuck": sorted([u["task"] or "", u["did"], u["outcome"]] for u in found.get("unstuck") or []),
    }
    if aside := sorted(i["ref"] for i in found["issues"] if i.get("set_aside")):
        # Only when there are some, so a goal with none keeps the digest it had.
        key["set_aside"] = aside
    for part in ("left_out_of_plan", "default_branch_still_fails"):
        if found.get(part):
            key[part] = sorted(each.get("title") or each["repo"] for each in found[part])
    if found.get("not_assigned"):
        # Only when there are some, so a goal with none keeps the digest it had.
        key["not_assigned"] = sorted([i["ref"], i["person"]] for i in found["not_assigned"])
    if found.get("not_moved"):
        key["not_moved"] = sorted(i["ref"] for i in found["not_moved"])
    if found.get("follow_ups"):
        # A goal's next steps (next_steps._left_for_later): a follow-up filed, or added to from another pull
        # request. Never its title or status, which a failed tracker read empties.
        key["follow_ups"] = sorted([i["ref"], sorted(i["pull_requests"])] for i in found["follow_ups"])
    if review := found.get("document_review"):
        # Only while a document review waits on its owner, so other goals keep the digest they had.
        key["document_review"] = [
            review.get("round"),
            review.get("blocking"),
            bool(review.get("questions")),
            review.get("fix"),
            bool(review.get("why")),
        ]
    if found.get("left_issues"):
        key["left_issues"] = sorted(i["ref"] for i in found["left_issues"])
    if stands := found.get("standing"):
        # Only an update's facts hold one, so a narrative and a goal's next steps keep the digest they had. The words
        # of a stage's standing say what Muxxy does now (it reviews, fixes, plans), which is news. The words of any
        # other count tasks, whose issues are above.
        key["standing"] = [stands["state"], stands["stage"], stands["asks_for"], stands["stage"] and stands["says"]]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]


async def write_update(
    found: dict[str, Any], before: dict[str, Any] | None, transport: httpx.AsyncBaseTransport | None = None
) -> Written:
    """One model call that writes the update, through the HTTP Gateway's /v1/structured."""
    config = settings()
    engine, _, model = str(config["model"]).partition(":")
    last = {k: before[k] for k in ("headline", "body", "needs_you", "next")} if before else None
    prompt = prompts.render(
        "goal-update-input",
        facts=json.dumps(found, indent=1, default=str),
        last=json.dumps(last, indent=1) if last else prompts.render("no-last-update"),
    )
    system = prompts.render(
        "goal-update-v4",
        accept_fix=prompts.one_of("accept_fix", actions.ACTIONS),
        approve_plan=prompts.one_of("approve_plan", actions.ACTIONS),
        stage=str(found["goal"]["stage"]),
        stop=str(found["goal"]["stops_after"]),
        voice=voice.instructions(planning.settings(), "update"),
    )
    try:
        answer = await ai.ask(
            work.current(),
            "report",
            f"{engine}:{model}",
            writing_rules.after(system),
            prompt,
            SCHEMA,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
        )
    except errors.MuxxyError as err:
        raise UpdateError(str(err)) from err
    result = answer.raw
    data = result.get("data")
    if result.get("finish_reason") != "complete" or not isinstance(data, dict):
        raise UpdateError(f"the model did not finish ({result.get('finish_reason')})")
    return Written(
        headline=str(data.get("headline") or "").strip(),
        body=str(data.get("body") or "").strip(),
        needs_you=[
            {
                "what": str(n.get("what") or "").strip(),
                "ref": str(n.get("ref") or "").strip(),
                "action": str(n.get("action") or "").strip(),
            }
            for n in data.get("needs_you") or []
        ],
        next=str(data.get("next") or "").strip(),
        model=str(config["model"]),
        usd_cost=answer.usd,
        request_id=answer.call.request_id,
    )


def _row(row: dict) -> dict:
    row["created_at"] = row["created_at"].isoformat()
    return row


def at_cap(goal_id: str) -> bool:
    """Whether the goal has had all the updates the configuration allows, so no more is written for it."""
    newest = latest(goal_id, limit=1)
    return bool(newest) and int(newest[0].get("number") or 0) >= int(settings()["max_per_goal"])


def latest(goal_id: str, limit: int = 20) -> list[dict]:
    """The goal's updates, newest first."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {COLUMNS} FROM planner.goal_update WHERE goal_id = %s ORDER BY number DESC LIMIT %s",
            (goal_id, limit),
        )
        return [_row(row) for row in cur.fetchall()]


def _age(created_at: str) -> float:
    """Seconds since an update was saved, by the database's clock, which dated it (db.now)."""
    with db.session(autocommit=True) as conn:
        return (db.now(conn) - datetime.fromisoformat(created_at)).total_seconds()


def _save(goal_id: str, state: str, written: Written, plan_version: int | None = None) -> dict:
    """Saves the update as the goal's next. plan_version: the plan version it was written about, so the page
    can tell an update about a plan that has since been replaced."""
    with db.session(autocommit=True) as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT id FROM planner.goal WHERE id = %s FOR UPDATE", (goal_id,))
        cur.execute("SELECT coalesce(max(number), 0) AS n FROM planner.goal_update WHERE goal_id = %s", (goal_id,))
        number = cur.fetchone()["n"] + 1
        cur.execute(
            "INSERT INTO planner.goal_update (goal_id, number, digest, headline, body, needs_you, next, model, usd_cost, "
            f"plan_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {COLUMNS}",
            (
                goal_id,
                number,
                state,
                written.headline,
                written.body,
                Jsonb(written.needs_you),
                written.next,
                written.model,
                written.usd_cost,
                plan_version,
            ),
        )
        return _row(cur.fetchone())


def plan_standing(goal: dict) -> dict | None:
    """Where a planning goal's plan stands now, for the page to hold an update against: its latest version, and
    whether a planning task is writing a new one. None for a goal that is not being planned. The goal was read
    before the plan, so the plan read decides whether that task is still writing (planning.as_read)."""
    if not plan_pass.planning(goal):
        return None
    with db.session(autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"])
    goal, _ = planning.as_read(goal, plan, None)
    return {"version": (plan or {}).get("version"), "replanning": bool(plan and goal.get("plan_task_id"))}


def _reached(text: "outbound.Checked | str") -> str:
    """The text as it reached the writing pass, with what redaction took out left out: the pass keeps it as `before`
    for a text it changed."""
    if not isinstance(text, outbound.Checked):
        return str(text)
    [outcome] = outbound.writing_outcomes([text])
    return (outcome.before if outcome is not None else "") or str(text)


def _set_aside(text: "outbound.Checked | str", reason: str) -> None:
    """Records that the writing pass's change to this text is not shown, the way the pass sets a rewrite of its own
    aside (writing._last_step), so its record counts no rewrite and no cut the page does not have."""
    if not isinstance(text, outbound.Checked):
        return
    for outcome in outbound.writing_outcomes([text]):
        if outcome is not None and outcome.before:
            outcome.text, outcome.before, outcome.kept, outcome.reason, outcome.left_out = (
                outcome.before,
                "",
                False,
                reason,
                0,
            )


def _says_done(written: Written, found: dict[str, Any]) -> bool:
    """Whether the update says its goal is done, or soon will be, while the facts say otherwise (written_true)."""
    try:
        written_true(written, found)
    except UpdateError:
        return True
    return False


async def _checked(written: Written, found: dict[str, Any]) -> dict | None:
    """Sends the update's words through the outbound pipeline before a person reads them: secrets redacted,
    and each text rewritten where the writing pass found something and its rewrite held. An update is shown
    on the goal's page and posted nowhere, and it is still model-written text for a person. Changes
    `written` in place. Returns the pass's record (writing.record, kind `update`), or None when the pass
    looked at nothing.

    The pass runs after `written_true` read the model's words, so its words are read by the same rule (`found`: the
    facts). A rewrite that makes a true update say its goal is done, such as "done with its review" cut to "done", is
    set aside: the headline, the body and what comes next are shown as they reached the pass.

    A text the writing pass leaves nothing of keeps the words the model wrote, with any credential redaction
    took out left out, as `outbound.plain` does for Muxxy's own pages: the update is still saved, so the same state is not written again at the next pass.
    Any other stage that blocks (redaction) stops the update, so a credential never reaches the page.

    Raises:
        UpdateError: A stage other than the writing pass blocked a text.
    """
    where = outbound.for_console()
    texts = [written.headline, written.body, written.next, *(str(need.get("what") or "") for need in written.needs_you)]

    async def one(text: str) -> outbound.Checked | str:
        try:
            return await outbound.prepare(text, where)
        except outbound.Blocked as err:
            if err.stage != "deslop":
                raise
            log.warning("an update's text is shown as the model wrote it: %s", err, extra={"problem": "work"})
            # The text as it reached the writing pass: a credential redaction took out stays out.
            return err.text

    try:
        checked = list(await asyncio.gather(*(one(text) for text in texts)))
    except outbound.Blocked as err:
        log.warning("an update was left out: %s", err, extra={"problem": "work"})
        raise UpdateError(f"the update was left out: {err}") from err
    read = ("headline", "body", "next")
    rewritten = replace(written, **{part: str(text) for part, text in zip(read, checked[:3], strict=True)})
    reached = replace(written, **{part: _reached(text) for part, text in zip(read, checked[:3], strict=True)})
    if _says_done(rewritten, found) and not _says_done(reached, found):
        log.warning(
            "an update's rewrite said its goal was done, so the update is shown as it was before the rewrite",
            extra={"problem": "outside"},
        )
        for text in checked[:3]:
            _set_aside(text, "the rewrite said the goal was done")
        rewritten = reached
    written.headline, written.body, written.next = rewritten.headline, rewritten.body, rewritten.next
    for need, text in zip(written.needs_you, checked[3:], strict=True):
        need["what"] = str(text)
    passed = [text for text in checked if isinstance(text, outbound.Checked)]
    return writing.record("update", outbound.writing_outcomes(passed))


async def _now(goal: dict, tasks: Any, events: Any) -> tuple:
    """The goal as its records stand now: (the goal as read beside its plan, links, plan, suggestion, its tasks,
    the update before, the facts an update is written from, and the digest of those facts).

    The goal was read before its plan, and the plan's save clears its planning task in the same commit: the
    plan read decides whether that task is still writing it (planning.as_read)."""

    def read() -> tuple[list[dict], dict | None]:
        with db.session(autocommit=True) as conn:
            return store.links(conn, goal["id"]), plans.latest(conn, goal["id"])

    from meta_harness.planner import suggestions

    links, plan = await asyncio.to_thread(read)
    goal, _ = planning.as_read(goal, plan, None)
    planning_now = plan_pass.planning(goal)
    suggestion = await asyncio.to_thread(suggestions.current, goal["id"]) if planning_now else None
    applied = await asyncio.to_thread(suggestions.applied, goal["id"]) if planning_now else None
    from meta_harness.planner import plan_review

    reviewed = await asyncio.to_thread(plan_review.current, goal["id"]) if planning_now else None
    if planning_now:
        plan = await asyncio.to_thread(plan_review.marked, goal["id"], plan, goal)
    tasks_of_goal = await asyncio.to_thread(tasks.list, None, goal["id"], None)
    earlier = await asyncio.to_thread(latest, goal["id"], 1)
    before = earlier[0] if earlier else None
    since = before["created_at"] if before else ""
    remedies = await asyncio.to_thread(ledger.read, None, goal["id"], 20)
    done = [r for r in remedies if r["created_at"] > since][:10]
    acting = await asyncio.to_thread(yolo.acting, goal) if planning_now else ""
    outcome, standing = await asyncio.gather(
        asyncio.to_thread(document_outcome, goal), asyncio.to_thread(_standing, goal, tasks_of_goal)
    )
    links = await asyncio.to_thread(issue_standing.with_tries, goal, links)
    records = await asyncio.to_thread(issue_standing.read, goal, links)
    found = facts(
        goal, links, tasks_of_goal, plan, suggestion, done, applied, reviewed, acting, outcome, standing, records
    )
    # The issues the tracker would not assign to the person the goal names (assignees.py).
    if unassigned := await asyncio.to_thread(assignees.not_assigned, events, goal["id"], links):
        found["not_assigned"] = unassigned
    # The goal's issues Muxxy created that are on the retry list for the move to their pick-up status (filings.py).
    if unmoved := await asyncio.to_thread(filings.unmoved_of, events, links):
        found["not_moved"] = unmoved
    from meta_harness.planner import base_fix, sound

    def ended_without() -> tuple[list[dict], list[dict]]:
        with db.session(autocommit=True) as conn:
            return sound.left_out(conn, goal["id"]), base_fix.not_repaired(goal)

    left_out_parts, broken = await asyncio.to_thread(ended_without)
    if left_out_parts:
        # What a YOLO goal left out of its plan (sound.py), beside what the plan itself leaves out (facts).
        seen = {each["title"] for each in found.get("left_out_of_plan") or []}
        found["left_out_of_plan"] = [
            *(found.get("left_out_of_plan") or []),
            *({"title": each["title"], "why": each["why"]} for each in left_out_parts if each["title"] not in seen),
        ]
    if broken:
        # The default branches whose repair did not work (base_fix.py).
        found["default_branch_still_fails"] = [{"repo": row["repo"], "why": row["why"]} for row in broken]
    state = digest(found)
    return goal, links, plan, suggestion, tasks_of_goal, before, found, state


async def stale(goal: dict, tasks: Any, events: Any) -> bool:
    """Whether the goal has moved since its latest update was written: that update then describes a goal that
    is gone, and a page must not show its words as how things stand. False for a goal with no update yet."""
    *_, before, _found, state = await _now(goal, tasks, events)
    return bool(before) and before["digest"] != state


@spend.records("goal_update_written")
async def write(goal: dict, tasks: Any, events: Any, writer: Writer | None = None, asked: bool = False) -> dict | None:
    """Writes the goal's next update when its state has changed since the last one. Returns the update saved,
    or None when there was nothing new to say, updates are off, the goal has had its share of them, or the
    last one is too recent. asked: an operator asked for one now, so it is written even with nothing changed
    and however recent the last; the goal's share still holds.

    Raises:
        UpdateError: The model call failed. The page keeps the update before it.
    """
    config = settings()
    if not config["enabled"]:
        return None

    goal, links, plan, suggestion, tasks_of_goal, before, found, state = await _now(goal, tasks, events)
    if before and not asked:
        if before["digest"] == state:
            return None
        age = await asyncio.to_thread(_age, before["created_at"])
        # An update that asks something of the operator is replaced as soon as the goal moves: what it asks
        # may be done, and a page that still asks for it is wrong.
        if age < float(config["min_seconds"]) and not before["needs_you"]:
            return None
    if before and before["number"] >= int(config["max_per_goal"]):
        if asked:
            raise UpdateLimitReached(
                f"this goal has had its {config['max_per_goal']} updates.",
                "Raise Most updates a goal may have, under Configuration, Planning, to have more written",
            )
        return None
    written = await (writer or write_update)(found, before)
    try:
        written_true(written, found)
    except UpdateError as err:
        # One more try, told what was wrong. A second update that says the same is not posted.
        log.warning("goal %s: %s", goal["id"], err, extra={"problem": "outside"})
        corrected = {
            **found,
            "correction": "Your last draft said the goal was done, or nearly done. It is not: say where it stands, "
            "from standing, and what is left.",
        }
        written = await (writer or write_update)(corrected, before)
        try:
            written_true(written, found)
        except UpdateError as again:
            # Twice wrong: the update is written from the facts alone, so the page still says where the goal is.
            log.warning(
                "goal %s: %s. The update is written from the facts instead",
                goal["id"],
                again,
                extra={"problem": "outside"},
            )
            written = from_facts(found, written.model, written.usd_cost, written.request_id)
    if not written.headline or not written.body:
        raise UpdateError("the model wrote an empty update")
    from meta_harness.planner import needs

    # An issue the goal no longer holds asks nobody (membership.py): a need the model wrote about one is dropped.
    left = {row["ref"] for row in await asyncio.to_thread(membership.removed, goal["id"])}
    wrote = [need for need in written.needs_you if (need.get("ref") or "") not in left]
    # Through the same filter as the one list (needs.py): at YOLO, no need is kept for a step Muxxy takes itself.
    written.needs_you = needs.without_steps_muxxy_takes(
        goal, actionable(wrote, goal, links, tasks_of_goal, suggestion, plan)
    )
    written.needs_you += assignees.needs(found.get("not_assigned"), written.needs_you)
    written.needs_you += ready.needs(found.get("not_moved"), written.needs_you)
    passed = await _checked(written, found)
    saved = await asyncio.to_thread(_save, goal["id"], state, written, (plan or {}).get("version"))
    payload = {
        "goal_id": goal["id"],
        "number": saved["number"],
        "model": written.model,
        "usd_cost": written.usd_cost,
        "request_id": written.request_id,
    }
    # Only a pass that did something is recorded: a clean update's event stays as it was.
    if writing.worth_recording(passed):
        payload["writing"] = passed
    events.emit(
        "goal_update_written",
        payload,
        actor="planner",
        tags={"goal_id": goal["id"]},
    )
    return saved
