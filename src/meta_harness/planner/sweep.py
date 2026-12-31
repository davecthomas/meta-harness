"""The goal loop's intake: turn a goal's labeled issues into tasks, and release tasks whose dependencies closed.

For each active goal, a sweep lists the open issues with the goal's label in
each of its repos. An issue the planner has not seen becomes a task through
the Task API, with `external_ref` `github:<owner>/<repo>#<number>`, the
issue's text, its `## Acceptance checks` (else the repo registry's default
checks), and the open issues it depends on. The task service starts a task
with open dependencies in `blocked`. A sweep also records issues that closed,
and moves a blocked task to `queued` once every issue it depends on is
closed. An issue already in another goal stays there.

Each sweep also gives every task of the goal that is stopped or blocked its
issue's text as it is now (refresh.py), from the issues it has read already.
That starts no stopped task.

An issue no plan of the goal decided on is made ready by the issue builder
first, once it is in its pick-up status (taking_in.py): what it lacks is
written into it, it is sized, and one too large for one run is split into
parts, which the goal takes in. Then it waits for a plan, as below, and so
does one the builder could not complete or size: its planning run fills in
what it lacks. An issue a plan decided on is sized
with the builder's sizing step, once, when the sweep first sees it: one cheap
model call, recorded as `issue_sized`. It runs with what it lacks on its card:
one with no acceptance checks, its own or the repo's defaults, runs with none,
and its run asks the agent to run the repo's tests. With sizing off, an issue
with no checks is refused, as before sizing, and looked at again on every
sweep, so adding the checks is all it takes. One whose sizing fails runs
unsized: its plan already judged what one task can do. A held issue edited
since its sizing is sized again, unless it was split: a split issue stays
held, saying what it was split into, until it is closed or run anyway. The
size is stored on the task as its complexity, and the task's spend limit is
its issue's own `Spend limit:` line, else the task policy's limit for its
size.

Each sweep refreshes
the title and labels it keeps of every issue it holds that has a task, open
or closed, so costs by label follow a relabel.

An issue closed by someone else's pull request, or by hand, has no work
left: a sweep cancels its task when the task has not opened a pull request
of its own (queued, blocked, or running with none), so the goal never pays
to redo finished work and the task frees its repo area.

A sweep also watches the pull request of each of the goal's tasks that ended
`ready` or `review_unresolved`, which no RunTask workflow watches any more. It
reads the pull request and its head commit's checks from GitHub, records each
change as an event (`pull_request_checks` once a new head commit's checks
settle, and again when a re-run there ends another way, `pull_request_merged`,
`pull_request_closed`) with the event id the
workflow uses for the same fact, so the fact is recorded once whoever sees it,
and reports a merge to the task service as `closed` and a close without
merging as `canceled`. It reads too the pull request of each of the goal's
`canceled` tasks that left one open, which nothing else watches: an operator
can cancel a task and merge or close its pull request by hand later. Its end
is recorded the same way, once for each pull request, and the task stays
canceled, so costs by outcome see it (cost_facts.py). A task reopened or
started over has a second pull request, whose end is its own.

A goal no sweep covers whose tasks still run, one that reviews its
document, gets the same watch of its pull requests and the same progress
notes to its trackers at each of its turns (watch_goal).

Last, a sweep checks whether the goal is met: it has held at least one issue,
every issue it holds is closed, its label has no open issue it could take in,
and none of its tasks is queued, blocked, running or waiting on an operator.
A met goal moves to `met` and the planner emits `goal_met`. Only an `active`
goal is checked, so a paused goal, and one saved without starting, is left
alone.

A goal with a label watch (watch.py) is swept without reading its label: it
takes in the issues the watch added to it, as issues added by ref are taken
in. It is never met while it watches. Once it stops watching it is met when
its work ends, with no look at its label.

A goal with a budget then has its spend looked at (budget_api.check): the
spend is saved on the goal, `goal_budget_reached` is recorded the first time
it reaches the budget (each month, for a goal that watches a label), and a
`block` goal moves to `budget_exhausted` at its blocking line. A
`budget_exhausted` goal is swept like an active one, so its pull requests are
still watched and it returns to `active` once its line is above what it has
spent.

The planner runs a sweep on every active goal every MH_PLANNER_SWEEP_SECONDS,
and right after a goal first starts: when it is created, or on its first
resume when it was saved without starting. Webhooks make it immediate later.

A watching goal's sweep reads from the tracker only the issues that are open or whose task has not ended. Its
follow-up refreshes the closed issues whose task ended, and does no more. A watching goal that is paused,
stalled or canceled has no sweep, so it gets the full follow-up below.

A goal no sweep covers any more, met, canceled, paused or stalled, is
followed up every FOLLOW_UP_SECONDS instead (follow_up_goal): the title and
labels of each issue it holds that has a task are refreshed, and its canceled
tasks' pull requests watched for their end, so costs by label and by outcome
stay true after the goal ends. It also records each issue the goal holds as
open that has closed (refresh_states), which the planner does too when the
goal's page is read, so the goal's record of its issues does not stop at its
last sweep. A met or canceled goal also files the follow-ups of its merged
pull requests until each is filed (follow_ups.py): the tracker may not have
taken them at its last sweep, and a canceled task's pull request may merge
after the goal ended. It tries at each look for FOLLOW_UPS_EACH_LOOK (7 days)
after the goal ended, then once a day (LATE_FOLLOW_UPS_SECONDS). It takes in
nothing and changes no task. The canceled tasks of no goal, which no goal's
sweep lists, have their pull requests watched as often (follow_up_goalless).
"""

import asyncio
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from collections.abc import Callable
from typing import Any

from meta_harness import acting, db, errors, goal_repos, outbound, remote
from meta_harness.config import store as config_store
from meta_harness.events.client import stable_event_id
from meta_harness.trackers import jira
from meta_harness.trackers.base import TODO, TrackerError, read_each
from meta_harness.health import dispatch as health_dispatch, store as health_store
from meta_harness.planner import (
    person_steps,
    aside,
    budget_api,
    copies,
    cost_facts,
    covered,
    document_fix,
    epics,
    filings,
    goal_moves,
    goal_types,
    intake,
    issue_repo,
    later_work,
    link_changes,
    membership,
    muxxy_devs,
    issue_task,
    own_edits,
    plan_holds,
    pull_request_goal,
    sizing,
    ready,
    splits,
    store,
    tracker_progress,
    tracker_replies,
    watch,
)
from meta_harness.planner.tracker import Issue, Tracker
from meta_harness import code_hosts
from meta_harness.code_hosts import CodeHostError, PullRequest
from meta_harness.run_service import base_activities, base_failures
from meta_harness.run_service.events import CHECKS_VERSION, checks_id, checks_payload, recover_creation
from meta_harness.scheduler.admission import AT_PULL_REQUEST
from meta_harness.stop_steps import stops
from meta_harness.stop_steps.checked import Seen
from meta_harness.supervisor import failures, pulls
from meta_harness.supervisor.goals import GoalEnd
from meta_harness.tasks import kinds
from meta_harness.tasks.client import StartRefused, TaskApiError, TaskClient
from meta_harness import shown, work
from meta_harness.events.client import Events

# The goals no sweep covers, which a follow-up looks at instead, and how often.
# A watching goal in one of these has a timed sweep, which leaves out its ended closed issues.
SWEPT_WATCHING_STATUSES = ("active", "budget_exhausted")
FOLLOWED_UP_STATUSES = ["met", "canceled", "paused", "stalled"]
FOLLOW_UP_SECONDS = 3600.0

log = logging.getLogger("meta_harness.planner")

# The issues one sweep has read, by ref, with why for each that could not be read.
Read = dict[str, Issue | Exception]


@dataclass
class SweepResult:
    goal_id: str
    joined: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    # Issues held instead of made tasks, each saying why (failures.HOLDS).
    held: list[str] = field(default_factory=list)
    # Issues left where they are, in another status than their project asks for (ready.py).
    waiting: list[str] = field(default_factory=list)
    # Issues the planner split itself: as the goal took them in (taking_in.py), or after their task failed for being
    # too large for one run (auto_split.py).
    split: list[str] = field(default_factory=list)
    # Issues the goal's approved plan does not cover: each is planned before it runs (no-plan-no-start.md).
    unplanned: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    unblocked: list[str] = field(default_factory=list)
    # Task ids canceled because their issue was closed with their work not yet published.
    stale: list[str] = field(default_factory=list)
    # Task ids whose pull request the sweep found merged, or closed without merging.
    merged: list[str] = field(default_factory=list)
    canceled: list[str] = field(default_factory=list)
    # Task ids, canceled with their pull request open, whose pull request the sweep found merged or closed.
    ended: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # The goal's tasks have ended and its plan names later work: that is planned now, and the goal is not met
    # (later_work.py).
    later_due: bool = False
    # Refs whose tracker was told how their task is going (tracker_progress.py).
    told: list[str] = field(default_factory=list)
    # Refs whose tracker was given, in a comment, the reason the issue was not started (tracker_replies.py).
    replied: list[str] = field(default_factory=list)
    # Task ids of open issues whose task was canceled, sent back to the queue.
    retaken: list[str] = field(default_factory=list)
    # Refs of the issues filed for merged pull requests' follow-up findings (follow_ups.py).
    follow_ups: list[str] = field(default_factory=list)
    # Task ids ended because the parts their issue was split into did its work (covered.py).
    covered: list[str] = field(default_factory=list)
    met: bool = False


