"""Admission: which queued tasks start now.

Every MH_ADMISSION_SECONDS the meta-harness scheduler runs one admission pass:

1. It releases the repo-area locks of tasks that are no longer queued or
   running, and renews the rest by LOCK_TTL, so a review loop that runs for
   hours keeps its lock. A lock row is a task slot in use: a task that ends
   `ready` or `review_unresolved` gives its row back, and its open pull
   request keeps its paths (step 3).
2. It takes queued tasks by priority, then age, in two lanes. A sysadmin
   goal's task starts while fewer such tasks hold locks than the task
   policy's system_parallel, and every other task while fewer others hold
   locks than its max_parallel. A sysadmin goal's task never takes a user's
   slot. Both limits are read each pass, so a saved change applies at the
   next one.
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
4. It locks the task's areas and starts its RunTask workflow.

While the kill switch is draining, as a deploy that replaces the VM sets it,
a pass admits nothing but stops nothing: running tasks finish.

Every task a pass does not start has a reason, saved as its hold (holds.py)
with a kind a page can act on, and recorded as `task_held` when the reason
is new or has changed. The Task API serves a queued task's hold as `held`.

Blocked tasks are not queued: the planner queues them once their
dependencies close.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any, Awaitable, Callable

from meta_harness import db, local_repos, outside, owners, shown
from meta_harness.tasks import spend as spend_sum
from meta_harness.events.client import stable_event_id
from meta_harness.money import usd
from meta_harness.scheduler import holds
from meta_harness.supervisor import pulls
from meta_harness.scheduler.holds import Hold

log = logging.getLogger("meta_harness.scheduler")
# An area no current task takes: a lock from before tasks with no paths took no area, which excludes every
# other task on its repo until it is released.
WHOLE_REPO = "*"
# The longest a stop waits for the record that the kill switch made it.
MARK_SECONDS = 5.0
# The lock row of a task that takes no area: it only counts the task as running.
NO_AREA = ""
LOCK_TTL = timedelta(hours=6)
# The task slots a task runs in: a sysadmin goal's in the task policy's system_parallel, any other in its
# max_parallel.
USER_LANE = "user"
SYSTEM_LANE = "system"
# The statuses of a task that ended with its pull request open. A goal sweep watches that pull request and moves the
# task on when it merges (closed) or closes unmerged (canceled): planner/sweep.py.
AT_PULL_REQUEST = ("ready", "review_unresolved")
# How a task sent back to the queue goes on at its open pull request: to merge it, or through its review loop.
BACK_TO_PULL_REQUEST = pulls.BACK_TO_PULL_REQUEST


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
    review) and a running task once its pull request is recorded. A task started over (`restart`) writes a new
    change, and its run closes the old pull request first: it holds none until its run records the new one. That
    record ends its `restart` (tasks/store.py set_status), so from then on it holds the new one, and the Task
    Manager reads it. A canceled or failed task holds its paths no more, even with its pull request left open,
    since no run works on it."""
    if not task.get("pr_url"):
        return False
    if task.get("status") in AT_PULL_REQUEST:
        return True
    if task.get("status") == "queued":
        return task.get("resume") in BACK_TO_PULL_REQUEST
    return task.get("status") in shown.LIVE and task.get("resume") != "restart"


def _overlap(a: str, b: str) -> bool:
    """The same path, or one a directory above the other."""
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def conflicts(wanted: list[str], held: list[str]) -> bool:
    wanted = [a for a in wanted if a != NO_AREA]
    held = [a for a in held if a != NO_AREA]
    if not wanted or not held:
        return False
    return WHOLE_REPO in wanted or WHOLE_REPO in held or any(_overlap(a, b) for a in wanted for b in held)


