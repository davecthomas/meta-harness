"""The version a merged task's change shipped in, for its timeline (docs/technical-design.md, After the merge).

A repo whose deploy publishes a release of its version, as this one's does in its last step
(`.github/workflows/deploy.yml`), ships a merge in the first release whose commit holds the merge commit: the
merge's own release, or the release of a later merge whose deploy replaced the merge's own. The planner looks when a
merge's checks are recorded, for each merge whose checks were recorded in the last day and whose version is not recorded
yet, and records the release it finds as `shipped_version`, once per merge. The release may be published after the
checks end, and GitHub sends Muxxy nothing then, so the planner looks again every five minutes while a merge waits for
its version (`look_again`), for a day at most. A repo with no matching release gets no version, and its timeline stays
as it was.

The merge message's `Meta-Harness-Version` line is never read here: it names the version of Muxxy that did the
work, not the version the change shipped in.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from meta_harness import code_hosts
from meta_harness import acting, errors, local_repos, work
from meta_harness.events.client import Events, stable_event_id
from meta_harness.tasks.client import TaskApiError, TaskClient

log = logging.getLogger("meta_harness.planner")

# How long the planner waits to look for releases again while a merge waits for its version.
AGAIN_SECONDS = 5 * 60.0
# How long after a merge's checks are recorded its release is looked for.
LOOK_FOR = timedelta(hours=24)
# The longest a merge's checks are recorded after the merge: the run service waits up to two hours for them
# (wait_merge_checks), with room for its retries. A release published before that cannot hold the merge.
CHECKS_AFTER_MERGE = timedelta(hours=3)
# How many events one read returns; the reads go on until one returns fewer.
READ_PAGE = 1000


@dataclass(frozen=True)
class Merge:
    """A task's merge whose shipped version is still to find, and when its checks were recorded."""

    task_id: str
    merge_sha: str
    checked_at: datetime


def _time(event: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(event.get("time_utc") or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def _read(events: Events, since: datetime) -> list[dict[str, Any]]:
    """Every merge_checks and shipped_version event since a time, oldest first."""
    found: list[dict[str, Any]] = []
    position = 0
    while True:
        page = (
            events.read(position, READ_PAGE, event_type="merge_checks,shipped_version", since=since.isoformat()).get(
                "events"
            )
            or []
        )
        found.extend(page)
        if len(page) < READ_PAGE:
            return found
        position = int(page[-1]["position"])


def waiting(events: Events, now: datetime) -> list[Merge]:
    """The merges whose checks were recorded in the last LOOK_FOR and whose shipped version is not recorded yet,
    oldest first."""
    found = _read(events, now - LOOK_FOR)
    shipped = {
        (str(e.get("task_id") or ""), str((e.get("payload") or {}).get("merge_sha") or ""))
        for e in found
        if e.get("event_type") == "shipped_version"
    }
    merges: dict[tuple[str, str], Merge] = {}
    for event in found:
        if event.get("event_type") != "merge_checks":
            continue
        key = (str(event.get("task_id") or ""), str((event.get("payload") or {}).get("merge_sha") or ""))
        at = _time(event)
        if not all(key) or key in shipped or key in merges or at is None or now - at > LOOK_FOR:
            continue
        merges[key] = Merge(key[0], key[1], at)
    return list(merges.values())


def look_again(events: Events, now: datetime | None = None) -> float | None:
    """The seconds until the planner looks for releases again: AGAIN_SECONDS while a merge waits for its version, and
    None when none does, so nothing looks until the next merge's checks are recorded."""
    return AGAIN_SECONDS if waiting(events, now or datetime.now(UTC)) else None


class _Reads:
    """What one pass has read of the code host, so two merges in a repo ask once."""

    def __init__(self, host: code_hosts.CodeHost) -> None:
        self.host = host
        self.listed: dict[str, list[Any]] = {}
        self.tags: dict[tuple[str, str], str] = {}

    async def releases(self, repo: str) -> list[Any]:
        if repo not in self.listed:
            self.listed[repo] = await self.host.releases(repo)
        return self.listed[repo]

    async def tag_commit(self, repo: str, tag: str) -> str:
        if (repo, tag) not in self.tags:
            self.tags[(repo, tag)] = await self.host.tag_commit(repo, tag)
        return self.tags[(repo, tag)]


async def shipped_in(reads: _Reads, repo: str, merge: Merge) -> tuple[Any, str] | None:
    """The first release published after the merge whose commit holds the merge commit, with that commit. None
    while there is none."""
    since = merge.checked_at - CHECKS_AFTER_MERGE
    later = sorted(
        (r for r in await reads.releases(repo) if r.published_at is not None and r.published_at >= since),
        key=lambda r: r.published_at or since,
    )
    for release in later:
        commit = await reads.tag_commit(repo, release.tag)
        if commit and await reads.host.contains(repo, commit, merge.merge_sha):
            return release, commit
    return None


async def record(
    events: Events,
    tasks: TaskClient,
    host: code_hosts.CodeHost,
    now: datetime | None = None,
    acts_as_of: Callable[[dict[str, Any]], str] = acting.of_task_row,
) -> list[str]:
    """One pass: record the version each waiting merge shipped in, once its release exists. Returns the versions
    recorded. A merge whose task or releases cannot be read now is looked at again on the next pass, so one repo's
    trouble never stops the others."""
    reads = _Reads(host)
    recorded: list[str] = []
    for merge in await asyncio.to_thread(waiting, events, now or datetime.now(UTC)):
        try:
            task = await asyncio.to_thread(tasks.get, merge.task_id)
        except TaskApiError as err:
            # One merge's read, tried again on the next pass: that task's work. Spread wide, Health makes it a defect.
            log.warning("shipped version: task %s could not be read: %s", merge.task_id, err, extra={"problem": "work"})
            continue
        repo = str(task.get("repo") or "")
        # A local repo has no releases.
        if not repo or local_repos.is_local(repo):
            continue
        goal_id = task.get("goal_id") or None
        try:
            # The code host is read with the access the task's own work uses.
            with work.current().acting(await asyncio.to_thread(acts_as_of, task)).run():
                found = await shipped_in(reads, repo, merge)
        except errors.OutsideError as err:
            # A repo the code host does not show has no release to find.
            if getattr(err, "status", None) != 404:
                log.warning(
                    "shipped version: the releases of %s could not be read: %s", repo, err, extra={"problem": "work"}
                )
            continue
        if found is None:
            continue
        release, commit = found
        events.emit(
            "shipped_version",
            {"merge_sha": merge.merge_sha, "version": release.tag, "url": release.url, "release_sha": commit},
            task_id=merge.task_id,
            actor="planner",
            tags={"goal_id": goal_id} if goal_id else {},
            event_id=stable_event_id(merge.task_id, "shipped_version", merge.merge_sha),
        )
        recorded.append(release.tag)
    return recorded
