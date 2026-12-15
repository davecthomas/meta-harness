"""What the wait for a pull request's checks reads of a check GitHub stopped at its time limit: the step that was
running, and how long the check usually takes (code_hosts GitHub.stopped_step and usual_seconds)."""

from meta_harness import code_hosts

STEP = "the console's strings keep the writing rules, and its pages decide nothing"


async def test_the_step_a_stopped_job_was_running_is_the_one_github_canceled(monkeypatch):
    asked: list[tuple[str, dict]] = []

    async def github(repo, permissions, method, path, **kwargs):
        asked.append((path, kwargs.get("params") or {}))
        return {
            "jobs": [
                {"name": "control plane tests", "conclusion": "success", "steps": []},
                {
                    "name": "console web app",
                    "conclusion": "cancelled",
                    "steps": [
                        {"name": "install", "conclusion": "success"},
                        {"name": STEP, "conclusion": "cancelled"},
                        {"name": "upload", "conclusion": "skipped"},
                    ],
                },
            ]
        }

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))

    assert await code_hosts.of().stopped_step("o/r", 99, "console web app") == STEP
    assert asked == [("/repos/o/r/actions/runs/99/jobs", {"per_page": 100})]
    assert await code_hosts.of().stopped_step("o/r", 99, "control plane tests") == "", "a job that did not stop"
    assert await code_hosts.of().stopped_step("o/r", 99, "no such job") == ""


def _run(name: str, seconds: int | None, ended: str = code_hosts.PASSED, **more) -> dict:
    """A check as check_details gives it."""
    return {
        "name": name,
        "status": "completed",
        "ended": ended,
        "skipped": False,
        "neutral": False,
        "seconds": seconds,
        **more,
    }


def _host(monkeypatch, on: dict[str, list[dict]]) -> list[str]:
    """A code host whose default branch's newest commit is HEAD and whose merged pull requests' heads are the other
    keys of on, newest first. Returns the commits read."""
    read: list[str] = []
    merged = [ref for ref in on if ref != "HEAD"]

    async def github(repo, permissions, method, path, **kwargs):
        stamp = "2026-12-14T{:02d}:00:00Z"
        return [{"merged_at": stamp.format(20 - i), "head": {"sha": ref}} for i, ref in enumerate(merged)]

    async def check_details(repo, ref):
        read.append(ref)
        return on[ref]

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    monkeypatch.setattr(code_hosts.GitHub, "check_details", staticmethod(check_details))
    return read


async def test_a_checks_usual_time_is_its_time_on_the_default_branch_or_its_last_run_before_a_merge(monkeypatch):
    head = [
        _run("console web app", 480),
        _run("deploy", 0, skipped=True),
        _run("lint", None),
    ]
    read = _host(monkeypatch, {"HEAD": head, "pr-1": [_run("deploy", 300)]})

    usual = await code_hosts.of().usual_seconds("o/r")

    assert usual == {"console web app": 480, "deploy": 300}, "a check with no time has no usual time"
    assert read == ["HEAD", "pr-1"]
    read.clear()
    assert await code_hosts.of().usual_seconds("o/r", head[:1]) == {"console web app": 480} and read == []


async def test_a_run_that_failed_fast_on_the_default_branch_says_nothing_of_the_usual_time(monkeypatch):
    """A check that failed after 30 seconds would make a 10-minute limit look like twenty times its usual time."""
    head = [_run("console web app", 30, code_hosts.FAILED)]
    pulls = {"pr-2": [_run("console web app", 20, code_hosts.FAILED)], "pr-1": [_run("console web app", 480)]}
    _host(monkeypatch, {"HEAD": head, **pulls})

    assert await code_hosts.of().usual_seconds("o/r") == {"console web app": 480}


async def test_a_run_its_time_limit_stopped_says_nothing_of_the_usual_time(monkeypatch):
    """A run stopped at its limit took the limit: as a usual time it would make any limit look too low."""
    limited = {"stop": code_hosts.TIME_LIMIT, "limit_seconds": 600}
    head = [_run("console web app", 600, code_hosts.STOPPED, **limited)]
    _host(monkeypatch, {"HEAD": head, "pr-1": [_run("console web app", 480)]})

    assert await code_hosts.of().usual_seconds("o/r") == {"console web app": 480}


async def test_a_check_with_no_passing_run_has_no_usual_time(monkeypatch):
    head = [_run("console web app", 600, code_hosts.STOPPED, stop=code_hosts.TIME_LIMIT), _run("neutral", 5)]
    head[1]["neutral"] = True
    pulls = {"pr-1": [_run("console web app", 40, code_hosts.FAILED), _run("neutral", 5, neutral=True)]}
    _host(monkeypatch, {"HEAD": head, **pulls})

    assert await code_hosts.of().usual_seconds("o/r") == {}
