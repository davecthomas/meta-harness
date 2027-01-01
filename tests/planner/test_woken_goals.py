"""A goal's turn and the Task Manager's, started by the events of what changed (planner/wakes.py, supervisor/loop.py
`reached`), with no wait for their timers.

Each pass's timer is an hour long here, and its first turn is over before a test begins. So whatever moves in a test
moved because an event said where to look. Every event the planner records comes back to it as the event service's tail
gives it, so a turn's own events start the next turn, as they do in production.
"""

import ast
import asyncio
import functools
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import ai, db, passes
from meta_harness.events import client as events_client
from meta_harness.events import following
from meta_harness.events.following import Follower
from meta_harness.planner import plan_holds, reach, repo_pick, service, sizing, store, user_keys_api, wakes
from meta_harness.planner.service import create_app
from meta_harness.supervisor import diagnose, standing
from meta_harness.supervisor.loop import PassResult, Supervisor
from meta_harness.trackers.base import TrackerError

from . import test_intake
from .test_plan_holds import _in_a_chain
from .test_label_watch import Tasks, Tracker
from .test_planner import OPERATOR, REPO, Events, FakeTasks, _label, _no_title, _number, migrated, registry  # noqa: F401
from .test_planning import _feature

pytestmark = pytest.mark.db
budgets_stop, yolo_offered = test_intake.budgets_stop, test_intake.yolo_offered

SWEEP, TASK_MANAGER = "sweep", "supervisor"
HOUR = 3600
# An event both passes are woken by, about a repo no goal and no task is in.
ELSEWHERE = {"repo": "nobody/nothing"}
# A failure no rule knows, which a model reads: the call the tests know by this name.
READS = "read a failure"
UNREAD = {
    "status": "failed",
    "status_reason": "run 1 ended blocked: every call returns nothing; it needs a sandbox that answers",
    "reason_kind": "sandbox_blocked",
    "reason_facts": {"run": 1, "what": "every call returns nothing", "needs": "a sandbox that answers"},
}


class Log(Events):
    """The event service: the planner's follower hears each event as it is recorded, with its goal as the tail works it
    out. `hears` is off while a test sets its goals up."""

    def __init__(self, tasks: FakeTasks) -> None:
        super().__init__()
        self.tasks, self.hears = tasks, True
        self.follower = Follower("planner", None)  # type: ignore[arg-type]

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        event = events_client.new_event(event_type, fields.pop("source", "planner"), payload, **fields)
        passes.recorded(event)
        super().emit(event_type, payload, **{**fields, "event_id": event["event_id"]})
        task = self.tasks.tasks.get(str(event.get("task_id"))) or {}
        goal = (event.get("tags") or {}).get("goal_id") or (payload or {}).get("goal_id") or task.get("goal_id")
        if self.hears:
            self.follower.hear({**event, "goal_id": goal})
        return event["event_id"]


class ToldTracker(Tracker):
    """A tracker that is told each task's progress, as Jira is: told that the work is done, it closes the issue."""

    writes_progress = True

    def __init__(self) -> None:
        super().__init__()
        self.listed: list[str | None] = []
        self.down = False
        # How long each read of open issues takes.
        self.slow = 0.0
        # A test sets `holds` to keep the next read from answering until it is set. `held` says a read waits on it,
        # and `went_on` that it waits no more.
        self.holds: threading.Event | None = None
        self.held = threading.Event()
        self.went_on = threading.Event()
        # Tells a test that waits for a label's open issues to be listed (`listed_times`) of each time one is.
        self.listing = threading.Condition()

    def listed_times(self, label: str, times: int, seconds: float = 5.0) -> bool:
        """Waits until the label's open issues were listed this many times, and says whether they were. For a test
        that holds one goal's turn, where waiting for every turn to end (passes.settled) would wait for that one."""
        with self.listing:
            return self.listing.wait_for(lambda: self.listed.count(label) >= times, seconds)

    async def list_open(self, repo: str, label: str | None) -> list[Any]:
        with self.listing:
            self.listed.append(label)
            self.listing.notify_all()
        if self.down:
            raise TrackerError("the tracker did not answer", retryable=False)
        if self.slow:
            await asyncio.sleep(self.slow)
        if self.holds is not None and not self.held.is_set():
            self.held.set()
            await asyncio.to_thread(self.holds.wait, 10)
            self.went_on.set()
        return await super().list_open(repo, label)

    async def set_status(self, ref: str, status: str) -> str:
        if status == "done":
            self.issues[ref].state = "closed"
        return status


class Workflows:
    """Temporal, where each task that runs has its workflow."""

    async def state(self, task_id: str) -> str:
        return "running"

    async def end_at_pull_request(self, task_id: str, state: str, pr_url: str, stands: Any, still: Any) -> bool:
        return False


