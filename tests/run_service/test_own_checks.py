"""Each check has one runner: a coding run and a fix round are told the repo's own checks, test what they changed,
and leave the whole suite to those checks. A repo with none has no other runner, so a run there runs
each acceptance check itself (run_service/own_checks.py, docs/technical-design.md, "Tests in a run")."""

import logging

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts
from meta_harness.planner import branch_checks
from meta_harness.run_service import activities, own_checks
from meta_harness.run_service.shared import LoopPromptRequest, RunTaskInput

# The code host's own read, kept for the tests of it: the run service's conftest replaces it everywhere else.
CHECK_NAMES = code_hosts.GitHub.check_names
OWN = ["control plane tests", "lint"]
SUITE, NARROW = "uv run pytest -q", "uv run pytest -q tests/test_route.py"
# What a repo with checks of its own is told, and what a repo with none is told.
LEAVES = "Do not run the whole suite, even when an acceptance check names it."
RUNS_EACH = "Run each acceptance check with the bash tool before you finish: nothing else runs them."
NAMED = "These are the checks on the newest commit of o/r's default branch: control plane tests, lint."
NONE_KNOWN = "Muxxy found no checks on the newest commit of o/r's default branch."


def _own(monkeypatch: pytest.MonkeyPatch, names: list[str] | Exception) -> list[str]:
    """The repo's own checks as the code host names them, or the error it raises. Returns the repos asked about."""
    asked: list[str] = []

    async def check_names(repo: str, found: list | None = None) -> list[str]:
        asked.append(repo)
        if isinstance(names, Exception):
            raise names
        return list(names)

    monkeypatch.setattr(code_hosts.GitHub, "check_names", staticmethod(check_names))
    return asked


async def _coding_prompt(monkeypatch: pytest.MonkeyPatch, checks: list[str]) -> str:
    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    request = RunTaskInput(repo="o/r", title="Add a route", task="Add the route.", checks=checks)
    prepared = await ActivityEnvironment().run(activities.prepare, request)
    assert prepared.template == activities.REPO_TEMPLATE and "$" not in prepared.prompt
    return prepared.prompt


async def _fix_prompt(checks: list[str]) -> str:
    request = LoopPromptRequest(
        kind="fix",
        repo="o/r",
        title="Add a route",
        description="Add the route.",
        checks=checks,
        base="main",
        branch="mh/t-1",
        round_no=1,
        findings=[{"body": "The route has no test."}],
    )
    prompt = await ActivityEnvironment().run(activities.loop_prompt, request)
    assert "$" not in prompt
    return prompt


async def test_a_coding_run_in_a_repo_with_checks_of_its_own_names_them_and_leaves_the_whole_suite_to_them(
    monkeypatch,
):
    asked = _own(monkeypatch, OWN)

    prompt = await _coding_prompt(monkeypatch, [SUITE, NARROW])

    assert asked == ["o/r"]
    assert NAMED in prompt and "The whole test suite is theirs to run." in prompt
    assert "run the tests of the files you changed" in prompt
    # A test in another file that uses the change fails on the pull request too (PR #1716, PR #1711).
    assert "and every other test that uses your change" in prompt
    assert "npx vitest related --run" in prompt
    assert "Run each acceptance check that is narrower than the whole test suite." in prompt and LEAVES in prompt
    assert RUNS_EACH not in prompt
    assert "the acceptance checks you left to the repository's own checks" in prompt, "its summary names them"


async def test_a_coding_run_in_a_repo_with_no_checks_of_its_own_runs_each_acceptance_check(monkeypatch):
    _own(monkeypatch, [])

    prompt = await _coding_prompt(monkeypatch, [SUITE])

    assert NONE_KNOWN in prompt and RUNS_EACH in prompt and "run the tests of the files you changed" in prompt
    assert LEAVES not in prompt and f"- {SUITE}" in prompt


async def test_a_fix_round_in_a_repo_with_checks_of_its_own_runs_what_it_was_asked_and_leaves_the_rest(monkeypatch):
    _own(monkeypatch, OWN)

    prompt = await _fix_prompt([SUITE, NARROW])

    assert NAMED in prompt and "Run what this round asks you to fix" in prompt
    assert "Run the tests of the files you changed too, and every other test that uses your change" in prompt
    assert "search the test files for each name you changed: a function, class, component or route." in prompt
    # A test that draws every page names neither the changed component nor its path (PR #1711): only the import
    # graph finds it.
    assert "npx vitest related --run" in prompt and "from the folder that holds its config" in prompt
    assert "Leave the rest to the repository's own checks." in prompt
    assert "Do not run the whole suite, or an acceptance check this round does not ask about." in prompt
    assert RUNS_EACH not in prompt


