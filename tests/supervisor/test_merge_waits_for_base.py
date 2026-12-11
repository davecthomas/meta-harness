"""The Task Manager's read of a parked pull request whose failed checks fail on the base too
(run_service/base_failures.py): its merge waits while the base fails them, and is asked for once the base passes
them, since the merge brings the base in and the new head's checks run first. A failure of the pull request's
own still goes back for a fix.

Before, such a pull request read as checks_failed, and the Task Manager sent it back for a fix run that the base's
repair had made pointless.
"""

import dataclasses

import pytest

from meta_harness import said
from meta_harness.code_hosts import CheckRun
from meta_harness.supervisor import pulls, rules
from meta_harness.supervisor.loop import Supervisor
from meta_harness.supervisor.rules import Facts, decide

REPO = "o/r"


def _run(name: str, conclusion: str | None = "success") -> CheckRun:
    return CheckRun(name, "completed", conclusion, "")


class Host:
    """A code host with an open pull request (#7, at h1, into main), the base's newest commit, the base commit the
    head sits on, and each commit's checks. GitHub blocks the merge for its failing required check."""

    def __init__(self, runs: dict[str, list[CheckRun]]):
        self.runs = runs
        self.newest = "b1"

    async def pull_request(self, repo: str, number: int) -> dict:
        return {"head": {"sha": "h1"}, "base": {"ref": "main"}, "mergeable": True, "mergeable_state": "blocked"}

    async def required_checks(self, repo: str, branch: str) -> list[str]:
        return ["tests"]

    async def check_runs(self, repo: str, sha: str) -> list[CheckRun]:
        return self.runs.get(sha, [])

    async def branch_head(self, repo: str, branch: str) -> str:
        return self.newest

    async def merge_base(self, repo: str, base: str, sha: str) -> str:
        return "b1"


class Pull:
    repo, number, head_sha = REPO, 7, "h1"


def _ready(how: str) -> Facts:
    return Facts(
        status="ready", workflow="none", pull="open", goal="active", auto_merge=True, mergeable=how, head="h1", number=7
    )


async def test_the_merge_waits_while_the_base_fails_the_checks_then_is_asked_for_once_it_passes_them():
    host = Host({"h1": [_run("tests", "failure"), _run("lint")], "b1": [_run("tests", "failure")]})
    supervisor = Supervisor(None, None, None, host)

    how = await supervisor._how_mergeable({"id": "t-1"}, Pull())

    # GitHub blocks the merge for the failing check, and no person is asked for what the base's repair gives.
    assert how == "base_failing"
    waiting = decide(_ready(how))
    assert (waiting.owner, waiting.action, waiting.kind) == ("supervisor", "wait", "merge_waits_for_base")
    # A day of it asks a person, as every wait no outside system ends does.
    stale = decide(dataclasses.replace(_ready(how), stale=True))
    assert (stale.owner, stale.kind) == ("operator", "merge_wait_stale")
    assert said.happened(stale.kind, stale.facts) == (
        "The merge of pull request #7 has waited a day on checks that also fail on the default branch."
    )

    # The base's repair merged: the newest commit passes it, and the head still sits on the commit that failed it.
    host.runs["b2"], host.newest = [_run("tests")], "b2"
    supervisor.forget_reads("t-1")
    how = await supervisor._how_mergeable({"id": "t-1"}, Pull())

    # The merge brings the base in first, and the new head's checks run before it merges.
    assert how == "clean"
    due = decide(_ready(how))
    assert (due.owner, due.action, due.kind) == ("supervisor", "merge", "merge_due")


async def test_the_task_manager_still_sends_back_a_failure_of_the_pull_requests_own():
    host = Host({"h1": [_run("tests", "failure")], "b1": [_run("tests")]})

    how = await Supervisor(None, None, None, host)._how_mergeable({"id": "t-1"}, Pull())

    assert how == "checks_failed"
    assert decide(_ready(how)).kind == "merge_checks_failed"


@pytest.mark.parametrize(
    ("checks", "how"),
    [("failed", "checks_failed"), (pulls.INHERITED, "base_failing"), (pulls.FIXED_ON_BASE, "clean")],
)
def test_a_draft_or_a_conflict_comes_before_the_bases_failures(checks, how):
    assert pulls.mergeable({"mergeable_state": "blocked"}, checks) == how
    assert pulls.mergeable({"mergeable": False}, checks) == "conflict"
    if checks == pulls.FIXED_ON_BASE:
        assert pulls.mergeable({"draft": True, "mergeable_state": "draft"}, checks) == "blocked"


def test_the_supervisor_and_the_pull_requests_list_the_same_merge_states():
    assert rules.MERGEABLE == pulls.MERGEABLE
