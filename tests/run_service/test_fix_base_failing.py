"""A fix run's prompt names the failed checks the base fails too, with the base's log, and leaves them to the task
that repairs the base (run_service/activities.py, docs/technical-design.md)."""

import asyncio
import uuid

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts, db
from meta_harness.code_hosts import CANCELED, FAILED, PASSED, STOPPED, CheckRun
from meta_harness.run_service import activities, base_checks
from meta_harness.run_service.shared import FailedCheck, LoopPromptRequest

import goal_rows

BASE_SHA = "ba5e0000"
ON_BASE = "Check lint fails on the base branch's newest commit too."


def _fix(**fields) -> LoopPromptRequest:
    """A fix of a pull request whose lint and tests failed."""
    return LoopPromptRequest(
        **{
            "kind": "fix",
            "repo": "o/r",
            "title": "Add the report",
            "description": "Add it.",
            "checks": [],
            "base": "main",
            "branch": "mh/t-1",
            "round_no": 1,
            "failed_checks": [
                FailedCheck("lint", "", "E501 line too long (pr)"),
                FailedCheck("tests", "", "FAILED tests/test_report.py"),
            ],
            "task_id": "t-1",
            **fields,
        }
    )


@pytest.fixture
def base(monkeypatch):
    """A base whose newest commit fails lint and e2e and passes tests, and what was asked of the code host."""
    asked: list[tuple] = []
    state = {"runs": [], "repairs": False}
    state["runs"] = [
        CheckRun("lint", "completed", FAILED, "lint failed", 7),
        CheckRun("tests", "completed", PASSED, "", 7),
        CheckRun("e2e", "completed", FAILED, "e2e failed", 7),
    ]

    async def branch_head(repo, branch):
        asked.append(("branch_head", repo, branch))
        return BASE_SHA

    async def check_runs(repo, sha):
        asked.append(("check_runs", repo, sha))
        return state["runs"]

    async def failed_job_log(repo, run_id, check):
        asked.append(("failed_job_log", repo, run_id, check))
        return f"E501 line too long ({check} on the base)"

    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(branch_head))
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(code_hosts.GitHub, "failed_job_log", staticmethod(failed_job_log))
    monkeypatch.setattr(base_checks, "repairs_base", lambda task_id: state["repairs"])
    return asked, state


async def test_a_check_the_base_fails_too_gets_the_bases_log_and_the_rule_to_leave_it(base):
    asked, _ = base

    prompt = await ActivityEnvironment().run(activities.loop_prompt, _fix())

    assert "--- log of lint ---\nE501 line too long (pr)\n--- end of log ---" in prompt, "the branch's log stays"
    assert ON_BASE in prompt and "The task that repairs the base fixes that failure, so leave it" in prompt
    assert "--- log of lint on the base ---\nE501 line too long (lint on the base)\n--- end of the base's log ---" in (
        prompt
    )
    assert "Fix only a failure of lint that this branch's log shows and the base's log does not." in prompt
    assert "Check tests fails on the base" not in prompt, "a failure only the pull request has is its to fix"
    assert "e2e" not in prompt, "a check that did not fail on the pull request is not named"
    assert asked == [
        ("branch_head", "o/r", "main"),
        ("check_runs", "o/r", BASE_SHA),
        ("failed_job_log", "o/r", 7, "lint"),
    ]


async def test_a_failure_only_the_pull_request_has_gets_the_prompt_it_got_before(base):
    _, state = base
    state["runs"] = [CheckRun("lint", "completed", PASSED, "", 7), CheckRun("e2e", "completed", FAILED, "", 7)]
    request = _fix()

    assert await activities._failing_on_base(request) == {}
    assert activities._requested(request, {}) == activities._requested(request)
    assert ON_BASE not in activities._requested(request)


async def test_a_base_check_that_is_running_or_was_canceled_is_not_a_base_failure(base):
    _, state = base
    state["runs"] = [
        CheckRun("lint", "in_progress", None, "", 7),
        CheckRun("tests", "completed", STOPPED, "", 7, stop=CANCELED),
    ]

    assert await activities._failing_on_base(_fix()) == {}


async def test_the_task_that_repairs_the_base_is_not_told_to_leave_its_failures(base):
    asked, state = base
    state["repairs"] = True

    assert await activities._failing_on_base(_fix()) == {}
    assert not [a for a in asked if a[0] == "failed_job_log"], "its logs are not read"


@pytest.mark.parametrize(
    "fields",
    [
        {"conflict": True},
        {"merged_pr": "#12"},
        {"failed_checks": []},
        {"repo": "/srv/repos/r.git"},
    ],
    ids=["conflict", "merge", "findings", "local"],
)
async def test_a_conflict_a_merges_fix_a_review_fix_and_a_local_repo_do_not_ask_the_base(base, fields):
    asked, _ = base

    assert await activities._failing_on_base(_fix(**fields)) == {}
    assert asked == []


async def test_a_base_that_cannot_be_read_or_is_slow_leaves_the_prompt_as_it_was(base, monkeypatch):
    async def refused(repo, branch):
        raise code_hosts.CodeHostError("GitHub answered 502")

    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(refused))
    assert await activities._failing_on_base(_fix()) == {}

    async def slow(repo, branch):
        await asyncio.sleep(5)
        return BASE_SHA

    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(slow))
    monkeypatch.setattr(activities, "BASE_LOOK_SECONDS", 0.01)
    assert await activities._failing_on_base(_fix()) == {}


@pytest.mark.db
def test_the_task_made_from_the_base_fix_issue_is_the_one_that_repairs_the_base(conn):
    from meta_harness import migrations

    migrations.apply(conn)
    repo = f"owner/repo-{uuid.uuid4().hex[:8]}"
    ref = f"mh:i-{uuid.uuid4().hex[:8]}"
    fixer, other = f"t-{uuid.uuid4().hex[:8]}", f"t-{uuid.uuid4().hex[:8]}"
    goal = goal_rows.insert(conn, "operator@example.com", repos=[repo])
    conn.execute(
        "INSERT INTO planner.issue_link (ref, goal_id, repo, task_id, state) VALUES (%s, %s, %s, %s, 'open'), "
        "(%s, %s, %s, %s, 'open')",
        (ref, goal, repo, fixer, f"{ref}-other", goal, repo, other),
    )
    conn.execute(
        "INSERT INTO planner.base_fix (repo, commit_sha, goal_id, ref) VALUES (%s, 'c0ffee', %s, %s)",
        (repo, goal, ref),
    )
    try:
        assert base_checks.repairs_base(fixer)
        assert not base_checks.repairs_base(other), "another task of the goal leaves the base's failures"
        assert not base_checks.repairs_base("")
    finally:
        with db.connect(autocommit=True) as clean:
            clean.execute("DELETE FROM planner.base_fix WHERE repo = %s", (repo,))
            clean.execute("DELETE FROM planner.issue_link WHERE goal_id = %s", (goal,))
            clean.execute("DELETE FROM planner.goal WHERE id = %s", (goal,))
