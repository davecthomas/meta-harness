"""Admission: which queued tasks start now, and which waiting runs get a sandbox slot.

The meta-harness scheduler runs one admission pass when an event says that
something a pass reads changed, and when a time in the records comes
(`until_due`). service.py names the events. A pass decides from the records,
whatever woke it. What it could not finish, such as a start that failed, it
leaves to a later pass (`passes.left_undone`). One pass:

1. It releases the repo-area locks of tasks that are no longer queued or
   running. A lock lasts as long as its task is in flight, however long its
   review loop runs: a task that ends `ready` or `review_unresolved` gives its
   row back, and its open pull request keeps its paths (step 3). So does a
   task put back in the queue after its start, whose run is lost, so that it
   starts again. It frees the sandbox slots whose sandbox must be gone
   (slots.py).
2. It gives the free sandbox slots, which only a pass gives: as many as the
   task policy's max_parallel leaves over the slots held now, each on the
   server with the most free places (servers.py). A slot is a sandbox, so a
   task between its runs holds none. Each goes to the person
   with the fewest slots, first to their run that has waited longest, else to
   their next queued task by priority, then age (fair_order), a sysadmin
   goal's as any other. A run is told its slot is given. A task starts with
   its first run's slot. The limit is read each pass, so a saved change
   applies at the next one. It is the last check of a task, after those of
   step 3, so a task held for it (`system_parallel`) waits for nothing else.
   A queued task whose turn fails is held as `start_failed`, and the turns
   after it go on: a task in flight needs each pass for its next run.
3. It holds a task whose goal is not active, whose `block` goal has spent
   to its blocking line (its `max_usd` plus its allowed overage; a `warn`
   goal is never held for budget), whose goal already runs its
   `max_parallel` tasks, or whose repo
   area another task holds, in any goal. A task holds its paths from its start
   until its pull request merges or closes: while it writes its change, and
   while its pull request is open (has_open_pull_request), through its review
   loop, `ready`, `review_unresolved` and a return to the queue to merge it or
   to its review. A second change to the same files started meanwhile
   conflicted with the first once either merged. A task that goes back to its
   own open pull request waits only for a task writing in its areas, so two
   open pull requests never wait for each other. A canceled or failed task
   holds no area, even with its pull request left open: no run of Muxxy's
   works on it. A task's areas are its `paths`, from its issue's
   `Paths:` lines. Two areas conflict when they are the same path or one is a
   directory above the other. A task with none takes no area and runs beside
   the others, since each run has its own clone and branch and the merge step
   turns a conflict into a fix run.
   A task that something changed since it was made, such as a start or a wait
   for another issue, then takes its issue's text as it is now
   (planner/refresh.py), once nothing else holds it. So an edit made while it
   waited reaches its run. An issue that is closed, that somebody moved, or
   that cannot be read holds it as `issue`, and one that waits for another
   issue again is blocked by it. All these looks of one pass share
   LOOKS_SECONDS, and the tasks it did not get to come first in the next.
4. It locks the task's areas and starts its RunTask workflow.

While the kill switch is draining, as a deploy that replaces the VM sets it,
a pass admits nothing and gives no slot, but stops nothing: the sandboxes
alive finish, and a run that waits for a slot waits on. A pass first ends a
drain past its end time (drain.py).

Every task a pass does not start has a reason, saved as its hold (holds.py)
with a kind a page can act on, and recorded as `task_held` when the reason
is new or has changed. The Task API serves a queued task's hold as `held`.
With its holds each pass records the minute's demand: the slots held, the
runs and tasks that wait only for a slot, and the tasks in flight (slots.py).
It tells `sandboxes_changed` when any of those, or who holds them, is not as
the last pass told.

Blocked tasks are not queued: the planner queues them once their
dependencies close.
"""

import asyncio
import logging
import math
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Awaitable, Callable

import psycopg
from psycopg.rows import TupleRow

from meta_harness import db, errors, local_repos, outside, passes, said, shown
from meta_harness.tasks import kinds
from meta_harness.tasks import spend as spend_sum
from meta_harness.events.client import stable_event_id
from meta_harness import display
from meta_harness.health import dispatch
from meta_harness.run_service import goal_grants
from meta_harness.run_service import start as run_start
from meta_harness.run_service.sandbox import CONTROL
from meta_harness.scheduler import drain, health_starts, holds, servers, slots
from meta_harness.supervisor import pulls
from meta_harness.scheduler.holds import Hold
from meta_harness.tasks.client import TaskApiError

log = logging.getLogger("meta_harness.scheduler")
# An area no current task takes: a lock from before tasks with no paths took no area, which excludes every
# other task on its repo until it is released.
WHOLE_REPO = "*"
# The longest a stop waits for the record that the kill switch made it.
MARK_SECONDS = 5.0
# The lock row of a task that takes no area: it only counts the task as running.
NO_AREA = ""
# How often a pass deletes old slots and demand.
DAY_SECONDS = 86400.0
# The statuses of a task that ended with its pull request open. A goal sweep watches that pull request and moves the
# task on when it merges (closed) or closes unmerged (canceled): planner/sweep.py.
AT_PULL_REQUEST = ("ready", "review_unresolved")
# How often a pass has the issue of a task it holds for its issue read again: every read is one of its tracker.
ASK_ISSUE_SECONDS = 60.0
# How long all the looks at issues of one pass may take. A pass also stops tasks for the kill switch and gives runs their
# slots, so no slow tracker may keep it. The tasks it did not get to are looked at first by the next pass.
LOOKS_SECONDS = 10.0
# How a task sent back to the queue goes on at its open pull request: to merge it, or through its review loop.
BACK_TO_PULL_REQUEST = pulls.BACK_TO_PULL_REQUEST
# What a running task records just before its next run starts. It keeps the slot it started with then. Any other wait
# (shown.WAITING_KINDS) may last, so its slot goes to someone who can use it now.
BEFORE_A_RUN = ("back_to_review", "back_to_checks", "conflict_resolved", "waiting_for_sandbox")


def takes_issue(task: dict) -> bool:
    """Whether the task takes its issue's text before it starts: one that something changed since it was made, such as a
    start, a wait for another issue or an edit. A new one was made from its issue a moment ago. A merge writes no code,
    and the planner knows which tasks have a text of their own."""
    changed = task.get("updated_at") != task.get("created_at")
    return changed and bool(task.get("goal_id")) and not kinds.of(task) and task.get("resume") != "merge"