class Clock:
    """The passes' clock, which a test moves on past the timer."""

    def __init__(self) -> None:
        self.ahead, self.time = 0.0, time.time

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


@dataclass
class World:
    client: TestClient
    log: Log
    tracker: ToldTracker
    tasks: Tasks
    clock: Clock

    def says(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> None:
        """Another service records an event. Returns once every turn that follows from it has ended."""
        assert self.client.portal is not None
        self.client.portal.call(functools.partial(self.log.emit, event_type, payload, **fields))
        self.client.portal.call(passes.settled)

    def ends(self, task: dict[str, Any], status: str = "closed") -> None:
        """The Task API records that a task's status changed."""
        before, task["status"] = task["status"], status
        self.says("task_status_changed", {"from": before, "to": status}, task_id=task["id"])

    def timer(self) -> None:
        """The timer's turn of both passes."""
        self.clock.ahead += HOUR + 1
        self.says("base_check_ran", ELSEWHERE)

    def goal(self, label: str, **fields: Any) -> dict[str, Any]:
        body = {"statement": "Fix bugs", "repos": [REPO], "label": label, **fields}
        made = self.client.post("/v1/goals", json=body, headers=OPERATOR)
        assert made.status_code == 201, made.text
        return made.json()

    def read(self, goal: dict[str, Any]) -> dict[str, Any]:
        return self.client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()

    def task_of(self, ref: str) -> dict[str, Any] | None:
        return next((task for task in self.tasks.tasks.values() if task["external_ref"] == ref), None)


def _turns(name: str) -> tuple[int, int]:
    """How many turns of the pass its timer started, and how many an event did."""
    known = passes.status(name)
    return known.by_timer, known.by_event


@pytest.fixture
def world(migrated, registry, monkeypatch, caplog) -> Iterator[World]:  # noqa: F811
    monkeypatch.setattr(passes, "_statuses", {})
    monkeypatch.setattr(following, "start", lambda *args: None)
    monkeypatch.setattr(wakes, "_unfinished", set())
    monkeypatch.setattr(wakes, "_retrying", set())
    monkeypatch.setenv("MH_SUPERVISOR_SECONDS", str(HOUR))
    clock = Clock()
    monkeypatch.setattr(passes, "time", clock)
    for how in ("every", "on"):
        start = getattr(passes, how)

        def only_these(name: str, *args: Any, start: Any = start, **kwargs: Any) -> Any:
            return start(name, *args, **kwargs) if name in (SWEEP, TASK_MANAGER) else None

        monkeypatch.setattr(passes, how, only_these)
    with db.connect(autocommit=True) as conn:
        # The goals other tests left, which a timer's turn would go over too.
        conn.execute("TRUNCATE planner.goal CASCADE")
        conn.execute("TRUNCATE supervisor.standing")
    tasks, tracker = Tasks(), ToldTracker()
    log = Log(tasks)
    app = create_app(
        log,  # type: ignore[arg-type]
        tracker,  # type: ignore[arg-type]
        tasks,  # type: ignore[arg-type]
        operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=HOUR, titler=_no_title,
        workflows=Workflows(), sizer=lambda issue: sizing.size_issue(issue),
    )  # fmt: skip
    with TestClient(app) as client:
        made = World(client, log, tracker, tasks, clock)
        # Each pass's first turn is the timer's. The Task Manager's answers whatever came before it. The sweep's
        # leaves this event to an event's turn beside it (beside_timer).
        made.says("base_check_ran", ELSEWHERE)
        assert _turns(SWEEP)[0] == _turns(TASK_MANAGER)[0] == 1
        yield made
    stopped = [r.getMessage() for r in caplog.get_records("call") if "woke itself" in r.getMessage()]
    assert not stopped, "no turn wakes its pass for long: each turn that changes nothing records nothing"


@pytest.fixture
def quiet(world) -> None:
    """The events of a test's set-up reach nobody. The test turns them on."""
    world.log.hears = False


def test_a_tasks_recorded_close_closes_its_issue_and_queues_the_task_that_waited_on_it(world, quiet):
    label, number = _label(), _number()
    goal = world.goal(label)
    first = world.tracker.add(REPO, number, labels=[label])
    second = world.tracker.add(REPO, number + 1, body=f"Depends on: #{number}", labels=[label])
    world.client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    done, waiter = world.task_of(first), world.task_of(second)
    assert done is not None and waiter is not None and waiter["status"] == "blocked"
    timers = _turns(SWEEP)[0]
    world.log.hears = True

    world.ends(done)

    assert world.tracker.issues[first].state == "closed", "the tracker is told, which closes the issue"
    assert waiter["status"] == "queued"
    assert [e["payload"]["ref"] for e in world.log.stored.values() if e["event_type"] == "issue_closed"] == [first]
    assert _turns(SWEEP)[0] == timers, "events alone"


def test_a_held_issues_recorded_close_frees_its_waiter_and_starts_that_ones_planning_run(world, real_plans, quiet):
    parts = (world.log, world.tracker, world.tasks)
    goal, (first, second) = _in_a_chain(world.client, parts)
    planned = len(test_intake._planning(world.tasks, goal))
    timers = _turns(SWEEP)[0]
    world.log.hears = True

    # A sweep a person asks for records the close, after it looked at which holds are over.
    world.tracker.issues[first].state = "closed"
    world.client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)

    freed = test_intake._link(second)
    assert freed is not None and freed["held_kind"] == plan_holds.UNPLANNED
    assert len(test_intake._planning(world.tasks, goal)) == planned + 1
    assert test_intake._plan_issues(goal) == [second]
    assert _turns(SWEEP)[0] == timers, "events alone"


