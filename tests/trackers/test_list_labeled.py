# Created by the meta-harness in run t-3d5285b20872:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The label watch's read on GitHub, against the adapter's fake: no call leaves the test."""

import asyncio

import pytest

from meta_harness import work
from meta_harness.planner import reach
from meta_harness.trackers import GitHubTracker
from meta_harness.trackers.spacing import Spacer

pytestmark = pytest.mark.usefixtures("unchecked_text")


class FakeClock:
    """Time that moves only when something sleeps."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def raw(repo: str, number: int = 1) -> dict:
    return {
        "number": number,
        "title": "Fix it",
        "state": "open",
        "labels": [{"name": "watch"}],
        "repository_url": f"https://api.github.com/repos/{repo}",
    }


@pytest.fixture
def github(monkeypatch):
    """GitHub as the adapter calls it: the calls made, with the time each started."""
    calls: list[tuple[str, str, dict]] = []
    clock = FakeClock()
    answers: dict = {}

    async def call(apps, repo, permissions, method, path, **kwargs):
        calls.append((method, path, kwargs.get("params"), clock.now))
        return answers.get(path, {})

    monkeypatch.setattr("meta_harness.trackers.github.acting.github", call)
    return calls, clock, answers


def offer(monkeypatch, repos: list[tuple[str, str]]) -> None:
    async def offered(identity, transport=None):
        return {"repos": [{"name": name, "access": access} for name, access in repos]}

    monkeypatch.setattr(reach, "offered", offered)


def adapter(clock: FakeClock) -> GitHubTracker:
    return GitHubTracker(object(), spacer=Spacer(clock=clock, sleep=clock.sleep))  # type: ignore[arg-type]


async def test_with_no_limit_an_issue_in_a_repo_the_owner_cannot_push_to_is_dropped(github, monkeypatch):
    calls, clock, answers = github
    offer(monkeypatch, [("acme/api", "write"), ("acme/docs", "read")])
    answers["/search/issues"] = {"items": [raw("acme/api", 1), raw("acme/docs", 2), raw("other/x", 3)]}

    with work.Work(acts_as="dave", named=False, payer_named=False).run():
        found = await adapter(clock).list_labeled("watch", [])

    assert [i.ref for i in found] == ["github:acme/api#1"]
    assert [c[1] for c in calls] == ["/search/issues"]


async def test_a_turns_40_searches_for_40_accounts_start_2_seconds_apart(github, monkeypatch):
    calls, clock, answers = github
    offer(monkeypatch, [(f"acct{n}/r", "write") for n in range(40)])
    answers["/search/issues"] = {"items": []}
    tracker_ = adapter(clock)

    with work.Work(acts_as="dave", named=False, payer_named=False).run():
        await tracker_.list_labeled("watch", [])

    starts = [c[3] for c in calls]
    assert len(starts) == 40
    assert all(b - a >= 2.0 for a, b in zip(starts, starts[1:]))


async def test_a_goal_with_a_limit_of_repos_makes_no_spaced_wait(github, monkeypatch):
    calls, clock, answers = github
    answers["/repos/acme/api/issues"] = [{**raw("acme/api"), "number": 4}]
    answers["/repos/acme/web/issues"] = []

    found = await adapter(clock).list_labeled("watch", ["acme/api", "acme/web"])

    assert [i.ref for i in found] == ["github:acme/api#4"]
    assert [c[1] for c in calls] == ["/repos/acme/api/issues", "/repos/acme/web/issues"]
    assert clock.sleeps == []


async def test_the_spacer_is_shared_by_calls_made_at_once():
    clock = FakeClock()
    spacer = Spacer(clock=clock, sleep=clock.sleep)
    await asyncio.gather(*(spacer.wait() for _ in range(3)))
    assert clock.sleeps == [2.0, 2.0]