async def sweep_goal(
    goal: dict,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    host: code_hosts.CodeHost | None = None,
    sizer: sizing.Sizer | None = None,
) -> SweepResult:
    """One sweep of a goal, as the module says. sizer sizes each issue before it becomes a task; None: none is
    sized, and every issue runs as it did before sizing."""
    work.current().acting(await asyncio.to_thread(acting.of, goal)).begin()
    # The goal's tracker, for its repos and what it told the tracker (its Jira project): every call below is its.
    tracker = goal_tracker(tracker, goal)
    result = SweepResult(goal["id"])
    if goal_types.adopts(goal):
        # A pull request goal holds no issue and takes nothing in by a label: its one task is made from the goal, and
        # its pull request's end closes or cancels that task, as any task's does.
        await _make_pull_request_task(goal, tasks, result)
        await _watch_pull_requests(goal, tasks, events, host or code_hosts.of(), result)
        if not result.errors:
            await _complete_pull_request_goal(goal, tasks, events, result, host)
        await _check_budget(goal, tasks, events, result)
        return result
    # First, so an issue whose wait on a held one is over is taken in below and planned with the others. A close
    # this sweep records later frees its waiters at the next one: a hold lifted after the issues were taken in
    # would leave an issue that nothing holds and nothing plans until then.
    await asyncio.to_thread(plan_holds.release_ended, goal["id"], events)
    seen: set[str] = set()
    # What this sweep read, so a task takes its text from here and an issue that several wait for is asked for once.
    read: Read = {}
    for repo in goal["repos"]:
        try:
            # A goal with no label lists none by label: listing with no label would list every open issue in
            # the repo. It takes the issues an operator added by ref, and those assigned to the meta-harness
            # in the tracker when the goal asked for them.
            # A goal with a watch lists none by label either: the watch adds its label's issues to it.
            by_label = goal["label"] and not goal_types.takes_in(goal)
            issues = await tracker.list_open(repo, goal["label"]) if by_label else []
            issues = await epics.without([*issues, *await tracker.list_assigned(repo)])
        except TrackerError as err:
            result.errors.append(f"{repo}: {err}")
            continue
        read.update({issue.ref: issue for issue in issues})
        for issue in issues:
            if issue.ref in seen:
                continue
            seen.add(issue.ref)
            await _take_in(goal, issue, tracker, tasks, events, result, read, sizer)
    await _take_in_added(goal, seen, tracker, tasks, events, result, read, sizer)
    await _watch_pull_requests(goal, tasks, events, host or code_hosts.of(), result)
    await _watch_canceled_pull_requests(goal, tasks, events, host or code_hosts.of(), result)
    await _record_closed(goal, seen, tracker, events, result, tasks, read)
    await _cancel_for_closed_issues(goal, tasks, result)
    await _refresh(goal, read, tracker, tasks, events, result)
    # Before the replies: an issue held for a person is told the step there.
    await _hold_for_people(goal, tracker, tasks, events, result)
    result.replied = await tracker_replies.write(goal, tracker, result.errors)
    # Before the goal is looked at for being met: for a tracker that is told, done is what closes an issue.
    # With the events, a started task's issue with no assignee is assigned too.
    result.told = await tracker_progress.write(goal, goal_tracker(tracker, goal), tasks, result.errors, events)
    # A split issue's own failed task ends when its parts did its work, and the issue is its parts' again.
    result.covered = await covered.end_covered(await asyncio.to_thread(_links, goal["id"]), tasks, result.errors)
    # A split issue whose parts are all done is closed, with a comment: it needs nothing from anyone.
    replaced = await splits.close_done(tracker, await asyncio.to_thread(_links, goal["id"]), goal, events)
    if result.told or replaced:
        # Telling a tracker done is what closed those issues, so their closing is recorded now, not a sweep
        # later: a goal whose last task just merged is met in this sweep.
        await _record_closed(goal, seen - set(result.told) - set(replaced), tracker, events, result, tasks)
    await _note_set_aside(goal, tasks, events, result)
    # A goal with an issue its plan has not decided on yet is not met: the plan decides on it first.
    if not result.errors and not result.unplanned:
        await _complete_if_met(goal, tracker, tasks, events, result)
    await _check_budget(goal, tasks, events, result)
    return result


async def _check_budget(goal: dict, tasks: TaskClient, events: Events, result: SweepResult) -> None:
    """The goal's spend against its budget, at the end of each sweep (budget_api.check)."""
    try:
        await budget_api.check(goal, tasks, events)
    except Exception as err:  # noqa: BLE001 - an unreadable spend is this sweep's error; the next one looks again
        result.errors.append(f"{goal['id']}: could not check the budget: {err}")


async def _make_pull_request_task(goal: dict, tasks: TaskClient, result: SweepResult) -> None:
    """Makes a pull request goal's one task, once, while the goal is under way (pull_request_goal.task_fields). A
    task it already has, in any status, is never made again: a canceled one, whose pull request closed unmerged, is
    for its owner to retry, and a sweep would only end it canceled again."""
    if goal.get("status") not in ("active", "budget_exhausted"):
        return
    try:
        found = await asyncio.to_thread(tasks.list, None, goal["id"], None)
        if pull_request_goal.its_task(goal, found) is not None:
            return
        await new_task(
            tasks,
            goal,
            pull_request_goal.task_ref(goal["id"]),
            kind=pull_request_goal.task_kind(goal),
            **pull_request_goal.task_fields(goal),
        )
    except (TaskApiError, Unplanned) as err:
        result.errors.append(f"{goal['id']}: the task for its pull request could not be made: {err}")


# What telling a goal's trackers may fail with besides a tracker's refusal, which tracker_progress.write keeps: the Task
# API's failure, a system that did not answer and a comment the outbound pipeline stops. The next watch tries again.
_NOT_TOLD = (TaskApiError, remote.Unreachable, outbound.Blocked)


async def watch_goal(
    goal: dict, tracker: Tracker, tasks: TaskClient, events: Events, host: code_hosts.CodeHost | None = None
) -> SweepResult:
    """What a sweep does to keep a goal's tasks current, for a goal no sweep covers whose tasks still run: the planner
    calls it at each turn of a goal that reviews its document (service.review_turn), whose fix runs as an active goal's
    task. Each open pull request no workflow watches is read: its head commit's checks are recorded once they settle,
    and its end is recorded and closes or cancels its task (`_watch_pull_requests`). Then the goal's trackers are told
    what changed for each of its issues (tracker_progress.write), each change once. The caller holds the goal's lock,
    as a sweep does, so a tracker never gets one comment twice. Returns what it could not do, in `errors`: the next
    watch tries again."""
    result = SweepResult(goal["id"])
    await _watch_pull_requests(goal, tasks, events, host or code_hosts.of(), result)
    try:
        result.told = await tracker_progress.write(goal, goal_tracker(tracker, goal), tasks, result.errors, events)
    except _NOT_TOLD as err:
        result.errors.append(f"{goal['id']}: could not tell its tracker how its tasks stand: {err}")
    return result


# An ended goal files its follow-ups until each is filed, however long its tracker fails to take them. Each try pays for the
# writing pass again, so a goal tries at every hourly look for a week after it ended, and then once a day.
FOLLOW_UPS_EACH_LOOK = timedelta(days=7)
LATE_FOLLOW_UPS_SECONDS = 86400.0
# A goal that ended before this day files none. Muxxy began filing an ended goal's follow-ups on Dec 16, 2026, for the
# goals of the week before: those of every older goal would come weeks late, all at once, as stale issues.
FOLLOW_UPS_FROM = datetime(2026, 12, 9, tzinfo=UTC)


def _files_follow_ups(goal: dict, late: bool) -> bool:
    """Whether this look files the goal's follow-ups: it ended, met or canceled, on or after FOLLOW_UPS_FROM, and
    within FOLLOW_UPS_EACH_LOOK or this is the day's look for the others (late). One with no end time does not."""
    closed_at = goal.get("closed_at")
    if goal["status"] not in goal_moves.ENDED or not closed_at:
        return False
    ended = datetime.fromisoformat(str(closed_at))
    return ended >= FOLLOW_UPS_FROM and (late or datetime.now(UTC) - ended <= FOLLOW_UPS_EACH_LOOK)


async def follow_up_goal(
    goal: dict,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    host: code_hosts.CodeHost | None = None,
    late: bool = False,
) -> SweepResult:
    """For a goal no sweep covers any more: refresh the title and labels of each issue it holds that has a
    task, record each open one that has closed, and record the end of each pull request its canceled tasks
    left open. A tracker that is told how tasks go is told what changed. An ended goal files the follow-ups of
    its merged pull requests that are not filed yet (_files_follow_ups). late: this is the day's look that files
    those of the goals that ended longer ago too. Nothing is taken in, and no task or goal changes status."""
    work.current().acting(await asyncio.to_thread(acting.of, goal)).begin()
    # Every connected tracker: a finding raised again goes on the open follow-up that holds it, in any tracker.
    connected = tracker
    tracker = goal_tracker(tracker, goal)
    result = SweepResult(goal["id"])
    if watch.watching(goal) and goal["status"] in SWEPT_WATCHING_STATUSES:
        # Its sweep reads the issues that are open or whose task has not ended: this reads the rest.
        await _follow_up_ended(goal, tracker, tasks, result)
        return result
    for link in await asyncio.to_thread(_links, goal["id"]):
        if not link["task_id"]:
            continue
        try:
            issue = await tracker.read(link["ref"])
        except (TrackerError, ValueError) as err:
            # One that cannot be read keeps the labels it had.
            result.errors.append(f"{link['ref']}: {err}")
            continue
        await _refresh_link(link, issue)
    # A task that ended after its goal did (a merge, a cancel) is still told to its issue's tracker.
    result.told = await tracker_progress.write(goal, goal_tracker(tracker, goal), tasks, result.errors)
    # A met goal is not swept, so a split issue whose close was refused is retried here; refresh_states
    # records the close once the tracker shows it.
    await splits.close_done(tracker, await asyncio.to_thread(_links, goal["id"]), goal, events)
    result.errors.extend(await refresh_states(goal, tracker, events, result))
    await _watch_canceled_pull_requests(goal, tasks, events, host or code_hosts.of(), result)
    await epics.close(goal, tracker, result.errors)
    if _files_follow_ups(goal, late):
        # An ended goal is never swept again. So this look files the follow-ups its last sweep could not, and those
        # of a pull request merged after the goal ended. A paused goal's sweep files them once it resumes.
        from meta_harness.planner import follow_ups  # not at module level: it reads goal_tracker from here

        result.follow_ups = await follow_ups.file(goal, connected, events, result.errors)
    return result


async def refresh_states(goal: dict, tracker: Tracker, events: Events, result: SweepResult | None = None) -> list[str]:
    """Record each issue the goal holds as open that has closed on the tracker, as a sweep would, for a goal
    no sweep covers: without it the goal's record keeps the state its last sweep saw, and its page shows a
    closed issue as open. Returns what could not be read; those keep the state they had.

    A goal's page waits for this, so the issues are read together (read_each): read one at a time, the page
    waited for each read in turn."""
    tracker = goal_tracker(tracker, goal)
    errors: list[str] = []
    held = [link for link in await asyncio.to_thread(_links, goal["id"]) if link["state"] == "open"]
    read = await read_each(tracker.read, [link["ref"] for link in held])
    for link in held:
        issue = read[link["ref"]]
        if isinstance(issue, str):
            errors.append(f"{link['ref']}: {issue}")
            continue
        if issue.state != "closed":
            continue
        if await _closed(link, events) and result is not None:
            result.closed.append(link["ref"])
    return errors


async def _closed(link: dict, events: Events) -> bool:
    """Records that an issue the goal held as open has closed: its link's state, and an `issue_closed` event.
    Returns False, recording nothing, when another pass recorded the close first. The event's id holds when
    the link closed, so a close after the issue was opened again is a new event and not a copy of the first."""
    closed_at = await asyncio.to_thread(_close_link, link["ref"])
    if not closed_at:
        return False
    events.emit(
        "issue_closed",
        {"ref": link["ref"]},
        task_id=link["task_id"],
        actor="planner",
        event_id=stable_event_id("issue_closed", link["ref"], since=closed_at),
    )
    return True


# Why a task ended when a person closed its pull request: a task with this reason is not taken up again. One
# definition, with how a merge ends a task (supervisor/pulls.py end_of).
PULL_REQUEST_CLOSED_REASON = pulls.CLOSED_REASON
# What holds an issue whose words an outsider changed since they were read (failures.HOLDS).
REREAD = "reread"
# What a task's page says when its goal's Cancel ended it. Code asks the task's `goal_ended`, never these words.
GOAL_CANCELED_REASON = "its goal was canceled"
# A task that ended with its pull request possibly still open: its end is recorded when a person merges or
# closes it. A task parked with one (admission.AT_PULL_REQUEST) is watched by an active goal's sweep, and by the
# follow-up of a goal no sweep covers.
ENDED_WITH_PULL_REQUEST = ["canceled", "failed"]