def test_a_goal_that_waits_on_another_starts_and_works_when_that_one_is_met(world, quiet):
    label, later = _label(), _label()
    awaited = world.goal(label)
    ref = world.tracker.add(REPO, _number(), labels=[label])
    world.client.post(f"/v1/goals/{awaited['id']}/sweep", headers=OPERATOR)
    waiting = world.goal(later, start_after=[awaited["id"]])
    behind = world.tracker.add(REPO, _number(), labels=[later])
    assert world.read(waiting)["status"] == "paused"
    task, timers = world.task_of(ref), _turns(SWEEP)[0]
    assert task is not None
    world.log.hears = True

    world.ends(task)

    assert world.read(awaited)["status"] == "met"
    started = world.read(waiting)
    assert started["status"] == "active" and started["start_after"] == []
    assert (world.task_of(behind) or {}).get("status") == "queued", "its first sweep follows its start"
    assert _turns(SWEEP)[0] == timers, "events alone"


def test_an_event_sweeps_only_the_goals_it_reaches(world, quiet):
    label, other = _label(), _label()
    goal, _ = world.goal(label), world.goal(other)
    world.log.hears = True
    world.tracker.listed.clear()

    world.says("issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": goal["id"]})
    assert world.tracker.listed == [label]
    world.says("base_check_ran", {"repo": REPO.upper()})
    assert sorted(world.tracker.listed[1:], key=str) == sorted([label, other]), "each goal that works in the repo"
    world.says("goal_met", tags={"goal_id": f"g-{uuid.uuid4().hex[:8]}"})
    assert len(world.tracker.listed) == 3


def test_a_reopened_issue_wakes_the_turn_of_its_goal_alone(world, quiet):
    label = _label()
    goal, _ = world.goal(label), world.goal(_label())
    ref = f"github:{REPO}#{_number()}"
    world.log.hears = True
    world.tracker.listed.clear()
    sweeps, looks = _turns(SWEEP)[1], _turns(TASK_MANAGER)[1]

    world.says("issue_reopened", {"ref": ref, "goal_id": goal["id"]}, tags={"goal_id": goal["id"]})
    assert world.tracker.listed == [label], "its goal alone"
    assert (_turns(SWEEP)[1], _turns(TASK_MANAGER)[1]) == (sweeps + 1, looks), "the Task Manager acts on tasks"


def test_a_goals_change_wakes_the_passes_only_when_its_status_changed(world, quiet):
    goal = world.goal(_label())
    world.log.hears = True
    before = _turns(SWEEP), _turns(TASK_MANAGER)

    named = world.client.patch(f"/v1/goals/{goal['id']}", json={"title": "Fix the login page"}, headers=OPERATOR)
    assert named.status_code == 200, named.text
    assert "goal_changed" in world.log.types()
    assert (_turns(SWEEP), _turns(TASK_MANAGER)) == before

    assert world.client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).status_code == 200
    assert (_turns(SWEEP)[1], _turns(TASK_MANAGER)[1]) == (before[0][1] + 1, before[1][1] + 1)


def test_a_goals_budget_wakes_the_task_manager_alone(world, quiet):
    goal = world.goal(_label())
    world.log.hears = True
    before = _turns(SWEEP), _turns(TASK_MANAGER)

    raised = world.client.patch(f"/v1/goals/{goal['id']}", json={"max_usd": 50}, headers=OPERATOR)

    assert raised.status_code == 200, raised.text
    assert (_turns(SWEEP), _turns(TASK_MANAGER)[1]) == (before[0], before[1][1] + 1)


def _statuses(world: World, goal: dict[str, Any]) -> list[str]:
    """Each status the goal's recorded changes moved it to, in order."""
    found = []
    for event in world.log.stored.values():
        changes = (event.get("payload") or {}).get("changes") or {}
        if event["event_type"] == "goal_changed" and event["payload"]["goal_id"] == goal["id"] and "status" in changes:
            found.append(changes["status"]["to"])
    return found


