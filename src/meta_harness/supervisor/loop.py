"""One pass of the supervisor: look at every open task, decide who has it, and move the ones no one has.

A pass reads each task that has not ended closed, gathers where it stands (its row, its RunTask workflow in
Temporal, its pull request on the code host, its goal), asks rules.decide who has it, and saves the answer
(standing.py). Where the answer is the supervisor, the pass acts:

    recover               a task with no workflow behind it goes back to the queue, to resume where its pull
                          request stands, with what it spent carried over; a task asked to cancel is canceled
    end_at_pull_request   a task whose pull request merged or closed, which no goal's sweep covers, is closed
                          or canceled, and so is a queued task sent back to a pull request that a person merged
                          or closed since
    stop_at_pull_request  a running task whose pull request merged or closed outside Muxxy has its run stopped,
                          and its run ends it as merged or as closed, in every goal
    merge                 a ready task of a goal that merges by itself, whose pull request the code host
                          would take or that conflicts with its base, goes back for its merge; the merge
                          step resolves a conflict in a fix run first
    review                one whose checks failed after its review goes back through its review loop, and so
                          does a ready task one of whose checks stopped, whoever merges it: its loop's wait
                          starts the check again, and the review that passed stands at the same commit. So does
                          a task that waits for its repo's time limit, once the default branch changed a
                          workflow file its pull request does not stand on, once for those commits
    wait                  one whose checks have not reported is looked at again next pass, and so is one that
                          waits on an outside system that is down (meta_harness/outside.py): GitHub Actions, the
                          code host, a model provider, the tracker, Temporal. Nothing is retried into an outage
                          and none of the task's tries or clocks run through it
    restart_checks        one whose required checks never started, with GitHub Actions up, has its pull request
                          closed and reopened so GitHub starts them, once per head commit
    retry                 a failed task whose failure was the system's (failures.py) runs again, after a
                          wait that grows with each try; a review loop the system stopped goes back the same
    cancel_for_goal       a task that has not started, of a goal that ended, is canceled

Every action is safe to repeat: the task service refuses a move that no longer applies. A task is acted on
only after it has stood in its situation for GRACE, so a status write still on its way is not taken for a
lost one, and an action that fails is tried again with a longer wait each time. Nothing a pass cannot read
(Temporal, the code host, one goal) stops the pass: that task's facts say unknown, and no one is moved on
an unknown.
"""

import asyncio
import dataclasses
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from typing import Any, Protocol

from meta_harness import spend
from meta_harness import acting, db, errors, fallback, outside, owners, remote, retrying, said, shown, user_keys
from meta_harness.planner import check_limits, cost_facts, membership, user_keys_api, wakes, store as goal_store
from meta_harness import code_hosts
from meta_harness.health import checks
from meta_harness.code_hosts import CodeHostError
from meta_harness import waits
from meta_harness.supervisor import (
    diagnose,
    explain,
    failures,
    first_change,
    ledger,
    pulls,
    remedies,
    standing,
    stops,
    too_large,
)
from meta_harness.supervisor.remedies import registry
from meta_harness.supervisor.remedies.drive import UNCOUNTED_SITUATIONS, Retry
from meta_harness.supervisor.remedies.raise_limit import for_task, over_ceiling, will_raise
from meta_harness.config.kinds import max_turns_for, remedy_tries
from meta_harness.run_service import base_failures, checks_again, routing
from meta_harness.scheduler.admission import admitted, has_open_pull_request
from meta_harness.stop_steps import waiting
from meta_harness.stop_steps.stops import STOPPED, Commits
from meta_harness.supervisor.rules import (
    ENDED,
    ENDS_ITSELF,
    REVIEW_STATES,
    GOES_STALE,
    OPEN_STATUSES,
    RETRY_WINDOW,
    SET_ASIDE,
    SWEPT,
    Decision,
    Facts,
    after_restart,
    decide,
    retries,
    retry_wait,
)
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskApiError, TaskClient
from meta_harness import work
from meta_harness.events.client import Events
from meta_harness.passes import Woken

log = logging.getLogger("meta_harness.supervisor")

# How long a task stands with no one having it before the supervisor recovers it. A workflow that just
# ended may still be writing the task's last status, and one just started has not marked it running yet.
GRACE = timedelta(minutes=3)
# The wait before an action that failed is tried again: doubled each time, up to the longest.
RETRY_FIRST = timedelta(minutes=1)
RETRY_LONGEST = timedelta(hours=1)
# How long a read of a pull request stands, so a pass does not read every parked task's each minute.
PULL_SECONDS = 300.0
# How long a read of how a pull request stands for a merge is kept: shorter, since a merge waits on it.
MERGEABLE_SECONDS = 120.0
# The systems of GitHub that a read of a repo or a pull request needs.
GITHUB = ("github_api", "github_pulls")
# The longest a wait of the supervisor's that no outside system ends lasts before it asks a person (rules.GOES_STALE):
# a pull request's checks that have not reported, or a change a failed task's run needs that has not merged.
WAIT_LONGEST = timedelta(hours=24)
# How long a read of a repo's default branch head stands: a task that waits for a change reads it each pass.
BASE_SECONDS = 300.0
# How long a pull request's required checks may have no run at all, with GitHub Actions up, before the supervisor
# restarts them; and after a restart, how long it waits again before it asks a person. GitHub starts a pull
# request's workflows within a minute or two when it is well. Read at startup: a bad value falls back to 600
# and says so (fallback.py).
CHECKS_MISSING_SECONDS = fallback.seconds("MH_CHECKS_MISSING_SECONDS", 600.0)
# The wait for required checks to start, with GitHub Actions up. An outage is not part of it: once GitHub
# recovers it may still start the workflows it held, so the wait starts again then.
MISSING_WAITS = ("checks_missing_waiting",)
# What _failure answers besides failures.kind's two: the model that reads an unknown failure could not be asked
# (rules: failure_unread), or the goal's owner has no model key to ask it with (rules: needs_model_key).
UNREAD = "unread"
NO_KEY = "no_key"


# Reads where a closed pull request stood, None when that cannot be known.
type Stands = Callable[[], Awaitable[Commits | None]]
# Reads whether a task is still as it was when its pull request's end was decided.
type Still = Callable[[], Awaitable[bool]]


class Workflows(Protocol):
    async def state(self, task_id: str) -> str:
        """running, ended, none or unknown (rules.WORKFLOWS)."""
        ...

    async def end_at_pull_request(
        self, task_id: str, state: str, pr_url: str, stands: Stands | None, still: Still
    ) -> bool:
        """Stops the task's run because its pull request ended outside Muxxy, and the run ends the task as that end.
        stands: reads where the pull request stood then, None for one that merged. False when no workflow is running to
        stop, or the task moved on since this was decided (still). Raises WorkflowUnreachable when Temporal does not
        answer."""
        ...


class WorkflowUnreachable(errors.OutsideError):
    """Temporal did not take the Task Manager's word for a task's workflow. The next pass tries again."""


@dataclass
class PassResult:
    looked_at: int = 0
    # Task ids by what the supervisor did, and what it could not do.
    recovered: list[str] = field(default_factory=list)
    # Sent back for a merge, or through the review loop.
    driven: list[str] = field(default_factory=list)
    ended: list[str] = field(default_factory=list)
    canceled: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # How many tasks each owner has.
    owners: dict[str, int] = field(default_factory=dict)


async def _say_stood(workflow: Any, stood: Commits) -> None:
    """Tells a run that is about to be canceled where its pull request stood. It is given pulls.STOOD_SECONDS and may fail:
    the run spends until its cancel, which matters more than what the record of its stop says."""
    try:
        await asyncio.wait_for(workflow.signal("pull_stood", args=[stood.head, stood.work]), pulls.STOOD_SECONDS)
    except Exception as err:  # noqa: BLE001 - the cancel after it says whether Temporal answers
        log.info("a run was not told where its closed pull request stood: %r", err)


class TemporalWorkflows:
    """Whether a task's RunTask workflow is running, from Temporal."""

    def __init__(self) -> None:
        self._client = None

    async def state(self, task_id: str) -> str:
        from temporalio.client import WorkflowExecutionStatus
        from temporalio.service import RPCError, RPCStatusCode

        from meta_harness.run_service import start

        try:
            if self._client is None:
                self._client = await start.client()
            described = await self._client.get_workflow_handle(task_id).describe()
        except RPCError as err:
            if err.status == RPCStatusCode.NOT_FOUND:
                outside.worked("temporal")
                return "none"
            outside.gave_up("temporal", str(err))
            return "unknown"
        except Exception as err:  # noqa: BLE001 - Temporal not reachable: the task's workflow is unknown, not gone
            self._client = None
            outside.gave_up("temporal", str(err))
            return "unknown"
        outside.worked("temporal")
        if described.status not in (None, WorkflowExecutionStatus.RUNNING):
            return "ended"
        return "running"

    async def end_at_pull_request(
        self, task_id: str, state: str, pr_url: str, stands: Stands | None, still: Still
    ) -> bool:
        """Cancels the task's RunTask workflow with a reason that names its pull request's end (pulls.cancel_reason).
        The run stops and is counted as for any cancel, and the workflow ends the task as merged or as closed. Where
        the pull request stood goes ahead of the cancel as a signal of its own: a worker from before it ignores that
        one, and still reads the reason. The cancel goes out whatever becomes of that signal.

        A task that starts again has a workflow of the same id, and may keep the pull request's address. So the run is
        named first and the task read again after it: one that has not moved since this was decided had no other run
        until then. Both go to the run named, so one that begins later is left alone too."""
        from temporalio.service import RPCError, RPCStatusCode

        from meta_harness.run_service import start

        try:
            if self._client is None:
                self._client = await start.client()
            described = await self._client.get_workflow_handle(task_id).describe()
            if not await still():
                return False
            workflow = self._client.get_workflow_handle(task_id, run_id=described.run_id)
            if stands is not None and (stood := await stands()) is not None:
                await _say_stood(workflow, stood)
            await workflow.cancel(reason=pulls.cancel_reason(state, pr_url))
        except RPCError as err:
            if err.status == RPCStatusCode.NOT_FOUND:
                outside.worked("temporal")
                return False
            outside.gave_up("temporal", str(err))
            raise WorkflowUnreachable(f"Temporal did not take the stop of the task's run: {err}") from err
        except TaskApiError:
            # The task could not be read again, which says nothing of Temporal. The next pass tries again.
            raise
        except Exception as err:  # noqa: BLE001 - Temporal not reachable: the stop is tried again next pass
            self._client = None
            outside.gave_up("temporal", str(err))
            raise WorkflowUnreachable(f"Temporal did not take the stop of the task's run: {err}") from err
        outside.worked("temporal")
        return True


