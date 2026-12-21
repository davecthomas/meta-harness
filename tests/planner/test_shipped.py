"""A merged task's timeline says the version its change shipped in, from the repo's releases (planner/shipped.py)."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from meta_harness import work
from meta_harness.planner import shipped
from meta_harness import code_hosts
from meta_harness.code_hosts import CodeHostError, Release
from meta_harness.tasks.client import TaskApiError

MERGED_AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MERGE = "a" * 40
LATER = "b" * 40
NEWER = "c" * 40
BEFORE = "9" * 40
# What the merge commit's message says of Muxxy itself: never the version the change shipped in.
MUXXY_VERSION = "Meta-Harness-Version: 1.99.0"


class Events:
    """The event service, as far as the pass reads and writes it."""

    def __init__(self) -> None:
        self.stored: list[dict[str, Any]] = []

    def add(self, event_type: str, payload: dict, at: datetime, task_id: str = "t-1", event_id: str = "") -> None:
        if event_id and any(e["event_id"] == event_id for e in self.stored):
            return
        self.stored.append(
            {
                "position": len(self.stored) + 1,
                "event_id": event_id or str(len(self.stored) + 1),
                "event_type": event_type,
                "time_utc": at.isoformat(),
                "task_id": task_id,
                "payload": payload,
            }
        )

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        self.add(event_type, payload or {}, self.now, fields.get("task_id", ""), fields.get("event_id", ""))
        self.stored[-1]["fields"] = fields
        return fields.get("event_id", "")

    def read(self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str):
        types = set(filters.get("event_type", "").split(","))
        since = datetime.fromisoformat(filters["since"]) if "since" in filters else None
        found = [
            e
            for e in self.stored
            if e["position"] > from_position
            and e["event_type"] in types
            and (since is None or datetime.fromisoformat(e["time_utc"]) >= since)
        ]
        return {"events": found[:limit]}

    def shipped(self) -> list[dict]:
        return [e for e in self.stored if e["event_type"] == "shipped_version"]


class Tasks:
    def __init__(self, tasks: dict[str, dict]) -> None:
        self.tasks = tasks

    def get(self, task_id: str) -> dict:
        if task_id not in self.tasks:
            raise TaskApiError(404, "no such task")
        return self.tasks[task_id]


class Host:
    """A repo's releases, the commit each tag points to, and which commits hold which. Each commit's message says
    which Muxxy did the work, as a merge commit's does."""

    def __init__(self, releases: list[Release] | None = None, tags: dict[str, str] | None = None) -> None:
        self.listed = releases or []
        self.tags = tags or {}
        # The commits in history order: a later one holds every earlier one.
        self.history = [BEFORE, MERGE, LATER, NEWER]
        self.messages = {sha: f"Merge pull request\n\n{MUXXY_VERSION}" for sha in self.history}
        self.asked: list[tuple[str, str]] = []
        self.acting: list[str] = []
        self.fails: CodeHostError | None = None

    async def releases(self, repo: str) -> list[Release]:
        self.asked.append(("releases", repo))
        self.acting.append(work.current().acts_as)
        if self.fails:
            raise self.fails
        return list(reversed(self.listed))

    async def tag_commit(self, repo: str, tag: str) -> str:
        self.asked.append(("tag", tag))
        return self.tags.get(tag, "")

    async def contains(self, repo: str, commit: str, sha: str) -> bool:
        self.asked.append(("contains", commit))
        return self.history.index(commit) >= self.history.index(sha)


def release(tag: str, minutes: int) -> Release:
    return Release(tag, f"https://github.com/o/r/releases/tag/{tag}", MERGED_AT + timedelta(minutes=minutes))


def merged(events: Events, checks_minutes: int = 20) -> None:
    events.add("pull_request_merged", {"merge_sha": MERGE, "pr_url": "https://github.com/o/r/pull/7"}, MERGED_AT)
    events.add("merge_checks", {"merge_sha": MERGE, "state": "passed"}, MERGED_AT + timedelta(minutes=checks_minutes))


async def pass_at(events: Events, host: Host, minutes: int, tasks: Tasks | None = None) -> list[str]:
    events.now = MERGED_AT + timedelta(minutes=minutes)
    return await shipped.record(
        events,
        tasks or Tasks({"t-1": {"id": "t-1", "repo": "o/r", "goal_id": "g-1"}}),
        host,
        now=events.now,
        acts_as_of=lambda task: "pat" if task.get("goal_id") == "g-1" else "",
    )


async def test_the_merge_commits_release_is_recorded_once_with_its_link():
    events, host = (
        Events(),
        Host([release("v1.20.4", -60), release("v1.20.5", 15)], {"v1.20.4": BEFORE, "v1.20.5": MERGE}),
    )
    merged(events)

    assert await pass_at(events, host, 30) == ["v1.20.5"]

    [event] = events.shipped()
    assert event["task_id"] == "t-1"
    assert event["payload"] == {
        "merge_sha": MERGE,
        "version": "v1.20.5",
        "url": "https://github.com/o/r/releases/tag/v1.20.5",
        "release_sha": MERGE,
    }
    assert event["fields"]["event_id"] == shipped.stable_event_id("t-1", "shipped_version", MERGE)
    assert event["fields"]["tags"] == {"goal_id": "g-1"}
    # The code host is read as the goal's operator.
    assert host.acting == ["pat"]
    # The next pass finds it recorded and asks the code host nothing.
    host.asked.clear()
    assert await pass_at(events, host, 35) == []
    assert host.asked == [] and len(events.shipped()) == 1