def _turn_failures(caplog) -> list[str]:
    """What a goal's turn logged that it could not do."""
    words = ("failed on goal", "its sweep could not finish")
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and any(word in record.getMessage() for word in words)
    ]


def test_a_start_and_the_turn_it_wakes_pause_a_goal_with_nothing_to_plan_once_and_log_nothing(
    world, real_plans, caplog
):
    """The start moves the goal to planning, which wakes the goal's turn while the start still looks for issues to
    plan. Each used to find none and pause the goal, and the second failed: the goal was paused already."""
    label = _label()
    goal = world.goal(label, start=False)
    assert goal["status"] == "paused"
    # The read of the goal's open issues takes long enough for the woken turn to reach the goal meanwhile.
    world.tracker.slow = 0.5
    woken = _turns(SWEEP)[1]

    with caplog.at_level(logging.WARNING):
        started = world.client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert started.status_code == 409 and "no open issue to plan yet" in started.json()["detail"]
    assert world.read(goal)["status"] == "paused"
    assert _statuses(world, goal) == ["planning", "paused"]
    assert _turns(SWEEP)[1] > woken, "the move woke the goal's turn"
    assert _turn_failures(caplog) == []
    assert test_intake._planning(world.tasks, goal) == []


def test_a_start_and_the_turn_it_wakes_start_one_planning_run(world, real_plans, caplog):
    label = _label()
    goal = world.goal(label, start=False)
    world.tracker.add(REPO, _number(), labels=[label])
    world.tracker.slow = 0.5
    woken = _turns(SWEEP)[1]

    with caplog.at_level(logging.WARNING):
        started = world.client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert started.status_code == 200, started.text
    assert world.read(goal)["status"] == "planning"
    asked = [
        event
        for event in world.log.stored.values()
        if event["event_type"] == "plan_requested" and event["payload"]["goal_id"] == goal["id"]
    ]
    assert len(asked) == 1 and len(test_intake._planning(world.tasks, goal)) == 1
    assert _turns(SWEEP)[1] > woken, "the move woke the goal's turn"
    assert _turn_failures(caplog) == []


def test_an_events_turn_runs_beside_the_timers_turn_which_leaves_a_goal_that_changed_since_it_listed_it(world, quiet):
    """The timer's turn lists every goal, then takes seconds over each. A goal paused meanwhile has its own turn at
    once, and the timer's turn reads it again when it reaches it and leaves it: it is no longer one to sweep."""
    labels = {_label(): "", _label(): ""}
    for label in labels:
        labels[label] = world.goal(label)["id"]
    world.log.hears = True
    world.tracker.listed.clear()
    timers, woken = _turns(SWEEP)
    world.tracker.holds = threading.Event()
    assert world.client.portal is not None

    # The timer's turn begins, and its sweep of the first goal waits for the tracker.
    world.clock.ahead += HOUR + 1
    world.client.portal.call(functools.partial(world.log.emit, "base_check_ran", ELSEWHERE))
    assert world.tracker.held.wait(10)
    [first] = world.tracker.listed
    later = next(goal_id for label, goal_id in labels.items() if label != first)

    paused = world.client.post(f"/v1/goals/{later}/pause", headers=OPERATOR)
    assert paused.status_code == 200, paused.text
    assert _turns(SWEEP) == (timers + 1, woken + 2), "the wake before the timer's turn, and the pause's, had theirs"
    assert world.tracker.listed == [first], "and the timer's turn is still at its first goal"

    world.tracker.holds.set()
    world.client.portal.call(passes.settled)
    assert world.tracker.listed == [first], "the goal paused since the turn listed it is not swept"
    assert world.client.get(f"/v1/goals/{later}", headers=OPERATOR).json()["status"] == "paused"


def test_a_change_to_one_goal_has_its_turn_while_another_goals_turn_runs(world, quiet):
    """A goal's turn may wait most of a minute on its tracker, or on a plan a model writes. A change to another goal
    used to wait for that turn to end. Each goal has its own turns now (passes.every, per_goal)."""
    labels = [_label(), _label()]
    slow, other = (world.goal(label) for label in labels)
    world.log.hears = True
    world.tracker.listed.clear()
    timers, woken = _turns(SWEEP)
    world.tracker.holds = threading.Event()
    assert world.client.portal is not None

    # The first goal's turn begins, and its sweep waits for the tracker.
    added = {"ref": f"github:{REPO}#1"}
    world.client.portal.call(functools.partial(world.log.emit, "issue_added", added, tags={"goal_id": slow["id"]}))
    assert world.tracker.held.wait(10)

    since = passes.mark()
    world.client.portal.call(functools.partial(world.log.emit, "issue_added", added, tags={"goal_id": other["id"]}))
    world.client.portal.call(functools.partial(passes.settled, since=since))
    assert world.tracker.listed == labels, "the second goal was swept"
    assert not world.tracker.went_on.is_set(), "while the first goal's turn still waits for the tracker"
    assert _turns(SWEEP) == (timers, woken + 2)

    world.tracker.holds.set()
    world.client.portal.call(passes.settled)
    assert world.tracker.listed == labels and _turns(SWEEP) == (timers, woken + 2)


