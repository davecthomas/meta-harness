"""Checks a branch requires that never ran are not passed checks.

On 2026-12-02 GitHub Actions had an outage, so pull request #903 got no workflow runs at all. Its base required 5
checks, and only GitGuardian, a third-party app, reported. Muxxy read its checks as passed because the one run
there passed, GitHub refused the merge, and the owner was asked to approve something that was not theirs to give.
"""

import httpx
import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import github_status
from meta_harness.run_service import activities
from meta_harness import code_hosts
from meta_harness.check_endings import STOPPED, TIME_LIMIT
from meta_harness.code_hosts import FAILED, PASSED, CheckRun, CodeHostError
from meta_harness.run_service.shared import MergeRequest

REQUIRED = ["control-plane", "console", "e2e", "image-checks", "harness-pi"]
GITGUARDIAN = CheckRun("GitGuardian Security Checks", "completed", PASSED, "")


def test_a_branch_that_requires_checks_with_no_run_is_missing_them_not_passed():
    state = code_hosts.github.checks_state([GITGUARDIAN], REQUIRED)

    assert state.state == "missing" and state.missing == sorted(REQUIRED)
    assert code_hosts.github.checks_state([GITGUARDIAN]).state == "passed", "with nothing required, as before"
    assert code_hosts.github.checks_state([], REQUIRED).state == "missing"
    assert code_hosts.github.checks_state([], []).state == "none"


def test_a_running_failed_or_stopped_check_says_more_than_a_missing_one():
    running = CheckRun("e2e", "in_progress", None, "")
    assert code_hosts.github.checks_state([GITGUARDIAN, running], REQUIRED).state == "pending"
    failed = CheckRun("e2e", "completed", FAILED, "")
    assert code_hosts.github.checks_state([GITGUARDIAN, failed], REQUIRED).state == "failed"
    stopped = CheckRun("e2e", "completed", STOPPED, "", stop=TIME_LIMIT)
    found = code_hosts.github.checks_state([GITGUARDIAN, stopped], REQUIRED)
    assert (found.state, found.stopped) == ("stopped", ["e2e"])
    assert found.missing == ["console", "control-plane", "harness-pi", "image-checks"]
    every = [CheckRun(name, "completed", PASSED, "") for name in REQUIRED]
    assert code_hosts.github.checks_state([GITGUARDIAN, *every], REQUIRED).state == "passed"


def _github(monkeypatch, answers: dict[str, object]) -> list[tuple[str, str, object]]:
    """code_host's REST calls, answered by path; an Exception is raised."""
    calls: list[tuple[str, str, object]] = []

    async def call(repo, permissions, method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        state = (kwargs.get("json") or {}).get("state")
        answer = answers.get(f"{method} {path} {state}", answers.get(f"{method} {path}", answers.get(path)))
        if isinstance(answer, list) and answer and isinstance(answer[0], Exception):
            raise answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(call))
    return calls


async def test_the_required_checks_are_read_from_branch_protection_and_rulesets(monkeypatch):
    _github(
        monkeypatch,
        {
            "/repos/o/r/branches/main": {
                "protection": {
                    "required_status_checks": {
                        "contexts": ["control-plane", "console"],
                        "checks": [{"context": "e2e", "app_id": 15368}],
                    }
                }
            },
            "/repos/o/r/rules/branches/main": [
                {"type": "pull_request", "parameters": {}},
                {
                    "type": "required_status_checks",
                    "parameters": {"required_status_checks": [{"context": "harness-pi"}]},
                },
            ],
        },
    )

    assert await code_hosts.of().required_checks("o/r", "main") == ["console", "control-plane", "e2e", "harness-pi"]


async def test_a_branch_whose_rules_cannot_be_read_requires_nothing_here(monkeypatch):
    _github(monkeypatch, {"/repos/o/r/branches/main": CodeHostError("403", retryable=False, status=403)})

    assert await code_hosts.of().required_checks("o/r", "main") == []
    assert await code_hosts.of().required_checks("o/r", "") == []


async def test_restarting_the_checks_closes_and_reopens_the_pull_request_and_retries_the_reopen(monkeypatch):
    monkeypatch.setattr(code_hosts.github, "REOPEN_WAIT_SECONDS", 0.0)
    path = "/repos/o/r/pulls/903"
    calls = _github(
        monkeypatch,
        {
            f"GET {path}": {"state": "open"},
            f"PATCH {path} open": [CodeHostError("502", status=502)],
        },
    )

    await code_hosts.of().restart_checks("o/r", 903)

    assert [(m, j) for m, p, j in calls] == [
        ("GET", None),
        ("PATCH", {"state": "closed"}),
        ("PATCH", {"state": "open"}),
        ("PATCH", {"state": "open"}),
    ]