@dataclass
class AdmissionResult:
    started: list[str] = field(default_factory=list)
    held: dict[str, str] = field(default_factory=dict)
    released: list[str] = field(default_factory=list)
    canceled: list[str] = field(default_factory=list)


def paths_for(task: dict) -> list[str]:
    """The task's paths, without leading and trailing slashes; none for a task that names no paths."""
    return sorted({p.strip().removeprefix("./").strip("/") for p in task.get("paths") or []} - {""})


def areas_for(task: dict) -> list[str]:
    """The areas a queued task waits on and locks: its paths. None for a task sent back only to merge its reviewed
    pull request: it writes no code, so it waits on no other task's area, and locks none. (Held behind a task
    running in its area, a ready pull request waited for that whole run before it could merge.) Its open pull
    request still holds its paths for the tasks after it (has_open_pull_request)."""
    if task.get("resume") == "merge":
        return []
    return paths_for(task)


def has_open_pull_request(task: dict) -> bool:
    """Whether the task's pull request is open, so its paths stay held until it merges or closes. A task that ended
    `ready` or `review_unresolved` has one, and so does a queued task sent back to it (to merge it, or to its
    review) and a running task once its pull request is recorded. A task started over writes a new change, and its run
    closes the old pull request first: it holds none until its run records the new one (pulls.starting_over). From then
    on it holds the new one, and the Task Manager reads it. A canceled or failed task holds its paths no more, even with
    its pull request left open, since no run works on it."""
    if not task.get("pr_url"):
        return False
    if task.get("status") in AT_PULL_REQUEST:
        return True
    if task.get("status") == "queued":
        return task.get("resume") in BACK_TO_PULL_REQUEST
    return task.get("status") in shown.LIVE and not pulls.starting_over(task)


def _overlap(a: str, b: str) -> bool:
    """The same path, or one a directory above the other."""
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def conflicts(wanted: list[str], held: list[str]) -> bool:
    wanted = [a for a in wanted if a != NO_AREA]
    held = [a for a in held if a != NO_AREA]
    if not wanted or not held:
        return False
    return WHOLE_REPO in wanted or WHOLE_REPO in held or any(_overlap(a, b) for a in wanted for b in held)


def fair_order(
    waiting: list[slots.WaitingRun], queued: list[dict], owner_of: dict[str, str], held: dict[str, int]
) -> Iterator[slots.WaitingRun | dict]:
    """The waiting runs and the queued tasks in the order they are offered a free slot, so that no user takes them all.

    Each next one is of the user who holds the fewest slots, so a user with nothing running comes before one with
    many runs and tasks waiting. A user's runs come before their queued tasks, since a run finishes work under way.
    Runs keep the order they asked in, and tasks the order the queue gave them (priority, then age). A tie between
    users goes to the one whose run has waited longest, else whose task is earliest in the queue. Work of no user,
    such as a deploy's smoke task, is the deployment's own and comes first.

    owner_of: each task's user, by task id; a task missing from it is the deployment's own. held: how many slots each
    user holds. It is read anew for each next one, so a slot the caller gives, and adds to it, counts at once.
    """
    turns: dict[str, list[tuple[tuple[int, int], slots.WaitingRun | dict]]] = {}
    for place, run in enumerate(waiting):
        turns.setdefault(owner_of.get(run.task_id, ""), []).append(((0, place), run))
    for place, task in enumerate(queued):
        turns.setdefault(owner_of.get(task["id"], ""), []).append(((1, place), task))
    for _, own in turns.pop("", []):
        yield own
    while turns:
        user = min(turns, key=lambda who: (held.get(who, 0), turns[who][0][0]))
        yield turns[user].pop(0)[1]
        if not turns[user]:
            del turns[user]


@dataclass
class _Looks:
    """The looks one pass takes at the issues of its tasks. until: when it stops, on the pass's clock. begun: whether it
    took one. found: what came of those it took before the first turn, for the tasks the last pass did not get to."""

    until: float
    begun: bool = False
    found: dict[str, Hold | dict] = field(default_factory=dict)


_UNCHECKED = "Muxxy could not check the task's issue"