def _emit(world: World, event_type: str, payload: dict[str, Any], goal: dict[str, Any]) -> None:
    """Another service records an event about a goal, and the test goes on while the turns it wakes run."""
    assert world.client.portal is not None
    tagged = functools.partial(world.log.emit, event_type, payload, tags={"goal_id": goal["id"]})
    world.client.portal.call(tagged)


def test_a_goals_turn_hands_on_the_other_goals_its_events_reach(world, quiet):
    """A check of a repo's base branch that one goal's task ran names that goal and reaches every goal in the repo.
    The goal's turn used to sweep them all itself, so it waited for any of them whose own turn was in a long step, and
    the goal's next change waited with it. Each goal reached has a turn of its own now (passes.hand_on)."""
    labels = [_label(), _label()]
    slow, mine = (world.goal(label) for label in labels)
    world.log.hears = True
    world.tracker.listed.clear()
    timers = _turns(SWEEP)[0]
    world.tracker.holds = threading.Event()
    assert world.client.portal is not None

    # The first goal's turn begins, and its sweep waits for the tracker.
    _emit(world, "issue_added", {"ref": f"github:{REPO}#1"}, slow)
    assert world.tracker.held.wait(10)

    _emit(world, "base_check_ran", {"repo": REPO, "goal_id": mine["id"]}, mine)
    _emit(world, "issue_added", {"ref": f"github:{REPO}#2"}, mine)
    # Its turn for the check, and one more for the issue that came while that turn ran.
    assert world.tracker.listed_times(labels[1], 2), "the goal's next change did not wait for the first goal's turn"
    assert world.tracker.listed == [labels[0], labels[1], labels[1]]
    assert not world.tracker.went_on.is_set(), "while the first goal's turn still waits for the tracker"

    world.tracker.holds.set()
    world.client.portal.call(passes.settled)
    assert world.tracker.listed == [*labels, labels[1], labels[0]], "then the first goal has its turn for the check"
    assert _turns(SWEEP)[0] == timers, "events alone"


def test_a_goal_with_no_step_to_do_is_not_handed_a_turn(world, quiet):
    """An event about a repo reaches every goal that ever worked in it. Only a goal a step would take has a turn."""
    working, ended = world.goal(_label()), world.goal(_label())
    assert world.client.post(f"/v1/goals/{ended['id']}/pause", headers=OPERATOR).status_code == 200
    world.log.hears = True
    world.tracker.listed.clear()
    woken = _turns(SWEEP)[1]

    world.says("base_check_ran", {"repo": REPO})

    assert world.tracker.listed == [working["label"]]
    assert _turns(SWEEP)[1] == woken + 2, "the turn of the check, which names no goal, and the working goal's own"


@pytest.mark.parametrize("held_by", ["its own turn", "the timer's turn"])
def test_a_step_that_fails_is_not_done_again_by_a_turn_that_waited_for_its_goal(world, quiet, held_by):
    """A step that could not finish is done again on the timer alone, since doing it again may be paid for. A turn
    that waited for the goal while the step failed used to find the goal unmarked when it listed it, and did the step
    again as soon as it held the goal."""
    failing, other = _label(), _label()
    goal, beside = world.goal(failing), world.goal(other)
    world.log.hears = True
    world.tracker.listed.clear()
    held = threading.Event()

    async def list_open(repo: str, label: str | None) -> list[Any]:
        world.tracker.listed.append(label)
        if label != failing:
            return []
        if not held.is_set():
            held.set()
            # Long enough for the turn the events below wake to come and wait for the goal.
            await asyncio.sleep(0.5)
        raise TrackerError("the tracker did not answer", retryable=False)

    world.tracker.list_open = list_open  # type: ignore[method-assign]
    assert world.client.portal is not None
    if held_by == "its own turn":
        _emit(world, "issue_added", {"ref": f"github:{REPO}#1"}, goal)
    else:
        world.clock.ahead += HOUR + 1
        world.client.portal.call(functools.partial(world.log.emit, "base_check_ran", ELSEWHERE))
    assert held.wait(10)

    # While the step waits for the tracker, another goal's check reaches the goal, and so does an event of its own.
    _emit(world, "base_check_ran", {"repo": REPO, "goal_id": beside["id"]}, beside)
    _emit(world, "issue_added", {"ref": f"github:{REPO}#2"}, goal)
    world.client.portal.call(passes.settled)
    assert world.tracker.listed.count(failing) == 1, "the step that failed waits for the timer"
    assert other in world.tracker.listed