def fair_order(queued: list[dict], owner_of: dict[str, str], running: dict[str, int]) -> list[dict]:
    """The queued tasks in the order they are considered, so that no user takes every free slot.

    Each next task is the first waiting task of the user who has the fewest tasks running or already picked,
    so users take turns and a user who queues 20 tasks does not delay a user who queues one. A user's own
    tasks keep the order the queue gave them (priority, then age), and a tie between users goes to the task
    earlier in the queue. A task of no user, such as a deploy's smoke task, is the deployment's own and comes
    first. With one user the order is the queue's own.

    owner_of: each task's user, by task id; a task missing from it is the deployment's own. running: how many
    tasks each user has running now.
    """
    own = [task for task in queued if not owner_of.get(task["id"])]
    waiting: dict[str, list[tuple[int, dict]]] = {}
    for place, task in enumerate(queued):
        if owner := owner_of.get(task["id"]):
            waiting.setdefault(owner, []).append((place, task))
    counts = {owner: running.get(owner, 0) for owner in waiting}
    ordered = list(own)
    while waiting:
        owner = min(waiting, key=lambda o: (counts[o], waiting[o][0][0]))
        ordered.append(waiting[owner].pop(0)[1])
        counts[owner] += 1
        if not waiting[owner]:
            del waiting[owner]
    return ordered