class Admission:
    def __init__(
        self,
        tasks: Any,
        goals: Any,
        events: Any,
        start: Callable[[str], Awaitable[None]],
        max_running: int | Callable[[], int] = 2,
        cancel: Callable[[str], Awaitable[None]] | None = None,
        signal: Callable[[str, dict], Awaitable[None]] | None = None,
        health: Callable[[], Awaitable[outside.Health]] | None = None,
        tell_given: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        self.tasks = tasks
        self.goals = goals
        self.events = events
        self.start = start
        self.cancel = cancel
        self.signal = signal
        self.max_running = max_running
        # Which outside systems are down (outside.health): no run is started into one it needs.
        self.health = health or outside.health
        # Tells a workflow, by its id, that the slot its run waits for is given (service.signal_slot_given).
        self.tell_given = tell_given
        # Each task holding a lock, with its goal (None for a task with no goal), from the last release pass.
        self._running_goal: dict[str, str | None] = {}
        # Each task holding a lock, as last read: a hold names it by its name and goal.
        self._holding: dict[str, dict] = {}
        # Tasks whose workflow was sent a cancel that has not taken effect yet (see _stop_running).
        self._canceling: set[str] = set()
        # Tasks the kill switch is stopping whose record of it is not saved yet, each with the try it stopped.
        self._unmarked: dict[str, int] = {}
        # Tasks held for their issue, each with its hold and when the issue is read again.
        self._issue_holds: dict[str, tuple[Hold, float]] = {}
        # The queued tasks whose issue a pass had no time to look at, the longest waiting first.
        self._unreached: list[str] = []
        self.clock: Callable[[], float] = time.monotonic
        # What the last pass found, for when the next is due (until_due): each task it held, the repairs whose start is
        # not confirmed, when a system that is down reads as up if nothing tries it, and when the pass ended.
        self._held: dict[str, Hold] = {}
        self._pending: set[str] = set()
        self._quiet_at: float | None = None
        self._ended = -math.inf
        # The task sandboxes as last told (sandboxes_changed). None before the first pass.
        self._told: slots.InUse | None = None

    def until_due(self) -> float | None:
        """The seconds until a time in the records at which a pass has something to do and no event says so. None while
        there is none. It is asked after each pass (service.py).

        - A drain's end.
        - The end of the slot kept for a first run that did not ask, and of the most time a sandbox may be alive.
        - The end of a grant that no run was recorded for, while a task waits for what its goal has set aside.
        - The next look at the issue of a task held for it, since a tracker sends Muxxy no event, and at a repair System
          health does not let start yet.
        - When a system that is down by what was observed reads as up, so that one piece of work tries it, while tasks
          wait for it."""
        waits_for_grant = {
            hold.detail["goal_id"]
            for hold in self._held.values()
            if hold.kind == "goal_budget" and "granted_usd" in hold.detail
        }
        times = [drain.ends_at(), slots.next_due(self._pending)]
        if waits_for_grant:
            times.append(goal_grants.next_end(waits_for_grant))
        now = datetime.now(UTC)
        left = [(at - now).total_seconds() for at in times if at is not None]
        left += [
            self._issue_due(task_id) - self.clock() for task_id, hold in self._held.items() if hold.kind == "issue"
        ]
        if self._quiet_at is not None and any(hold.kind == "outside" for hold in self._held.values()):
            left.append(self._quiet_at - time.time())
        return min(left, default=None)

    def _issue_due(self, task_id: str) -> float:
        """When the task, held for its issue, is looked at again, on the pass's clock: at once for one the last pass did
        not get to."""
        if task_id in self._unreached:
            return self.clock()
        known = self._issue_holds.get(task_id)
        return known[1] if known else self._ended + ASK_ISSUE_SECONDS

    async def pass_once(self) -> AdmissionResult:
        result = AdmissionResult()
        await passes.part("late drain", lambda: drain.end_late(self.events))
        engaged, draining = await asyncio.to_thread(kill_switch_state)
        await self._stop_running(engaged, result)
        await self._hand_over_messages()
        live = await asyncio.to_thread(dispatch.live)
        found = await health_starts.reconcile(self.goals, _unlock) if live else {}
        pending = self._pending = set(found)
        if pending:
            passes.left_undone()
        await self._release(result, pending)
        # A slot that cannot be freed now is freed at a later pass.
        moved_on = [task_id for task_id, task in self._holding.items() if _waits_elsewhere(task)]
        await passes.part(
            "stale slots", lambda: asyncio.to_thread(slots.free_stale, moved_on, engaged or draining, pending)
        )
        queued = await asyncio.to_thread(self.tasks.list, ["queued"], None, None)
        repairs: set[str] = set()
        if live:
            queued, repairs = await health_starts.screen(self.goals, self.tasks, queued, found)
        if engaged or draining:
            stopped = (
                Hold("kill_switch", "the kill switch is on, so no task starts until an admin turns it off")
                if engaged
                else Hold("draining", "a deploy is under way: no new task starts until it ends")
            )
            # A task being canceled is not waiting to start.
            found.update({task["id"]: stopped for task in queued if not task.get("cancel_requested")})
            await self._save_holds(found, result)
            return result
        down = await self._down()
        if down is not None:
            # A run started now would fail on the system that is down, after spending on the way there. Every
            # queued task waits for it, and is told so in the one sentence about that system. A task in flight takes
            # its own runs up again after an outage, so its waiting runs still get their slots.
            waits = Hold("outside", outside.says(down), {"system": down.id})
            found.update({task["id"]: waits for task in queued if not task.get("cancel_requested")})
            queued = []
        limit = await _read(self.max_running)
        opened = await self._open_pull_requests(queued)
        locked = await asyncio.to_thread(_locks)
        in_flight = {row["task_id"] for row in locked}
        goals: dict[str, dict] = {}
        spend: dict[str, Decimal] = {}
        per_goal: dict[str, int] = {}
        for task_id in in_flight:
            if goal_id := self._running_goal.get(task_id):
                per_goal[goal_id] = per_goal.get(goal_id, 0) + 1
        standing = await asyncio.to_thread(slots.standing)
        places = await asyncio.to_thread(servers.places, standing.on, limit)
        owner_of, held_by = await self._owners(standing, queued, in_flight, goals)

        looks = _Looks(self.clock() + LOOKS_SECONDS)

        async def look(task: dict) -> Hold | dict | None:
            """`_take_issue`, whose new paths count for every task this pass looks at after it."""
            taken = await self._take_issue(task, looks)
            if isinstance(taken, dict) and task["id"] in opened:
                opened[task["id"]] = taken
            return taken

        if places.best() is not None:
            again = {task["id"]: task for task in queued if takes_issue(task)}
            missed, self._unreached = self._unreached, []
            for task in (again[task_id] for task_id in missed if task_id in again):
                taken = await passes.part("a look at a queued task's issue", lambda task=task: look(task))
                if taken is not None:
                    looks.found[task["id"]] = taken

        def took(task_id: str, server: str) -> None:
            """Counts a slot this pass gave, before it looks at who gets the next."""
            places.take(server)
            if who := owner_of.get(task_id):
                held_by[who] = held_by.get(who, 0) + 1

        async def admit(task: dict, server: str | None) -> bool:
            """Starts the task, with its first run's slot on this server, if its goal, its budget, its repo's areas and
            the limit let it; else records why it waits. True when it took a slot. server: None when every slot is in use.
            The task's areas are then only looked at, and the limit holds it when nothing else does."""
            hold = await self._goal_hold(task, goals, spend)
            repair = task["id"] in repairs
            if hold is None:
                hold = self._goal_parallel_hold(task, goals, per_goal)
            if hold is None:
                take = server is not None and not takes_issue(task) and not repair
                hold = await self._take_areas(task, opened, goals, take=take)
            if hold is None and server is not None and takes_issue(task):
                taken = looks.found.get(task["id"]) or await look(task)
                if taken is None:
                    return False
                if isinstance(taken, Hold):
                    hold = taken
                else:
                    task = taken
                    hold = await self._take_areas(task, opened, goals, take=not repair)
            if hold is None and server is None:
                hold = _limit_hold(places.in_use())
            if hold is not None:
                found[task["id"]] = hold
                return False
            assert server is not None, "the limit holds a task that has none"
            intent = None
            if repair:
                intent = await asyncio.to_thread(self.goals.health_start, task, "claim")
                if intent["state"] != "intent":
                    found[task["id"]] = Hold("issue", intent.get("reason", dispatch.CHANGED))
                    return False
                hold = await self._take_areas(task, opened, goals)
                if hold:
                    await asyncio.to_thread(self.goals.health_outcome, intent["claim"], False)
                    found[task["id"]] = hold
                    return False
            try:
                await asyncio.to_thread(slots.keep, task["id"], server)
                if intent is not None:
                    await run_start.repair(task, self.goals, intent["claim"])
                else:
                    await self.start(task["id"])
            except run_start.Unconfirmed:
                passes.left_undone()
                found[task["id"]] = Hold("start_failed", dispatch.PENDING)
                self._pending.add(task["id"])
                if goal_id := task.get("goal_id"):
                    per_goal[goal_id] = per_goal.get(goal_id, 0) + 1
                return True  # The reservation still counts against this pass's remaining capacity.
            except Exception as err:  # noqa: BLE001 - any failure to start: free the area and the slot, and say why
                await asyncio.to_thread(_unlock, task["id"])
                await passes.part("unused slot", lambda: asyncio.to_thread(slots.drop_kept, task["id"]))
                if intent is not None:
                    found[task["id"]] = Hold("issue", str(err))
                    await passes.part(
                        "unused repair claim",
                        lambda: asyncio.to_thread(self.goals.health_outcome, intent["claim"], False),
                    )
                    return False
                passes.left_undone()
                system = outside.classify(err) or (
                    outside.BY_ID["temporal"] if type(err).__module__.startswith("temporalio") else None
                )
                if system is not None:
                    # What starts runs did not answer: counted against that system, and said as a wait on it.
                    outside.gave_up(system, str(err))
                    found[task["id"]] = Hold("outside", outside.says(system), {"system": system.id})
                    return False
                found[task["id"]] = Hold(
                    "start_failed", f"the task's run did not start: {err}. The scheduler tries again by itself"
                )
                return False
            outside.worked("temporal")
            in_flight.add(task["id"])
            self._running_goal[task["id"]] = task.get("goal_id")
            # A task held behind this one later in the pass names it as the next passes will.
            self._holding[task["id"]] = task
            if task.get("goal_id"):
                per_goal[task["goal_id"]] = per_goal.get(task["goal_id"], 0) + 1
            self.events.emit(
                "task_admitted",
                {"repo": task["repo"], "areas": areas_for(task)},
                task_id=task["id"],
                actor="scheduler",
                # Once for each time the task joins the queue: a retried task is admitted again, and that admission
                # is its own event, as task_unblocked's is.
                event_id=stable_event_id("task_admitted", task["id"], since=task.get("status_changed_at")),
            )
            result.started.append(task["id"])
            return True

        for turn in fair_order(standing.waiting, queued, owner_of, held_by):
            # A deploy's smoke task runs whatever is running, and takes none of the slots: it is tiny, and the deploy
            # waits on it.
            if isinstance(turn, slots.WaitingRun):
                server = CONTROL if turn.smoke else places.best(turn.was_on, *turn.not_on)
                if server is not None and await self._give_slot(turn, server) and not turn.smoke:
                    took(turn.task_id, server)
                continue
            task = turn
            if task["id"] in in_flight:
                continue
            smoke = task.get("task_type") == "smoke"
            if not smoke and not await self._goal_read(task.get("goal_id"), goals):
                passes.left_undone()
                found[task["id"]] = Hold(
                    "goal_unread",
                    f"Muxxy could not read goal {task['goal_id']}, so it does not know whether this task may start. "
                    "The scheduler tries again by itself",
                    {"goal_id": task["goal_id"]},
                )
                continue
            # A task that cannot be looked at must not keep the runs after it from their slots: a task in flight
            # needs this pass for its next run. The failure is recorded under the part's name, and the pass goes on.
            server = CONTROL if smoke else places.best()
            started = await passes.part("a queued task's turn", lambda task=task, server=server: admit(task, server))
            if started is None:
                found.setdefault(
                    task["id"],
                    Hold("start_failed", "the scheduler could not look at this task. It tries again by itself"),
                )
            elif started and server is not None and not smoke:
                took(task["id"], server)
        self._issue_holds = {task_id: kept for task_id, kept in self._issue_holds.items() if task_id in found}
        await self._save_holds(found, result, limit)
        return result

    async def _give_slot(self, run: slots.WaitingRun, server: str) -> bool:
        """Gives a waiting run its slot on this server and tells its workflow. True when it still waited. A workflow
        that cannot be told finds the slot given when it asks again, so the pass does not try twice."""
        if not await asyncio.to_thread(slots.give, run.run_id, server):
            return False
        if run.was_on:
            servers.tell_moved(self.events, run.run_id, run.task_id, run.was_on, server)
        if self.tell_given is not None and run.workflow_id:
            try:
                await self.tell_given(run.workflow_id, run.run_id)
            except Exception as err:  # noqa: BLE001 - the run asks again by itself
                log.warning(
                    "could not tell run %s that its sandbox slot is given: %s",
                    run.run_id,
                    err,
                    extra={"problem": "outside"},
                )
        return True

    async def _down(self) -> outside.System | None:
        """The first system a run needs that is down now; None when all are up or that cannot be read."""
        self._quiet_at = None
        try:
            health = await self.health()
            down = health.first_down(outside.RUN_NEEDS)
            self._quiet_at = health.of(down).quiet_at if down else None
            return down
        except Exception as err:  # noqa: BLE001 - nothing waits on a guess
            log.warning(
                "which outside systems are down could not be read, so all are taken as up: %s",
                err,
                extra={"problem": "outside"},
            )
            return None

    async def _save_holds(self, found: dict[str, Hold], result: AdmissionResult, limit: int | None = None) -> None:
        """Saves why each task this pass did not start waits, and records task_held for each reason that is new
        or has changed. A task the pass started, or that is queued no longer, has no hold any more. The minute's
        demand is saved with them, and told when it changed. limit: the most sandboxes at once, when the pass read it to
        admit by."""
        self._held, self._ended = found, self.clock()
        result.held.update({task_id: hold.reason for task_id, hold in found.items()})
        if limit is None:
            limit = await passes.part("demand limit", lambda: _read(self.max_running))
        saved = await passes.part("demand", lambda: asyncio.to_thread(_save_with_demand, found, limit))
        if saved is None:
            # The demand could not be recorded, which undid the holds saved with it: they are saved on their own.
            saved = await asyncio.to_thread(holds.save, found), False, None
        changed, new_minute, in_use = saved
        for task_id in changed:
            hold = found[task_id]
            self.events.emit(
                "task_held", {"reason": hold.reason, "kind": hold.kind}, task_id=task_id, actor="scheduler"
            )
        if in_use is not None and in_use != self._told:
            self._told = in_use
            self.events.emit(
                "sandboxes_changed",
                {
                    "alive": len(in_use.held),
                    "waiting": len(in_use.waiting),
                    "in_flight": in_use.in_flight,
                    "slots": in_use.slots,
                },
                actor="scheduler",
            )
        if new_minute:
            # Asked once a minute, not every pass.
            await passes.when_due("old slots", DAY_SECONDS, lambda: asyncio.to_thread(slots.delete_old))

    async def _hand_over_messages(self) -> None:
        """Hands each operator message to its task's RunTask workflow as a signal, then marks it delivered. One
        that cannot be sent waits for a later pass."""
        if self.signal is None or not hasattr(self.tasks, "pending_messages"):
            return
        for message in await asyncio.to_thread(self.tasks.pending_messages):
            try:
                await self.signal(
                    message["task_id"],
                    {"message_id": message["id"], "text": message["body"], "when": message["deliver"]},
                )
            except Exception as err:  # noqa: BLE001 - a later pass tries again
                passes.left_undone()
                log.warning(
                    "could not hand message %s to %s: %s",
                    message["id"],
                    message["task_id"],
                    err,
                    extra={"problem": "outside"},
                )
                continue
            await asyncio.to_thread(self.tasks.mark_delivered, message["id"])

    async def _stop_running(self, engaged: bool, result: AdmissionResult) -> None:
        """Cancels the RunTask workflow of each task that has a cancel request, a taken-over one included, or of
        every running task while the kill switch is on. The workflow stops pi and marks the task canceled.

        A task the kill switch stops is recorded as such first, so nothing but a person starts it again. A
        record that cannot be saved does not hold up the stop: it is saved at a later pass."""
        if self.cancel is None:
            return
        # Tasks whose workflow runs are read on their own, so no queue, however long, keeps one from being stopped.
        # Every status a cancel flags is read (shown.LIVE): one left out keeps its flag and its run.
        running = await asyncio.to_thread(self.tasks.list, list(shown.LIVE), None, None)
        running += await asyncio.to_thread(self.tasks.list, ["queued"], None, None)
        to_stop = [t for t in running if engaged and t["status"] == "running" or t.get("cancel_requested")]
        # A cancel is sent once per stop, not once per task: a task that was stopped, then retried under the
        # same id, is stopped again when asked. It leaves this set once it no longer needs stopping.
        self._canceling &= {t["id"] for t in to_stop}
        if engaged:
            for task in to_stop:
                if task["id"] not in self._canceling and not task.get("cancel_requested"):
                    self._unmarked[task["id"]] = int(task.get("retries") or 0)
        await self._mark_stopped()
        for task in to_stop:
            if task["id"] in self._canceling:
                continue
            try:
                await self.cancel(task["id"])
            except Exception as err:  # noqa: BLE001 - a later pass tries again
                passes.left_undone()
                log.warning("could not cancel %s: %s", task["id"], err, extra={"problem": "outside"})
                continue
            self._canceling.add(task["id"])
            result.canceled.append(task["id"])

    async def _mark_stopped(self) -> None:
        """Saves which tasks the kill switch stopped, all at once and for MARK_SECONDS at most, so a task
        service that is slow to answer does not delay the stop."""

        async def mark(task_id: str, retries: int) -> None:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self.tasks.stopped_by_switch, task_id, retries), timeout=MARK_SECONDS
                )
            except Exception as err:  # noqa: BLE001 - a later pass tries again
                passes.left_undone()
                log.warning(
                    "could not record that the kill switch stopped %s: %s",
                    task_id,
                    err or type(err).__name__,
                    extra={"problem": "outside"},
                )
                return
            self._unmarked.pop(task_id, None)

        await asyncio.gather(*(mark(task_id, retries) for task_id, retries in list(self._unmarked.items())))

    async def _release(self, result: AdmissionResult, pending: set[str]) -> None:
        """Frees the lock rows of tasks no longer queued or running, and of those put back in the queue since they
        started (_sent_back)."""
        running: dict[str, str | None] = {}
        holding: dict[str, dict] = {}
        started = {row["task_id"]: row["acquired_at"] for row in await asyncio.to_thread(_locks)}
        for task_id, started_at in started.items():
            try:
                task = await asyncio.to_thread(self.tasks.get, task_id)
            except Exception:  # noqa: BLE001 - keep the lock until the task can be read
                passes.left_undone()
                running[task_id] = self._running_goal.get(task_id)
                continue
            if task_id in pending or (task["status"] in ("queued", *shown.LIVE) and not _sent_back(task, started_at)):
                running[task_id] = task.get("goal_id")
                # Every task holding a lock counts as running, one in its review loop too (checks, reviews and short
                # fix runs). A hold names it from what is read here, and its open pull request holds its paths.
                holding[task_id] = task
            else:
                await asyncio.to_thread(_unlock, task_id)
                result.released.append(task_id)
        self._running_goal = running
        self._holding = holding

    async def _open_pull_requests(self, queued: list[dict]) -> dict[str, dict]:
        """Every task whose pull request is open, by id: running in its review loop, queued to go back to it, or
        waiting on it (`ready`, `review_unresolved`). Their paths stay held until it merges or closes."""
        waiting = await asyncio.to_thread(self.tasks.list, list(AT_PULL_REQUEST), None, None)
        return {
            task["id"]: task for task in [*self._holding.values(), *queued, *waiting] if has_open_pull_request(task)
        }

    async def _take_areas(self, task: dict, opened: dict[str, dict], goals: dict, take: bool = True) -> Hold | None:
        """Locks the task's areas, or says which tasks hold them: a task writing in them, and, for a task that
        writes a new change, a task whose pull request on them is open, in any goal. A task that goes back to its
        own open pull request waits only for a writer: two open pull requests waiting for each other would never
        start. With take False it locks nothing, for a task that cannot start in this pass."""
        areas = areas_for(task)
        repo = task["repo"].lower()
        reviewed: dict[str, list[str]] = {}
        if areas and not has_open_pull_request(task):
            for other in opened.values():
                paths = paths_for(other)
                if other["id"] != task["id"] and other["repo"].lower() == repo and conflicts(areas, paths):
                    reviewed[other["id"]] = paths
        # The rows of a task with its pull request open count no writer: its pull request holds its paths above.
        writing = await asyncio.to_thread(_lock, task["id"], repo, areas, set(opened), take and not reviewed)
        if not writing and not reviewed:
            return None
        about = {**self._holding, **opened}
        names = {holder: await self._name(holder, about.get(holder), goals) for holder in {*writing, *reviewed}}
        hold = _area_hold(repo, areas, writing, reviewed, names)
        goal_of = {
            holder: about[holder]["goal_id"]
            for holder in hold.detail["holders"]
            if about.get(holder, {}).get("goal_id")
        }
        if goal_of:
            hold.detail["goals"] = goal_of
        if reviewed:
            hold.detail["pull_requests"] = {holder: opened[holder]["pr_url"] for holder in sorted(reviewed)}
        return hold

    async def _take_issue(self, task: dict, looks: _Looks) -> Hold | dict | None:
        """Has the task take its issue's text as it is now, and returns the task as it then is, or why its issue holds
        it. None for a task that is not queued any more: an issue it waits for blocks it now, or somebody ended it.
        looks: what is left of the pass's time for this. A task it is too short for waits for the next pass, and one that
        had all of it to itself is looked at again as late as any that its issue holds."""
        known = self._issue_holds.get(task["id"])
        if known is not None and self.clock() < known[1]:
            return known[0]
        self._issue_holds.pop(task["id"], None)
        anew = task.get("resume") not in BACK_TO_PULL_REQUEST
        first, left = not looks.begun, looks.until - self.clock()
        looks.begun = True
        try:
            # Whoever pressed the step said yes to where its issue stood then, and the planner kept that (refresh.py).
            found = await asyncio.wait_for(asyncio.to_thread(self.goals.refresh, task["id"], anew, False), left)
        except TimeoutError:
            if not first:
                return self._not_reached(task)
            return self._hold_for_issue(task, f"{_UNCHECKED} in time. The scheduler tries again by itself")
        except TaskApiError as err:
            if err.status == 404:
                # A planner from before it could be asked, as during a deploy: the task runs from the text it has.
                return task
            return self._hold_for_issue(task, f"{err.detail} The scheduler tries again by itself")
        except errors.OutsideError as err:
            log.warning(
                "the issue of task %s could not be checked before it starts: %s",
                task["id"],
                err,
                extra={"problem": "outside"},
            )
            return self._hold_for_issue(task, f"{_UNCHECKED}. The scheduler tries again by itself")
        if found["state"] == "held":
            return self._hold_for_issue(task, f"The task has not started: {found['why']}")
        if found["state"] != "go":
            return None
        if not found["written"]:
            return task
        now = await asyncio.to_thread(self.tasks.get, task["id"])
        return now if now["status"] == "queued" else None

    def _not_reached(self, task: dict) -> Hold:
        self._unreached.append(task["id"])
        return Hold(
            "issue", "The scheduler has not checked the task's issue yet. It looks at this task first next time"
        )

    def _hold_for_issue(self, task: dict, reason: str) -> Hold:
        hold = Hold("issue", reason)
        self._issue_holds[task["id"]] = (hold, self.clock() + ASK_ISSUE_SECONDS)
        return hold

    async def _name(self, task_id: str, task: dict | None, goals: dict) -> str:
        """A task as a hold names it: its name or title, quoted, with its goal's title. Its id when it was not read,
        and its goal's id when the goal cannot be read."""
        if task is None:
            return task_id
        label = shown.task_name(task, unnamed="")
        named = f'"{label}"' if label else task_id
        goal_id = task.get("goal_id")
        if not goal_id:
            return named
        goal = goals.get(goal_id)
        if goal is None and self.goals is not None:
            try:
                goal = goals[goal_id] = await asyncio.to_thread(self.goals.get, goal_id)
            except Exception:  # noqa: BLE001 - its id names the goal
                goal = None
        title = (goal or {}).get("title")
        return f'{named} in goal "{title}"' if title else f"{named} in goal {goal_id}"

    async def _owners(
        self, standing: slots.Standing, queued: list[dict], in_flight: set[str], goals: dict
    ) -> tuple[dict[str, str], dict[str, int]]:
        """Whose each queued task and each waiting run's task is, and how many slots each user holds, for users to
        take turns by (fair_order). A task's user is its goal's owner. A goal that cannot be read leaves its task
        the deployment's own for this pass, which only moves it forward: its own hold says why it cannot start."""
        if self.goals is None:
            return {}, {}

        async def owner(goal_id: str | None) -> str:
            if not goal_id:
                return ""
            if goal_id not in goals:
                try:
                    goals[goal_id] = await asyncio.to_thread(self.goals.get, goal_id)
                except Exception:  # noqa: BLE001 - the task's own goal hold reports it
                    return ""
            goal = goals[goal_id]
            return str(goal.get("owner") or goal.get("created_by") or "").lower()

        owner_of = {task["id"]: await owner(task.get("goal_id")) for task in queued if task["id"] not in in_flight}
        held: dict[str, int] = {}
        for task_id in {*(task_id for task_id in standing.held if task_id), *(run.task_id for run in standing.waiting)}:
            owner_of[task_id] = who = await owner(self._running_goal.get(task_id))
            if who and (count := standing.held.get(task_id)):
                held[who] = held.get(who, 0) + count
        return owner_of, held

    async def _goal_read(self, goal_id: str | None, goals: dict) -> bool:
        """Reads the task's goal into this pass's goals, for its holds; False when it cannot be read, so whether
        the task may start is not known. A task with no goal has none to read."""
        if not goal_id or self.goals is None or goal_id in goals:
            return True
        try:
            goals[goal_id] = await asyncio.to_thread(self.goals.get, goal_id)
        except Exception:  # noqa: BLE001 - the task waits with goal_unread, and the next pass reads it again
            return False
        return True

    def _goal_parallel_hold(self, task: dict, goals: dict, per_goal: dict[str, int]) -> Hold | None:
        """Why the task waits for its goal's own parallel limit, when the goal sets one and runs that many."""
        goal_id = task.get("goal_id")
        limit = (goals.get(goal_id) or {}).get("max_parallel") if goal_id else None
        if limit is not None and per_goal.get(goal_id, 0) >= int(limit):
            holders = sorted(t for t, g in self._running_goal.items() if g == goal_id)
            return Hold(
                "goal_parallel",
                f"goal {goal_id} has {_tasks(per_goal[goal_id])} running, the most it runs at once. This one starts "
                "when one ends",
                {"goal_id": goal_id, "holders": holders},
            )
        return None

    async def _goal_hold(self, task: dict, goals: dict, spend: dict) -> Hold | None:
        goal_id = task.get("goal_id")
        if not goal_id or self.goals is None:
            return None
        if goal_id not in goals:
            goals[goal_id] = await asyncio.to_thread(self.goals.get, goal_id)
        goal = goals[goal_id]
        # A goal in planning runs one kind of task: the planning task that drafts its issues. A goal reviewing its
        # document runs only that document's review runs and the task of its fix (`_while_reviewing`).
        planning = goal["status"] == "planning" and task.get("task_type") == "plan"
        planning = planning or (goal["status"] == "reviewing" and _while_reviewing(task))
        # A goal stopped by its budget that the budget policy no longer stops: its next sweep makes it active.
        if goal["status"] == "budget_exhausted" and goal.get("budget_policy") == "track":
            return Hold("goal_status", f"goal {goal_id} is starting again", {"goal_id": goal_id, "status": "active"})
        if goal["status"] == "budget_exhausted":
            return Hold(
                "goal_budget",
                f"goal {goal_id} has spent its budget. Raise the budget to carry on",
                {"goal_id": goal_id},
            )
        if goal["status"] != "active" and not planning:
            return Hold(
                "goal_status", f"goal {goal_id} is {goal['status']}", {"goal_id": goal_id, "status": goal["status"]}
            )
        # No blocking line: the goal only warns at its budget, or the budget policy only tracks spend.
        if goal.get("max_usd") is None or ("budget_block_at" in goal and goal["budget_block_at"] is None):
            return None
        if goal_id not in spend:
            spend[goal_id] = await asyncio.to_thread(self._goal_spend, goal_id, goal)
        spent, granted = spend[goal_id]
        # The planner works the blocking line out; one from before it did blocks at the budget.
        line = Decimal(goal.get("budget_block_at") or goal["max_usd"])
        detail = {"goal_id": goal_id, "spent_usd": str(spent), "max_usd": str(goal["max_usd"])}
        if spent >= line:
            return Hold(
                "goal_budget",
                f"goal {goal_id} spent {display.money(spent)} of its {display.money(goal['max_usd'])} budget, and stops at {display.money(line)}",
                detail,
            )
        # Nothing is left to grant a new task's run: it would start only to wait. It is admitted once a run
        # under way is recorded and gives back what it did not spend.
        if spent + granted >= line:
            return Hold(
                "goal_budget",
                f"goal {goal_id} spent {display.money(spent)} of its {display.money(goal['max_usd'])} budget and has set aside "
                f"{display.money(granted)} for the runs under way. Together that reaches {display.money(line)}, where the goal stops. This "
                "task starts when one of those runs ends having spent less, or when you raise the goal's budget",
                detail | {"granted_usd": str(granted)},
            )
        return None

    def _goal_spend(self, goal_id: str, goal: dict) -> tuple[Decimal, Decimal]:
        """What the goal's runs spent that its budget counts (tasks.spend.goal_spent), and what it has granted to
        its running tasks' runs that are not recorded yet (run_service.goal_grants)."""
        tasks = self.tasks.list(None, goal_id, None)
        total = spend_sum.goal_spent(goal_id, goal, tasks, self.events.read)
        running = [task["id"] for task in tasks if task["status"] == "running"]
        with db.session(autocommit=True) as conn:
            granted = goal_grants.outstanding(conn, goal_id, running)
        return total, granted