async def cancel_goal_tasks(
    goal: dict,
    tasks: TaskClient,
    who: str,
    reason: str = GOAL_CANCELED_REASON,
    fates: Callable[[dict], str | None] = goal_moves.on_cancel,
    ended: GoalEnd = "canceled",
) -> dict[str, list[str]]:
    """End a canceled goal's work by the rule its cancel dialog counts (goal_moves.on_cancel): cancel each task
    that has not started, and ask each running one to stop, as a task cancel does, whether it has a pull request
    or not. A task that holds a pull request and does not run is left as it is: the pull request stays open on
    the code host. Returns the task ids by what was done: canceled, stopping, left (a pull request open), and
    errors for those the task service refused. reason: why each task says it ended. ended: how
    its goal ended, which each task keeps. fates: another rule for what
    happens to each, such as a sysadmin's cancel of the goal's tasks (goal_moves.on_stop)."""
    done: dict[str, list[str]] = {"canceled": [], "stopping": [], "left": [], "errors": []}
    try:
        # Read whatever their status, and picked from after: a task that changed status between two pages of
        # a list by status would move the rest, and one could be missed.
        every = await asyncio.to_thread(tasks.list, None, goal["id"], None)
    except TaskApiError as err:
        done["errors"].append(f"{goal['id']}: {err}")
        return done
    for task in every:
        fate = fates(task)
        if fate is None:
            continue
        if fate == "left":
            done["left"].append(task["id"])
            continue
        if task.get("cancel_requested"):
            done["stopping"].append(task["id"])
            continue
        try:
            answer = await asyncio.to_thread(tasks.cancel, task["id"], reason, who, ended)
        except TaskApiError as err:
            done["errors"].append(f"{task['id']}: {err}")
            continue
        done["canceled" if answer["status"] == "canceled" else "stopping"].append(task["id"])
    return done


def issues_done(links: list[dict], goal: dict | None = None) -> bool:
    """Whether a goal's issues are all closed, a split one counting as closed once its parts are, whatever its
    tracker could do with it. One the goal goes on without is not counted: for its status (ready.set_aside),
    or set aside (aside.py). A goal that never held an issue it works on waits for its first one, and one that
    got nothing done is not done, whatever it set aside."""
    by_ref = {link["ref"]: link for link in links}
    without = _without(goal or {})
    counted = [link for link in links if not without(link)]
    return any(link["state"] == "closed" for link in counted) and all(
        link["state"] == "closed" or splits.settled(link, by_ref, without) for link in counted
    )


def _without(goal: dict) -> Callable[[dict], bool]:
    """Whether the goal goes on without an issue: for its status (ready.set_aside), or set aside (aside.py)."""
    return lambda link: ready.set_aside(link, goal) or bool(link.get("set_aside"))


async def _note_set_aside(goal: dict, tasks: TaskClient, events: Events, result: SweepResult) -> None:
    """Keep what the goal goes on without, as its tasks and its holds stand now (aside.py). The tasks are read only
    when something may be set aside, or taken back."""
    links = await asyncio.to_thread(_links, goal["id"])
    if goal["status"] != "active" or not aside.may_note(goal, links):
        return
    try:
        found = await asyncio.to_thread(tasks.list, None, goal["id"], None)
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return
    await asyncio.to_thread(aside.note, goal, links, found, events)


async def _complete_if_met(goal: dict, tracker: Tracker, tasks: TaskClient, events: Events, result: SweepResult):
    """Move an active goal to met once every issue it holds is closed and none of its tasks has work left. A
    goal that watches its label is never met while it watches. One that stopped watching before any issue came
    holds none, and is met once none of its tasks has work left: no issue will ever come to it. A goal whose
    plan names later work is not met either: the result says that work is due (later_work.py)."""
    if watch.watching(goal):
        return
    if goal_types.adopts(goal):
        await _complete_pull_request_goal(goal, tasks, events, result)
        return
    links = await asyncio.to_thread(_links, goal["id"])
    stopped_empty = goal_types.takes_in(goal) and not links
    if goal["status"] != "active" or not (stopped_empty or issues_done(links, goal)):
        return
    left = {link["task_id"] for link in links if link.get("set_aside") and link.get("task_id")}
    try:
        unfinished = await asyncio.to_thread(
            membership.current, await asyncio.to_thread(tasks.list, list(shown.NOT_OVER), goal["id"], None)
        )
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return
    if any(task["id"] not in left or task["status"] not in aside.STOPPED for task in unfinished):
        return
    # The label may have picked up an issue since the sweep listed it: look once more before closing the goal.
    # A goal that stopped watching ends with what it holds.
    by_ref = {link["ref"]: link for link in links}
    for repo in goal["repos"] if goal["label"] and not goal_types.takes_in(goal) else []:
        try:
            issues = await epics.without(await goal_tracker(tracker, goal).list_open(repo, goal["label"]))
        except TrackerError as err:
            result.errors.append(f"{repo}: {err}")
            return
        for issue in issues:
            existing = await asyncio.to_thread(_link, issue.ref)
            mine = existing is not None and existing["goal_id"] == goal["id"]
            # A split issue with no part left to do is done, even if the tracker would not close it.
            if mine and existing is not None and splits.settled(existing, by_ref, _without(goal)):
                continue
            if mine and existing is not None and _without(goal)(existing):
                continue
            removed = existing is not None and bool(existing.get("dropped"))
            # An open issue this goal holds, or one it could take in, keeps it open. One an operator removed
            # from this goal does not: the goal never takes it again. One another goal removed is free to take.
            if existing is None or (mine and not removed) or (removed and not mine):
                return
    if await asyncio.to_thread(later_work.waits, goal):
        result.later_due = True
        return
    reason = "every issue it holds is closed and none of its tasks has work left"
    if stopped_empty:
        reason = "it stopped watching its label before any issue came"
    if count := sum(1 for link in links if link.get("set_aside")):
        reason = f"it finished what it could and set {count} issue{'s' if count != 1 else ''} aside"
    if await _record_met(goal, events, result, reason):
        await epics.close(goal, goal_tracker(tracker, goal), result.errors)


async def _record_met(goal: dict, events: Events, result: SweepResult, reason: str) -> bool:
    """Moves an active goal to met, records why, and says whether it moved: a sweep that found it moved already
    changes nothing."""
    met, changed = await asyncio.to_thread(_complete, goal["id"])
    if not changed:
        return False
    goal_moves.record_change(events, met, changed, "planner")
    events.emit(
        "goal_met",
        {"goal_id": goal["id"], "reason": reason},
        actor="planner",
        tags={"goal_id": goal["id"]},
        event_id=stable_event_id("goal_met", goal["id"], met["closed_at"]),
    )
    goal["status"] = met["status"]
    result.met = True
    return True


async def _complete_pull_request_goal(
    goal: dict, tasks: TaskClient, events: Events, result: SweepResult, host: code_hosts.CodeHost | None = None
) -> None:
    """Moves an active pull request goal to met once its pull request merged, by Muxxy or by hand, or once the task of
    one that stops after comment posted its review: its task closed (pull_request_goal.met), or its task was canceled
    when the pull request closed and a person reopened and merged it later, which no watch of a canceled task reads
    again. One whose pull request is still closed stays for its owner."""
    if goal["status"] != "active":
        return
    try:
        found = await asyncio.to_thread(tasks.list, None, goal["id"], None)
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return
    merged = pull_request_goal.met(goal, found)
    task = pull_request_goal.its_task(goal, found)
    if not merged and task is not None and task.get("status") == "canceled" and goal.get("pull_request"):
        try:
            repo, number = code_hosts.pr_number(str(goal["pull_request"]))
            merged = (await (host or code_hosts.of()).read_pull_request(repo, number)).state == "merged"
        except CodeHostError as err:
            result.errors.append(f"{goal['id']}: its pull request could not be read: {err}")
            return
    if merged:
        reviewed = task is not None and task.get("reason_kind") == "pull_reviewed"
        await _record_met(goal, events, result, "Muxxy posted its review" if reviewed else "its pull request merged")


async def _take_in_added(
    goal: dict,
    seen: set[str],
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    result: SweepResult,
    read: Read,
    sizer: sizing.Sizer | None = None,
):
    """Take in the issues an operator added to the goal by ref, or its label watch did, which its label did not
    list. One in a repo the goal no longer names makes no task there. One whose tracker cannot tell its repo
    works in the repo Muxxy gave it, as any issue does (_take_in_one). One that has closed is left to `_record_closed`, which records the close, so a reopen later finds it closed
    (store.reopen_link)."""
    names = {name.lower() for name in goal["repos"]}
    for link in await asyncio.to_thread(_links, goal["id"]):
        # A refused issue is read again each sweep: it may have been given its acceptance checks since.
        if link["task_id"] or link["state"] != "open" or link["ref"] in seen:
            continue
        if link["repo"].lower() not in names:
            continue
        try:
            issue = await _read_once(link["ref"], tracker, read)
        except (TrackerError, ValueError) as err:
            result.errors.append(f"{link['ref']}: {err}")
            continue
        if issue.state == "open":
            seen.add(issue.ref)
            await _take_in(goal, issue, tracker, tasks, events, result, read, sizer)


async def _take_in(
    goal: dict,
    issue: Issue,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    result: SweepResult,
    read: Read,
    sizer: sizing.Sizer | None = None,
):
    """Take one issue into the goal, or hold it saying why. What its work is, is then kept on its link, so a
    copy of it that turns up later, or later in this same sweep, is told from it (copies.py)."""
    try:
        await _take_in_one(goal, issue, tracker, tasks, events, result, read, sizer)
    finally:
        if content := copies.content_hash(issue.title[:300], issue.body):
            await asyncio.to_thread(_set_content, issue.ref, goal["id"], content)


def _no_repo_reason(repos: list[str], issue: Issue) -> str:
    """Why an issue with none of the goal's repos waits, and what its owner can do. One that names a repo says
    which, so its owner knows to add that repo to the goal or fix the name."""
    listed = ", ".join(repos)
    named = jira.repos_named(issue.body, issue.labels)
    if not named:
        return (
            f"it names none of the goal's repos ({listed}): add a line `Repo: <owner/name>` to its description, or "
            "the label `repo:<name>`"
        )
    if len(jira.repos_matching(named[0], repos)) > 1:
        return f"it names the repo {named[0]}, which fits more than one of the goal's repos ({listed}): write it as owner/name"
    return f"it names the repo {named[0]}, which is not one of the goal's repos ({listed}): add it to the goal, or fix the name"