class Admission:
    def __init__(
        self,
        tasks: Any,
        goals: Any,
        events: Any,
        start: Callable[[str], Awaitable[None]],
        max_running: int | Callable[[], int] = 2,
        system_running: int | Callable[[], int] = 0,
        cancel: Callable[[str], Awaitable[None]] | None = None,
        signal: Callable[[str, dict], Awaitable[None]] | None = None,
        health: Callable[[], Awaitable[outside.Health]] | None = None,
    ) -> None:
        self.tasks = tasks
        self.goals = goals
        self.events = events
        self.start = start
        self.cancel = cancel
        self.signal = signal
        self.max_running = max_running
        # The slots kept for sysadmin goals' tasks, beyond max_running: the task policy's system_parallel. Their
        # tasks run only in these.
        self.system_running = system_running
        # Which outside systems are down (outside.health): no run is started into one it needs.
        self.health = health or outside.health
        # Each task holding a lock, with its goal (None for a task with no goal), from the last release pass.
        self._running_goal: dict[str, str | None] = {}
        # Each task holding a lock, as last read: a hold names it by its name and goal.
        self._holding: dict[str, dict] = {}
        # Tasks whose workflow was sent a cancel that has not taken effect yet (see _stop_running).
        self._canceling: set[str] = set()
        # Tasks the kill switch is stopping whose record of it is not saved yet, each with the try it stopped.
        self._unmarked: dict[str, int] = {}

    async def pass_once(self) -> AdmissionResult:
        result = AdmissionResult()
        engaged, draining = await asyncio.to_thread(kill_switch_state)
        await self._stop_running(engaged, result)
        await self._hand_over_messages()
        await self._release_and_renew(result)
        queued = await asyncio.to_thread(self.tasks.list, ["queued"], None, None)
        found: dict[str, Hold] = {}
        if engaged or draining:
            stopped = (
                Hold("kill_switch", "the kill switch is on, so no task starts until an admin turns it off")
                if engaged
                else Hold("draining", "a deploy is under way: no new task starts until it ends")
            )
            # A task being canceled is not waiting to start.
            found = {task["id"]: stopped for task in queued if not task.get("cancel_requested")}
            await self._save_holds(found, result)
            return result
        down = await self._down()
        if down is not None:
            # A run started now would fail on the system that is down, after spending on the way there. Every
            # queued task waits for it, and is told so in the one sentence about that system.
            waits = Hold("outside", outside.says(down), {"system": down.id})
            found = {task["id"]: waits for task in queued if not task.get("cancel_requested")}
            await self._save_holds(found, result)
            return result
        limit = await _read(self.max_running)
        system_limit = await _read(self.system_running)
        opened = await self._open_pull_requests(queued)
        locked = await asyncio.to_thread(_locks)
        in_flight = {row["task_id"] for row in locked}
        goals: dict[str, dict] = {}
        spend: dict[str, Decimal] = {}
        per_goal: dict[str, int] = {}
        for task_id in in_flight:
            if goal_id := self._running_goal.get(task_id):
                per_goal[goal_id] = per_goal.get(goal_id, 0) + 1
        ordered = await self._in_turn(queued, in_flight, goals)
        # Each lane's running tasks. A running task whose goal cannot be read this pass counts against both,
        # so a lane never runs more than its slots on a guess.
        user_flight: set[str] = set()
        system_flight: set[str] = set()
        for task_id in in_flight:
            running_lane = await self._lane(self._running_goal.get(task_id), goals)
            if running_lane != SYSTEM_LANE:
                user_flight.add(task_id)
            if running_lane != USER_LANE:
                system_flight.add(task_id)

        async def admit(task: dict, task_lane: str) -> None:
            """Starts the task if its goal, its budget and its repo's areas let it; else records why it waits."""
            hold = await self._goal_hold(task, goals, spend)
            if hold is None:
                hold = self._goal_parallel_hold(task, goals, per_goal)
            if hold is None:
                hold = await self._take_areas(task, opened, goals)
            if hold is not None:
                found[task["id"]] = hold
                return
            try:
                await self.start(task["id"])
            except Exception as err:  # noqa: BLE001 - any failure to start: free the area and say why
                await asyncio.to_thread(_unlock, task["id"])
                system = outside.classify(err) or (
                    outside.BY_ID["temporal"] if type(err).__module__.startswith("temporalio") else None
                )
                if system is not None:
                    # What starts runs did not answer: counted against that system, and said as a wait on it.
                    outside.gave_up(system, str(err))
                    found[task["id"]] = Hold("outside", outside.says(system), {"system": system.id})
                    return
                found[task["id"]] = Hold(
                    "start_failed", f"the task's run did not start: {err}. The scheduler tries again by itself"
                )
                return
            outside.worked("temporal")
            in_flight.add(task["id"])
            (system_flight if task_lane == SYSTEM_LANE else user_flight).add(task["id"])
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

        for task in ordered:
            if task["id"] in in_flight:
                continue
            # A deploy's smoke task runs whatever is running: it is tiny, and the deploy waits on it.
            smoke = task.get("task_type") == "smoke"
            task_lane = USER_LANE if smoke else await self._lane(task.get("goal_id"), goals)
            if task_lane is None:
                found[task["id"]] = Hold(
                    "goal_unread",
                    f"Muxxy could not read goal {task['goal_id']}, so it does not know which task slots this task "
                    "may use. The scheduler tries again by itself",
                    {"goal_id": task["goal_id"]},
                )
                continue
            if task_lane == SYSTEM_LANE and len(system_flight) >= system_limit:
                found[task["id"]] = _system_lane_hold(system_flight, system_limit)
                continue
            if task_lane == USER_LANE and len(user_flight) >= limit and not smoke:
                found[task["id"]] = Hold(
                    # The user lane's hold keeps its name from before the system lane: see holds.KINDS.
                    "system_parallel",
                    f"{_tasks(len(user_flight))} {'is' if len(user_flight) == 1 else 'are'} running, the most "
                    "users' tasks Muxxy runs at once. This one starts when one ends",
                    {"holders": sorted(user_flight)},
                )
                continue
            # However the lanes count, no more run than both lanes' slots together: the sandboxes the VM holds.
            if len(in_flight) >= limit + system_limit and not smoke:
                found[task["id"]] = Hold(
                    "system_parallel",
                    f"{_tasks(len(in_flight))} {'is' if len(in_flight) == 1 else 'are'} running, every task slot "
                    "Muxxy has. This one starts when one ends",
                    {"holders": sorted(in_flight)},
                )
                continue
            await admit(task, task_lane)
        await self._save_holds(found, result)
        return result

    async def _down(self) -> outside.System | None:
        """The first system a run needs that is down now; None when all are up or that cannot be read."""
        try:
            return (await self.health()).first_down(outside.RUN_NEEDS)
        except Exception as err:  # noqa: BLE001 - nothing waits on a guess
            log.warning(
                "which outside systems are down could not be read, so all are taken as up: %s",
                err,
                extra={"problem": "outside"},
            )
            return None

    async def _save_holds(self, found: dict[str, Hold], result: AdmissionResult) -> None:
        """Saves why each task this pass did not start waits, and records task_held for each reason that is new
        or has changed. A task the pass started, or that is queued no longer, has no hold any more."""
        result.held.update({task_id: hold.reason for task_id, hold in found.items()})
        for task_id in await asyncio.to_thread(holds.save, found):
            hold = found[task_id]
            self.events.emit(
                "task_held", {"reason": hold.reason, "kind": hold.kind}, task_id=task_id, actor="scheduler"
            )

    async def _hand_over_messages(self) -> None:
        """Hands each operator message to its task's RunTask workflow as a signal, then marks it delivered. One
        that cannot be sent waits for the next pass."""
        if self.signal is None or not hasattr(self.tasks, "pending_messages"):
            return
        for message in await asyncio.to_thread(self.tasks.pending_messages):
            try:
                await self.signal(
                    message["task_id"],
                    {"message_id": message["id"], "text": message["body"], "when": message["deliver"]},
                )
            except Exception as err:  # noqa: BLE001 - try again next pass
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
            except Exception as err:  # noqa: BLE001 - try again next pass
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
            except Exception as err:  # noqa: BLE001 - try again next pass
                log.warning(
                    "could not record that the kill switch stopped %s: %s",
                    task_id,
                    err or type(err).__name__,
                    extra={"problem": "outside"},
                )
                return
            self._unmarked.pop(task_id, None)

        await asyncio.gather(*(mark(task_id, retries) for task_id, retries in list(self._unmarked.items())))

    async def _release_and_renew(self, result: AdmissionResult) -> None:
        """Frees the lock rows of tasks no longer queued or running, and renews the rest by LOCK_TTL."""
        running: dict[str, str | None] = {}
        holding: dict[str, dict] = {}
        for task_id in {row["task_id"] for row in await asyncio.to_thread(_locks)}:
            try:
                task = await asyncio.to_thread(self.tasks.get, task_id)
            except Exception:  # noqa: BLE001 - keep the lock until the task can be read; it expires on its own
                running[task_id] = self._running_goal.get(task_id)
                continue
            if task["status"] in ("queued", *shown.LIVE):
                await asyncio.to_thread(_renew, task_id)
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

    async def _take_areas(self, task: dict, opened: dict[str, dict], goals: dict) -> Hold | None:
        """Locks the task's areas, or says which tasks hold them: a task writing in them, and, for a task that
        writes a new change, a task whose pull request on them is open, in any goal. A task that goes back to its
        own open pull request waits only for a writer: two open pull requests waiting for each other would never
        start."""
        areas = areas_for(task)
        repo = task["repo"].lower()
        reviewed: dict[str, list[str]] = {}
        if areas and not has_open_pull_request(task):
            for other in opened.values():
                paths = paths_for(other)
                if other["id"] != task["id"] and other["repo"].lower() == repo and conflicts(areas, paths):
                    reviewed[other["id"]] = paths
        # The rows of a task with its pull request open count no writer: its pull request holds its paths above.
        writing = await asyncio.to_thread(_lock, task["id"], repo, areas, set(opened), not reviewed)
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

    async def _name(self, task_id: str, task: dict | None, goals: dict) -> str:
        """A task as a hold names it: its name or title, quoted, with its goal's title. Its id when it was not read,
        and its goal's id when the goal cannot be read."""
        if task is None:
            return task_id
        label = task.get("name") or task.get("title")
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

    async def _in_turn(self, queued: list[dict], in_flight: set[str], goals: dict) -> list[dict]:
        """The queued tasks in the order they are considered: users take turns (fair_order). A task's user is
        its goal's owner. A goal that cannot be read leaves its task the deployment's own for this pass, which
        only moves it forward: its own hold says why it cannot start."""
        if self.goals is None:
            return queued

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
        running: dict[str, int] = {}
        for task_id in in_flight:
            if who := await owner(self._running_goal.get(task_id)):
                running[who] = running.get(who, 0) + 1
        return fair_order(queued, owner_of, running)

    async def _lane(self, goal_id: str | None, goals: dict) -> str | None:
        """Which slots a task of this goal runs in: SYSTEM_LANE for a sysadmin goal's, USER_LANE for any other,
        a task with no goal included. None when the goal cannot be read, so its lane is not known."""
        if not goal_id or self.goals is None:
            return USER_LANE
        if goal_id not in goals:
            try:
                goals[goal_id] = await asyncio.to_thread(self.goals.get, goal_id)
            except Exception:  # noqa: BLE001 - a queued task waits with goal_unread, a running one counts in both
                return None
        return SYSTEM_LANE if owners.for_sysadmin(goals[goal_id] or {}) else USER_LANE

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
        # A goal in planning runs one kind of task: the planning task that drafts its issues.
        planning = goal["status"] == "planning" and task.get("task_type") == "plan"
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
                f"goal {goal_id} spent {usd(spent)} of its {usd(goal['max_usd'])} budget, and stops at {usd(line)}",
                detail,
            )
        # Nothing is left to grant a new task's run: it would start only to wait. It is admitted once a run
        # under way is recorded and gives back what it did not spend.
        if spent + granted >= line:
            return Hold(
                "goal_budget",
                f"goal {goal_id} spent {usd(spent)} of its {usd(goal['max_usd'])} budget and has set aside "
                f"{usd(granted)} for the runs under way. Together that reaches {usd(line)}, where the goal stops. This "
                "task starts when one of those runs ends having spent less, or when you raise the goal's budget",
                detail | {"granted_usd": str(granted)},
            )
        return None

    def _goal_spend(self, goal_id: str, goal: dict) -> tuple[Decimal, Decimal]:
        """What the goal's runs spent that its budget counts (tasks.spend.goal_spent), and what it has granted to
        its running tasks' runs that are not recorded yet (run_service.goal_grants)."""
        from meta_harness.run_service import goal_grants

        tasks = self.tasks.list(None, goal_id, None)
        total = spend_sum.goal_spent(goal_id, goal, tasks, self.events.read)
        running = [task["id"] for task in tasks if task["status"] == "running"]
        with db.session(autocommit=True) as conn:
            granted = goal_grants.outstanding(conn, goal_id, running)
        return total, granted