class Supervisor:
    def __init__(
        self,
        tasks: TaskClient,
        events: Events,
        workflows: Workflows,
        host: code_hosts.CodeHost | None = None,
        diagnoser: diagnose.Diagnoser | None = None,
        actions_down: Callable[[], Awaitable[bool]] | None = None,
        health: Callable[[], Awaitable[outside.Health]] | None = None,
    ) -> None:
        self.tasks = tasks
        self.events = events
        self.diagnoser = diagnoser or diagnose.diagnose
        self.workflows = workflows
        self.host = host or code_hosts.of()
        # Which outside systems are down (outside.health), read once at the start of each pass. actions_down
        # is a test's own word for GitHub Actions, over whatever the reading says.
        self.health = health or outside.health
        self.actions_down = actions_down
        self._health = outside.Health()
        # When the supervisor last let one task try each system that had gone quiet (outside.State.unsettled).
        self._probed: dict[str, datetime] = {}
        self._pulls: dict[str, _Read[Any]] = {}
        # How each task's pull request stands for a merge, read at most once every MERGEABLE_SECONDS (_Mergeable).
        self._mergeable: dict[str, _Mergeable] = {}
        # What GitHub last said of each task's pull request's reviews, and at which head (_review_need).
        self._reviews: dict[str, tuple[str, Any]] = {}
        # Each repo's default branch head, for the tasks that wait for a change to merge (_base_moved).
        self._bases: dict[str, _Read[str]] = {}
        # For each task that waits for its repo's time limit: the default branch head and the pull request head its
        # last answer of checks_again.workflows_behind was for, that answer, and the default branch's workflow commits
        # it was read against (_limit_facts). Asked again only once either head moves.
        self._behind: dict[str, tuple[str, str, bool, str]] = {}
        # Each default branch's workflow commits, read once in a pass for every task that waits on it.
        self._workflow_reads: dict[tuple[str, str], list[str]] = {}
        # The open issue that raises each repo's time limit for a check, by (repo, check key), read once in a pass.
        self._raising: dict[tuple[str, tuple[str, int]], str] = {}
        # The issue each waiting task waited for at its last look: once it is no longer open, the default branch is
        # read fresh, so the task goes back to its checks as soon as the change is on it.
        self._raised: dict[str, str] = {}
        # What GitHub last said of a stopped task's condition that nothing else here reads (_ask).
        self._asked: dict[tuple, _Read[Any]] = {}
        # What GitHub did not answer in this pass, by the key of each read. It is not asked again until the next, so an
        # outage is waited for once and not once for each task.
        self._unanswered: set[tuple] = set()

    async def pass_once(self, now: datetime | None = None, woken: Woken | None = None) -> PassResult:
        """Look at every open task once. Raises only when the tasks cannot be listed at all.

        woken: what events named. What is kept in memory of that is read again on any turn. A turn an event started
        decides, saves and acts only for the tasks the event reaches (`reached`), less those left to the timer's turn
        (`left_to_timer`). It still lists every open task, since where a task stands depends on the tasks it waits for.
        Every other task keeps its standing, with its tries, and what was read of its pull request."""
        now = now or datetime.now(UTC)
        result = PassResult()
        self._workflow_reads, self._raising, self._unanswered = {}, {}, set()
        self._health = await self._read_health()
        woken = woken or Woken.on_time(None)
        self._forget_named(woken)
        found = await asyncio.to_thread(cost_facts.every_task, self.tasks, None, list(OPEN_STATUSES))
        before = await asyncio.to_thread(_standings)
        admitted = await asyncio.to_thread(_admitted)
        goals: dict[str, dict | None] = {}
        by_id = {task["id"]: task for task in found}
        # The tasks whose issue left their goal: for each of them, its goal has ended (rules.GOALS "left").
        left = await asyncio.to_thread(membership.gone, found)
        look = found
        if not woken.by_timer:
            ids = await asyncio.to_thread(reached, woken, found, before)
            look = [task for task in found if task["id"] in ids and not left_to_timer(task, before.get(task["id"]))]
        self._forget_stale(woken, look)
        # Where this pass found each task, and the stopped ones whose pages are still to hear of it: they read the steps
        # again then, so they hear once those are saved.
        decided: dict[str, tuple[Decision, str]] = {}
        untold: set[str] = set()
        try:
            for task in look:
                result.looked_at += 1
                try:
                    work.current().acting(await asyncio.to_thread(acting.of_task_row, task)).begin()
                    goal = await self._goal(task.get("goal_id"), goals)
                    if goal is not None and task["id"] in left:
                        goal = {**goal, "status": "left"}
                    earlier = before.get(task["id"])
                    # A wait no outside system ends goes stale once it has lasted WAIT_LONGEST, and stays stale while
                    # it is still that wait's stop (rules.GOES_STALE): one rule for every such wait.
                    stale = earlier is not None and (
                        earlier.situation in (*GOES_STALE.values(), SET_ASIDE)
                        or (earlier.situation in GOES_STALE and now - earlier.since >= WAIT_LONGEST)
                    )
                    facts, pull = await self._facts(task, goal, task["id"] in admitted, stale, now, earlier)
                    if (task["status"] == "blocked" or facts.change_issue) and facts.goal in SWEPT:
                        how, blocker = await asyncio.to_thread(dependency, task, by_id, before)
                        # An issue an outage holds: this task waits with it ("name|system", dependency).
                        if how == "outside":
                            blocker, _, held = blocker.partition("|")
                            facts = dataclasses.replace(facts, blocker=blocker, blocked_by=held)
                        else:
                            facts = dataclasses.replace(facts, dependency=how, blocker=blocker)
                    decision = decide(facts)
                except Exception as err:  # noqa: BLE001 - one task's facts must not stop the pass for the rest
                    log.warning(
                        "could not read %s's facts: %s: %s",
                        task["id"],
                        type(err).__name__,
                        err,
                        extra={"problem": "work"},
                    )
                    result.errors.append(f"{task['id']}: {err}")
                    continue
                result.owners[decision.owner] = result.owners.get(decision.owner, 0) + 1
                changed = await asyncio.to_thread(_save, task["id"], decision)
                # A stop is recorded once: when the task reaches it, or when a situation the Task Manager was acting on
                # is handed to a person (standing.save sees no change then: the situation is the same). A task set aside
                # stays the planner's, so later passes record nothing.
                handed = (
                    earlier is not None and earlier.owner != decision.owner and earlier.situation == decision.situation
                )
                if (changed or handed) and stops.stopped(decision.owner, decision.situation, decision.kind):
                    stops.recorded(self.events, task, goal, decision)
                decided[task["id"]] = (decision, facts.autonomy)
                if changed and task["status"] in STOPPED:
                    untold.add(task["id"])
                elif changed:
                    self._tell_standing(task["id"], decision, facts.autonomy)
                await self._settle_unread(task, decision, facts)
                if decision.action == "end_hold" and await asyncio.to_thread(
                    ledger.applied_within, task["id"], "raise_limit", RAISE_SETTLES_MINUTES
                ):
                    # The raise was made a moment ago and its answer may still be on its way to the workflow: an
                    # end sent now could arrive with it and win. The hold is looked at again on a later pass.
                    continue
                if decision.action and _due(decision, earlier if not changed else None, now):
                    if task["status"] in STOPPED and decision.action != "wait":
                        # What GitHub just said may be why the task starts, and the note on its start reads what is saved
                        # (stop_steps/noted.py). A wait starts nothing, and is saved below with all the others.
                        await self._save_waits([task], decided, untold, now)
                    await self._act(task, goal, pull, decision, result, facts)
            await self._save_waits(look, decided, untold, now)
        finally:
            for task_id in sorted(untold):
                self._tell_standing(task_id, *decided[task_id])
        if not woken.by_timer:
            return result
        await asyncio.to_thread(_forget, [task["id"] for task in found])
        self._asked = {key: kept for key, kept in self._asked.items() if kept.lasts(PULL_SECONDS)}
        # What was read of the reviews of tasks this pass no longer looks at is let go.
        looked = {task["id"] for task in found}
        self._reviews = {task_id: kept for task_id, kept in self._reviews.items() if task_id in looked}
        return result

    def _tell_standing(self, task_id: str, decision: Decision, autonomy: str) -> None:
        """Tells every page that shows the task to read again who has it and what comes next."""
        self.events.emit(
            "task_standing",
            {
                "owner": decision.owner,
                "situation": decision.situation,
                "reason": decision.reason,
                "ask": decision.ask,
                **({"system": decision.system} if decision.system else {}),
                # The system's name, so a page that draws the wait later names it, though it has recovered.
                **({"system_name": outside.BY_ID[decision.system].name} if decision.system in outside.BY_ID else {}),
                "kind": decision.kind,
                "facts": decision.facts,
                "autonomy": autonomy,
                # What a person reads at the goal's autonomy: one sentence at Assertive and YOLO.
                "said": said.served(decision.reason, decision.kind, decision.facts, autonomy),
            },
            task_id=task_id,
            actor="supervisor",
            # The version that carries what a person reads at the goal's autonomy (said.py `served`).
            schema_version=5,
        )

    async def _save_waits(
        self, look: list[dict], decided: dict[str, tuple[Decision, str]], untold: set[str], now: datetime
    ) -> None:
        """Saves what each of these stopped tasks waits on and the steps it has (stop_steps/waiting.py), with what GitHub
        says of a condition that only GitHub knows. Then tells the pages of each whose steps changed or that is in
        `untold`, once, and takes it out of there. None of it decides what the Task Manager does. When it fails, what was
        saved stays, and the next pass tries again."""
        if not look:
            return
        try:
            looked = await asyncio.to_thread(waiting.look, look, self.events, now)
            await self._ask_github(looked)
            changed = await asyncio.to_thread(waiting.save, looked, [task["id"] for task in look])
        except Exception as err:  # noqa: BLE001 - the tasks were decided and moved, and the next pass saves this
            log.warning(
                "what stopped tasks wait on could not be saved, so an event may find them only at the timer's turn: %s",
                type(err).__name__,
                extra={"problem": "work"},
            )
            return
        for task_id in sorted((changed | (untold & {task["id"] for task in look})) & decided.keys()):
            untold.discard(task_id)
            self._tell_standing(task_id, *decided[task_id])

    async def _ask_github(self, looked: waiting.Looked) -> None:
        """Asks GitHub what only it knows of the stopped tasks. While it is down nothing is asked, and what it said last
        stands, as it does for a question that fails: no other task waits for that one's answer."""
        if self._health.first_down(GITHUB) is not None:
            return
        for task_id, question in looked.questions.items():
            try:
                said_now = await self._condition_over(question)
            except Exception as err:  # noqa: BLE001 - not known, and the next pass asks again
                # An error may name whose connection it was, so only its kind is told.
                log.info("what GitHub says of task %s could not be read: %s", task_id, type(err).__name__)
                continue
            if said_now is not None:
                looked.answer(task_id, said_now)

    async def _condition_over(self, question: waiting.Question) -> waiting.Said | None:
        """Whether GitHub says that what stopped the task is over, and when it said so. None when it does not say. Each
        answer is kept as long as a read of a pull request is, so a pass asks nothing it just asked. One from before the
        stop is of what the task met then, and is asked again."""
        task, since = question.task, question.since
        with work.current().acting(await asyncio.to_thread(acting.of_task_row, task)).run():
            if question.condition == waiting.APP_MISSING:
                return await self._app_back(task, since)
            if not task.get("pr_url"):
                return None
            state, pull = await self._pull(task, since=since)
            read = self._pulls.get(task["id"])
            if read is None:
                return None
            if question.condition == waiting.PULL_CLOSED:
                return waiting.Said(state == "open", read.at) if state in ("open", "closed") else None
            if state != "open":
                return None
            if question.condition == waiting.CONFLICT:
                return await self._conflict_over(task, pull, since)
            return await self._limit_over(task, pull, read.at, since)

    async def _limit_over(self, task: dict, pull: Any, read_at: datetime, since: datetime) -> waiting.Said | None:
        """Whether the default branch has a workflow change that the checks of the task's pull request have not run with.
        read_at: when the pull request was read."""
        check = check_limits.of_task(task)
        if check is None:
            return None
        repo = str(task.get("repo") or getattr(pull, "repo", "") or "")
        read = self._mergeable.get(task["id"])
        _, commits = await self._limit_read(task, pull, check, (read.base if read else "") or pull.base, since)
        base = self._bases.get(repo)
        return None if commits is None or base is None else waiting.Said(bool(commits), min(read_at, base.at))

    async def _app_back(self, task: dict, since: datetime) -> waiting.Said | None:
        """Whether the GitHub App reaches the task's repo now, and holds the permissions the task lacked when it lacked
        one. None when the stop does not say which, as one from before stops kept them does not."""
        repo, facts = str(task["repo"]), task.get("reason_facts") or {}
        lacked = {} if failures.of(task).permission == "github_app" else facts.get("permissions")

        async def reads() -> tuple[bool, dict[str, str]]:
            granted = await self.host.app_grants(repo)
            return granted is not None, granted or {}

        read = await self._ask(("app", repo.lower()), reads, since)
        if read is None:
            return None
        reached, granted = read.found
        if reached and lacked is None:
            return None
        return waiting.Said(reached and not checks.lacks(lacked or {}, granted), read.at)

    async def _conflict_over(self, task: dict, pull: Any, since: datetime) -> waiting.Said | None:
        """Whether the task's open pull request no longer conflicts with its base. None while GitHub works it out."""
        kept = self._mergeable.get(task["id"])
        if kept is not None and kept.how == "conflict" and kept.read.lasts(MERGEABLE_SECONDS, since):
            return waiting.Said(False, kept.read.at)

        async def reads() -> bool | None:
            raw = await self.host.pull_request(pull.repo, pull.number)
            return False if pulls.mergeable(raw, "none") == "conflict" else True if raw.get("mergeable") else None

        read = await self._ask(("conflict", task["id"]), reads, since)
        return None if read is None else waiting.Said(read.found, read.at)

    async def _ask(
        self, key: tuple, reads: Callable[[], Awaitable[Any | None]], since: datetime
    ) -> "_Read[Any] | None":
        """What GitHub answers, kept for PULL_SECONDS under this key; None when it does not answer. since: one from
        before then is asked again."""
        kept = self._asked.get(key)
        if kept is not None and kept.lasts(PULL_SECONDS, since):
            return kept
        if key in self._unanswered:
            return None
        asked_at = datetime.now(UTC)
        try:
            answer = await reads()
        except Exception as err:  # noqa: BLE001 - not known, and the next pass asks again
            # A refusal may name whose connection it was, so only its kind is told.
            log.info("GitHub did not say whether what stopped a task is over: %s", type(err).__name__)
            self._unanswered.add(key)
            return None
        if answer is None:
            return None
        self._asked[key] = _Read(answer, asked_at)
        return self._asked[key]

    async def _read_health(self) -> outside.Health:
        """Which outside systems are down, for this pass. Unreadable reads as all up, as outside.py says."""
        try:
            health = await self.health()
        except Exception as err:  # noqa: BLE001 - nothing waits on a guess
            log.warning(
                "which outside systems are down could not be read, so all are taken as up: %s",
                err,
                extra={"problem": "outside"},
            )
            health = outside.Health()
        if self.actions_down is not None:
            try:
                down = bool(await self.actions_down())
            except Exception as err:  # noqa: BLE001 - an unread status page reads as up
                log.warning(
                    "whether GitHub Actions is down could not be read, so it is taken as up: %s",
                    err,
                    extra={"problem": "outside"},
                )
                down = False
            health = outside.Health(health)
            health["github_actions"] = outside.State("github_actions", down=down, source=outside.STATUS_PAGE)
        return health

    def _outside(self, task: dict, now: datetime) -> tuple[str, bool]:
        """For a failed or unresolved task: the outside system its failure names when that system is down now,
        and whether that system has come back since the task stopped (so it is tried once more, uncounted).

        A system that went quiet with no success since (unsettled) is tried by one task at a time: that task
        goes, the others still wait, and whether it works or fails settles the system for all of them."""
        system = failures.of(task).outside
        if not system:
            return "", False
        state = self._health.of(system)
        if state.down:
            return system, False
        changed = task.get("status_changed_at")
        stopped = datetime.fromisoformat(str(changed)) if changed else None
        if state.unsettled:
            last = self._probed.get(system)
            if last is not None and now - last < timedelta(seconds=outside.WINDOW_SECONDS):
                return system, False
            self._probed[system] = now
            return "", True
        return "", self._health.recovered_after(system, stopped) is not None

    async def _goal(self, goal_id: str | None, known: dict[str, dict | None]) -> dict | None:
        if not goal_id:
            return None
        if goal_id not in known:
            known[goal_id] = await asyncio.to_thread(_goal, goal_id)
        return known[goal_id]

    async def _facts(
        self,
        task: dict,
        goal: dict | None,
        admitted: bool,
        stale: bool,
        now: datetime,
        earlier: standing.Standing | None = None,
    ) -> tuple[Facts, Any]:
        status = task["status"]
        workflow = "none"
        if status in shown.LIVE or (status == "queued" and admitted):
            workflow = await self.workflows.state(task["id"])
        # Every task that holds its pull request has it read: has_open_pull_request is the one definition of which
        # do, and the scheduler holds their paths by it. A canceled task's is read too, which it may have left open.
        held_state, held = "none", None
        if task.get("pr_url") and (has_open_pull_request(task) or status == "canceled"):
            held_state, held = await self._pull(task)
        # A task parked at its pull request, or canceled, is decided on all of it. A queued or running one only on
        # its end: one that merged or closed outside Muxxy while the task held it. Muxxy's own merge is not that:
        # its run goes on to the merge commit's checks.
        parked = status in ("ready", "review_unresolved", "canceled")
        if not parked and pulls.ended_while_held(held, task, now):
            # An end stops a run only as a fresh read shows it. A restart of the checks closes the pull request for a
            # moment (pulls.SETTLES), and a read kept from that moment for PULL_SECONDS can outlive SETTLES.
            held_state, held = await self._pull(task, fresh=True)
        ended_outside = (
            not parked
            and pulls.ended_while_held(held, task, now)
            and not (held_state == "merged" and await asyncio.to_thread(pulls.merged_by_muxxy, self.events, task))
        )
        pull_state, pull = (held_state, held) if parked or ended_outside else ("none", None)
        auto_merge = bool(goal and goal.get("auto_merge"))
        # The fix of a reviewing goal's document runs as an active goal's task (`goal_state`).
        goal_state = await asyncio.to_thread(_goal_state, goal, task)
        how = "unknown"
        # A task the supervisor may merge has its pull request's mergeability read, and so does an unresolved
        # review's: a conflict there is resolved, or said to the operator who has it.
        # A merge that was asked for and waits for the base keeps the ask: `resume` says what was asked last.
        merge_asked = status == "ready" and task.get("resume") == "merge" and failures.waits_for_base(task)
        may_merge = status == "ready" and ((auto_merge and goal_state in SWEPT) or merge_asked)
        # A ready task's pull request is read whoever merges it: a person asked to merge reads how it stands now,
        # a conflict or failed checks included, as the supervisor does for a merge of its own.
        if pull_state == "open" and status in ("ready", "review_unresolved"):
            how = await self._how_mergeable(task, pull)
        if how == "clean" and await asyncio.to_thread(_checks_never_ran, task, pull.head_sha if pull else ""):
            # GitHub says it can merge and refuses each merge for a required check that has not run: the checks
            # never started, whatever the pull request's state says.
            how = "checks_missing"
            # The refused asks were the wait: the checks are restarted now, once, and a person is asked only
            # if the merge is refused the same way as often again after that.
            missing = {**await self._missing(task, pull, earlier, now), "missing_long": True}
        elif how == "checks_missing":
            missing = await self._missing(task, pull, earlier, now)
        elif how == "checks_stopped":
            # A check that stopped is started again through the task's review loop, which waits for GitHub Actions
            # while it is down (rules._stopped_check).
            missing = {
                "actions_down": self._health.is_down("github_actions"),
                "actions_trouble": self._health.has_trouble("github_actions"),
            }
        else:
            missing = {}
        seen = Reviews()
        if pull_state == "open":
            seen = await asyncio.to_thread(reviews_seen, self.events, task["id"])
        # A retry after the worker's own restart is not one of the task's tries: it has a count of its own.
        tried, most = retries(task)
        wait = retry_wait(tried)
        # The last review passed the commit the pull request is at, whatever the workflow's reason says.
        passed_head = bool(seen.clean_head) and pull is not None and seen.clean_head == pull.head_sha
        stopped = status in ("failed", "review_unresolved")
        # A failed task whose goal ended has nothing left to do, whatever a model would say of its failure (rules._failed).
        asks = not (status == "failed" and goal_state in ENDED)
        failure = await self._failure(task, asks) if stopped else "permanent"
        permission = failures.of(task).permission if stopped else None
        if failure == NO_KEY:
            failure, permission = failures.PERMANENT, permission or "model_key"
        waits_on, after_outside = self._outside(task, now) if stopped and not permission else ("", False)
        named = failures.of(task).outside if stopped and not permission else ""
        trouble = named if named and self._health.has_trouble(named) else ""
        if how in ("checks_stopped", "checks_failed") and not stopped and _waited_on(earlier, "github_actions"):
            # Its check did not pass, and it waited for GitHub Actions at the last pass: it goes back once Actions is well.
            after_outside = not (self._health.is_down("github_actions") or self._health.has_trouble("github_actions"))
        if failure == UNREAD and self._health.is_down("model_gateway"):
            waits_on = waits_on or "model_gateway"
        # A merge that waits on checks waits on GitHub Actions while it is down, and one the code host will not
        # describe waits on the code host while that is: neither is a wait a person can end.
        if (
            pull_state == "open"
            and (may_merge or stopped)
            and how in ("checks_pending", "checks_missing", "checks_stopped")
        ):
            waits_on = waits_on or ("github_actions" if self._health.is_down("github_actions") else "")
        if pull_state == "open" and may_merge and how == "checks_failed" and self._health.fails("github_actions"):
            # The failure may be the outage's, so it uses none of the task's tries. Once Actions is back the task goes
            # back to its review, whose wait runs the check again (run_service/activities.py _settle).
            waits_on = waits_on or "github_actions"
        if "unknown" in (pull_state, how if pull_state == "open" and (may_merge or stopped) else ""):
            hosts = self._health.first_down(GITHUB)
            waits_on = waits_on or (hosts.id if hosts else "")
        if status == "ready" and pull_state == "open" and how in ("checks_pending", "unknown"):
            on = ("github_actions",) if how == "checks_pending" else GITHUB
            trouble = next((system for system in on if self._health.has_trouble(system)), "")
        needs = tuple(system for system in outside.RUN_NEEDS if self._health.is_down(system))
        # A task that has used more turns than its size allows is not converging: the Task Manager's own
        # send-backs stop, and the task's next step is a person's or it is set aside.
        past_turns = (stopped or status == "ready") and await asyncio.to_thread(over_turns, self.events, task)
        # Its work needs a change that is not on the default branch yet (rules._waits_for_work). A failed task's rerun is
        # the retry remedy's, so with that remedy off (retry_left) a person is asked at once.
        unmerged = stopped and failures.of(task).unmerged
        change = await self._change_facts(task, goal) if unmerged else {}
        if missing.get("actions_down") and not waits_on:
            waits_on = "github_actions"
        # What stopped it, as its card says it: a stop said.py has no sentence for is said in the card's words.
        diagnosed = (explain.diagnose(task) or {}) if stopped else {}
        # A check whose time limit is too low: the task waits for its repo's limit (rules._limit_low).
        limit = check_limits.of_task(task) if pull_state == "open" else None
        return (
            Facts(
                status=status,
                workflow=workflow,
                pull=pull_state,
                goal=goal_state,
                waiting_on=task.get("waiting_on") or "",
                cancel_requested=bool(task.get("cancel_requested")),
                held=failures.of(task).held,
                approval=_approval(task),
                owner_on_github=await asyncio.to_thread(_owner_on_github, goal, task),
                security_refused=failures.of(task).security_refused,
                unreviewed=failures.of(task).unreviewed,
                # A planning task is taken up with Plan again, from its goal.
                stopped_by_switch=bool(task.get("stopped_by_switch")) and task.get("task_type") != "plan",
                head=pull.head_sha if pull is not None else "",
                merge_refused_at_head=how == "clean"
                and await asyncio.to_thread(_merge_refused_at, task, pull.head_sha if pull is not None else ""),
                admitted=admitted,
                auto_merge=auto_merge,
                merge_asked=merge_asked,
                autonomy=str((goal or {}).get("autonomy") or "standard"),
                mergeable=how,
                drives_left=tried < most,
                restarted=after_restart(task),
                restart_retries=int(task.get("restart_retries") or 0),
                failure=failure,
                outside=waits_on,
                unmerged=unmerged,
                **change,
                needs_down=needs,
                after_outside=after_outside,
                trouble=trouble,
                permission=permission or "",
                blocked_what=str((task.get("reason_facts") or {}).get("what") or "") if permission == "sandbox" else "",
                blocked_needs=str((task.get("reason_facts") or {}).get("needs") or "")
                if permission == "sandbox"
                else "",
                retry_due=_since_status(task, now) >= wait,
                retry_at=_retry_at(task, wait),
                diagnosis=str(diagnosed.get("kind") or "").split(":")[0],
                diagnosis_cause=str(diagnosed.get("cause") or ""),
                diagnosis_fix=str(diagnosed.get("fix") or ""),
                lift=failures.lift_of(task, permission) if stopped else failures.RUN,
                failed_long_ago=_since_status(task, now) > RETRY_WINDOW,
                # Only a wait can go stale: any other situation is acted on, or is an operator's already.
                stale=stale,
                **(
                    await asyncio.to_thread(self._remedies_left, task, past_turns)
                    if status in ("failed", "review_unresolved")
                    else {}
                ),
                start_over_left=status in ("ready", "review_unresolved")
                and pull_state == "open"
                and not past_turns
                and await asyncio.to_thread(start_over_left, task, self.events),
                raise_left=task.get("waiting_on") == "budget" and await asyncio.to_thread(self._may_raise, task, goal),
                own_limit=task.get("waiting_on") == "budget" and for_task(task),
                ended_outside=ended_outside,
                left_closed=parked and pulls.left_closed(task, held),
                over_ceiling=task.get("waiting_on") == "budget" and await asyncio.to_thread(over_ceiling, task),
                clean_review=status == "review_unresolved" and (failures.of(task).clean_blocked or passed_head),
                review_stands=passed_head,
                reviews=seen.rounds,
                clean_reviews=seen.clean,
                findings_open=seen.findings_open,
                number=int(getattr(pull, "number", 0) or 0),
                **missing,
                **_cause(task, stopped),
                **self._stopped_facts(task, how),
                **self._review_facts(task, how),
                **(await self._limit_facts(task, pull, limit) if limit is not None else {}),
            ),
            pull,
        )

    async def _missing(self, task: dict, pull: Any, earlier: standing.Standing | None, now: datetime) -> dict[str, Any]:
        """The facts of a pull request whose required checks have no run on its head: which they are, whether
        GitHub Actions is down, whether they have been missing past CHECKS_MISSING_SECONDS, and whether the
        supervisor already restarted them at this head. The wait is timed from when the task's standing became
        a wait for them, so after a restart, or once an outage ends, it starts again."""
        cached = self._mergeable.get(task["id"])
        names = cached.missing if cached else ()
        down = self._health.is_down("github_actions")
        waited = earlier is not None and (
            earlier.situation in ("checks_missing_restarted", SET_ASIDE)
            or (earlier.situation in MISSING_WAITS and now - earlier.since >= timedelta(seconds=CHECKS_MISSING_SECONDS))
        )
        head = pull.head_sha if pull is not None else ""
        back = self._health.recovered_after("github_actions", None)
        restarted = await asyncio.to_thread(_restarted_at, task, head, back)
        return {
            "missing_checks": tuple(names),
            "actions_down": down,
            "actions_trouble": self._health.has_trouble("github_actions"),
            "missing_long": waited,
            "checks_restarted": restarted,
        }

    @spend.records("failure_diagnosed")
    async def _failure(self, task: dict, asks: bool = True) -> str:
        """Whether the task's failure was the system's or its own: by the rules (failures.of) when they can tell, else
        as a model read it once (diagnose.py), recorded in the ledger. A reading is put on the task
        (failures.MODEL_READ), as the Task API serves it, so every later read of the task's failure in this pass,
        its cause, permission and what lifts it included, follows it (failures.of). asks: whether a model may be
        asked. Without one, a failure that nothing has read is the task's own."""
        reason = str(task.get("status_reason") or "")
        found = failures.of(task)
        if not reason or found.known:
            return found.kind
        kept = await asyncio.to_thread(ledger.reading, task)
        if kept:
            task[failures.MODEL_READ] = kept
            return kept
        if not asks:
            return failures.PERMANENT
        because = said.capped(reason)
        try:
            # The task's goal's owner's keys pay for the model that reads its failure.
            owner = await asyncio.to_thread(owners.owner_of_goal, task.get("goal_id"))
            mine = work.current().paid_by(owner or None).about(task.get("repo")).on(task.get("goal_id"), task["id"])
            with mine.run():
                kind, why, model, cost = await self.diagnoser(reason)
        except user_keys.NoKeys:
            # The goal's owner has no model key: theirs to add, at every level (rules.PERMISSIONS). The error names them,
            # so its words stay out of the log.
            log.info("task %s: its failure could not be read, since its goal's owner has no model key", task["id"])
            return NO_KEY
        except diagnose.DiagnoseError as err:
            if errors.meaning(err).kind == errors.FAULT:
                # The model answered, and Muxxy could use no answer: no system is down, and Muxxy's own request is at
                # fault.
                log.error(
                    "task %s: no answer said whose failure it was: %s", task["id"], err, extra={"problem": "defect"}
                )
                return UNREAD
            # The model that reads failures did not answer. That says nothing about the task: it is read again
            # next pass, and the system that keeps failing is counted as down (outside.py): the provider when the
            # gateway's answer names a provider's failure, else the gateway.
            outside.gave_up(outside.classify(err) or "model_gateway", str(err))
            log.info("task %s: its failure could not be read yet, and is read again next pass: %s", task["id"], err)
            return UNREAD
        system = kind == failures.TRANSIENT
        self.events.emit(
            "failure_diagnosed",
            {"goal_id": task.get("goal_id") or "", "kind": kind, "model": model, "usd_cost": cost},
            task_id=task["id"],
            actor="supervisor",
        )
        await self._record(
            {
                "task_id": task["id"],
                "goal_id": task.get("goal_id"),
                "situation": "failure_unclear",
                "remedy": ledger.DIAGNOSE,
                "try": 1,
                "of": 1,
                "because": because,
                "outcome": "done",
                "did": f"read its failure as {'a problem outside it' if system else 'a problem in its own work'}: {why}",
                "next": "it is retried like any other failure from outside it"
                if system
                else "it is handled like any other failure in its own work",
                "error": None,
                "finding": kind,
            }
        )
        task[failures.MODEL_READ] = kind
        return kind

    def _may_raise(self, task: dict, goal: dict | None) -> bool:
        """Whether a task held for budget may have its spend limit raised by the supervisor (raise_limit)."""
        return will_raise(task, goal)

    def _remedies_left(self, task: dict, past_turns: bool = False) -> dict[str, Any]:
        return remedies_left(task, self.events, past_turns)

    async def _pull(self, task: dict, fresh: bool = False, since: datetime | None = None) -> tuple[str, Any]:
        """The task's pull request's state on the code host, read at most once every PULL_SECONDS, or now when
        fresh. since: what was read before then is read again."""
        cached = self._pulls.get(task["id"])
        if cached and not fresh and cached.lasts(PULL_SECONDS, since):
            pull = cached.found
        elif ("pull", task["id"]) in self._unanswered:
            return "unknown", None
        else:
            try:
                repo, number = code_hosts.pr_number(task["pr_url"])
            except CodeHostError:
                # A local repo's pull request is a file, with no code host to read it from.
                return "none", None
            asked_at = datetime.now(UTC)
            try:
                pull = await self.host.read_pull_request(repo, number)
            except Exception:  # noqa: BLE001 - the code host did not answer: unknown, and no one is moved on it
                self._unanswered.add(("pull", task["id"]))
                return "unknown", None
            self._pulls[task["id"]] = _Read(pull, asked_at)
        return ("open" if pull.state in ("open", "draft") else pull.state), pull

    async def _how_mergeable(self, task: dict, pull: Any) -> str:
        """How the task's open pull request stands for a merge (pulls.MERGEABLE), read at most once every
        MERGEABLE_SECONDS. A code host that does not answer reads as unknown, which the supervisor waits on."""
        cached = self._mergeable.get(task["id"])
        if cached and cached.read.lasts(MERGEABLE_SECONDS):
            return cached.how
        asked_at = datetime.now(UTC)
        try:
            raw = await self.host.pull_request(pull.repo, pull.number)
            head = str((raw.get("head") or {}).get("sha") or pull.head_sha)
            base = str((raw.get("base") or {}).get("ref") or "")
            # What the base branch requires: a required check with no run on the head is not a pass.
            required = await self.host.required_checks(pull.repo, base)
            checks = (
                code_hosts.checks_state(await self.host.check_runs(pull.repo, head), required)
                if head
                else code_hosts.ChecksState("none", [])
            )
        except Exception:  # noqa: BLE001 - unknown, and the next pass asks again
            self._unanswered.add(("conflict", task["id"]))
            return "unknown"
        # A failure the base has too is not the change's, as the run's own wait judged it (base_failures.py).
        state, whose = await base_failures.state_of(pull.repo, base, head, checks, host=self.host)
        if state == pulls.INHERITED and not whose.unfixed:
            state = pulls.FIXED_ON_BASE
        how = pulls.mergeable(raw, state)
        need = None
        no_checks = how == "checks_pending" and state == "none" and raw.get("mergeable_state") == "blocked"
        if how == "blocked" or no_checks:
            # Blocked with every check it needs passed, or in a repo that runs none: a reviewer's approval the repo's
            # rules want is the usual cause, and GitHub says whether it is. A read that fails keeps what the last read
            # of this pull request said, so its status and the wait's day do not start over.
            need, read = await self._review_need(task, pull, head)
            if need is not None and need.required:
                how = "changes_requested" if need.changes else "review_required"
            elif (not read and need is None) or (need is not None and need.unread):
                # Nothing said of its reviews at this head yet: the merge waits, and is never offered.
                how = "review_unread"
        stopped = [run for run in checks.unpassed if run.name in checks.stopped]
        self._mergeable[task["id"]] = _Mergeable(
            _Read(how, asked_at), tuple(checks.missing), _named_facts(said.stopped_facts(stopped)), base, need
        )
        return how

    def _stopped_facts(self, task: dict, how: str) -> dict[str, Any]:
        """For a pull request with a check that stopped (mergeable checks_stopped), of a task whose review loop did not
        end on one: what the Task Manager read of it, for its sentence (rules.Facts cause_facts). Nothing for any
        other: a loop that ended on a check that stopped has the data its run recorded (_cause)."""
        cached = self._mergeable.get(task["id"])
        if how != "checks_stopped" or cached is None or failures.check_stop(task):
            return {}
        return {"cause_facts": cached.stopped}

    def _review_facts(self, task: dict, how: str) -> dict[str, Any]:
        """What GitHub said of the reviews of a pull request that waits for a reviewer (mergeable review_required or
        changes_requested), for its decision and sentence: who was asked, whether a code owner was, and whether a
        person may merge past the rule. Nothing for any other state."""
        cached = self._mergeable.get(task["id"])
        need = cached.need if cached is not None else None
        if how not in REVIEW_STATES or need is None:
            return {}
        return {"reviewers": tuple(need.reviewers), "code_owner": need.code_owner, "review_bypass": need.bypass}

    async def _review_need(self, task: dict, pull: Any, head: str) -> tuple[Any, bool]:
        """What GitHub says of the pull request's reviews, kept by task and head, and whether GitHub answered now. A
        read that fails gives what the last read at that head said, or None when there was none: the merge then waits
        (review_unread), and never reads as ready."""
        try:
            need = await self.host.review_needed(pull.repo, pull.number)
        except Exception:  # noqa: BLE001 - the last answer stands, and the next read asks again
            kept = self._reviews.get(task["id"])
            return (kept[1] if kept is not None and kept[0] == head else None), False
        self._reviews[task["id"]] = (head, need)
        return need, True

    async def _change_facts(self, task: dict, goal: dict | None) -> dict[str, Any]:
        """For a stopped task that needs another change first: that change, the open issue that makes it, whether the
        planner still finds or files that issue, and whether the change may be on the default branch now. The close of
        every issue this stop waited for says so, though the branch did not move, as when that change was another
        repo's. The task keeps what it waited for (tasks/store.py set_waits_on), so a close that came while its goal
        was paused, or while a person was asked, still counts."""
        issue = await asyncio.to_thread(_first_open, task)
        closed = task.get("waits_on") is not None and not issue
        return {
            "change": first_change.change_of(task),
            "change_issue": issue,
            "change_due": await asyncio.to_thread(first_change.due, goal, task),
            "base_moved": not issue and (closed or await self._base_moved(task)),
        }

    async def _base_moved(self, task: dict) -> bool:
        """Whether the task's repo's default branch has moved since the commit its last run started from (that
        run's run_guidance `base`), so a change the run needed may be on it now. False when either is unknown: the
        task then waits, and its wait goes stale and asks a person."""
        repo = str(task.get("repo") or "")
        started = await asyncio.to_thread(run_base, self.events, task["id"]) if repo else ""
        if not started:
            return False
        # A read from before the stop may be older than the commit the run began from, which is no move.
        changed = task.get("status_changed_at")
        head = await self._base_head(repo, since=datetime.fromisoformat(str(changed)) if changed else None)
        return bool(head) and head != started

    async def _base_head(self, repo: str, fresh: bool = False, since: datetime | None = None) -> str:
        """The newest commit of the repo's default branch, read at most once every BASE_SECONDS for all its tasks, or
        now when fresh. since: what was read before then is read again. Empty when the code host does not answer: the
        next pass asks again."""
        cached = self._bases.get(repo)
        if cached and not fresh and cached.lasts(BASE_SECONDS, since):
            return cached.found
        unread = ("base", repo, await _whose(repo))
        if unread in self._unanswered:
            return ""
        asked_at = datetime.now(UTC)
        try:
            head = await self.host.base_head(repo)
        except Exception:  # noqa: BLE001 - unknown, and no one is moved on an unknown
            self._unanswered.add(unread)
            return ""
        if cached and cached.found != head:
            # The workflow commits this pass read are the older head's.
            self._workflow_reads = {key: kept for key, kept in self._workflow_reads.items() if key[0] != repo}
        self._bases[repo] = _Read(head, asked_at)
        return head

    async def _limit_facts(self, task: dict, pull: Any, check: check_limits.Check) -> dict[str, Any]:
        """For a task whose check stopped at a time limit that is too low (check_limits.of_task): the open issue that
        raises that limit, by its name (rules.Facts limit_issue), and the default branch's workflow commits its pull
        request does not stand on, when its checks have not run with them yet (workflows_behind, _ran_with).

        The code host is asked (checks_again.workflows_behind) only once the default branch's newest commit or the
        pull request's head moved since the answer held for the task, and the branch's workflow commits are read once
        in a pass for all its tasks: a pass with nothing new on the default branch asks nothing. An answer the code
        host could not give is asked again next pass, and the task waits meanwhile."""
        read = self._mergeable.get(task["id"])
        ref, commits = await self._limit_read(task, pull, check, read.base if read else "")
        # Named as a blocked task names the issue it waits on (dependency).
        named = {"limit_issue": ref.removeprefix("github:")} if ref else {}
        return {**named, "workflows_behind": commits} if commits else named

    async def _limit_read(
        self, task: dict, pull: Any, check: check_limits.Check, base: str, since: datetime | None = None
    ) -> tuple[str, str | None]:
        """The open issue that raises the check's time limit, and the default branch's workflow commits that the pull
        request's checks have not run with: "" for none, None when they could not be read. base: the branch the pull
        request merges into. since: the default branch's head as it was read before then is read again."""
        repo = str(task.get("repo") or getattr(pull, "repo", "") or "")
        key = (repo.lower(), check.key)
        if key not in self._raising:
            found = await asyncio.to_thread(check_limits.raising, {repo: [check]})
            self._raising[key] = found.get(repo, {}).get(check.key, "")
        ref = self._raising[key]
        was = self._raised.get(task["id"], "")
        self._raised[task["id"]] = ref
        head = str(getattr(pull, "head_sha", "") or "")
        base_head = await self._base_head(repo, bool(was) and not ref, since)
        if not head or not base_head or not base:
            return ref, None
        held = self._behind.get(task["id"])
        whose = await _whose(repo)
        workflows, compared = ("workflows", repo, base, whose), ("behind", repo, base, head, whose)
        if held is not None and held[:2] == (base_head, head):
            behind, commits = held[2], held[3]
        elif {workflows, compared} & self._unanswered:
            return ref, None
        else:
            answer, err = await checks_again.workflows_behind(repo, base, head, self._workflow_reads, self.host)
            if answer is None:
                self._unanswered.add(compared if (repo, base) in self._workflow_reads else workflows)
                log.info("task %s: whether %s has a workflow change its branch lacks could not be read: %s",
                         task["id"], base, err)  # fmt: skip
                return ref, None
            behind, commits = answer, checks_again.workflow_key(self._workflow_reads.get((repo, base)) or [])
            self._behind[task["id"]] = (base_head, head, behind, commits)
        ran = not behind or not commits or await asyncio.to_thread(_ran_with, task["id"], head, commits)
        return ref, "" if ran else commits

    async def _settle_unread(self, task: dict, decision: Decision, facts: Facts) -> None:
        """A ready task whose status was written before GitHub said whether its pull request needs a reviewer
        (failures.REVIEW_UNREAD), once this pass read it: its status says what was read, so its timeline and its row
        stop saying that GitHub has not answered. A reviewer's wait keeps its kind, and anything else is said as the
        run would have said it, ready to merge."""
        if task.get("status") != "ready" or task.get("reason_kind") != failures.REVIEW_UNREAD:
            return
        if decision.kind == failures.REVIEW_UNREAD or facts.mergeable == "unknown":
            # GitHub has not answered this pass either, of its reviews or of the pull request itself.
            return
        kind = (
            decision.kind
            if decision.kind in failures.REVIEW_KINDS
            else ("ready_for_merge" if task.get("goal_id") else "ready_no_goal")
        )
        named = {**(task.get("reason_facts") or {}), **decision.facts}
        try:
            settled = await asyncio.to_thread(
                self.tasks.set_status,
                task["id"],
                "ready",
                said.kind_text(kind, named),
                reason_kind=kind,
                reason_facts=named,
                only_from="ready",
            )
            # The rest of the pass has the reason it wrote itself, or its own step would be for a task that changed.
            task.update({each: settled.get(each) for each in ("status_reason", "reason_kind", "reason_facts")})
        except TaskApiError as err:
            log.info("%s: could not say what GitHub answered of its reviews: %s", task["id"], err)

    def forget_reads(self, task_id: str) -> None:
        """Drop what was read of the task's pull request, so the next pass reads it fresh after a remedy."""
        self._mergeable.pop(task_id, None)
        self._pulls.pop(task_id, None)
        self._asked.pop(("conflict", task_id), None)

    def _forget_named(self, woken: Woken) -> None:
        """Drops what is kept of each repo and person an event names, so this turn reads it again: the repo's newest
        commit, whether the person has a model key, and whom their goals act as."""
        repos = _lowered(woken.repos)
        self._bases = {repo: kept for repo, kept in self._bases.items() if repo.lower() not in repos}
        for email in woken.people:
            user_keys_api.forget(email)
        if woken.people:
            acting.forget()

    def _forget_stale(self, woken: Woken, look: list[dict]) -> None:
        """Drops what was read of a pull request an event says changed, so this turn reads it again: that of a task the
        event names, and that of a task whose merge waits for a base branch whose checks ran."""
        repos = _lowered(repo for one in woken.apart if "base_check_ran" in one.types for repo in one.repos)
        for task in look:
            kept = self._mergeable.get(task["id"])
            on_base = kept is not None and kept.how == "base_failing" and str(task.get("repo")).lower() in repos
            if task["id"] in woken.tasks or on_base:
                self.forget_reads(task["id"])

    async def _act(
        self,
        task: dict,
        goal: dict | None,
        pull: Any,
        decision: Decision,
        result: PassResult,
        facts: Facts | None = None,
    ) -> None:
        """Apply the remedy the decision names, and record the try in the ledger (ledger.py). facts: what the decision
        was made from, which a remedy's words may name (remedies.Context)."""
        task_id = task["id"]
        try:
            remedy = registry.get(decision.action)
        except ValueError as err:
            result.errors.append(f"{task_id}: {err}")
            return
        tried = remedy.tries(task) + 1
        record = {
            "task_id": task_id,
            "goal_id": task.get("goal_id"),
            "situation": decision.situation,
            "remedy": remedy.id,
            "try": tried,
            # A send-back that is none of the task's tries has no limit to be counted against.
            "of": None if decision.situation in UNCOUNTED_SITUATIONS else remedy.of(task),
            "because": decision.reason,
        }
        try:
            outcome = await remedy.apply(remedies.Context(task, goal, pull, decision, self, facts))
        except remote.Unreachable as err:
            # The step may have been taken, so the ledger says neither that it was nor that it failed: a later pass
            # decides from where the task stands then.
            result.errors.append(f"{task_id}: {decision.action}: {err}")
            self.forget_reads(task_id)
            await asyncio.to_thread(_acted, task_id, said.capped(str(err)))
            log.warning("task %s: no answer to its %s: %s", task_id, remedy.id, err, extra={"problem": "outside"})
            return
        except (TaskApiError, CodeHostError, WorkflowUnreachable, ValueError) as err:
            result.errors.append(f"{task_id}: {decision.action}: {err}")
            await asyncio.to_thread(_acted, task_id, said.capped(str(err)))
            await self._record(
                {
                    **record,
                    "outcome": "failed",
                    "did": "could not apply it",
                    "next": "it is tried again later",
                    "error": said.capped(str(err)),
                }
            )
            status = err.status if isinstance(err, TaskApiError) else 0
            refused = 400 <= status < 500 and status != 409
            if refused and await asyncio.to_thread(ledger.refused_in_a_row, task_id, remedy.id) == ledger.REFUSALS:
                # Muxxy's own service refused its own remedy: a defect in Muxxy, whatever the task. It names no
                # task, so System health keeps one problem for the remedy and files it.
                log.error(
                    "the Task Manager's %s was refused %d times in a row for one task (Task API %d). Where the "
                    "remedy has a next step the Task Manager takes it; otherwise it tries again each hour. This "
                    "is a defect in Muxxy: file it from the Health page",
                    remedy.id,
                    ledger.REFUSALS,
                    status,
                    extra={"problem": "defect"},
                )
            return
        if outcome is None:
            return
        if remedy.id == "cancel_for_goal":
            result.canceled.append(task_id)
        elif outcome.outcome == "done":
            result.ended.append(task_id)
        else:
            (result.recovered if remedy.id == "recover" else result.driven).append(task_id)
        await asyncio.to_thread(_acted, task_id, "")
        await self._record(
            {
                **record,
                "outcome": outcome.outcome,
                "did": outcome.did,
                "next": outcome.next,
                "error": None,
                **({"finding": outcome.finding or decision.finding} if (outcome.finding or decision.finding) else {}),
            }
        )
        # What the supervisor did for one task: that task's own state, which is no System health problem.
        log.info("task %s: %s, so the supervisor %s", task_id, decision.reason, outcome.did)

    async def _record(self, record: dict) -> None:
        """One try in the ledger: its row, and its remedy_applied event. A ledger that cannot be written is
        logged: the remedy stands either way."""
        try:
            await asyncio.to_thread(ledger.write, record)
        except Exception as err:  # noqa: BLE001 - the remedy was applied; only its record is missing
            # Most often a row the database refuses, which only a code change fixes; a database outage is rarer.
            log.error(
                "task %s: could not record remedy %s: %s",
                record["task_id"],
                record["remedy"],
                err,
                extra={"problem": "defect"},
            )
        payload = {k: record[k] for k in ("situation", "remedy", "try", "outcome", "because", "did", "next")}
        payload["of"] = record["of"] or 0
        if record.get("error"):
            payload["error"] = record["error"]
        self.events.emit("remedy_applied", payload, task_id=record["task_id"], actor="supervisor")