def test_a_goal_left_to_the_timer_is_left_to_the_timers_turn_that_runs_beside_an_event(world, quiet):
    """The timer's turn takes over the goals with a step to do again when it begins, and reaches each seconds later.
    An event's turn beside it used to find such a goal unmarked meanwhile and do its step first, so a step that may
    be paid for was done again twice in one turn of the timer."""
    labels = {_label(): "", _label(): ""}
    for label in labels:
        labels[label] = world.goal(label)["id"]
    world.log.hears = True
    world.tracker.down = True
    world.timer()
    world.tracker.down = False
    world.tracker.listed.clear()
    world.tracker.holds = threading.Event()
    assert world.client.portal is not None

    # The timer's turn begins, and its sweep of the first goal waits for the tracker.
    world.clock.ahead += HOUR + 1
    world.client.portal.call(functools.partial(world.log.emit, "base_check_ran", ELSEWHERE))
    assert world.tracker.held.wait(10)
    [first] = world.tracker.listed
    later = next(label for label in labels if label != first)

    since = passes.mark()
    world.client.portal.call(
        functools.partial(world.log.emit, "issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": labels[later]})
    )
    world.client.portal.call(functools.partial(passes.settled, since=since))
    assert world.tracker.listed == [first], "the event's turn left the goal to the timer's turn"

    world.tracker.holds.set()
    world.client.portal.call(passes.settled)
    assert world.tracker.listed == [first, later], "which did its step again, once"
    world.says("issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": labels[later]})
    assert world.tracker.listed[2:] == [later], "once a turn of it worked, events wake it again"


def test_two_whole_turns_never_run_at_once(world, quiet, monkeypatch):
    """An event that names nothing asks for the whole turn, as the timer does, and an event's turn runs beside the
    timer's. Two whole turns at once would each write the goals' updates and name the same tasks."""
    naming, most = [0], [0]

    async def named(*args: Any) -> None:
        naming[0] += 1
        most[0] = max(most[0], naming[0])
        await asyncio.sleep(0.2)
        naming[0] -= 1

    monkeypatch.setattr(service.naming, "name_unnamed", named)
    world.log.hears = True
    timers, woken = _turns(SWEEP)

    world.clock.ahead += HOUR + 1
    world.says("base_check_ran", {})

    assert _turns(SWEEP) == (timers + 1, woken + 1), "the timer's turn, and the turn of the event that names nothing"
    assert most == [1]


def test_only_a_step_of_the_goals_turn_starts_its_first_planning_run_or_its_review():
    """plan_one and review_now run while the goal is held (goal_turn): a step of the pass, or a request's way in
    (plan_asked, review_asked). A request that called one itself raced the turn its own change woke, and both
    started the goal's planning run."""
    source = Path(str(service.__file__)).read_text()
    held = {"plan_one": {"plan_asked", "plan_turn", "release_one"}, "review_now": {"review_asked", "release_one"}}
    found: dict[str, set[str]] = {name: set() for name in held}

    def walk(node: ast.AST, inside: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Name) and child.id in held and isinstance(child.ctx, ast.Load):
                found[child.id].add(inside)
            walk(child, child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else inside)

    walk(ast.parse(source), "")
    assert found == held


def test_a_goal_whose_last_turn_failed_waits_for_the_timer(world, quiet):
    label, other = _label(), _label()
    goal, sound = world.goal(label), world.goal(other)
    world.log.hears = True
    world.tracker.down = True
    world.timer()
    world.tracker.down = False
    world.tracker.listed.clear()

    for each in (goal, sound):
        world.says("issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": each["id"]})
    assert world.tracker.listed == [], "each failed, and is tried again by the timer"

    world.timer()
    assert sorted(world.tracker.listed) == sorted([label, other])
    world.says("issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": goal["id"]})
    assert world.tracker.listed[2:] == [label], "once a turn of it worked, events wake it again"


def test_a_woken_goal_that_fails_is_not_tried_again_by_the_next_event(world, quiet):
    label = _label()
    goal = world.goal(label)
    world.log.hears = True
    world.tracker.down = True
    world.tracker.listed.clear()

    for _ in range(5):
        world.says("issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": goal["id"]})

    assert world.tracker.listed == [label]


def _standing(task: dict[str, Any]) -> dict[str, Any] | None:
    with db.connect(autocommit=True) as conn:
        return standing.get(conn, task["id"])