async def _read(limit: int | Callable[[], int]) -> int:
    """A limit given as a number, or read each pass from the function that reads the task policy."""
    return limit if isinstance(limit, int) else await asyncio.to_thread(limit)


def _while_reviewing(task: dict) -> bool:
    """Whether a goal reviewing its document runs the task while it holds every other: a review of its document
    (planner/document_review.py) or its fix (planner/document_improve.py), with that task's own review and fix runs.
    The task's kind says which (kinds.WHILE_REVIEWING)."""
    return kinds.of(task) in kinds.WHILE_REVIEWING


def _sent_back(task: dict, started_at: datetime) -> bool:
    """Whether the task was put back in the queue after the start that took its lock, as the Task Manager does with one
    whose run is lost (supervisor). Until that start reaches its workflow, a task is queued since before it."""
    since = task.get("status_changed_at")
    return task["status"] == "queued" and bool(since) and datetime.fromisoformat(str(since)) > started_at


def _waits_elsewhere(task: dict) -> bool:
    """Whether a task in flight waits on something other than a sandbox, such as its budget, its pull request's checks
    or its paused goal, so it is not about to start a run."""
    if shown.waits_on_person(task):
        return True
    kind = task.get("reason_kind")
    return task.get("status") == "running" and kind in shown.WAITING_KINDS and kind not in BEFORE_A_RUN


