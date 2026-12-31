"""Recover recent PR openings even when no workflow or goal still watches the PR."""

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial

from meta_harness import code_hosts, db, passes, spend
from meta_harness.events.client import Events
from meta_harness.planner import sysadmin
from meta_harness.run_service.events import recover_creation
from meta_harness.work import Work

PER_TURN = 20
RECHECK = timedelta(hours=1)


async def _check(events: Events, key: str, task: str, candidates: set[str]) -> None:
    """Use this task's access, but credit only the opening task from the original description."""
    repo, _, number = key.rpartition("/")
    work = await asyncio.to_thread(Work.for_task, task)
    with work.run():
        pull = await code_hosts.of(work).read_pull_request(repo, int(number))
    if code_hosts.pull_key(pull.url) == key:
        recover_creation(events.emit, pull, candidates)


async def turn(pool: db.Pool, events: Events, checked: dict[tuple[str, str], datetime]) -> None:
    """Try new gaps first. Unreadable or unsigned PRs wait their turn behind other work."""
    now = datetime.now(UTC)
    missing = await asyncio.to_thread(sysadmin.missing_creations, pool, events, spend.last_day(now))
    for key, task in list(checked):
        if task not in missing.get(key, ()):
            del checked[key, task]
    due = []
    for key, tasks in missing.items():
        last, task = min((checked.get((key, task), datetime.min.replace(tzinfo=UTC)), task) for task in tasks)
        if last <= now - RECHECK:
            due.append((last, key, task))
    for _, key, task in sorted(due)[:PER_TURN]:
        checked[key, task] = now
        await passes.part("PR opening", partial(_check, events, key, task, missing[key]))


def start(pool: db.Pool, events: Events) -> asyncio.Task:
    """Run at startup and retry gaps without waiting for a page view or another PR event."""
    return passes.every(
        "PR history",
        300,
        partial(turn, pool, events, {}),
        why="A PR that closed before Muxxy recorded openings sends no more events.",
    )