async def test_a_newer_merge_that_replaced_the_deploy_ships_it_in_the_first_later_release_that_holds_it():
    # The merge's own deploy was replaced: no release points at it. A release of an older commit came out after the
    # merge too, and holds nothing of it.
    host = Host(
        [release("v1.20.4", 5), release("v1.20.6", 40), release("v1.20.7", 90)],
        {"v1.20.4": BEFORE, "v1.20.6": LATER, "v1.20.7": NEWER},
    )
    events = Events()
    merged(events)

    assert await pass_at(events, host, 120) == ["v1.20.6"]
    assert events.shipped()[0]["payload"]["release_sha"] == LATER
    # Releases are tried oldest first, and the search stops at the first that holds the merge.
    assert ("tag", "v1.20.7") not in host.asked


async def test_a_release_published_after_the_checks_is_still_found():
    events, host = Events(), Host()
    merged(events)

    assert await pass_at(events, host, 25) == []
    host.listed, host.tags = [release("v1.20.5", 60)], {"v1.20.5": MERGE}
    assert await pass_at(events, host, 65) == ["v1.20.5"]


async def test_a_merge_with_no_matching_release_shows_no_version_and_is_let_go_after_a_day(caplog):
    events = Events()
    merged(events)
    # No release holds the merge: only one of an older commit.
    host = Host([release("v1.20.4", 5)], {"v1.20.4": BEFORE})

    assert await pass_at(events, host, 30) == []
    # A repo with no releases at all, and one the code host does not show, are the same: no version, no alarm.
    host.listed = []
    assert await pass_at(events, host, 40) == []
    host.fails = CodeHostError("Not Found", retryable=False, status=404)
    with caplog.at_level(logging.WARNING):
        assert await pass_at(events, host, 50) == []
    assert not caplog.records
    assert events.shipped() == []
    # A day after its checks, the merge is no longer looked for.
    host.fails, host.listed, host.tags = None, [release("v1.20.5", 60)], {"v1.20.5": MERGE}
    host.asked.clear()
    assert await pass_at(events, host, 20 + 24 * 60 + 1) == []
    assert host.asked == []


async def test_the_muxxy_version_in_the_merge_message_is_never_the_shipped_version():
    events = Events()
    merged(events)
    # Every commit says which Muxxy did the work; with no release, no version is recorded at all.
    host = Host()
    assert await pass_at(events, host, 30) == []
    host.listed, host.tags = [release("v1.20.5", 15)], {"v1.20.5": MERGE}
    await pass_at(events, host, 35)
    [event] = events.shipped()
    assert event["payload"]["version"] == "v1.20.5"
    assert "1.99.0" not in str(event["payload"])


async def test_a_task_or_repo_that_cannot_be_read_is_tried_again_and_a_local_repo_is_skipped():
    events = Events()
    merged(events)
    host = Host([release("v1.20.5", 15)], {"v1.20.5": MERGE})

    assert await pass_at(events, host, 25, Tasks({"t-1": {"id": "t-1", "repo": "/srv/repos/r.git"}})) == []
    assert host.asked == []
    assert await pass_at(events, host, 30, Tasks({})) == []
    host.fails = CodeHostError("GitHub answered 502", status=502)
    assert await pass_at(events, host, 35) == []
    host.fails = None
    assert await pass_at(events, host, 40) == ["v1.20.5"]


async def test_the_code_host_lists_published_releases_and_finds_what_a_commit_holds(monkeypatch):
    asked = []

    async def github(repo, permissions, method, path, **kwargs):
        asked.append((method, path, kwargs.get("params")))
        if path.endswith("/releases"):
            return [
                {"tag_name": "v2", "html_url": "u2", "published_at": "2026-12-01T13:00:00Z"},
                {"tag_name": "v2-rc", "html_url": "u", "published_at": "2026-12-01T12:30:00Z", "prerelease": True},
                {"tag_name": "v3", "html_url": "u3", "draft": True},
                {"tag_name": "v1", "html_url": "u1", "published_at": None},
            ]
        if "/commits/" in path:
            return {"sha": "f" * 40}
        return {"status": "ahead"}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))

    assert await code_hosts.of().releases("o/r") == [
        Release("v2", "u2", datetime(2026, 12, 1, 13, 0, tzinfo=UTC)),
        Release("v1", "u1", None),
    ]
    assert asked[0] == ("GET", "/repos/o/r/releases", {"per_page": 100})
    assert await code_hosts.of().tag_commit("o/r", "v1.20.5") == "f" * 40
    assert asked[-1][1] == "/repos/o/r/commits/v1.20.5"
    assert await code_hosts.of().contains("o/r", "f" * 40, "f" * 40) is True
    assert await code_hosts.of().contains("o/r", "e" * 40, "f" * 40) is True
    assert asked[-1][1] == f"/repos/o/r/compare/{'f' * 40}...{'e' * 40}"