async def _take_in_one(
    goal: dict,
    issue: Issue,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    result: SweepResult,
    read: Read,
    sizer: sizing.Sizer | None = None,
):
    existing = await asyncio.to_thread(_link, issue.ref)
    # Whether the issue comes from another goal, whose task of it this one's starts again.
    other_goal = False
    if existing and existing.get("dropped"):
        # An operator removed the issue from its goal. That goal never takes it in again by its label;
        # another goal takes it as an issue it has not seen.
        if existing["goal_id"] == goal["id"]:
            return
        await asyncio.to_thread(_forget_link, issue.ref)
        existing = None
        other_goal = True
    title = issue.title[:300]
    labels = list(dict.fromkeys(issue.labels))
    if existing and existing["goal_id"] == goal["id"] and existing.get("title") != title:
        await asyncio.to_thread(_set_title, issue.ref, title)
    if existing and existing["goal_id"] == goal["id"] and existing.get("labels") != labels:
        await asyncio.to_thread(_set_labels, issue.ref, labels)
    if existing and existing["goal_id"] != goal["id"]:
        # An open goal's issue is that goal's. One held by a goal that was canceled or met is free: nothing
        # will move it there, and its label is this goal's now.
        if not await asyncio.to_thread(_release_from_ended_goal, issue.ref):
            return
        existing = None
        other_goal = True
    if existing and existing.get("held_kind") == person_steps.HOLD and not existing["task_id"]:
        # The plan left it for a person: it stays held with their step until they close it.
        result.held.append(issue.ref)
        return
    if existing and existing.get("held_kind") == plan_holds.HOLD and not existing["task_id"]:
        # An intake could not plan it: it stays held until its text changes (plan_holds.still_held).
        if await asyncio.to_thread(plan_holds.still_held, goal["id"], issue, events):
            result.held.append(issue.ref)
            return
        existing = await asyncio.to_thread(_link, issue.ref)
    # An issue whose tracker cannot tell its repo works in the repo Muxxy gave it, which its link holds with the
    # reason: the label watch placed it (label_watch.py), or a change of the goal's repos did (issue_repo.py).
    # Holding it again for its repo would ask the goal's owner what Muxxy already decided.
    if not issue.repo and (given := issue_repo.given(existing, goal["repos"])):
        issue = replace(issue, repo=given)
    # Whether a person reads it before its words become an agent's: an outsider's, or on Muxxy's own repo one no
    # Muxxy dev wrote (muxxy_devs.py). Asked once, for every check below.
    outsider = await muxxy_devs.outsider(issue, goal, source=goal_tracker(tracker, goal))
    # An issue runs as it was read, or as someone trusted wrote it. An outsider can edit it afterwards: then it
    # waits to be read again, and no task is made, made over or split from the new text.
    if existing and not await read_or_held(goal, issue, existing, outsider, events):
        result.held.append(issue.ref)
        return
    if existing and existing["task_id"]:
        await _retake(existing, goal, issue, tracker, tasks, result, read)
        return
    if existing and existing.get("split_into") is not None and not existing.get("run_anyway"):
        # Split by an operator or by Muxxy: it stays held, saying what it was split into, and is neither sized nor
        # split again. A split the issue builder began as the goal took it in, and was cut short, is finished.
        from meta_harness.planner import taking_in  # not at module level: it reads goal_tracker from here

        await taking_in.finish(goal, issue, existing, tracker, events, result)
        result.held.append(issue.ref)
        return
    # An issue held for its repo keeps the goal's first repo on its link as a stand-in. The repo the tracker gives
    # it now may be a default too: Jira gives an issue that names no repo, in a goal with one, that repo
    # (jira.repo_for), and a pick the label watch never used is no repo the issue named. Only its own text lifts
    # the hold here, and its link moves to the repo it names (store.place_link). Muxxy never guesses where work
    # runs.
    if issue.repo and (existing or {}).get("held_kind") == store.NO_REPO:
        named = jira.repo_named(goal["repos"], issue.body, issue.labels)
        if not named or not await asyncio.to_thread(_place, events, issue.ref, goal["id"], named):
            result.held.append(issue.ref)
            return
        existing, issue = await asyncio.to_thread(_link, issue.ref), replace(issue, repo=named)
    # Each issue needs a repo its work is done in, where the tracker does not say by itself (a Jira project is not
    # a repo's): one its text names among the goal's, or the goal's one repo when its text names none.
    if not issue.repo:
        reason = _no_repo_reason(goal["repos"], issue)
        # A watching goal's label watch holds an issue for its repo with a reason of its own, which says what the
        # owner can push to (label_watch._place). That reason stays: the sweep's, written over it each turn,
        # would change what the goal's page and the tracker say back and forth.
        kept = watch.watching(goal) and (existing or {}).get("held_kind") == store.NO_REPO
        # So does a plan's finding that its code is in none of the goal's repos (issue_repo.hold): naming one of
        # them in the issue, which the sweep's reason asks for, would not be true.
        kept = kept or issue_repo.elsewhere(existing, goal["repos"])
        if not existing:
            await asyncio.to_thread(
                _save,
                events,
                issue.ref,
                goal["id"],
                goal_repos.item_repo(goal["repos"]),
                "open",
                issue.depends_on,
                None,
                None,
                title,
                labels,
            )
        if not kept and reason != (existing or {}).get("held_reason"):
            await asyncio.to_thread(_hold, events, issue.ref, reason, store.NO_REPO)
        result.held.append(issue.ref)
        return
    # An outsider's issue waits for an operator to read it: anyone may open an issue, and its text becomes an
    # agent's instructions. One an operator picked by ref, or ran anyway, has been read.
    if outsider and not (existing or {}).get("run_anyway") and not (existing or {}).get("picked"):
        reason = (
            muxxy_devs.why_held(issue)
            if muxxy_devs.works_on_muxxy(goal)
            else (
                f"opened by {issue.author or 'someone'}, who has no write access to {issue.repo}: read the issue, "
                "including its raw text, then press Run as written"
            )
        )
        if not existing:
            await asyncio.to_thread(
                _save, events, issue.ref, goal["id"], issue.repo, "open", issue.depends_on, None, None, title, labels
            )
        if reason != (existing or {}).get("held_reason"):
            await asyncio.to_thread(_hold, events, issue.ref, reason, "outsider")
        result.held.append(issue.ref)
        return
    # An issue in another status than its project asks for stays where it is, until it is in that status: the goal's
    # owner's Include moves it there. After the look at who wrote it: a choice about its status never stands for that.
    part = bool(issue.awaits_status) and await asyncio.to_thread(split_part, goal["id"], issue.ref)
    # An issue Muxxy filed waits until it is moved, whatever its plan or its split recorded: the retry list says.
    unmoved = ready.recorded_only(issue, existing, part) and await asyncio.to_thread(ready.unmoved, events, issue.ref)
    if ready.waits(issue, existing, part, unmoved):
        if ready.unchosen(issue):
            # Its project has no pick-up status: a sysadmin is asked to choose one (ready.pickup).
            await ready.pickup(tracker)
        if not existing:
            await asyncio.to_thread(
                _save, events, issue.ref, goal["id"], issue.repo, "open", issue.depends_on, None, None, title, labels
            )
        seen = (issue.status, issue.awaits_status)
        if seen != ((existing or {}).get("tracker_status"), (existing or {}).get("awaits_status")):
            await asyncio.to_thread(_set_status, issue.ref, goal["id"], *seen)
        if (existing or {}).get("held_reason"):
            # What held it before is looked at again once its status is settled.
            await asyncio.to_thread(_hold, events, issue.ref, None)
        result.waiting.append(issue.ref)
        return
    # A part may have been seen before its split was recorded, and kept as one that waits.
    if (part or not issue.awaits_status) and (existing or {}).get("awaits_status"):
        await asyncio.to_thread(_set_status, issue.ref, goal["id"], None, None)
    # No answer lifts this hold. The access it names does, at the next sweep, and so does the system that did not answer.
    reason, unread = await issue_task.no_access(issue.repo, issue.paths)
    if reason:
        if not existing:
            await asyncio.to_thread(
                _save, events, issue.ref, goal["id"], issue.repo, "open", issue.depends_on, None, None, title, labels
            )
        if reason != (existing or {}).get("held_reason"):
            if unread is not None:
                await asyncio.to_thread(_hold, events, issue.ref, reason, "outside", system=unread.id)
            else:
                await asyncio.to_thread(_hold, events, issue.ref, reason, "access")
        result.held.append(issue.ref)
        return
    # An issue that is the same work as one the goal already took in is a copy: built too, it is the same change
    # made twice, and the second conflicts with the first. Run anyway takes it in, for the rare pair that is
    # meant.
    content = copies.content_hash(title, issue.body)
    original = await asyncio.to_thread(_earlier_copy, goal["id"], issue.ref, content) if content else None
    if original and not (existing or {}).get("run_anyway"):
        if not existing:
            await asyncio.to_thread(
                _save, events, issue.ref, goal["id"], issue.repo, "open", issue.depends_on, None, None, title, labels
            )
        reason = (
            f"it is the same work as {splits.short(original)}, which this goal already has: the same title, from "
            "the same plan or with the same text. Remove this copy from the goal, or press Run it too if both are meant"
        )
        if reason != (existing or {}).get("held_reason"):
            await asyncio.to_thread(_hold, events, issue.ref, reason, "copy")
        result.held.append(issue.ref)
        return
    # No plan, no start: a goal runs only what its approved plan decided on, or a part of such an issue
    # (docs/technical-design.md, "Creating a goal"). An issue that joins after the plan was approved (its label put on later,
    # assigned or picked later) is planned before it runs. A watching goal plans it by an intake, at every level
    # (intake.py). Any other goal that asks nobody plans again itself (service.sweep_one); any other asks its owner to.
    covered = await asyncio.to_thread(_plan_covers, goal["id"], issue.ref)
    # First the issue builder makes it ready, as it makes ready every issue Muxxy writes: completed, sized, and split
    # when it is too large for one run (taking_in.py). One it could not complete or size goes on to its plan as it
    # reads: a plan's run completes the issues it decides on.
    from meta_harness.planner import taking_in  # not at module level: it reads goal_tracker from here

    if not covered and taking_in.builds(issue, existing, outsider):
        made = await taking_in.made_ready(goal, issue, existing, tracker, events, sizer, result)
        if made is None:
            return
        issue, existing = made, await asyncio.to_thread(_link, issue.ref)
        if existing is None or existing.get("split_into") is not None:
            # A person removed or split it as it was made ready: theirs stands.
            if existing is not None:
                result.held.append(issue.ref)
            return
    if not covered:
        if goal_types.takes_in(goal):
            reason = intake.HELD
        elif aside.asks_nobody(goal):
            reason = "it joined the goal after its plan was approved. The goal is planned again to take it in"
        else:
            reason = "it joined the goal after its plan was approved, so the plan does not cover it. Press Plan again"
        if not existing:
            await asyncio.to_thread(
                _save, events, issue.ref, goal["id"], issue.repo, "open", issue.depends_on, None, None, title, labels
            )
        if reason != (existing or {}).get("held_reason"):
            await asyncio.to_thread(_hold, events, issue.ref, reason, "after_plan")
        result.held.append(issue.ref)
        result.unplanned.append(issue.ref)
        return
    # An issue refused before is looked at again each sweep, so one given its acceptance checks since, or
    # whose repo was given default checks, becomes a task without anyone dropping and adding it.
    checks = issue_task.checks_of(issue, issue.repo)
    found = await _size(goal, issue, existing, tracker, sizer, events)
    if found is None:
        return
    size, sized = found
    if not checks and not size:
        # Unsized, with sizing off or failing, an issue with no checks is refused as it was before sizing. A sized
        # one runs with no checks and the gap on its card: the run asks its agent to run the repo's tests.
        reason = "the issue has no ## Acceptance checks and the repo registry names no default checks"
        if existing and existing.get("refused_reason") == reason:
            result.refused.append(issue.ref)
            return
        await asyncio.to_thread(
            _save, events, issue.ref, goal["id"], issue.repo, "open", issue.depends_on, None, reason, title, labels
        )
        events.emit(
            "issue_refused",
            {"ref": issue.ref, "reason": reason},
            actor="planner",
            tags={"goal_id": goal["id"]},
            event_id=stable_event_id("issue_refused", issue.ref),
        )
        result.refused.append(issue.ref)
        return
    # The issue's own limit, else the Advanced settings' for its size; neither: the task has none, as before sizing.
    max_usd = sizing.issue_limit(issue.body) or await asyncio.to_thread(config_store.max_usd_for_size, size)
    # What it waits on: what its own text names, and what its goal's plan says.
    waits = store.waits_of(issue.depends_on, existing)
    open_deps = [ref for ref in waits if await is_open(ref, tracker, read)]
    # The link was read before the sizer's call: an operator may have split or removed the issue since, or another
    # goal taken it. Look again under the row's lock, so the original makes no task beside its smaller issues and
    # keeps the reason its split recorded, and a removed issue or another goal's makes none for this goal.
    # A sized issue has a link, as has one held before: if it is gone, the goal's repo was removed with it.
    released = await asyncio.to_thread(_release, events, issue.ref, goal["id"], bool(size or existing))
    if released == "split":
        result.held.append(issue.ref)
    if released != "released":
        return
    complexity = sizing.COMPLEXITY_FOR_SIZE.get(size or "")
    if await asyncio.to_thread(_strongest, issue.ref):
        # A second fix for a base runs on the strongest tier (base_fix.py).
        complexity = "high"
    optional: dict[str, Any] = {
        name: value for name, value in (("max_usd", max_usd), ("complexity", complexity)) if value
    }
    try:
        task = await new_task(
            tasks,
            goal,
            issue.ref,
            repo=issue.repo,
            task_type=issue_task.task_type_for(issue),
            **issue_task.text_of(issue, issue.repo, existing),
            depends_on=open_deps or None,
            renews=_renews(existing, other_goal),
            **optional,
        )
    except (TaskApiError, Unplanned) as err:
        result.errors.append(f"{issue.ref}: {err}")
        return
    # An operator may have removed the issue, or its repo from the goal, while the task was being made: the
    # link is saved only if the goal still covers the issue, and otherwise the task just made is canceled.
    if not await asyncio.to_thread(
        _bind, events, issue.ref, goal["id"], issue.repo, open_deps, task["id"], title, labels
    ):
        why = "its goal stopped covering its issue while the task was being made"
        try:
            await asyncio.to_thread(membership.end_task, tasks, task, why, "planner", stops.GOAL, "cancel")
        except errors.OutsideError as err:
            result.errors.append(
                f"{issue.ref}: its goal no longer covers it, and its task {task['id']} could not be canceled: {err}"
            )
        return
    if not outsider:
        # The words the task was made from, which an outsider's later ones are told by (as_read).
        await asyncio.to_thread(_set_approved, issue.ref, copies.text_hash(issue.title, issue.body))
    joined = {"ref": issue.ref, "goal_id": goal["id"], "depends_on": open_deps, "status": task["status"]}
    if size:
        joined |= {"size": size, "max_usd": max_usd}
    events.emit(
        "issue_joined",
        joined,
        task_id=task["id"],
        actor="planner",
        event_id=stable_event_id("issue_joined", issue.ref, goal["id"]),
    )
    result.joined.append(issue.ref)