def _limit_hold(in_use: int) -> Hold:
    """Why a task waits when every sandbox is in use and nothing else holds it, in the words a person reads."""
    detail = {"sandboxes": in_use}
    # The kind's name is from before System health's slots: see holds.KINDS.
    return Hold("system_parallel", said.waits_served(None, "system_parallel", detail)["text"], detail)


def _save_with_demand(found: dict[str, Hold], limit: int | None) -> tuple[list[str], bool, slots.InUse]:
    """Saves a pass's holds and the minute's demand in one transaction, so the two never disagree. Returns the tasks
    whose reason is new or changed, whether the pass began the minute, and the task sandboxes as it leaves them."""
    waiting = sum(1 for hold in found.values() if hold.kind == "system_parallel")
    with db.session(autocommit=True) as conn, conn.transaction():
        changed, in_flight = holds.save_in(conn, found), _running(conn)
        began = slots.record_demand(conn, waiting, in_flight, limit)
        return changed, began, slots.in_use_now(conn, in_flight, limit)


def _running(conn: psycopg.Connection) -> int:
    """How many tasks are in flight, a deploy's smoke task left out: it is not work an operator would stop, and no
    demand for a larger VM. Every admitted task holds at least one area lock row."""
    row = conn.execute(
        "SELECT count(DISTINCT task_id) FROM scheduler.repo_area_lock WHERE repo <> %s",
        (str(local_repos.smoke_repo()).lower(),),
    ).fetchone()
    return int(row[0]) if row else 0