async def test_a_fix_round_in_a_repo_with_no_checks_of_its_own_runs_each_acceptance_check(monkeypatch):
    _own(monkeypatch, [])

    prompt = await _fix_prompt([SUITE])

    assert NONE_KNOWN in prompt and RUNS_EACH in prompt and "Leave the rest" not in prompt


async def test_a_read_that_fails_is_a_warning_and_the_none_text_and_the_task_still_starts(monkeypatch, caplog):
    _own(monkeypatch, code_hosts.CodeHostError("GitHub GET /repos/o/r/commits/HEAD/check-runs answered 503"))

    with caplog.at_level(logging.WARNING, logger="meta_harness.run_service"):
        prompt = await _coding_prompt(monkeypatch, [SUITE])

    assert NONE_KNOWN in prompt and RUNS_EACH in prompt
    [warned] = [r for r in caplog.records if "could not read which checks" in r.getMessage()]
    assert warned.levelno == logging.WARNING and "answered 503" in warned.getMessage()
    assert getattr(warned, "problem", None) == "outside"


async def test_a_read_that_breaks_is_a_defect_and_taken_as_none(caplog):
    async def broken(repo: str) -> list[str]:
        raise KeyError("name")

    with caplog.at_level(logging.WARNING, logger="meta_harness.run_service"):
        assert await own_checks.names("o/r", broken) == []

    [warned] = [r for r in caplog.records if "own checks broke" in r.getMessage()]
    assert getattr(warned, "problem", None) == "defect" and "KeyError" in warned.getMessage()


async def test_a_read_that_takes_too_long_is_taken_as_none(monkeypatch):
    import asyncio

    async def slow(repo: str, found: list | None = None) -> list[str]:
        await asyncio.sleep(5)
        return OWN

    monkeypatch.setattr(code_hosts.GitHub, "check_names", staticmethod(slow))
    monkeypatch.setattr(own_checks, "READ_SECONDS", 0.01)

    assert await own_checks.names("o/r") == []


async def test_a_task_with_no_acceptance_checks_in_a_repo_with_checks_of_its_own_tests_what_it_changed(monkeypatch):
    _own(monkeypatch, OWN)

    coding = await _coding_prompt(monkeypatch, [])
    fixing = await _fix_prompt([])

    for prompt in (coding, fixing):
        assert "Acceptance checks:\n- None were given.\n" in prompt
        assert "Run the repository's tests" not in prompt and "run the tests of the files you changed" in prompt.lower()
    _own(monkeypatch, [])
    assert "Run the repository's tests, if it has them." in await _coding_prompt(monkeypatch, [])


async def test_repo_health_and_the_prompts_read_the_names_from_one_function(monkeypatch):
    """The code host's check_names gives the names to the planner's kept read, which Repo health and the planning
    prompt use, and to a run's own read: each says the same."""
    from meta_harness import kept

    kept.reset()
    found = [{"name": "lint", "status": "completed"}, {"name": "deploy", "status": "in_progress"}]

    details: list[str] = []

    async def check_details(repo: str, ref: str) -> list[dict]:
        details.append(repo)
        return [*found, {"name": "lint", "status": "completed"}]

    async def no_commit(repo: str) -> dict:
        return {}

    async def no_times(repo: str, found: list | None = None) -> dict:
        return {}

    monkeypatch.setattr(code_hosts.GitHub, "check_details", staticmethod(check_details))
    monkeypatch.setattr(code_hosts.GitHub, "head_commit", staticmethod(no_commit))
    monkeypatch.setattr(code_hosts.GitHub, "usual_seconds", staticmethod(no_times))
    read: list[str] = []

    async def counted(self, repo: str, found: list | None = None) -> list[str]:
        read.append(repo)
        return await CHECK_NAMES(self, repo, found)

    monkeypatch.setattr(code_hosts.GitHub, "check_names", counted)

    planner = await own_checks.names("o/r", branch_checks.names)
    run = await own_checks.names("o/r")

    assert planner == run == ["deploy", "lint"], "every check on the newest commit, running or not, once each"
    assert read == ["o/r", "o/r"] and details == ["o/r", "o/r"]
    assert await branch_checks.names("o/r") == planner and details == ["o/r", "o/r"], "the planner's read is kept"
    local = "/srv/repos/local.git"
    assert await branch_checks.names(local) == await own_checks.names(local) == [], "a local repo has none"
    assert details == ["o/r", "o/r"], "and nothing is read for it"
    kept.reset()


def test_the_rule_names_only_a_coding_run_and_a_fix_round():
    assert own_checks.tests(own_checks.TASK, OWN).name == "own-checks-task"
    assert own_checks.tests(own_checks.FIX, OWN).name == "own-checks-fix"
    assert own_checks.tests(own_checks.FIX, []).name == own_checks.tests(own_checks.TASK, []).name
    with pytest.raises(ValueError, match="no test rule for a review run"):
        own_checks.tests("review", OWN)