class Unplanned(errors.Fault):
    """A task was to be made for an issue its goal's approved plan never decided on, or for a goal that is not
    active. No such task is made (docs/technical-design.md, "Creating a goal")."""


def _repair(ref: str, task_id: str | None = None) -> None:
    """Only a verified filing may enter the queue. A task cannot start until its link is durable."""
    try:
        health_dispatch.guard_task([ref], task_id)
    except errors.NotNow as err:
        raise Unplanned(str(err)) from err


async def new_task(
    tasks: TaskClient, goal: dict, ref: str, ran_before: bool = False, kind: str = "", **fields: Any
) -> dict:
    """Makes the task for one of the goal's issues: the one way a goal's issue becomes a task. It refuses unless
    the goal is under way (active, or held for its budget) with an approved plan (store.started), and that plan
    decided on the issue or on the issue it is a part of (store.plan_covers). ran_before: the issue had a task,
    canceled since, so it was decided on already; a plan never decides on an issue with a task. kind: what the task
    is for (tasks/kinds.py), "" for an ordinary task. `tests/planner/test_starting_work.py` fails code that makes a
    goal's task another way.

    A reviewing goal runs only the tasks of its review and its fix (kinds.WHILE_REVIEWING), and has no plan: the review
    that asked for the fix of its document (kinds.DOCUMENT_FIX) stands in for one. A fix issue becomes a task only
    then, from the prompt the improve stage writes (document_improve.file_fix), so no plan covers it, and no task of
    any other kind is ever made from it (document_fix.filed_as).

    Raises:
        Unplanned: The goal is not under way, or its plan does not cover the issue, or a fix is asked of a goal that
            does not review its document, or another task of a reviewing goal's, or the issue is a fix issue.
        TaskApiError: The Task API refused the task or did not answer.
    """
    reviewing = goal.get("status") == goal_types.REVIEWING
    if reviewing != (kind in kinds.WHILE_REVIEWING):
        if not reviewing:
            raise Unplanned(f"{ref}: it fixes goal {goal['id']}'s document, which runs only while the goal reviews it")
        raise Unplanned(f"{ref}: goal {goal['id']} is reviewing its document, so no task starts. Plan it first")
    if reviewing:
        return await asyncio.to_thread(
            tasks.create, external_ref=ref, goal_id=goal["id"], priority=goal["priority"], kind=kind, **fields
        )
    if (kind in kinds.ADOPTED) != goal_types.adopts(goal):
        raise Unplanned(f"{ref}: only a pull request goal's one task works on a pull request Muxxy did not open")
    if kind in kinds.ADOPTED:
        # Its plan is the empty one its creator approved (goals.start_approved): the goal itself says the task.
        if goal.get("status") not in ("active", "budget_exhausted"):
            raise Unplanned(f"{ref}: goal {goal['id']} is not under way, so no task starts")
        return await asyncio.to_thread(
            tasks.create, external_ref=ref, goal_id=goal["id"], priority=goal["priority"], kind=kind, **fields
        )
    if await asyncio.to_thread(document_fix.filed_as, goal["id"], ref):
        raise Unplanned(f"{ref}: it fixes goal {goal['id']}'s document, which runs only while the goal reviews it")
    if goal.get("status") not in ("active", "budget_exhausted") or store.started(goal) != "active":
        raise Unplanned(f"{ref}: goal {goal['id']} has no approved plan, so no task starts. Plan it first")
    if not ran_before and not await asyncio.to_thread(_plan_covers, goal["id"], ref):
        raise Unplanned(f"{ref}: goal {goal['id']}'s approved plan does not cover it. Plan the goal again")
    repair = health_dispatch.repair_goal(goal)
    if repair:
        await asyncio.to_thread(_repair, ref)
    made = await asyncio.to_thread(
        tasks.create, external_ref=ref, goal_id=goal["id"], priority=goal["priority"], kind=kind, **fields
    )
    if repair:
        await asyncio.to_thread(_repair, ref, made["id"])
    if goal_types.takes_in(goal) and made.get("status") == "closed":
        # An issue the goal fixed that was opened again (label_watch.py): the task service answers with the
        # task it has, closed. Make it over from the issue as it is now, so its new pull request closes the issue
        # again and its earlier runs stay in its history.
        return await asyncio.to_thread(
            tasks.reopen,
            made["id"],
            {"external_ref": ref, "goal_id": goal["id"], "priority": goal["priority"], **fields},
        )
    return made


async def _hold_for_people(
    goal: dict, tracker: Tracker, tasks: TaskClient, events: Events, result: SweepResult
) -> None:
    """Hold for a person each open issue of the goal whose task closed because no change to the repository can do
    its work (run_service/shared.py NEEDS_PERSON), as a plan that left it for one holds it. Read from the goal's own
    links, whatever listed the issue: a System health goal has no label. A tracker told the task's progress moves
    the issue back to to-do, where it waits for the person."""
    links = [
        link
        for link in await asyncio.to_thread(_links, goal["id"])
        if link["task_id"] and link["state"] == "open" and not link.get("dropped")
    ]
    if not links:
        return
    try:
        closed = {task["id"]: task for task in await asyncio.to_thread(tasks.list, ["closed"], goal["id"], None)}
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: its closed tasks could not be read: {err}")
        return
    told = goal_tracker(tracker, goal)
    for link in links:
        task = closed.get(link["task_id"])
        if task is None or not person_steps.wanted(task.get("status_reason")):
            continue
        step, fix_at = person_steps.step(str(task["status_reason"]))
        if not await asyncio.to_thread(_ran_for_person, events, goal["id"], link["ref"], task["id"], step, fix_at):
            continue
        result.held.append(link["ref"])
        if not getattr(told, "writes_progress", False):
            continue
        try:
            await own_edits.move(told, link["ref"], TODO)
        # The step is told either way; the status is only where the issue sits.
        except TrackerError as err:
            log.warning(
                "%s waits for a person, but its status could not be set back to to-do: %s",
                link["ref"],
                err,
                extra={"problem": "outside"},
            )


def _ran_for_person(events: Events, goal_id: str, ref: str, task_id: str, step: str, fix_at: str | None) -> bool:
    """Hold the issue for a person: its task's run found the work is a step no code change takes. The goal's System
    health problem is setup from then on. False when it was held so already, or its link has another task now."""
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        held = store.ran_for_person(conn, goal_id, ref, task_id, f"{person_steps.PREFIX} {step}", fix_at, changed)
        if held:
            health_store.left_for_person(conn, ref, goal_id, fix_at)
    link_changes.record(events, changed, "planner")
    return held


def _renews(link: dict | None, other_goal: bool) -> str:
    """Why the task of an issue the goal takes in starts again, when the issue had one (tasks/service.py TaskIn)."""
    if other_goal:
        return "other_goal"
    return "undo_split" if (link or {}).get("split_undone") else "taken_back"