def _due(decision: Decision, earlier: standing.Standing | None, now: datetime) -> bool:
    """Whether the supervisor acts on the task this pass. A recovery waits for the task to have stood GRACE
    with no workflow; any action that failed waits longer after each failure before it is tried again."""
    if decision.action == "recover" and (earlier is None or now - earlier.since < GRACE):
        return False
    if earlier is None or earlier.acted_at is None:
        return True
    return now - earlier.acted_at >= retrying.wait_after(earlier.attempts, RETRY_FIRST, RETRY_LONGEST)


# The data the run recorded of a pull request's check that stopped (run_service/workflows.py _stop_facts), which the
# Task Manager's sentence names in words (said.py CHECK_WORDS).
CHECK_FACTS = ("check", "check_stop", "reason", "limit_seconds", "usual_seconds", "step", "started")


def _cause(task: dict, stopped: bool) -> dict[str, Any]:
    """The cause a failed or review_unresolved task stopped on, read once for every rule (rules.Facts cause): what its
    record names that the table knows (failures.of; for a review loop, failures.review_stop). For a review loop that
    ended on a check that stopped, where no failure was the work's, the check's data as the run recorded it too
    (rules.Facts cause_facts). Nothing for any other task."""
    if not stopped:
        return {}
    cause = failures.review_stop(task) if task.get("status") == "review_unresolved" else failures.of(task).cause
    named = _named_facts(task.get("reason_facts") or {}) if cause in failures.CHECK_CAUSES else ()
    return {"cause": cause, **({"cause_facts": named} if named else {})}