def test_an_events_turn_of_the_task_manager_leaves_what_the_timers_turn_found(world, quiet):
    label = _label()
    goal = world.goal(label)
    refs = [world.tracker.add(REPO, _number(), labels=[label]) for _ in range(2)]
    world.client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    first, second = (world.task_of(ref) for ref in refs)
    assert first is not None and second is not None
    world.log.hears = True
    world.timer()
    supervised, stood = world.client.app.state.supervised, _standing(second)  # type: ignore[attr-defined]
    timers = _turns(TASK_MANAGER)[0]
    assert (_standing(first) or {})["owner"] == "scheduler" and stood is not None

    first.update(status_reason="pi changed nothing")
    world.ends(first, "failed")

    assert (_standing(first) or {})["owner"] == "operator", "the task that failed is somebody's at once"
    assert _standing(second) == stood
    assert world.client.app.state.supervised is supervised  # type: ignore[attr-defined]
    assert _turns(TASK_MANAGER)[0] == timers


def test_everyone_is_told_when_what_the_planner_could_not_check_changed(world, monkeypatch):
    """The Overview says what the Task Manager and a goal's turn could not do. It is told when that changed, and not that
    a check ran."""
    found = PassResult()

    async def checks(self: Supervisor, **kwargs: Any) -> PassResult:
        if found.errors == ["down"]:
            raise RuntimeError("the database is down")
        return found

    monkeypatch.setattr(Supervisor, "pass_once", checks)
    goal = world.goal(_label())

    def told(does: Callable[[], object]) -> list[str]:
        start = len(world.log.events)
        does()
        said = [payload["part"] for kind, payload in world.log.events[start:] if kind == "muxxy_health_changed"]
        return sorted(said)

    world.timer()
    assert told(world.timer) == [], "a check that found nothing wrong is not told"
    found.errors = ["t-1: KeyError"]
    assert told(world.timer) == ["task_manager"]
    assert told(world.timer) == []
    found.errors = ["down"]
    assert told(world.timer) == ["task_manager"]
    found.errors = []
    assert told(world.timer) == ["task_manager"]

    swept = world.client.app.state.label_watch.swept
    assert told(lambda: swept(goal["id"], ["o/r: GitHub answered 502"])) == ["goals"]
    assert told(lambda: swept(goal["id"], ["o/r: GitHub answered 502"])) == []
    assert told(lambda: swept(goal["id"], [])) == ["goals"]


def test_the_timers_turn_reads_again_what_the_event_it_answers_named(world, quiet, monkeypatch):
    """An event that comes just before the timer is due has no turn of its own."""
    pat, sam = "pat@example.com", "sam@example.com"
    monkeypatch.setattr(user_keys_api, "_standing", {each: (9e9, "none") for each in (pat, sam)})
    world.log.hears = True
    timers, events = _turns(TASK_MANAGER)

    world.clock.ahead += HOUR + 1
    world.says("user_key_set", {"provider": "openai"}, actor=pat)

    assert _turns(TASK_MANAGER) == (timers + 1, events)
    assert set(user_keys_api._standing) == {sam}, "nobody's key but the one the event named"


@pytest.fixture
def asked(monkeypatch) -> list[str]:
    """The job of each model call, or `READS` for the one that reads a failure. `asked.answers` says whether a call
    gives an answer that serves each step an event's turn may reach, or fails."""

    class Asked(list[str]):
        answers = False

    found = Asked()

    async def ask(who: Any, job: str, model: str, system: Any, prompt: Any, schema: Any, **more: Any) -> Any:
        found.append(READS if schema is diagnose.SCHEMA else job)
        if not found.answers:
            raise ai.AiError("the gateway did not answer")
        data = {
            **{"size": "small", "reasons": [], "missing": [], "split": []},
            **{"repos": [{"name": REPO, "reason": "It holds the page."}]},
            **{"kind": "permanent", "why": "the sandbox gave no output"},
        }
        raw = {"usd_cost": "0", "finish_reason": "complete", "data": data}
        return SimpleNamespace(data=data, model=model, usd="0", raw=raw)

    monkeypatch.setattr(ai, "ask", ask)
    monkeypatch.setattr(repo_pick.ai, "ask", ask)
    size_issue = sizing.size_issue
    # The sizing itself, which hands its transport to the call above (tests/conftest.py no_model_for_issues).
    monkeypatch.setattr(sizing, "size_issue", lambda issue, transport=None: size_issue(issue, object()))

    async def offered(identity: Any, transport: Any = None) -> dict[str, Any]:
        return {"repos": [{"name": REPO, "description": "d", "language": "Python", "pushed_at": "", "access": "write"}]}

    monkeypatch.setattr(reach, "offered", offered)
    return found


