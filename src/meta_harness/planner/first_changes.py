"""The change a stopped task needs merged first: the planner finds the issue that makes it, or files one, and the task
waits on that issue by name.

A run, a review, a fix run or the check of a run that changed nothing can say that the work needs another change first,
such as a release that reads a new format before one that writes it (run_service/workflows.py, the `needs_work` cause).
Nothing in the task can lift that. Without an issue to wait on, the Task Manager could only run the task again after any
merge at all, and each such run stopped the same way.

So after each sweep of an active goal, `look` takes each of its open issues whose task stopped that way
(failures.Read.unmerged) and works out which open issues it waits on: those its own text names now, so a person's
`Depends on:` line counts at once, and those its plan names (store.waits_of). When none is open, it asks a model once
whether an open issue makes the change: one of the goal's, or one of another open goal that the change's own words
name. That issue is the wait, or the one drafted here is filed for the goal (goal_issue.py), as a failing base's fix
is. What the task waits on is written on it (`waits_on`), as a blocked task's is, and the Task Manager waits for
exactly that issue: its close wakes both (supervisor/rules.py _waits_for_work). Once each issue it waited for closed,
the list is empty and stays so until the task stops again: the change is made, and nothing more is looked for.

Every try is a remedy in the supervisor's ledger (too_large.recorded), at most the task policy's
`remedies.first_change` for an issue (default 1, 0 turns it off). Whether one is left is decided in
supervisor/first_change.py, which the Task Manager reads too.
"""

import asyncio
import hashlib
import json
import logging
from typing import Any

from meta_harness import db, errors, passes, prompts, spend
from meta_harness.config.kinds import remedy_tries
from meta_harness.planner import goal_issue, splits, store
from meta_harness.planner.auto_split import as_approved, stopped
from meta_harness.planner.sweep import goal_tracker, is_open
from meta_harness.run_service import routing
from meta_harness.said import capped
from meta_harness.supervisor import failures, ledger
from meta_harness.supervisor.first_change import FILED_AS, REMEDY, because, change_of, due
from meta_harness.supervisor.too_large import recorded
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers import refs as tracker_refs
from meta_harness.trackers.base import Issue, TrackerError

log = logging.getLogger("meta_harness.planner")

# The holds of an issue that is not to be waited on for its change: the same work as another issue, which is the one to
# wait on, and one from a person outside the repo's team, whose words no model here reads before an operator does.
NOT_WAITED_ON = ("copy", "outsider")
# The most issues a change's words name that are read in the tracker.
NAMED_MOST = 5

SCHEMA = {
    "type": "object",
    "properties": {
        "made_by": {
            "type": "string",
            "description": "The ref of the open issue listed that makes the change, exactly as listed. Empty when none "
            "does.",
        },
        **splits.ISSUE_FIELDS,
    },
    "required": ["made_by", *splits.ISSUE_FIELDS],
    "additionalProperties": False,
}


class NotAnIssue(errors.OutsideError, RuntimeError):
    """The model named no issue that makes the change and drafted none, as for a change no code in the repo makes."""


@spend.records("split_drafted")
async def look(goal: dict, tracker: Any, events: Any, tasks: Any) -> list[str]:
    """Works out what each stopped task of the goal that needs another change first waits on, and writes it on the
    task. Returns the issues found or filed for one."""
    if goal["status"] != "active" or tasks is None:
        return []
    source = goal_tracker(tracker, goal)
    found: list[str] = []
    try:
        candidates = await asyncio.to_thread(stopped, goal["id"], tasks, ["failed", "review_unresolved"])
    except TaskApiError as err:
        _could_not(goal, "read its stopped tasks to see what they wait on", err)
        return []
    for link, task in candidates:
        if failures.of(task).unmerged:
            # One task's failure stops none after it.
            made = await passes.part(
                "looking for the change a stopped task needs first",
                lambda link=link, task=task: _look_at(goal, link, task, source, tracker, events, tasks),
            )
            found += [made] if made else []
    return found


async def _look_at(goal: dict, link: dict, task: dict, source: Any, tracker: Any, events: Any, tasks: Any) -> str:
    """Works out what one stopped task waits on, and writes it on the task (tasks/store.py set_waits_on). Returns the
    issue found or filed for it now, or ""."""
    try:
        issue = await as_approved(goal, link, source)
        if issue is None:
            return ""
        before = task.get("waits_on")
        named = [ref for ref in store.waits_of(issue.depends_on, link) if ref != link["ref"]]
        waits: list[str] | None = [ref for ref in named if await is_open(ref, source)]
        made = ""
        if not waits:
            # What it waited for closed, or is no longer named: only a close says the change is made.
            closed = before is not None and all([not await is_open(ref, source) for ref in before])
            waits = [] if closed else None
            if await asyncio.to_thread(due, goal, {**task, "waits_on": waits}):
                made = await _find_or_file(goal, link, task, issue, source, tracker, events)
                waits = [made] if made else None
        if waits != before:
            await asyncio.to_thread(tasks.set_waits_on, task["id"], waits)
        return made
    except (TrackerError, TaskApiError) as err:
        _could_not(goal, f"work out what {link['ref']} waits on", err)
        return ""