async def _retake(
    link: dict, goal: dict, issue: Issue, tracker: Tracker, tasks: TaskClient, result: SweepResult, read: Read
) -> None:
    """An open issue the goal still holds whose task was canceled goes back to work, so the goal does not wait
    on an issue nothing works on. Its task is submitted again as the issue is now, which makes the task over
    (the Task API's renew): an issue edited since its task was made runs from what it says today, and for this
    goal. Its size and spend limit stay. An operator who wants it left alone removes it from
    the goal instead (Remove from goal), which this sweep never takes in again. A failed task is not retaken:
    the supervisor retries a failure that was the system's, and any other is an operator's, since running it
    again unasked could fail the same way at the same cost. One that waits for an open issue is blocked by it. What else
    its issue says of the start is asked as the queue reaches it (scheduler/admission.py)."""
    from meta_harness.planner import refresh  # not at module level: it reads from here

    task_id = link["task_id"]
    try:
        task = await asyncio.to_thread(tasks.get, task_id)
        if task["status"] != "canceled":
            return
        if task.get("stopped_by_switch"):
            # The kill switch stopped it, and lifting the switch is not a request to run it again. It waits for
            # a person's Retry, which Needs you and Get tasks moving offer.
            return
        if task.get("status_reason") == PULL_REQUEST_CLOSED_REASON:
            # A person closed its pull request without merging: that is a no to this work, not a task to run
            # again with a fresh spend limit. Retry on its page takes it up when they mean it to.
            return
        if kinds.of(task) == kinds.DOCUMENT_FIX:
            # The fix of the goal's document runs again only on its owner's Improve again, from the findings, never
            # from the issue (document_improve.again).
            return
        repo = issue.repo or task["repo"]
        open_waits = [ref for ref in refresh.waits_for(issue, link) if await is_open(ref, tracker, read)]
        await new_task(
            tasks,
            goal,
            issue.ref,
            ran_before=True,
            repo=repo,
            task_type=issue_task.task_type_for(issue),
            **issue_task.text_of(issue, repo, link),
            depends_on=open_waits or None,
            renews="retake",
            seen=Seen.of(task).sent(),
        )
    except StartRefused as refused:
        # Somebody started it since, or is splitting its issue: the next sweep decides from where it stands then.
        log.info("%s: its canceled task %s was not sent back to work: %s", issue.ref, task_id, refused)
        return
    except (TaskApiError, Unplanned) as err:
        result.errors.append(f"{issue.ref}: its canceled task {task_id} could not be sent back to work: {err}")
        return
    result.retaken.append(task_id)


async def _size(
    goal: dict, issue: Issue, existing: dict | None, tracker: Tracker, sizer: sizing.Sizer | None, events: Events
) -> tuple[str | None, dict | None] | None:
    """The size and sizing record of an issue its goal's plan decided on: the one its link holds, the one the issue
    builder kept as it filed an issue the link has none for while the issue says what it wrote, or a new one from
    the builder's sizing step for an issue not sized yet, or held and edited since it was sized (taking_in.sized).
    None when another goal, or an operator's removal, took the link while it was sized. A sizing that fails leaves
    the issue with the size it had, or none: its goal's approved plan already judged what one task can do."""
    from meta_harness.planner import issue_builder, taking_in  # not at module level: they read goal_tracker from here

    size = (existing or {}).get("size")
    recorded = (existing or {}).get("sizing")
    edited = bool(
        size
        and (existing or {}).get("held_reason")
        and not (existing or {}).get("run_anyway")
        and taking_in.edited_since(recorded or {}, issue)
    )
    if sizer is None or (size and not edited):
        return size, recorded
    if not size and (filed := await asyncio.to_thread(filings.sizing_of, issue.ref, issue.title, issue.body)):
        # The issue builder sized it as it filed it, and recorded that as issue_sized: it is not paid for again.
        record = await sizing.saved(events, goal["id"], issue.ref, issue.repo, issue, filed)
        return None if record is None else (record["size"], record)
    try:
        return await taking_in.sized(goal, issue, tracker, events, sizer)
    except issue_builder.Incomplete as err:
        # One issue the sizer fails on goes on with the size it had; the sweep goes on to the next. A try within the
        # wait after one that failed paid for nothing, and is not logged again.
        if err.paid:
            # The record carries the error, so System health reads from it whether Muxxy or another system failed.
            log.warning("could not size %s: %s", issue.ref, err.reason, exc_info=err, extra={"problem": "outside"})
        if size:
            return size, recorded
        # Its approved plan already judged what one task can do: the issue runs unsized.
        return None, None


async def _unended_task_ids(goal: dict, tasks: TaskClient, result: SweepResult) -> set[str] | None:
    """The ids of the goal's tasks that have not ended, or None when they could not be read."""
    try:
        found = await asyncio.to_thread(tasks.list, list(shown.NOT_OVER), goal["id"], None)
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return None
    return {task["id"] for task in found}


def _ended_and_closed(link: dict, unended: set[str]) -> bool:
    """Whether a link is a closed issue whose task has ended: nothing in it changes but its labels."""
    return link["state"] != "open" and bool(link["task_id"]) and link["task_id"] not in unended


async def _follow_up_ended(goal: dict, tracker: Tracker, tasks: TaskClient, result: SweepResult) -> None:
    """Refresh the title and labels of each closed issue of a watching goal whose task ended, which its sweep
    leaves unread so that the sweep does not grow with the goal."""
    unended = await _unended_task_ids(goal, tasks, result)
    if unended is None:
        return
    for link in await asyncio.to_thread(_links, goal["id"]):
        if not _ended_and_closed(link, unended):
            continue
        try:
            issue = await tracker.read(link["ref"])
        except (TrackerError, ValueError) as err:
            result.errors.append(f"{link['ref']}: {err}")
            continue
        await _refresh_link(link, issue)


async def _record_closed(
    goal: dict,
    seen: set[str],
    tracker: Tracker,
    events: Events,
    result: SweepResult,
    tasks: TaskClient,
    read: Read | None = None,
) -> None:
    """Record each held issue the label's listing left out that has closed, and refresh the title and labels
    of every one the listing left out: one taken in already, one closed, one an operator added by ref. Costs by
    label read them (cost_facts.py), so a relabel shows even after the issue was taken in or closed. A
    watching goal's sweep leaves out the closed issues whose task ended: the follow-up refreshes those. read: what the
    sweep has read already; None reads each anew."""
    read = {} if read is None else read
    unended = await _unended_task_ids(goal, tasks, result) if watch.watching(goal) else None
    for link in await asyncio.to_thread(_links, goal["id"]):
        if link["ref"] in seen or (link["state"] != "open" and not link["task_id"]):
            continue
        if unended is not None and _ended_and_closed(link, unended):
            continue
        try:
            issue = await _read_once(link["ref"], tracker, read)
        except TrackerError as err:
            # A closed issue is read only for its labels: one that cannot be read keeps those it had.
            if link["state"] == "open":
                result.errors.append(f"{link['ref']}: {err}")
            continue
        await _refresh_link(link, issue)
        if link["state"] == "open" and issue.state == "closed" and await _closed(link, events):
            result.closed.append(link["ref"])


async def _refresh_link(link: dict, issue: Issue) -> None:
    """Save the issue's title and labels on its link where they changed."""
    title = issue.title[:300]
    labels = list(dict.fromkeys(issue.labels))
    if link.get("title") != title:
        await asyncio.to_thread(_set_title, issue.ref, title)
    if link.get("labels") != labels:
        await asyncio.to_thread(_set_labels, issue.ref, labels)


async def _cancel_for_closed_issues(goal: dict, tasks: TaskClient, result: SweepResult) -> None:
    """End each of the goal's tasks whose issue is closed, by membership's rule, keeping one with a pull request.

    The issue was closed some other way: another pull request, or by hand. A task with a pull request is left
    alone, since its own merge is what closes its issue, and its workflow or the watch above ends it.
    """
    closed = {
        link["task_id"]: link["ref"]
        for link in await asyncio.to_thread(_links, goal["id"])
        if link["state"] == "closed" and link["task_id"]
    }
    if not closed:
        return
    try:
        unfinished = await asyncio.to_thread(tasks.list, list(shown.CANCELABLE), goal["id"], None)
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return
    for task in unfinished:
        if task["id"] not in closed or task.get("cancel_requested"):
            continue
        why = f"its issue {closed[task['id']].removeprefix('github:')} was closed"
        try:
            ended = await asyncio.to_thread(membership.end_task, tasks, task, why, "planner", "issue_closed", "keep")
        except errors.OutsideError as err:
            result.errors.append(f"{task['id']}: {err}")
            continue
        if ended:
            result.stale.append(ended)


async def _refresh(
    goal: dict, read: Read, tracker: Tracker, tasks: TaskClient, events: Events, result: SweepResult
) -> None:
    """Gives each stopped or blocked task of the goal its issue's text as this sweep read it, and queues each blocked one
    whose every issue has closed. read: those issues, by ref. A task whose issue is not among them keeps its text, and is
    freed by what its link says it waits for."""
    links = {link["task_id"]: link for link in await asyncio.to_thread(_links, goal["id"]) if link["state"] == "open"}
    links.pop(None, None)
    if not links:
        return
    try:
        found = await asyncio.to_thread(cost_facts.every_task, tasks, goal["id"], [*stops.STOPPED, "blocked"])
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return
    for task in found:
        if (link := links.get(task["id"])) is None:
            continue
        try:
            await _refresh_one(goal, link, task, read, tracker, tasks, events, result)
        except TaskApiError as err:
            result.errors.append(f"{task['id']}: {err}")


async def _refresh_one(
    goal: dict,
    link: dict,
    task: dict,
    read: Read,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    result: SweepResult,
) -> None:
    from meta_harness.planner import refresh  # not at module level: it reads from here

    issue = read.get(link["ref"])
    waits = link["depends_on"] or []
    if issue is not None and not isinstance(issue, Exception) and refresh.from_issue(task, link):
        taken = await refresh.take(goal, link, task, issue, tracker, tasks, events)
        if taken is None:
            return
        waits = taken.waits
    elif not waits:
        return
    if task["status"] != "blocked":
        return
    still_open = [ref for ref in waits if await is_open(ref, tracker, read)]
    if still_open:
        # Record what it still waits for, so a closed issue stops being counted. Only a change is written.
        known = task.get("waits_on") if task.get("waits_on") is not None else waits
        if still_open != known:
            await asyncio.to_thread(tasks.set_waits_on, task["id"], still_open)
        return
    try:
        why = "every issue it depends on is closed" if waits else "its issue waits for no other issue any more"
        await asyncio.to_thread(tasks.set_status, task["id"], "queued", why, seen=Seen.of(task))
    except TaskApiError as err:
        if err.status == 409 and not await still_there(tasks, task):
            return
        raise
    events.emit(
        "task_unblocked",
        {"ref": link["ref"]},
        task_id=task["id"],
        actor="planner",
        # When its wait began: a task a person retried waits again, and its next release is a new event.
        event_id=stable_event_id("task_unblocked", task["id"], since=task.get("status_changed_at")),
    )
    result.unblocked.append(link["ref"])


async def _watched_pull(host: code_hosts.CodeHost, events: Events, task: dict, repo: str, number: int) -> PullRequest:
    """Recover missing creation history on a normal watch read, never on an Overview request."""
    pull = await host.read_pull_request(repo, number)
    recover_creation(events.emit, pull, {task["id"]})
    return pull


async def _watch_pull_requests(
    goal: dict, tasks: TaskClient, events: Events, host: code_hosts.CodeHost, result: SweepResult
):
    """Record what became of each open pull request no workflow watches, and report its merge or close."""
    try:
        waiting = await asyncio.to_thread(tasks.list, list(AT_PULL_REQUEST), goal["id"], None)
    except TaskApiError as err:
        result.errors.append(f"{goal['id']}: {err}")
        return
    for task in waiting:
        if not task.get("pr_url"):
            continue
        try:
            repo, number = code_hosts.pr_number(task["pr_url"])
        except CodeHostError:
            # A local repo's pull request is a file, with no code host to read it from.
            continue
        try:
            pull = await _watched_pull(host, events, task, repo, number)
            if pull.state in ("open", "draft"):
                if await _record_checks(goal, task, pull, host, events):
                    await _keep_stand(task, pull, tasks)
            else:
                await end_by_pull_request(goal, task, pull, tasks, events, result)
        except (CodeHostError, TaskApiError) as err:
            result.errors.append(f"{task['id']}: {err}")