@pytest.mark.parametrize("answers", [False, True], ids=["each call fails", "each call answers"])
def test_twenty_wakes_for_a_goal_pay_for_no_more_than_one_turn_of_the_timer(world, quiet, unplanned, asked, answers):
    """Three goals whose turn asks a model: one with an issue to size, one whose repos a model picks, and one with a
    failed task whose reason a model reads."""
    asked.answers = answers

    def made() -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
        world.log.hears = False
        sized, stuck = _label(), _label()
        goals = [world.goal(sized), world.goal(stuck), _feature(world.client)]
        unplanned.add(world.tracker.add(REPO, _number(), labels=[sized]))
        ref = world.tracker.add(REPO, _number(), labels=[stuck])
        world.client.post(f"/v1/goals/{goals[1]['id']}/sweep", headers=OPERATOR)
        failed = world.task_of(ref)
        assert failed is not None
        failed.update(UNREAD)
        for task in [t for t in world.tasks.tasks.values() if t["goal_id"] == goals[2]["id"]]:
            del world.tasks.tasks[task["id"]]
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE planner.goal SET repos = '{}', repo_reasons = NULL, plan_task_id = NULL WHERE id = %s",
                (goals[2]["id"],),
            )
        world.log.hears = True
        asked.clear()
        return [(goals[0], None), (goals[1], failed), (goals[2], None)]

    made()
    world.timer()
    # The timer's turn also writes each goal's update (the job report), which an event's turn leaves to it.
    one_turn = sorted(job for job in asked if job != "report")
    # Each answer's reason goes through the writing pass (clean_up).
    assert [job for job in one_turn if job != "clean_up"] == [READS, "size", "write"]
    assert ("clean_up" in one_turn) is answers

    woken = made()
    for _ in range(20):
        for goal, task in woken:
            world.says("issue_added", {"ref": f"github:{REPO}#1"}, tags={"goal_id": goal["id"]})
            if task is not None:
                world.says("task_status_changed", {"from": "running", "to": "failed"}, task_id=task["id"])
    assert sorted(asked) == one_turn


def test_what_an_event_names_says_which_goals_its_turn_works_on(world, quiet):
    number = _number()
    refs = {name: f"github:{REPO}#{number + n}" for n, name in enumerate(("own", "text", "plan", "hold", "dropped"))}
    goals = {name: world.goal(_label())["id"] for name in refs}
    awaited = f"github:{REPO}#{number + 90}"
    with db.connect(autocommit=True) as conn:
        for name, ref in refs.items():
            waits = [awaited] if name in ("text", "dropped") else []
            store.save_link(conn, ref, goals[name], REPO, "open", waits, None)
        conn.execute("UPDATE planner.issue_link SET plan_depends_on = %s WHERE ref = %s", ([awaited], refs["plan"]))
        conn.execute(
            "UPDATE planner.issue_link SET held_cause = %s WHERE ref = %s",
            (plan_holds.HELD_WAIT + awaited, refs["hold"]),
        )
        conn.execute("UPDATE planner.issue_link SET dropped = true WHERE ref = %s", (refs["dropped"],))
        conn.execute("UPDATE planner.goal SET repos = %s WHERE id = %s", (["Octo/Other"], goals["own"]))

        def reached(**names: str) -> set[str]:
            named = {kind: frozenset({name}) for kind, name in names.items()}
            return wakes.goals_of(conn, replace(passes.Woken(), **named))

        assert reached(goals=goals["own"]) == {goals["own"]}
        assert reached(issues=refs["own"]) == {goals["own"]}
        assert reached(issues=awaited) == {goals[name] for name in ("text", "plan", "hold")}
        assert reached(repos="octo/other") == {goals["own"]}
        assert reached(issues=refs["dropped"]) == set() == reached(tasks="t-1")


def test_only_a_changed_status_of_a_goal_is_a_change_that_wakes():
    assert wakes.status_changed({"payload": {"changes": {"status": {"from": "active", "to": "met"}, "title": {}}}})
    assert not wakes.status_changed({"payload": {"changes": {"title": {"from": "a", "to": "b"}}}})
    assert not wakes.status_changed({"payload": None})


def test_the_task_manager_hears_a_goals_status_and_budget_and_no_other_edit_of_it():
    assert wakes.moves_tasks({"payload": {"changes": {"max_usd": {"from": "5", "to": "50"}}}})
    assert wakes.moves_tasks({"payload": {"changes": {"status": {"from": "active", "to": "met"}}}})
    assert not wakes.moves_tasks({"payload": {"changes": {"title": {"from": "a", "to": "b"}}}})


@pytest.mark.parametrize(
    ("said", "wakes_it"),
    [({"engaged": True}, True), ({"engaged": False}, True), ({"engaged": True, "mode": "drain"}, False)],
)
def test_the_task_manager_hears_the_kill_switch_but_not_a_drain_that_starts(
    world, quiet, said: dict[str, Any], wakes_it: bool
):
    world.log.hears = True
    before = _turns(TASK_MANAGER)[1]

    world.log.emit("kill_switch_changed", {"reason": None, **said})
    world.client.get("/v1/goals", headers=OPERATOR)

    assert _turns(TASK_MANAGER)[1] == before + wakes_it