async def _find_or_file(
    goal: dict, link: dict, task: dict, issue: Issue, source: Any, tracker: Any, events: Any
) -> str:
    """The issue that makes the change the task needs first: an open one, or one filed now. Empty when the try failed.
    A try that fails counts as one, whatever failed it, so none is paid for each sweep, and the task's wait goes to a
    person when it goes stale."""
    ref = link["ref"]
    tried = await asyncio.to_thread(ledger.tries_for_issue, ref, REMEDY)
    record: dict[str, Any] = {
        "ref": ref,
        "task_id": task["id"],
        "goal_id": goal["id"],
        "situation": "waits_for_work",
        "remedy": REMEDY,
        "try": tried + 1,
        "of": remedy_tries(routing.task_policy(), REMEDY),
        "because": because(task),
        "error": None,
    }
    try:
        others = await asyncio.to_thread(_others, goal["id"], ref)
        others += await _named(goal["id"], ref, change_of(task), source)
        made, body, title = await _answer(goal, task, issue, others, events)
        filed = not made
        if filed:
            key = hashlib.sha256(change_of(task).encode()).hexdigest()[:12]
            made = await goal_issue.file(
                goal, tracker, events, task["repo"], f"{FILED_AS}{goal['id']}:{ref}:{key}", title, body, "planner"
            )
        await asyncio.to_thread(_waits_for, goal["id"], ref, made)
    except Exception as err:
        await recorded(
            events,
            {
                **record,
                "outcome": "failed",
                "did": "could not find or file the change it needs",
                "next": "it goes on once the default branch changes, and after a day a person is asked",
                "error": capped(str(err)),
            },
        )
        if not isinstance(err, (splits.SplitError, NotAnIssue, TrackerError, store.GoalError, ValueError)):
            raise
        _could_not(goal, f"find or file the change {ref} needs first", err)
        return ""
    name = splits.short(made)
    did = f"filed {name}, which makes that change" if filed else f"found that {name} makes that change"
    await recorded(
        events, {**record, "outcome": "done", "did": did, "next": f"it goes on once {name} closes", "finding": made}
    )
    return made


async def _answer(goal: dict, task: dict, issue: Any, others: list[dict], events: Any) -> tuple[str, str, str]:
    """The model's answer: the ref of one of the goal's open issues (others) that makes the change, or the body and the
    title of an issue that would."""
    given = {
        "needed_first": change_of(task),
        "issue": {"title": issue.title, "body": issue.body[:20000], "paths": issue.paths, "checks": issue.checks},
        "open_issues": [{"ref": each["ref"], "title": each.get("title") or ""} for each in others],
    }
    data, model, cost = await splits.write(
        prompts.render("first-change"),
        prompts.render("first-change-input", given=json.dumps(given, indent=1)),
        SCHEMA,
        again="Muxxy looks again while it has a try left",
    )
    made = str(data.get("made_by") or "").strip()
    events.emit(
        "split_drafted",
        {"goal_id": goal["id"], "ref": issue.ref, "parts": 0 if made else 1, "model": model, "usd_cost": cost},
        actor="planner",
        tags={"goal_id": goal["id"]},
    )
    if made in {each["ref"] for each in others}:
        return made, "", ""
    if made or not str(data.get("title") or "").strip() or not str(data.get("what") or "").strip():
        raise NotAnIssue("no open issue makes the change, and the model drafted none that would")
    ((title, what, outcome),) = await splits.plain([data])
    paths, checks = splits.named(data, "paths", issue.paths), splits.named(data, "checks", [])
    return "", splits.compose(what, outcome, paths, checks, issue.ref, origin=origin(issue.ref)), title


def origin(ref: str) -> str:
    """The line that says where a filed change came from. It is no part of a split (splits.is_part): the issue it is
    for still runs, after it."""
    return f"{splits.short(ref)} needs this change merged first."


def _others(goal_id: str, ref: str) -> list[dict]:
    """The goal's other open issues that may make the change: not one whose parts run in its place, not one held as a
    copy or an outsider's (NOT_WAITED_ON), not one the goal set aside before it had a task, and not one that waits on
    this issue itself, through any others, which would leave each waiting for the other."""
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal_id)
    waits = {link["ref"]: store.waits_of(link.get("depends_on") or [], link) for link in links}

    def on_this(other: str, seen: set[str]) -> bool:
        return other == ref or any(on_this(w, seen | {other}) for w in waits.get(other, []) if w not in seen)

    return [
        link
        for link in links
        if link["state"] == "open"
        and not splits.is_replaced(link)
        and failures.hold_of(link) not in NOT_WAITED_ON
        and not (link.get("set_aside") and not link.get("task_id"))
        and not on_this(link["ref"], set())
    ]


async def _named(goal_id: str, ref: str, change: str, source: Any) -> list[dict]:
    """The open issues of other open goals that the change's own words name, so work another goal has is waited on and
    not filed again. Another person's goal may hold one, so only that it is held is read of the goal. The issue is read
    in this goal's tracker, with its access: one it may not read is left out."""
    named = tracker_refs.named_in(change, ref)[:NAMED_MOST]
    held = await asyncio.to_thread(_held_elsewhere, goal_id, named)
    found = []
    for each in (name for name in named if name in held):
        try:
            issue = await source.read(each)
        except (TrackerError, ValueError):
            continue
        if issue.state == "open" and ref not in issue.depends_on:
            found.append({"ref": each, "title": issue.title})
    return found


def _held_elsewhere(goal_id: str, refs: list[str]) -> set[str]:
    """Which of these issues another open goal holds."""
    with db.session(autocommit=True) as conn:
        return {ref for ref, goal in store.holders(conn, refs).items() if goal != goal_id}


def _waits_for(goal_id: str, ref: str, made: str) -> None:
    with db.session(autocommit=True) as conn:
        store.add_plan_wait(conn, goal_id, ref, made)


def _could_not(goal: dict, what: str, err: Exception) -> None:
    # A tracker, the task service or the model failed: the next sweep looks again.
    log.warning("goal %s: could not %s: %s", goal["id"], what, err, extra={"problem": "outside"})