async def test_a_pull_request_that_is_not_open_is_not_restarted(monkeypatch):
    calls = _github(monkeypatch, {"GET /repos/o/r/pulls/9": {"state": "closed"}})

    await code_hosts.of().restart_checks("o/r", 9)

    assert [m for m, _, _ in calls] == ["GET"]


async def test_merge_pr_says_a_refusal_for_missing_required_checks_apart(monkeypatch):
    async def merge_pull_request(repo, number, head_sha, base, kind="", provenance=None):
        return "blocked", "", head_sha, '405: {"message":"5 of 5 required status checks are expected."}'

    async def pull_request_files(repo, number):
        return [{"path": "src/app.py", "previous_path": None}]

    async def check_runs(repo, sha):
        return [GITGUARDIAN]

    async def required_checks(repo, branch):
        return REQUIRED if branch == "main" else []

    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", staticmethod(merge_pull_request))
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(code_hosts.GitHub, "required_checks", staticmethod(required_checks))
    request = MergeRequest(
        task_id="", repo="o/r", pr_url="https://github.com/o/r/pull/903", branch="mh/t-1", base="main", head_sha="abc"
    )

    refused = await ActivityEnvironment().run(activities.merge_pr, request)

    assert (refused.state, refused.checks, refused.missing) == ("blocked", "missing", sorted(REQUIRED))


async def test_merge_pr_says_a_refusal_while_a_check_stopped_apart_and_names_the_check(monkeypatch):
    """A stop beside a failure the base has too is still a stop: the merge waits for the check to run again."""
    web = CheckRun("web", "completed", STOPPED, "", stop=TIME_LIMIT, reason="exceeded 10m0s")
    lint = CheckRun("lint", "completed", FAILED, "")
    runs = {"abc": [GITGUARDIAN, web], "base": [lint]}

    async def merge_pull_request(repo, number, head_sha, base, kind="", provenance=None):
        return "blocked", "", head_sha, '405: {"message":"Required status check \\"web\\" is expected."}'

    async def pull_request_files(repo, number):
        return [{"path": "src/app.py", "previous_path": None}]

    async def check_runs(repo, sha):
        return runs.get(sha, [])

    async def required_checks(repo, branch):
        return []

    async def branch_head(repo, branch):
        return "base"

    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", staticmethod(merge_pull_request))
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(code_hosts.GitHub, "required_checks", staticmethod(required_checks))
    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(branch_head))
    request = MergeRequest(
        task_id="", repo="o/r", pr_url="https://github.com/o/r/pull/903", branch="mh/t-1", base="main", head_sha="abc"
    )

    alone = await ActivityEnvironment().run(activities.merge_pr, request)
    assert (alone.state, alone.checks, alone.stopped) == ("blocked", "stopped", ["web"])

    runs["abc"] = [GITGUARDIAN, web, lint]
    beside = await ActivityEnvironment().run(activities.merge_pr, request)
    assert (beside.state, beside.checks, beside.stopped) == ("blocked", "stopped", ["web"])

    runs["abc"] = [GITGUARDIAN, lint]
    inherited = await ActivityEnvironment().run(activities.merge_pr, request)
    assert (inherited.checks, inherited.stopped) == ("inherited", []), "with no stop, as before"


def _status(answer: object) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == github_status.COMPONENTS_URL
        if isinstance(answer, int):
            return httpx.Response(answer)
        return httpx.Response(200, json=answer)

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("answer", "down"),
    [
        (
            {
                "components": [
                    {"name": "Git Operations", "status": "operational"},
                    {"name": "Actions", "status": "operational"},
                ]
            },
            False,
        ),
        ({"components": [{"name": "Actions", "status": "major_outage"}]}, True),
        ({"components": [{"name": "Actions", "status": "partial_outage"}]}, False),
        ({"components": [{"name": "Actions", "status": "degraded_performance"}]}, False),
        ({"components": [{"name": "Pages", "status": "major_outage"}]}, False),
        ({"unexpected": True}, False),
        (404, False),
    ],
)
async def test_github_actions_is_down_only_when_the_status_page_says_so(answer, down):
    github_status.forget()
    try:
        assert await github_status.actions_down(_status(answer)) is down
    finally:
        github_status.forget()


async def test_an_unreachable_status_page_reads_as_up():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    github_status.forget()
    try:
        assert await github_status.actions_down(httpx.MockTransport(handler)) is False
    finally:
        github_status.forget()