async def _read(limit: int | Callable[[], int]) -> int:
    """A limit given as a number, or read each pass from the function that reads the task policy."""
    return limit if isinstance(limit, int) else await asyncio.to_thread(limit)


def _system_lane_hold(lane: set[str], limit: int) -> Hold:
    """Why a sysadmin goal's task waits: the slots kept for system health are full, or the task policy keeps
    none (system_parallel 0). Its tasks run only in those slots."""
    if limit <= 0:
        return Hold(
            "system_lane",
            "no task slots are kept for system health: the task policy's system_parallel is 0. This one starts "
            "when a sysadmin raises it",
            {"holders": sorted(lane), "slots": limit},
        )
    running = f"{len(lane)} system task{'' if len(lane) == 1 else 's'} {'is' if len(lane) == 1 else 'are'}"
    return Hold(
        "system_lane",
        f"{running} running, the most kept for system health. This one starts when one ends",
        {"holders": sorted(lane), "slots": limit},
    )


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
            "SELECT engaged, changed_by, reason, changed_at, draining FROM scheduler.kill_switch WHERE id = 1"
        ).fetchone()
        # A deploy's smoke task is not work an operator would stop: with only one running, nothing is running,
        # and the console's Stop everything stays away. It showed after every deploy.
        running = conn.execute(
            "SELECT count(DISTINCT task_id) FROM scheduler.repo_area_lock WHERE expires_at > now() AND repo <> %s",
            (str(local_repos.smoke_repo()),),
        ).fetchone()[0]
    return {
        "engaged": row[0],
        "changed_by": row[1],
        "reason": row[2],
        "changed_at": row[3].isoformat(),
        "draining": row[4],
        "running": int(running),
    }


def set_draining(draining: bool, changed_by: str, reason: str | None) -> dict:
    """Starts or ends a drain: no new task is admitted, and running ones finish. engaged is left as it is."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.kill_switch SET draining = %s, changed_by = %s, reason = %s, changed_at = now() "
            "WHERE id = 1",
            (draining, changed_by, reason),
        )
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
        rows = conn.execute("SELECT task_id, repo, area FROM scheduler.repo_area_lock").fetchall()
    return [{"task_id": r[0], "repo": r[1], "area": r[2]} for r in rows]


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
        conn.execute("DELETE FROM scheduler.repo_area_lock WHERE expires_at < now()")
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
            conn.execute(
                "INSERT INTO scheduler.repo_area_lock (task_id, repo, area, expires_at) VALUES (%s, %s, %s, now() + %s) "
                "ON CONFLICT (task_id, area) DO UPDATE SET expires_at = EXCLUDED.expires_at",
                (task_id, repo, area, LOCK_TTL),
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


def _renew(task_id: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.repo_area_lock SET expires_at = now() + %s WHERE task_id = %s", (LOCK_TTL, task_id)
        )


def _unlock(task_id: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.repo_area_lock WHERE task_id = %s", (task_id,))