async def follow_up_goalless(tasks: TaskClient, events: Events, host: code_hosts.CodeHost | None = None) -> SweepResult:
    """Record the end of each pull request a canceled task of no goal left open. A task can be made without a
    goal, and no goal's sweep or follow-up lists it, so this watches those, as often as goals are followed up."""
    work.current().acting("").begin()
    result = SweepResult("")
    await _watch_canceled_pull_requests(None, tasks, events, host or code_hosts.of(), result)
    return result


async def _watch_canceled_pull_requests(
    goal: dict | None, tasks: TaskClient, events: Events, host: code_hosts.CodeHost, result: SweepResult
) -> None:
    """Record the end of each pull request an ended task left open, which no workflow and no other watch
    reads: one merged or closed by hand after its task was canceled or failed. A failed task whose pull request merged
    closes as merged, since its work is on the base; any other stays as it ended.
    A goal that is no longer swept (met, canceled, paused, stalled) has no other watch on its parked tasks
    either, so their pull requests are read here too, and one that ended closes or cancels its task as the
    sweep of an active goal does. Each pull request is read until its end is recorded, then never again; a task
    reopened or started over is read again for its new one. Without a goal, the ended tasks of no goal are
    watched."""
    statuses = list(ENDED_WITH_PULL_REQUEST)
    if goal and goal.get("status") in FOLLOWED_UP_STATUSES:
        statuses += AT_PULL_REQUEST
    try:
        if goal:
            ended_tasks = await asyncio.to_thread(cost_facts.every_task, tasks, goal["id"], statuses)
        else:
            every = await asyncio.to_thread(cost_facts.every_task, tasks, None, statuses)
            ended_tasks = [task for task in every if not task.get("goal_id")]
    except TaskApiError as err:
        result.errors.append(f"{goal['id'] if goal else 'tasks of no goal'}: {err}")
        return
    with_pull = [task for task in ended_tasks if task.get("pr_url")]
    if not with_pull:
        return
    held = {task["id"]: task["pr_url"] for task in with_pull}
    ended = await asyncio.to_thread(_ended, held)
    merged = await asyncio.to_thread(_merged, held)
    for task in with_pull:
        if task["id"] in ended:
            if (
                task["status"] == "failed"
                and task["id"] in merged
                and await asyncio.to_thread(_merged_by_hand, task, events)
            ):
                # Its merge was recorded while a failed task stayed failed: its work is on the base, so it closes now,
                # with the merge's event already on its timeline.
                await _close_merged(task, tasks, result)
            continue
        try:
            repo, number = code_hosts.pr_number(task["pr_url"])
        except CodeHostError:
            continue
        try:
            pull = await _watched_pull(host, events, task, repo, number)
        except CodeHostError as err:
            result.errors.append(f"{task['id']}: {err}")
            continue
        if pull.state in ("open", "draft"):
            continue
        if task["status"] in AT_PULL_REQUEST:
            try:
                await end_by_pull_request(goal, task, pull, tasks, events, result)
            except TaskApiError as err:
                result.errors.append(f"{task['id']}: {err}")
            continue
        await record_pull_request_end(goal, task, pull, events)
        # A failed task's pull request that a person merged holds its work: the task closes as merged, as one parked at
        # its pull request does, and stops asking anyone. A canceled task, a failed one whose pull request closed
        # without merging, and one Muxxy merged itself before it failed on the merge commit's checks, stay as they
        # ended: that failure is its own to retry or ask about.
        if (
            task["status"] == "failed"
            and pull.state == "merged"
            and await asyncio.to_thread(_merged_by_hand, task, events)
        ):
            await _close_merged(task, tasks, result)
            continue
        result.ended.append(task["id"])


async def _record_checks(goal: dict, task: dict, pull: PullRequest, host: code_hosts.CodeHost, events: Events) -> bool:
    """Record the head commit's checks once they settle, and return whether they have: pending checks are recorded when
    they end. Which failed and which stopped is code_hosts.checks_state's, and whose each failure is
    base_failures.state_of's: a failure the base has too is recorded beside the change's, as the run's own wait records
    it. A check that stopped did not fail: it is recorded apart, and only a failure is the change's
    (failures.of_check)."""
    if not pull.head_sha:
        return False
    checks = code_hosts.checks_state(await host.check_runs(pull.repo, pull.head_sha))
    if checks.state not in ("passed", "failed", "stopped"):
        return False
    # A pull request whose base the code host did not name leaves every failure the change's.
    state, whose = await base_failures.state_of(pull.repo, pull.base, pull.head_sha, checks, host=host)
    # Every failure the base's, and no check stopped beside them: the change's checks passed.
    state = "passed" if state == pulls.INHERITED else state
    failed, inherited = whose.caused, whose.inherited
    stopped = [
        {"name": r.name, "stop": r.stop, "reason": r.reason, "limit_seconds": r.limit_seconds}
        for r in (checks.unpassed if state == "stopped" else [])
        if r.ended != code_hosts.FAILED
    ]
    events.emit(
        "pull_request_checks",
        checks_payload(pull.head_sha, state, failed, inherited, stopped=stopped),
        task_id=task["id"],
        actor="planner",
        tags={"goal_id": goal["id"]},
        schema_version=CHECKS_VERSION,
        # The workflow's event id for the same outcome, so the event service keeps one, whoever saw it first. A
        # re-run at the same head that ends another way is a new outcome, and its event is kept.
        event_id=checks_id(task["id"], pull.head_sha, state, failed + [c["name"] for c in stopped]),
    )
    return True


async def stands_at(task: dict, pull: PullRequest) -> stops.Commits | None:
    """Where the task's pull request stands at the head this read found, which no workflow of the task may have seen.
    None when that could not be worked out."""
    return await base_activities.known_at(task["id"], pull.repo, pull.base, task["pr_url"], pull.head_sha)


async def _keep_stand(task: dict, pull: PullRequest, tasks: TaskClient) -> None:
    """Keep the work that settled checks ran on. A person may have pushed since the task's last status, and its next
    stop, such as a cancel, says what those checks passed as newer than what failed before. Only the record of a later
    stop reads it, so a failure to keep it changes nothing of the sweep, and the next sweep tries again."""
    at = await stands_at(task, pull)
    if at is None:
        return
    try:
        await asyncio.to_thread(tasks.pull_stands, task["id"], task["pr_url"], at.head, at.work)
    except errors.OutsideError as err:
        log.info(
            "where the pull request of %s stands was not kept, and the next sweep tries again: %s", task["id"], err
        )


async def still_there(tasks: TaskClient, task: dict[str, Any]) -> bool:
    """Whether the task has not moved since it was listed. A sweep and a pass read many tasks, and a task that starts
    again meanwhile may keep its pull request's address: that pull request's end is not the end of its new run."""
    now = await asyncio.to_thread(tasks.get, task["id"])
    return not Seen.of(task).moved(Seen.of(now))


async def end_by_pull_request(
    goal: dict | None, task: dict, pull: PullRequest, tasks: TaskClient, events: Events, result: SweepResult
) -> bool:
    """A merged pull request closes its task; one closed without merging cancels it (pulls.end_of). One the wait for its
    checks closed and GitHub would not reopen ends nothing: a person reopens it (pulls.left_closed). The sweep's watch
    and the Task Manager's remedy for a task whose pull request ended (supervisor/remedies/end_at_pull_request.py) end a
    task this way.

    A task that moved since it was listed is left as it is, for the next turn to read again. A merge's event goes out
    before the task ends, since nothing watches a closed task and a planner that stops in between would lose it. A later
    turn sends the same event, by its id. The rest is recorded once the task has ended: the planner's own note stops every
    watch of the pull request, which a task that started again may need. Returns whether it ended."""
    if pulls.left_closed(task, pull):
        return False
    status, reason = pulls.end_of(pull.state)
    stands: dict[str, str] = {}
    if status == stops.CANCELED and pull.head_sha:
        # A person may have pushed since the task's last status, and its stop says what work was closed. When that
        # cannot be worked out, the stop says the last work the task's row knows.
        at = await stands_at(task, pull)
        stands = {"pull_head": at.head, "work_sha": at.work} if at is not None else {}
    if merged := pull.state == "merged":
        _emit_end(goal, task, pull, events)
    if not await _ended_as_listed(tasks, task, status, reason, **stands):
        return False
    if not merged:
        _emit_end(goal, task, pull, events)
    await asyncio.to_thread(_save_end, task["id"], task["pr_url"], pull.state)
    (result.merged if status == "closed" else result.canceled).append(task["id"])
    return True


async def _ended_as_listed(tasks: TaskClient, task: dict, status: str, reason: str, **stands: str) -> bool:
    """Ends the task when it is still as it was listed. Returns whether it did."""
    try:
        await asyncio.to_thread(tasks.set_status, task["id"], status, reason, seen=Seen.of(task), **stands)
    except TaskApiError as err:
        if err.status != 409 or await still_there(tasks, task):
            raise
        log.info("%s moved as its pull request's end was read, so the next turn looks at it again", task["id"])
        return False
    return True


async def record_pull_request_end(goal: dict | None, task: dict, pull: PullRequest, events: Events) -> None:
    """Record the end of the pull request the task holds now: its event, as the run workflow records it, and the
    planner's note of it by the pull request, so no watch reads that pull request again. For a task this ends no more:
    end_by_pull_request records both around the end of a parked one."""
    _emit_end(goal, task, pull, events)
    await asyncio.to_thread(_save_end, task["id"], task["pr_url"], pull.state)


def _emit_end(goal: dict | None, task: dict, pull: PullRequest, events: Events) -> None:
    """Record a pull request's end, merged or closed without merging, as the run workflow does. Its id names the
    pull request too: a task reopened after its pull request merged has a second one, whose end is its own."""
    if pull.state == "merged":
        event_type = "pull_request_merged"
        payload = {
            "pr_url": task["pr_url"],
            "repo": pull.repo,
            "head_sha": pull.head_sha,
            "merge_sha": pull.merge_sha,
        }
        if pull.ended_at:
            # The planner only found the merge, so the event's own time says nothing of when it happened.
            payload["merged_at"] = pull.ended_at
        if pull.merged_by:
            # Who merged it on GitHub: the planner only found the merge, and the timeline names that person.
            payload["merged_by"] = pull.merged_by
    else:
        event_type = "pull_request_closed"
        payload = {"pr_url": task["pr_url"], "head_sha": pull.head_sha}
    events.emit(
        event_type,
        payload,
        task_id=task["id"],
        actor="planner",
        tags={"goal_id": goal["id"]} if goal else {},
        schema_version=2 if event_type == "pull_request_merged" else 1,
        event_id=stable_event_id(task["id"], event_type, task["pr_url"]),
    )


def goal_tracker(tracker: Tracker, goal: dict) -> Tracker:
    """The tracker a goal's issues are in. A goal uses one, and the connected trackers pick it by the goal; a
    single tracker given in their place is every goal's."""
    return tracker.for_goal(goal) if hasattr(tracker, "for_goal") else tracker


