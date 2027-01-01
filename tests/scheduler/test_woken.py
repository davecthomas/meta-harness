"""The scheduler's passes run when an event or a time in their records says so, and by no clock (scheduler/service.py)."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from meta_harness import cli, db, outside, passes, work
from meta_harness.config import store as config_store
from meta_harness.run_service import goal_grants
from meta_harness.scheduler import drain, slots
from meta_harness.scheduler.admission import Admission, set_draining
from meta_harness.scheduler.service import create_app

from .served import ADMISSION, Heard, Waiting, follows, hear, serving
from .test_admission import Goals, Tasks, _admission, migrated, repo  # noqa: F401
from .test_slots import nothing_recorded  # noqa: F401

pytestmark = pytest.mark.db


def _counted(admission: Admission) -> list[Any]:
    """What each pass of it found, from here on."""
    found: list[Any] = []
    once = admission.pass_once

    async def pass_once() -> Any:
        found.append(await once())
        return found[-1]

    admission.pass_once = pass_once  # type: ignore[method-assign]
    return found


async def test_a_served_scheduler_follows_the_log_and_a_tests_own_runs_no_pass(repo, monkeypatch) -> None:  # noqa: F811
    apps: list[Any] = []
    admission, _ = _admission(Tasks(), events=Heard())
    monkeypatch.setattr(cli, "_serve_logs", lambda name: None)
    monkeypatch.setattr(cli, "_admission", lambda: admission)
    monkeypatch.setattr(cli, "_run", lambda app, *args: apps.append(app))
    followed, turns = follows(monkeypatch), _counted(admission)
    served = CliRunner().invoke(cli.main, ["scheduler", "serve"])
    assert served.exit_code == 0, served.output
    for app, who in ((create_app(admission, operator_keys={}, service_keys={}), []), (apps[0], ["scheduler"])):
        waiting = Waiting(monkeypatch)
        async with app.router.lifespan_context(app):
            if who:
                await waiting.on(ADMISSION)
        assert followed == who and len(turns) == len(who)


async def test_with_nothing_queued_and_no_event_the_scheduler_runs_no_pass(repo, monkeypatch) -> None:  # noqa: F811
    admission, _ = _admission(Tasks(), events=Heard())
    turns = _counted(admission)
    async with serving(admission, monkeypatch) as waiting:
        assert await waiting.on(ADMISSION) is None, "it waits for an event, however long that takes"
        hear("issue_closed")
        await passes.settled()
        assert len(turns) == 1, "the one as it started"


async def test_a_queued_task_starts_once_a_run_gives_its_task_sandbox_back(repo, monkeypatch) -> None:  # noqa: F811
    tasks = Tasks()
    events = Heard()
    running = tasks.add(repo, priority=1)
    admission, started = _admission(tasks, events=events, max_running=1)
    await admission.pass_once()
    slots.ask(f"{running}:run-1", running, may_wait=True)
    queued = tasks.add(repo)
    app = create_app(admission, operator_keys={}, service_keys={"svc": "service"})
    async with serving(admission, monkeypatch) as waiting:
        await waiting.on(ADMISSION)
        assert started == [running]
        with TestClient(app) as client:
            await asyncio.to_thread(
                client.post, f"/v1/slots/{running}:run-1/release", json={}, headers={"Authorization": "Bearer svc"}
            )
        await passes.settled()
        assert started == [running, queued]
    assert [payload for kind, payload, _ in events.emitted if kind == "sandbox_slot_freed"] == [{"server": "control"}]


async def test_a_task_held_for_its_goals_budget_starts_when_a_run_returns_its_grant(
    repo,  # noqa: F811
    monkeypatch,
) -> None:
    tasks, goals = Tasks(), Goals()
    goals.goals["g-money"] = {"status": "active", "max_usd": "10", "title": "Money"}
    other = tasks.add(repo, status="running", goal_id="g-money")
    held = tasks.add(repo, goal_id="g-money")
    admission, started = _admission(tasks, goals, events=Heard())
    with goal_grants.locked("g-money") as conn:
        goal_grants.reserve(conn, other, "g-money", Decimal(10))
    async with serving(admission, monkeypatch) as waiting:
        left = await waiting.on(ADMISSION)
        assert started == []
        assert left is not None and 23 * 3600 < left <= 24 * 3600, "a grant no run is recorded for ends by itself"
        assert goal_grants.release(other) == "g-money"
        hear("goal_grant_returned", {"goal_id": "g-money"}, goal_id="g-money")
        await passes.settled()
        assert started == [held]


async def test_a_start_that_failed_is_tried_again_after_the_wait(repo, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(passes, "AGAIN_FIRST", timedelta(milliseconds=10))
    tasks = Tasks()
    task_id = tasks.add(repo)
    admission, _ = _admission(tasks, events=Heard())
    tries: list[str] = []
    started = asyncio.Event()

    async def start(one: str) -> None:
        tries.append(one)
        if len(tries) == 1:
            raise RuntimeError("the workflow could not be started")
        tasks.tasks[one]["status"] = "running"
        started.set()

    admission.start = start
    async with serving(admission, monkeypatch):
        await asyncio.wait_for(started.wait(), 10)
    assert tries == [task_id, task_id]


async def test_a_drain_ends_by_itself_at_its_time_and_the_queue_goes_on(repo, monkeypatch) -> None:  # noqa: F811
    tasks = Tasks()
    queued = tasks.add(repo)
    admission, _ = _admission(tasks, events=Heard())
    started = asyncio.Event()

    async def start(_: str) -> None:
        tasks.tasks[queued]["status"] = "running"
        started.set()

    admission.start = start
    set_draining(True, "deploy", "a deploy replaces the VM")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE scheduler.kill_switch SET drain_until = now() + interval '200 milliseconds'")
    try:
        assert drain.ends_at() is not None
        async with serving(admission, monkeypatch):
            await asyncio.wait_for(started.wait(), 10)
    finally:
        set_draining(False, "deploy", "the VM booted")
    assert drain.ends_at() is None


async def test_a_scheduler_beside_the_one_that_leads_admits_nothing_until_that_one_stops(
    repo,  # noqa: F811
    monkeypatch,
) -> None:
    """A deploy starts the scheduler's next copy beside the old one: two copies admitting at once could start one
    task twice, so only the copy that leads admits (passes.lead)."""
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    tasks = Tasks()
    queued = tasks.add(repo)
    admission, _ = _admission(tasks, events=Heard())
    started = asyncio.Event()

    async def start(_: str) -> None:
        tasks.tasks[queued]["status"] = "running"
        started.set()

    admission.start = start
    turns = _counted(admission)
    old = db.session(work.Work.for_deployment("the scheduler a deploy replaces"), autocommit=True)
    assert passes.take_lead(old, "scheduler")
    try:
        async with serving(admission, monkeypatch, lead=True):
            hear("task_created")
            await passes.settled()
            assert turns == [] and not passes.leads(), "it admits nothing while the old copy leads"
            old.close()
            await asyncio.wait_for(started.wait(), 10)
            assert passes.leads()
    finally:
        if not old.closed:
            old.close()


# What `wait` counts. test_admission.py has the next look at an issue, with the looks.


def _seconds(admission: Admission) -> int | None:
    left = admission.until_due()
    return None if left is None else round(left)


async def test_it_waits_for_the_end_of_a_slot_kept_for_a_first_run(repo) -> None:  # noqa: F811
    tasks = Tasks()
    task_id = tasks.add(repo)
    admission, _ = _admission(tasks)
    await admission.pass_once()
    assert _seconds(admission) == slots.KEEP_MINUTES * 60
    slots.ask(f"{task_id}:run-1", task_id, may_wait=True)
    longest = slots._longest_alive().total_seconds() + slots.GRACE_MINUTES * 60
    assert _seconds(admission) == round(longest), "then for the most time its task sandbox may be alive"
    slots.release(f"{task_id}:run-1")
    assert _seconds(admission) is None


async def test_while_a_system_is_down_it_waits_until_one_task_may_try_it(repo) -> None:  # noqa: F811
    tasks = Tasks()
    queued = tasks.add(repo)
    admission, started = _admission(tasks)
    quiet_at = (datetime.now(UTC) + timedelta(seconds=300)).timestamp()
    down = {"model_provider": outside.State("model_provider", down=True, since=0.0, quiet_at=quiet_at)}

    async def health() -> outside.Health:
        return outside.Health(dict(down))

    admission.health = health
    assert queued in (await admission.pass_once()).held
    left = _seconds(admission)
    assert left is not None and 298 <= left <= 300
    down.clear()
    assert (await admission.pass_once()).started == [queued] and started == [queued]


# What the turn of each event reads.


@pytest.mark.parametrize("event", ["task_created", "config_changed", "kill_switch_changed", "sandbox_slot_asked"])
async def test_an_event_that_says_something_changed_starts_a_pass(repo, monkeypatch, event) -> None:  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, events=Heard())
    async with serving(admission, monkeypatch) as waiting:
        await waiting.on(ADMISSION)
        queued = tasks.add(repo)
        hear(event)
        await passes.settled()
        assert started == [queued]


async def test_a_system_that_went_down_is_read_again_by_the_pass_its_event_wakes(
    repo,  # noqa: F811
    monkeypatch,
) -> None:
    """The scheduler keeps what it read of the outside systems for a while, and the event says that it changed."""
    read: list[bool] = []
    monkeypatch.setattr(outside, "read_again", lambda: read.append(True))
    admission, _ = _admission(Tasks(), events=Heard())
    async with serving(admission, monkeypatch) as waiting:
        await waiting.on(ADMISSION)
        hear("task_created")
        await passes.settled()
        assert read == []
        hear("outside_observed", {"source": outside.READING})
        await passes.settled()
    assert read == [True, True], "once for the queue, and once for the servers"


async def test_the_budget_policy_of_a_saved_setting_is_read_anew_before_it_is_told(monkeypatch) -> None:
    """The planner answers a goal with a policy it keeps for a few seconds, and the scheduler asks at once."""
    read: list[bool] = []
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: read.append(fresh) or "block")
    told: list[Callable[[], None] | str] = []
    events = type("E", (), {"emit": lambda self, kind, *_, **__: told.append(kind if read else "too soon")})()
    saved = {"kind": "task_policy", "version": 2, "origin": "", "note": "", "rolled_back_from": None}
    config_store.announce(events, saved, "ada")
    assert read == [True] and told == ["config_changed"]