def _tasks(count: int) -> str:
    """A count of tasks as a person says it: 1 task, 2 tasks."""
    return f"{count} task{'' if count == 1 else 's'}"


def kill_switch_engaged() -> bool:
    return kill_switch_state()[0]


def kill_switch_state() -> tuple[bool, bool]:
    """Whether the kill switch is on, and whether the scheduler is draining."""
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT engaged, draining FROM scheduler.kill_switch WHERE id = 1").fetchone()
    return (bool(row and row[0]), bool(row and row[1]))


def kill_switch() -> dict:
    """The switch, and how many tasks run now: every admitted task holds at least one area lock row, so the
    console offers Stop everything only while there is something to stop. A deploy's smoke task is not counted."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT engaged, changed_by, reason, changed_at, draining, drain_until FROM scheduler.kill_switch "
            "WHERE id = 1"
        ).fetchone()
        # With only a deploy's smoke task running, nothing is running, and the console's Stop everything stays away.
        # It showed after every deploy.
        running = _running(conn)
    assert row is not None, "its migration wrote the switch's one row"
    return {
        "engaged": row[0],
        "changed_by": row[1],
        "reason": row[2],
        "changed_at": row[3].isoformat(),
        "draining": row[4],
        # When the drain ends by itself. None while nothing drains, and for a drain only a person ends.
        "drain_until": row[5].isoformat() if row[5] else None,
        "running": running,
    }


def set_draining(draining: bool, changed_by: str, reason: str | None, until: datetime | None = None) -> dict:
    """Starts or ends a drain, whoever set it: no new task is admitted, and running ones finish. engaged is left as it
    is. until: when a drain that starts ends by itself. None: a person ends it."""
    drain.change(draining, changed_by, reason, until)
    return kill_switch()


def set_kill_switch(engaged: bool, changed_by: str, reason: str | None) -> dict:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.kill_switch SET engaged = %s, changed_by = %s, reason = %s, changed_at = now() WHERE id = 1",
            (engaged, changed_by, reason),
        )
    return kill_switch()


def _locks() -> list[dict]:
    with db.session(autocommit=True) as conn:
        rows = conn.execute("SELECT task_id, repo, area, acquired_at FROM scheduler.repo_area_lock").fetchall()
    return [{"task_id": r[0], "repo": r[1], "area": r[2], "acquired_at": r[3]} for r in rows]


def _lock(
    task_id: str, repo: str, areas: list[str], published: set[str] | frozenset[str] = frozenset(), take: bool = True
) -> dict[str, list[str]]:
    """Locks the task's areas, or returns the tasks writing in them, each with the areas it holds. A task in
    `published` has its pull request open: its rows count no writer. With take False the areas are only looked
    at, for a task another holder keeps waiting."""
    repo = repo.lower()
    with db.session(autocommit=True) as conn, conn.transaction():
        # One admission pass at a time per repo, so two schedulers never lock the same area.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (repo,))
        held: dict[str, list[str]] = {}
        for holder, area in conn.execute(
            "SELECT task_id, area FROM scheduler.repo_area_lock WHERE repo = %s AND task_id <> %s", (repo, task_id)
        ).fetchall():
            if holder not in published:
                held.setdefault(holder, []).append(area)
        writing = {holder: holder_areas for holder, holder_areas in held.items() if conflicts(areas, holder_areas)}
        if writing or not take:
            return writing
        # A task with no area still holds one row, so it counts as running.
        for area in areas or [NO_AREA]:
            # A lock never expires: a pass frees it once its task is no longer in flight (_release). The column is from
            # when each pass renewed every lock.
            conn.execute(
                "INSERT INTO scheduler.repo_area_lock (task_id, repo, area, expires_at) "
                "VALUES (%s, %s, %s, 'infinity') ON CONFLICT (task_id, area) DO NOTHING",
                (task_id, repo, area),
            )
    return {}


def _area_hold(
    repo: str,
    areas: list[str],
    writing: dict[str, list[str]],
    reviewed: dict[str, list[str]],
    names: dict[str, str],
) -> Hold:
    """Why a task waits for its repo area: the tasks writing in it, then the tasks whose pull request on it is open,
    each named, in a fixed order. Naming only the first one found made the reason flip between holders from one
    pass to the next, and each flip was recorded as a new hold."""
    where = f"in {repo}{' (' + ', '.join(areas) + ')' if areas else ''}"
    said: list[str] = []
    until: list[str] = []
    if writing:
        one = len(writing) == 1
        said.append(f"{_named(writing, names)} {'is' if one else 'are'} changing the same files {where}")
        until.append("it finishes" if one else "they finish")
    if reviewed:
        one = len(reviewed) == 1
        opened = "has a pull request open" if one else "have pull requests open"
        said.append(f"{_named(reviewed, names)} {opened} on the same files{'' if writing else ' ' + where}")
        until.append("that pull request merges or closes" if one else "those pull requests merge or close")
    return Hold(
        "repo_area",
        f"{', and '.join(said)}. This task starts when {' and '.join(until)}",
        {
            "holders": sorted({*writing, *reviewed}),
            "paths": areas,
            "held_paths": sorted({a for held in (*writing.values(), *reviewed.values()) for a in held if a}),
        },
    )


def _named(holders: dict[str, list[str]], names: dict[str, str]) -> str:
    """The holders as a hold names them, in the order of their ids."""
    return ", ".join(names.get(holder, holder) for holder in sorted(holders))


def _unlock(task_id: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.repo_area_lock WHERE task_id = %s", (task_id,))


def admitted(conn: psycopg.Connection) -> list[TupleRow]:
    """The id of each task a place is held for: its workflow was started."""
    return conn.execute("SELECT DISTINCT task_id FROM scheduler.repo_area_lock").fetchall()