async def _read_once(ref: str, tracker: Tracker, read: Read) -> Issue:
    """The issue as the sweep has it in read, asked of its tracker the first time only. One that could not be read fails
    in the same way for the rest of the sweep.

    Raises:
        TrackerError: Its tracker did not give it.
        ValueError: No connected tracker has issues of this kind.
    """
    if ref not in read:
        try:
            read[ref] = await tracker.read(ref)
        except (TrackerError, ValueError) as err:
            read[ref] = err
    if isinstance(found := read[ref], Exception):
        raise found
    return found


async def is_open(ref: str, tracker: Tracker, read: Read | None = None) -> bool:
    """Whether the issue is still open: by the goal's own record once it closed, else as its tracker says now. read: what
    the caller's sweep has read already (_read_once)."""
    known = await asyncio.to_thread(_link, ref)
    if known and known["state"] == "closed":
        return False
    try:
        return (await _read_once(ref, tracker, {} if read is None else read)).state == "open"
    except (TrackerError, ValueError):
        # An issue the app cannot read still blocks, so a typo never lets work run early.
        return True


def split_part(goal_id: str, ref: str) -> bool:
    with db.session(autocommit=True) as conn:
        return store.split_part(conn, goal_id, ref)


def _plan_covers(goal_id: str, ref: str) -> bool:
    with db.session(autocommit=True) as conn:
        return store.plan_covers(conn, goal_id, ref)


def _strongest(ref: str) -> bool:
    with db.session(autocommit=True) as conn:
        return store.second_base_fix(conn, ref)


def _link(ref: str) -> dict | None:
    with db.session(autocommit=True) as conn:
        return store.link(conn, ref)


def _place(events: Events, ref: str, goal_id: str, repo: str) -> bool:
    """Give an issue held for its repo the repo its text names, and lift the hold (store.place_link)."""
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        placed = store.place_link(conn, goal_id, ref, repo, None, changed)
    link_changes.record(events, changed, "planner")
    return placed


def _links(goal_id: str) -> list[dict]:
    with db.session(autocommit=True) as conn:
        return store.links(conn, goal_id)


def _save(events: Events, ref, goal_id, repo, state, depends_on, task_id, refused_reason, title, labels) -> None:
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        store.save_link(conn, ref, goal_id, repo, state, depends_on, task_id, refused_reason, title, labels, changed)
    link_changes.record(events, changed, "planner")


def _set_content(ref: str, goal_id: str, content: str) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_content(conn, ref, goal_id, content)


async def read_or_held(goal: dict, issue: Issue, link: dict, outsider: bool, events: Events) -> bool:
    """Whether the issue's words may become an agent's (still_as_read). It is held to be read again while they may not,
    and the hold of an issue with a task ends here once they may: its task is not made again, which ends any other's."""
    if await still_as_read(issue, link, outsider):
        if link["task_id"] and link.get("held_kind") == REREAD:
            await asyncio.to_thread(_hold, events, issue.ref, None)
        return True
    who = (
        # Its author may be a Muxxy dev, with somebody else's edit in its history.
        "someone who is not a Muxxy dev"
        if muxxy_devs.works_on_muxxy(goal)
        else f"{issue.author or 'its author'}, who has no write access to {issue.repo},"
    )
    since = "an operator read it" if _let_run(link) else "Muxxy took it in"
    reason = f"{who} changed it after {since}. Read the issue again, including its raw text, then press Run as written"
    if reason != link.get("held_reason"):
        await asyncio.to_thread(_hold, events, issue.ref, reason, REREAD)
    return False


async def still_as_read(issue: Issue, link: dict, outsider: bool) -> bool:
    """Whether the issue's words are as they were read (as_read), for the goal that holds it. The words of one that is no
    outsider's are kept here, so an outsider's later ones differ from them.

    An outsider's words are never kept for having been read here, with one exception: an issue an operator has just
    picked, or let run from its goal's set-aside list, which has no words kept and no task yet."""
    if not await as_read(issue, link, outsider):
        return False
    now, kept = copies.text_hash(issue.title, issue.body), link.get("approved_hash")
    if kept != now and (not outsider or (kept is None and _let_run(link) and not link["task_id"])):
        await asyncio.to_thread(_set_approved, issue.ref, now)
    return True


async def as_read(issue: Issue, link: dict, outsider: bool) -> bool:
    """Whether an outsider's issue (outsider, as muxxy_devs.outsider says now) still has the words an operator let run, or
    the last ones it had while it was no outsider's. True for one that is no outsider's, and for an outsider's that no
    operator let run and that has no task: the intake holds that one for its author."""
    if not outsider or not (_let_run(link) or link["task_id"]):
        return True
    if (kept := link.get("approved_hash")) is not None:
        return kept == copies.text_hash(issue.title, issue.body)
    # Nothing was kept for a task from before trusted words were: its own text says what was read.
    return await asyncio.to_thread(_task_says, link, issue) if link["task_id"] else True


def _let_run(link: dict) -> bool:
    """Whether an operator picked the issue by hand or let it run, either of which says they read it."""
    return bool(link.get("run_anyway") or link.get("picked"))


def _task_says(link: dict, issue: Issue) -> bool:
    """Whether the task of the issue says what the issue says now. True for a task with text of its own, such as the fix
    of a document: the issue's words never reach it."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT title, description, kind FROM tasks.task WHERE id = %s", (link["task_id"],)
        ).fetchone()
    text = issue_task.text_of(issue, issue.repo or link["repo"], link)
    return row is not None and (bool(row[2]) or (row[0], row[1]) == (text["title"], text["description"]))


def _set_approved(ref: str, approved: str) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_approved(conn, ref, approved)


def _earlier_copy(goal_id: str, ref: str, content: str) -> str | None:
    with db.session(autocommit=True) as conn:
        return store.earlier_copy(conn, goal_id, ref, content)


def set_waits(ref: str, goal_id: str, waits: list[str]) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_waits(conn, ref, goal_id, waits)


def _set_status(ref: str, goal_id: str, status: str | None, awaits: str | None) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_status(conn, ref, goal_id, status, awaits)


def _hold(events: Events, ref: str, reason: str | None, kind: str | None = None, system: str | None = None) -> None:
    """Hold the issue, saying why and what holds it (failures.HOLDS), or with None let it go on. system: the
    outside system a hold of kind `outside` waits on."""
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        store.set_link_held(conn, ref, reason, kind, system, changed=changed)
    link_changes.record(events, changed, "planner")


def _bind(events: Events, ref, goal_id, repo, depends_on, task_id, title, labels) -> bool:
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        bound = store.bind_task(conn, ref, goal_id, repo, depends_on, task_id, title, labels, changed)
    link_changes.record(events, changed, "planner")
    return bound


def _release(events: Events, ref: str, goal_id: str, linked: bool) -> str:
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        released = store.release_for_task(conn, ref, goal_id, linked, changed)
    link_changes.record(events, changed, "planner")
    return released


def _release_from_ended_goal(ref: str) -> bool:
    with db.session(autocommit=True) as conn:
        return store.release_from_ended_goal(conn, ref)


def _forget_link(ref: str) -> None:
    with db.session(autocommit=True) as conn:
        store.forget_link(conn, ref)


def _set_title(ref: str, title: str) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_title(conn, ref, title)


def _set_labels(ref: str, labels: list[str]) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_labels(conn, ref, labels)


def _merged_by_hand(task: dict, events: Events) -> bool:
    """Whether a failed task's merged pull request is someone else's merge: not one Muxxy made itself before the task
    failed on the merge commit's checks, by the kind it failed with or by the run's own record of the merge. An event
    service that does not answer leaves the task for the next sweep, and the rest of the watch goes on."""
    if failures.after_own_merge(task.get("reason_kind")):
        return False
    try:
        return not pulls.merged_by_muxxy(events, task)
    except errors.OutsideError as err:
        log.warning(
            "%s: could not read whether Muxxy merged its pull request; the next sweep asks again: %s",
            task["id"],
            err,
            extra={"problem": "outside"},
        )
        return False


async def _close_merged(task: dict, tasks: TaskClient, result: SweepResult) -> None:
    """Close a failed task whose pull request a person merged, as end_by_pull_request closes one parked at it. One
    retried since it was listed is left to its new run."""
    status, reason = pulls.end_of("merged")
    try:
        if await _ended_as_listed(tasks, task, status, reason):
            result.merged.append(task["id"])
    except TaskApiError as err:
        result.errors.append(f"{task['id']}: {err}")


def _merged(held: dict[str, str]) -> set[str]:
    """Which of these tasks, each given with the pull request it holds now, have that pull request's merge recorded."""
    with db.session(autocommit=True) as conn:
        return store.merged_pull_requests(conn, held)


def _ended(held: dict[str, str]) -> set[str]:
    """Which of these tasks, each given with the pull request it holds now, have that pull request's end recorded."""
    with db.session(autocommit=True) as conn:
        return store.ended_pull_requests(conn, held)


def _save_end(task_id: str, pr_url: str, state: str) -> None:
    """Record the end of the task's pull request at pr_url, by the pull request: a reopened or restarted task's
    second one has an end of its own."""
    with db.session(autocommit=True) as conn:
        store.save_pull_request_end(conn, task_id, pr_url, "merged" if state == "merged" else "closed")


def _complete(goal_id: str) -> tuple[dict, dict]:
    with db.session(autocommit=True) as conn:
        return store.update(conn, goal_id, only_if="active", status="met")


def _close_link(ref: str) -> str:
    with db.session(autocommit=True) as conn:
        return store.close_link(conn, ref)


def active_goals() -> list[dict]:
    with db.session(autocommit=True) as conn:
        return store.list_goals(conn, ["active"])


def followed_up_goals() -> list[dict]:
    """The goals a follow-up covers: those no timed sweep does, and the watching ones, whose sweep leaves out
    the closed issues whose task ended."""
    with db.session(autocommit=True) as conn:
        watching = [g for g in store.list_goals(conn, list(SWEPT_WATCHING_STATUSES)) if watch.watching(g)]
        return [*store.list_goals(conn, FOLLOWED_UP_STATUSES), *watching]


def is_followed_up(goal: dict) -> bool:
    """Whether a follow-up covers the goal as it is now, by the rule followed_up_goals lists them with."""
    return goal["status"] in FOLLOWED_UP_STATUSES or (is_swept(goal) and watch.watching(goal))


def swept_goals() -> list[dict]:
    """The goals a timed sweep covers: the active ones, and those stopped by their budget."""
    with db.session(autocommit=True) as conn:
        return store.list_goals(conn, list(SWEPT_WATCHING_STATUSES))


def is_swept(goal: dict) -> bool:
    """Whether a timed sweep covers the goal as it is now, by the rule swept_goals lists them with."""
    return goal["status"] in SWEPT_WATCHING_STATUSES


async def sweep_active(
    tracker: Tracker, tasks: TaskClient, events: Events, host: code_hosts.CodeHost | None = None
) -> list[SweepResult]:
    goals = await asyncio.to_thread(active_goals)
    return [await sweep_goal(goal, tracker, tasks, events, host) for goal in goals]