def _named_facts(recorded: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
    """The data of checks that stopped that a sentence names (CHECK_FACTS), as rules.Facts holds it: each fact that
    has a value, a list as a tuple of its words."""
    named = []
    for key in CHECK_FACTS:
        value = recorded.get(key)
        if isinstance(value, list):
            value = tuple(str(v) for v in value if str(v))
        if value not in (None, "", (), False):
            named.append((key, value))
    return tuple(named)


@dataclass(frozen=True)
class _Read[T]:
    """What the code host answered. at: when it was asked. clock: the same on the clock that only goes forward."""

    found: T
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    clock: float = field(default_factory=time.monotonic)

    def lasts(self, seconds: float, since: datetime | None = None) -> bool:
        """Whether it still stands so long after it was read, for whoever asks what is so since then."""
        return time.monotonic() - self.clock < seconds and (since is None or self.at > since)


@dataclass(frozen=True)
class _Mergeable:
    """What the Task Manager read of a task's pull request for a merge (_how_mergeable): how it stands
    (pulls.MERGEABLE) and when it was read, the required checks its head has no run of, the data of the checks that stopped there, for a
    sentence (_named_facts), the branch it merges into, and who was asked for a review it needs."""

    read: _Read[str]
    missing: tuple[str, ...]
    stopped: tuple[tuple[str, Any], ...]
    base: str = ""
    # With how review_required or changes_requested: what GitHub said of its reviews (code_hosts.ReviewNeed).
    need: Any = None

    @property
    def how(self) -> str:
        return self.read.found


def left_to_timer(task: dict, earlier: standing.Standing | None) -> bool:
    """Whether events leave a task where it stands for the timer's turn. A stopped one only while no model has read its
    failure, since each look asks one. Any other whose wait ends by itself (rules.ENDS_ITSELF) and that no event ends
    (waits.py), which each look asks about again, and one whose last action failed, which is tried again after a wait."""
    if earlier is None:
        return False
    if task["status"] in STOPPED:
        return earlier.situation == "failure_unread"
    asked_again = earlier.situation in ENDS_ITSELF and not waits.TASK_MANAGERS[earlier.situation].events
    return asked_again or bool(earlier.last_error)


def reached(woken: Woken, found: list[dict], before: Mapping[str, standing.Standing]) -> set[str]:
    """The ids of the open tasks an event's turn looks at. Events that name nothing reach every task. Any other reaches:

    - each task it names, and the task of an issue it names;
    - every task of a goal whose status changed, and every task in a repo whose base branch's checks ran;
    - each stopped task that waits on what it names (`_ends_wait`), as the last look saved it (before);
    - each blocked task that waits on an issue it names, or on the issue of a task it names (`_waits_on`).

    An event about one task names its goal too, and reaches none of the goal's other tasks by that."""
    if woken.everything:
        return {task["id"] for task in found}
    blocked = [task for task in found if task["status"] == "blocked"]
    stopped = {task["id"]: before[task["id"]] for task in found if task["status"] in STOPPED and task["id"] in before}
    links = _links(blocked, woken.tasks) if blocked or any(kept.about for kept in stopped.values()) else []
    # A task that closed is not among the open ones, so its issue is read from its link.
    issue_of = {row["task_id"]: row["ref"] for row in links if row["task_id"] in woken.tasks}
    own = {row["ref"]: row for row in links}
    refs = woken.issues | set(issue_of.values())
    ids = {task["id"] for task in blocked if refs & set(_waits_on(task, own.get(task.get("external_ref"))))}
    for one in woken.apart:
        goals = one.goals if "goal_changed" in one.types and wakes.STATUS in one.fields else frozenset()
        repos = _lowered(one.repos) if "base_check_ran" in one.types else set()
        blockers = one.issues | {issue_of[task_id] for task_id in one.tasks if task_id in issue_of}
        ids |= {
            task["id"]
            for task in found
            if task["id"] in one.tasks
            or task.get("external_ref") in one.issues
            or task.get("goal_id") in goals
            or str(task.get("repo")).lower() in repos
            or (task["id"] in stopped and _ends_wait(one, blockers, stopped[task["id"]]))
        }
    return ids


# The events that tell of a blocker: one says that its task stopped or started, the other finds a close whose own event
# was lost. Each reaches a task that waits for that issue, whatever its condition.
BLOCKER_MOVED = frozenset({"task_status_changed", "change_found"})


async def _whose(repo: str) -> str:
    """Whose GitHub connection the running work's calls about the repo use, "" for the GitHub App. It is part of what is
    remembered as unanswered: a connection that no longer works says nothing of another's."""
    return await asyncio.to_thread(acting.for_repo, work.current().acts_as, repo)


def _ends_wait(one: Woken, blockers: Collection[str], kept: standing.Standing) -> bool:
    """Whether an event may change what a stopped task waits on: it names something the task's condition is about, and
    its type ends that condition (waits.py). Or it says that an issue the task waits for moved. blockers: the issues it
    names, and those of the tasks it names. No condition has code of its own here."""
    about = {kind: set(kept.about.get(kind) or ()) for kind in waiting.ABOUT}
    issues = {waiting.name(ref) for ref in blockers}
    if one.types & BLOCKER_MOVED and issues & about[waiting.ISSUES]:
        return True
    ends = waits.STOPPED.get(kept.condition)
    if ends is None or not one.types & set(ends.events):
        return False
    named = {
        waiting.PEOPLE: one.people,
        waiting.ISSUES: issues,
        waiting.REPOS: _lowered(one.repos),
        waiting.GOALS: one.goals,
    }
    return any(about[kind] & names for kind, names in named.items())


def _links(tasks: list[dict], named: Collection[str]) -> list[dict[str, Any]]:
    """What the goals keep of the issues of these tasks, and of the issues whose tasks are named."""
    with db.session(autocommit=True) as conn:
        return goal_store.waits_of_links(
            conn, [task["external_ref"] for task in tasks if task.get("external_ref")], list(named)
        )


def _lowered(repos: Iterable[str]) -> set[str]:
    """Repo names as GitHub compares them: whatever their case."""
    return {repo.lower() for repo in repos}


def _waits_on(task: dict, link: dict | None) -> list[str]:
    """The issues a task waits on. A blocked one: those its own issue names now (its link's `depends_on`), else those
    the task was made with. One that stopped for a change it needs first: those the planner wrote on it
    (planner/first_changes.py). Until the planner has looked at this stop, those its issue and its goal's plan name
    (store.waits_of), so a task that stops again still waits for the issue it waited for."""
    named = (link or {}).get("depends_on") or []
    if task["status"] == "blocked":
        return named or task.get("depends_on") or []
    waits = task.get("waits_on")
    return waits if waits is not None else goal_store.waits_of(named, link)


type Open = list[tuple[str, dict | None]]


def open_waits(conn: Any, tasks: Iterable[dict]) -> dict[str, Open]:
    """The issues that each of these tasks waits on (_waits_on) and that are still open, by the task's id, each with its
    goal's link, or None for one no goal has. That one is open as far as the records say: the planner's sweep reads it
    in its tracker, and takes it off a stopped task once it closed. While the planner has not looked at a stop, or found
    nothing open for it, only an issue an open goal holds counts: the record of any other may be old, and nothing here
    would end that wait."""
    tasks = list(tasks)
    own = goal_store.links_of(conn, [task["external_ref"] for task in tasks if task.get("external_ref")])
    asked = {task["id"]: _waits_on(task, own.get(task.get("external_ref") or "")) for task in tasks}
    unlooked = [task["id"] for task in tasks if task["status"] != "blocked" and task.get("waits_on") is None]
    held = goal_store.holders(conn, [ref for task_id in unlooked for ref in asked[task_id]])
    asked |= {task_id: [ref for ref in asked[task_id] if ref in held] for task_id in unlooked}
    links = goal_store.links_of(conn, [ref for refs in asked.values() for ref in refs])
    return {
        task_id: [(ref, links.get(ref)) for ref in refs if ref not in links or links[ref]["state"] != "closed"]
        for task_id, refs in asked.items()
    }


class Waited:
    """What is read of the issues that these tasks wait on, for `dependency`: read once, however many tasks they are."""

    def __init__(self, tasks: list[dict]) -> None:
        self._own = {task["id"]: task.get("external_ref") or "" for task in tasks}
        self._circles: set[tuple[str, str]] | None = None
        with db.session(autocommit=True) as conn:
            self.open = open_waits(conn, tasks)
            # The open goal that has each of these issues.
            self.held = goal_store.holders(conn, sorted({ref for waits in self.open.values() for ref, _ in waits}))

    def in_circle(self, ref: str, own: str) -> bool:
        """Whether the issue that a task waits on waits for the task's own one."""
        if self._circles is None:
            pairs = {(ref, self._own[task_id]) for task_id, waits in self.open.items() for ref, _ in waits}
            with db.session(autocommit=True) as conn:
                self._circles = goal_store.waiting_for(conn, {pair for pair in pairs if pair[1]})
        return (ref, own) in self._circles


def _first_open(task: dict) -> str:
    """The first open issue the stopped task waits on, by the name a person writes, or empty when there is none."""
    with db.session(autocommit=True) as conn:
        waits = open_waits(conn, [task])[task["id"]]
    return waits[0][0].removeprefix("github:") if waits else ""


def dependency(
    task: dict, by_id: dict[str, dict], before: dict[str, standing.Standing], waited: Waited | None = None
) -> tuple[str, str]:
    """Where the issues a task waits on stand (rules.DEPENDENCIES), and the first one in the way: a blocked task, or one
    that stopped for a change one of them makes.

    It goes on when every issue it depends on closes, which needs each to be worked on. An issue whose task runs, is
    queued, or is being retried by the supervisor is not in the way. One is in the way when:

    - its task ended without closing it and waits on an operator, or it is the task's own issue (stuck);
    - its goal, which asks nobody, set it aside before it had a task (aside);
    - it waits for the task's own issue, or its goal for this one's, so neither would ever go on (circle);
    - no open goal has it, and no task of it goes on, so nothing closes it (unheld).

    An issue whose task waits on an outside system's outage holds this one too, and nobody is asked (outside).

    waited: what was read of the issues it waits on, with those of other tasks. Read here when it is left out."""
    own = task.get("external_ref") or ""
    unheld = ""
    held_by: tuple[str, str] | None = None
    waited = waited or Waited([task])
    for ref, held in waited.open[task["id"]]:
        name = str(ref).removeprefix("github:")
        if ref == own:
            return "stuck", f"{name}, its own issue"
        other = by_id.get(held["task_id"]) if held and held.get("task_id") else None
        status = other["status"] if other else ""
        ended = status in ("failed", "canceled", "review_unresolved")
        if held is None or held.get("dropped") or (ref not in waited.held and (ended or not held.get("task_id"))):
            unheld = unheld or name
            continue
        was = before.get(held["task_id"]) if held.get("task_id") else None
        if ended and was and (was.owner == "operator" or was.situation == SET_ASIDE):
            return "stuck", name
        if status in ("blocked", "ready") and was and was.situation == SET_ASIDE:
            return "stuck", name
        if held.get("set_aside") and not held.get("task_id"):
            # Held for a person or refused, in a goal that asks nobody (planner/aside.py): nothing will close it.
            return "aside", name
        if own and status not in (*shown.LIVE, "ready") and waited.in_circle(ref, own):
            return "circle", name
        if was and was.owner == "outside" and was.system:
            # Not in the way of anyone a person could ask: it waits out an outage, and so does this one.
            held_by = held_by or (name, was.system)
    if unheld:
        return "unheld", unheld
    # "name|system": the first issue an outage holds, and the outside system holding it.
    return ("outside", f"{held_by[0]}|{held_by[1]}") if held_by else ("open", "")


@dataclass(frozen=True)
class Reviews:
    """What a task's reviews came to, from its pull_request_reviewed events."""

    rounds: int = 0
    clean: int = 0
    # The findings the last review left open, and the commit it passed when it was clean.
    findings_open: int = 0
    clean_head: str = ""


def reviews_seen(events: Events, task_id: str) -> Reviews:
    """The task's reviews so far. An event service that cannot be read gives none, and the rules then decide
    as they did before a review was read."""
    try:
        found = events.read(0, 500, task_id=task_id, event_type="pull_request_reviewed").get("events") or []
    except Exception as err:  # noqa: BLE001 - unread is the same as none
        log.warning("task %s: its reviews could not be read: %s", task_id, err, extra={"problem": "outside"})
        return Reviews()
    verdicts = [e.get("payload") or {} for e in found]
    if not verdicts:
        return Reviews()
    last = verdicts[-1]
    clean = last.get("verdict") == "clean"
    return Reviews(
        rounds=len(verdicts),
        clean=sum(1 for v in verdicts if v.get("verdict") == "clean"),
        findings_open=0 if clean else int(last.get("findings") or 0),
        clean_head=str(last.get("head_sha") or "") if clean else "",
    )


def run_base(events: Events, task_id: str) -> str:
    """The commit the task's last run started from, as its run_guidance event records it. Empty when no run
    recorded one, or the event service cannot be read."""
    try:
        found = events.read(0, 500, task_id=task_id, event_type="run_guidance").get("events") or []
    except Exception as err:  # noqa: BLE001 - unread is the same as none
        log.warning("task %s: its runs' guidance could not be read: %s", task_id, err, extra={"problem": "outside"})
        return ""
    return str((found[-1].get("payload") or {}).get("base") or "") if found else ""


def last_tier(events: Events, task_id: str) -> str:
    """The tier the task's last route picked, from its task_routed events; empty when it was never routed."""
    found = events.read(0, 500, task_id=task_id, event_type="task_routed").get("events") or []
    return str((found[-1].get("payload") or {}).get("tier") or "") if found else ""


def remedies_left(task: dict, events: Events, past_turns: bool = False) -> dict[str, Any]:
    """Whether each remedy for a failed or unresolved task still has tries left: the task policy's tries,
    less those the ledger counts. A task whose last route was already the complex tier has no stronger
    model to try, and one past its size's turns (past_turns) gets neither a stronger model nor more fix
    rounds: only a split is left to it, as too_large decides. Nor does a stop that counted a run's whole spend
    limit (failures.Cause.guessed): the send-back would carry that guess, and its first run would stop for budget.
    The retry remedy's tries are the task's drives, or its restart retries after the worker's own restart
    (rules.retries), which the Task API counts, so the policy only turns it on or off (retry_left)."""
    policy = routing.task_policy()
    stronger = last_tier(events, task["id"]) != "complex" and ledger.tries(task["id"], "retry_stronger") < remedy_tries(
        policy, "retry_stronger"
    )
    stronger = stronger and not ledger.gave_way(task["id"], "retry_stronger")
    again = ledger.tries(task["id"], "fix_again") < remedy_tries(policy, "fix_again")
    guessed = failures.of(task).guessed
    again = again and not ledger.gave_way(task["id"], "fix_again") and not past_turns and not guessed
    stronger = stronger and not past_turns and not guessed
    # A failed task too large for one run is the planner's to split, within its tries (too_large).
    split = too_large.too_large(task, events)
    return {
        "stronger_left": stronger,
        "fix_again_left": again,
        "split_left": split,
        "retry_left": Retry().enabled(policy),
    }


def start_over_left(task: dict, events: Events | None = None) -> bool:
    """Whether the supervisor may still start the task over: the task policy's tries, less those in the ledger,
    and room under the task's spend limit for a run that costs what its last one did. A start over keeps what
    the task spent, so one with no room would only be held for budget at its first run. Never for a pull request
    Muxxy did not open, which a start over would close (tasks/kinds.py adopted)."""
    if kinds.adopted(task):
        return False
    if ledger.tries(task["id"], "start_over") >= remedy_tries(routing.task_policy(), "start_over"):
        return False
    if ledger.gave_way(task["id"], "start_over"):
        return False
    if events is None or task.get("max_usd") is None:
        return True
    spent, last = spent_and_last(events, task["id"])
    return Decimal(str(task["max_usd"])) - spent >= last


# How often the merge is asked for at one commit when each refusal was only a check still running.
MERGE_ASKS_PER_HEAD = 5


def _merge_refused_at(task: dict, head: str) -> bool:
    """Whether the supervisor already asked for the task's merge at this commit and was refused. A refusal for
    a required check that was still running does not count, up to MERGE_ASKS_PER_HEAD asks: the code host said
    the pull request could merge a moment before its check had finished."""
    if not head or failures.waits_for_base(task):
        # The code host was not asked: the merge waited for the base.
        return False
    asked = [
        row
        for row in ledger.read(task_id=task["id"], limit=50)
        if row["remedy"] == "merge" and row["situation"] == "merge_due" and head[:12] in (row["because"] or "")
    ]
    if not asked:
        return False
    # A refusal for a required check that has not run is GitHub's to clear, not a person's (_checks_never_ran).
    return not failures.of(task).merge_waits_on_checks


def _checks_never_ran(task: dict, head: str) -> bool:
    """Whether the task's merge was asked for MERGE_ASKS_PER_HEAD times at this commit and each time refused
    only because a required check had not run: its checks never started."""
    if not head or not failures.of(task).merge_waits_on_checks:
        return False
    asked = 0
    # Newest first: only the asks since the checks were last restarted at this commit count.
    for row in ledger.read(task_id=task["id"], limit=50):
        if checks_again.restarted_at(row, head):
            break
        if row["remedy"] == "merge" and row["situation"] == "merge_due" and head[:12] in (row["because"] or ""):
            asked += 1
    return asked >= MERGE_ASKS_PER_HEAD


def _ran_with(task_id: str, head: str, commits: str) -> bool:
    """Whether the task's checks already ran with the default branch's workflow files of these commits
    (checks_again.workflow_key): the Task Manager sent it back for them (rules check_limit_raised), or the wait for its
    checks restarted them at this head with them (checks_again.restarted_for). Then a send-back runs nothing new."""
    for row in ledger.read(task_id=task_id, limit=50):
        if row["situation"] == "check_limit_raised" and row.get("finding") == commits and row["outcome"] != "failed":
            return True
        if checks_again.restarted_at(row, head) and checks_again.restarted_for(row.get("finding")) == commits:
            return True
    return False


def _waited_on(earlier: standing.Standing | None, system: str) -> bool:
    """Whether the Task Manager's last look left the task to wait on this outside system."""
    return earlier is not None and earlier.owner == "outside" and earlier.system == system


def _restarted_at(task: dict, head: str, since: datetime | None = None) -> bool:
    """Whether the checks of the task's pull request were already restarted at this head commit, by the supervisor,
    the run's wait for its checks or a person (checks_again.restarted_at), or the supervisor may not restart them at
    all (the task policy's `remedies.restart_checks` is 0). since: when GitHub Actions last came back, so a restart
    made into its outage or trouble does not count."""
    if remedy_tries(routing.task_policy(), "restart_checks") <= 0:
        return True
    if not head:
        return False
    return any(checks_again.restarted_at(row, head, since) for row in ledger.read(task_id=task["id"], limit=50))


def _retry_at(task: dict, wait: timedelta) -> str:
    """When the wait before the next try of a stopped task ends, as an ISO time; empty with no time kept."""
    changed = task.get("status_changed_at")
    return (datetime.fromisoformat(str(changed)) + wait).isoformat() if changed else ""


def _since_status(task: dict, now: datetime) -> timedelta:
    """How long the task has been in its status. One with no time kept for it has been there longer than
    anything waits: it changed before the time was kept."""
    changed = task.get("status_changed_at")
    if not changed:
        return timedelta.max
    return now - datetime.fromisoformat(str(changed))


# How long after a raise the Task Manager sends no end to the same hold.
RAISE_SETTLES_MINUTES = 5

# What a run that ended without reporting its turns counts as: it died or timed out, and those are the runs
# that used the most.
UNREPORTED_TURNS = 80


def turns_so_far(events: Events, task_id: str) -> int:
    """The turns the task's runs have used since a person last sent it back or started it over: each run's
    reported turns (run_finished), and UNREPORTED_TURNS for a run that finished with none reported."""
    kinds = "attempt_finished,run_finished,task_retried,task_restarted"
    page = events.read(0, 5000, task_id=task_id, event_type=kinds)
    reported: dict[Any, int] = {}
    attempts: list[tuple[Any, bool]] = []
    for event in page.get("events") or []:
        kind = event["event_type"]
        if kind in ("task_retried", "task_restarted"):
            reported, attempts = {}, []
        elif kind == "run_finished":
            reported[event.get("run_id")] = int((event.get("payload") or {}).get("turns") or 0)
        else:
            # A run that spent nothing never reached a model: a candidate that failed in an outage used no turns.
            spent = Decimal(str((event.get("payload") or {}).get("spent_usd") or 0)) > 0
            attempts.append((event.get("run_id"), spent))
    return sum(reported[run] if run in reported else (UNREPORTED_TURNS if spent else 0) for run, spent in attempts)


# The size of the task's issue, on the row of a task that is read with others (stop_steps/facts.py).
SIZE = "issue_size"


def _size(task: dict) -> str | None:
    """The size the planner gave the task's issue; None for a task with no issue or an issue never sized."""
    if SIZE in task:
        return task[SIZE]
    ref = task.get("external_ref")
    if not ref:
        return None
    with db.session(autocommit=True) as conn:
        link = goal_store.link(conn, ref)
    return str(link["size"]) if link and link["goal_id"] == task.get("goal_id") and link["size"] else None


def over_turns(events: Events, task: dict) -> bool:
    """Whether the task has used more turns than Turns per task by size (Advanced) lets its size use. Past it the Task
    Manager sends the task back no more by itself: no stronger retry, further fix rounds or start over. A
    merge, a check restart, a retry after an outage and the one counted raise are none of those."""
    most = max_turns_for(_size(task))
    return most is not None and turns_so_far(events, task["id"]) > most


def spent_and_last(events: Events, task_id: str) -> tuple[Decimal, Decimal]:
    """What the task's runs have spent since a person last sent it back to the queue or started it over, and
    what the last of those runs cost, from the runs' attempt_finished events."""
    page = events.read(0, 5000, task_id=task_id, event_type="attempt_finished,task_retried,task_restarted")
    spent = last = Decimal(0)
    for event in page.get("events") or []:
        if event["event_type"] in ("task_retried", "task_restarted"):
            spent = last = Decimal(0)
        else:
            last = Decimal(str((event.get("payload") or {}).get("spent_usd") or 0))
            spent += last
    return spent, last


def spent_so_far(events: Events, task_id: str) -> Decimal:
    """What the task's runs have spent since a person last sent it back to the queue or started it over. A
    recovered task's next workflow counts it against the task's spend limit, so a recovery never gives a task
    its limit to spend again. The Task Manager's own start over is a drive, so it keeps the count."""
    return spent_and_last(events, task_id)[0]


def _standings() -> dict[str, standing.Standing]:
    with db.session(autocommit=True) as conn:
        return standing.read(conn)


def _save(task_id: str, decision: Decision) -> bool:
    with db.session(autocommit=True) as conn:
        return standing.save(conn, task_id, decision)


def _acted(task_id: str, error: str) -> None:
    with db.session(autocommit=True) as conn:
        standing.acted(conn, task_id, error)


def _forget(keep: list[str]) -> None:
    with db.session(autocommit=True) as conn:
        standing.forget(conn, keep)


def _admitted() -> set[str]:
    """The tasks the scheduler holds a place for: it started a workflow for each."""
    with db.session(autocommit=True) as conn:
        return {row[0] for row in admitted(conn)}


def _approval(task: dict) -> dict[str, Any] | None:
    """What the hold of a change to Muxxy's own repo names in its sentence (said.py merge_needs_approval,
    change_sent_back), from the task's record; None for any other task."""
    if failures.of(task).held not in (failures.HELD_APPROVAL, failures.HELD_SENT_BACK):
        return None
    facts = task.get("reason_facts") or {}
    return {key: facts[key] for key in ("needs", "why", "yolo_ended", "who") if facts.get(key)}


def _goal_state(goal: dict | None, task: dict) -> str:
    """The goal's status as the Task Manager reads it for one of its tasks: active for the fix of a reviewing goal's
    document (kinds.DOCUMENT_FIX), which runs as an active goal's task does; else the goal's own status, or none."""
    if goal is None:
        return "none"
    if goal.get("status") == "reviewing" and kinds.of(task) == kinds.DOCUMENT_FIX:
        return "active"
    return str(goal["status"])


def _owner_on_github(goal: dict | None, task: dict) -> bool:
    """Whether the goal's owner may act on the task's repo on GitHub's own pages. A Muxxy dev has no access of their own
    to Muxxy's own repo, where the GitHub App works for them (acting.for_repo). A task of no goal is a sysadmin's."""
    owner = owners.owner_of(goal) if goal else ""
    return not owner or bool(acting.for_repo(owner, str(task.get("repo") or "")))


def _goal(goal_id: str) -> dict | None:
    with db.session(autocommit=True) as conn:
        try:
            return goal_store.get(conn, goal_id)
        except goal_store.NotFound:
            return None
