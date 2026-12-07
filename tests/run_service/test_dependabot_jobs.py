"""Dependabot's own update jobs say nothing about a commit's code. On 2026-12-01 their failures were taken for a
broken main three times: each started a fix task, and each guess was merged and deployed."""

import pytest

from meta_harness.planner import base_fix
from meta_harness import code_hosts
from meta_harness.code_hosts import CodeHostError

UPDATE = {"event": "dynamic", "path": "dynamic/dependabot/dependabot-updates"}
OWN = {"event": "push", "path": ".github/workflows/dependabot.yml"}
PAGES = {"event": "dynamic", "path": "dynamic/pages/pages-build-deployment"}


def _check(name: str, run: int | None, conclusion: str = "failure", app: str = "github-actions") -> dict:
    url = f"https://github.com/o/r/actions/runs/{run}/job/7" if run else "https://ci.example.com/7"
    done = {"status": "completed", "conclusion": conclusion}
    return {"name": name, "app": {"slug": app}, "details_url": url, "html_url": url, **done}


class GitHub:
    """The calls the checks are read with. runs: what GitHub recorded for each workflow run, or an error."""

    def __init__(self, checks: list[dict], runs: dict[int, dict | Exception]) -> None:
        self.checks, self.runs, self.looked = checks, runs, []

    async def call(self, repo, permissions, method, path, **kwargs):
        if path.endswith("/check-runs"):
            return {"check_runs": self.checks}
        if path.endswith("/status"):
            return {"statuses": []}
        run = int(path.rsplit("/", 1)[1])
        self.looked.append(run)
        if isinstance(self.runs[run], Exception):
            raise self.runs[run]
        return self.runs[run]


@pytest.fixture
def github(monkeypatch):
    monkeypatch.setattr(code_hosts.github, "_read_runs", {})

    def start(checks, runs):
        host = GitHub(checks, runs)
        monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(host.call))
        return host

    return start


async def test_a_failed_dependabot_update_is_no_failed_check(github):
    host = github([_check("Dependabot", 1), _check("tests", 2, "success")], {1: UPDATE})

    runs = await code_hosts.of().check_runs("o/r", "abc")

    assert [r.name for r in runs] == ["tests"]
    assert code_hosts.github.checks_state(runs).state == "passed"
    assert [c["name"] for c in await code_hosts.of().check_details("o/r", "HEAD")] == ["tests"]
    assert host.looked == [1], "each run is read once, and only for a check of that name"


async def test_a_failed_check_beside_a_dependabot_update_still_counts(github):
    github([_check("Dependabot", 1), _check("tests", 2)], {1: UPDATE})

    assert code_hosts.github.checks_state(await code_hosts.of().check_runs("o/r", "abc")).failed == ["tests"]


@pytest.mark.parametrize(
    "check, runs",
    [
        (_check("Dependabot", 1), {1: OWN}),
        (_check("Dependabot", 1), {1: PAGES}),
        (_check("Dependabot", 1), {1: CodeHostError("no answer")}),
        (_check("Dependabot", None), {}),
        (_check("Dependabot", 1, app="some-app"), {}),
    ],
    ids=["a workflow of the repo", "another dynamic run", "a run that cannot be read", "no run", "another app"],
)
async def test_any_other_check_of_that_name_counts(github, check, runs):
    github([check], runs)

    assert code_hosts.github.checks_state(await code_hosts.of().check_runs("o/r", "abc")).failed == ["Dependabot"]


async def test_a_run_that_could_not_be_read_is_read_again(github):
    host = github([_check("Dependabot", 1)], {1: CodeHostError("no answer")})
    assert len(await code_hosts.of().check_runs("o/r", "abc")) == 1

    host.runs[1] = UPDATE
    assert await code_hosts.of().check_runs("o/r", "abc") == []


async def test_a_waiting_dependabot_update_is_not_waited_for(monkeypatch, pending_suites):
    suite = {"id": 91, "app": {"slug": "github-actions"}, "status": "queued"}
    answer: dict | Exception = {"workflow_runs": [{"check_suite_id": 91, **UPDATE}]}

    async def call(repo, permissions, method, path, **kwargs):
        if path.endswith("/check-suites"):
            return {"check_suites": [suite]}
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(call))
    assert await pending_suites("o/r", "abc") == 0

    answer = {"workflow_runs": [{"check_suite_id": 91, **OWN}]}
    assert await pending_suites("o/r", "abc") == 1
    answer = CodeHostError("no answer")
    assert await pending_suites("o/r", "abc") == 1, "when it cannot be told, it is waited for"


def test_a_base_fix_is_told_to_show_the_cause_and_never_to_guess():
    check = {"command": "tests", "output": "FAILED tests/test_a.py", "host": True}
    said = base_fix.body({"commit_sha": "a" * 40, "checks": [check]})

    assert "quotes the line of output that shows it" in said
    assert "A guess at the cause does not meet this issue" in said and "change nothing" in said
