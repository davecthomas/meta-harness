"""The merge's pieces, run for real: a conflict left for a fix run, a local merge, GitHub's answers, auto_merge."""

import asyncio
import subprocess
from pathlib import Path

import jsonschema
import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

import meta_harness
from meta_harness import versioning
from meta_harness import prompts
from meta_harness.events.types import by_key
from meta_harness.run_service import activities, provenance, security_review
from meta_harness import code_hosts
from meta_harness.code_hosts import CANCELED, FAILED, PASSED, STOPPED, CodeHostError
from meta_harness.run_service.provenance import COMMIT, Provenance
from meta_harness.run_service.shared import MergeRequest

from .test_guidance_writer import store  # noqa: F401 - store is a fixture


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(cwd: Path, message: str) -> None:
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-am", message, cwd=cwd)


@pytest.fixture
def diverged(tmp_path: Path) -> Path:
    """A bare repo whose branch mh/t-1 and main both changed line 1 of app.py since they split."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=seed)
    (seed / "app.py").write_text("x = 1\n")
    _git("add", ".", cwd=seed)
    _commit(seed, "seed")
    _git("checkout", "--quiet", "-b", "mh/t-1", cwd=seed)
    (seed / "app.py").write_text("x = 2\n")
    _commit(seed, "the task")
    _git("checkout", "--quiet", "main", cwd=seed)
    (seed / "app.py").write_text("x = 3\n")
    _commit(seed, "main moved on")
    bare = tmp_path / "origin.git"
    _git("clone", "--quiet", "--bare", str(seed), str(bare), cwd=tmp_path)
    _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=bare)
    return bare


async def test_a_conflict_fix_run_gets_the_base_merged_in_with_its_markers(diverged: Path, tmp_path: Path):
    workspace, git_dir = tmp_path / "run" / "workspace", tmp_path / "run" / "git"

    await code_hosts.of().clone(str(diverged), workspace, git_dir, branch="mh/t-1", merge_base="main")

    text = (workspace / "app.py").read_text()
    assert "<<<<<<<" in text and "x = 2" in text and "x = 3" in text
    assert (git_dir / "MERGE_HEAD").is_file(), "the publish's commit completes the merge"


async def test_a_clean_merge_of_the_base_says_where_it_came_from(tmp_path: Path):
    """A conflict fix's merge that needs no resolving is a commit the meta-harness makes, with its trailers."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=seed)
    (seed / "app.py").write_text("x = 1\n")
    (seed / "other.py").write_text("y = 1\n")
    _git("add", ".", cwd=seed)
    _commit(seed, "seed")
    _git("checkout", "--quiet", "-b", "mh/t-1", cwd=seed)
    (seed / "app.py").write_text("x = 2\n")
    _commit(seed, "the task")
    _git("checkout", "--quiet", "main", cwd=seed)
    (seed / "other.py").write_text("y = 2\n")
    _commit(seed, "main moved on elsewhere")
    bare = tmp_path / "origin.git"
    _git("clone", "--quiet", "--bare", str(seed), str(bare), cwd=tmp_path)
    _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=bare)
    workspace, git_dir = tmp_path / "run" / "workspace", tmp_path / "run" / "git"
    signed = Provenance(COMMIT, task="t-1", run="run-task-t-1:run-2", version="1.2.3")
    message = provenance.commit_message("Merge origin/main", signed)

    await code_hosts.of().clone(
        str(bare), workspace, git_dir, branch="mh/t-1", merge_base="main", merge_message=message
    )

    assert not (git_dir / "MERGE_HEAD").is_file(), "the base merged in cleanly"
    logged = _git(f"--git-dir={git_dir}", "log", "-1", "--format=%B", cwd=tmp_path)
    assert logged.startswith("Merge origin/main")
    assert provenance.parse_trailers(logged) == {"version": "1.2.3", "task": "t-1", "run": "run-task-t-1:run-2"}


async def test_a_local_merge_fast_forwards_the_base_or_reports_a_conflict(diverged: Path):
    branch_head = _git("rev-parse", "mh/t-1", cwd=diverged)
    state, _, _, detail = await code_hosts.github.merge_local(str(diverged), "main", branch_head)
    assert state == "conflict" and "moved on" in detail

    main_head = _git("rev-parse", "main", cwd=diverged)
    _git("update-ref", "refs/heads/mh/t-2", main_head, cwd=diverged)
    state, sha, _, _ = await code_hosts.github.merge_local(str(diverged), "main", main_head)
    assert state == "merged" and sha == main_head


def _github(monkeypatch, merge_status: int | None, pull: dict):
    calls = []

    async def github(repo, permissions, method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if method == "PUT":
            if merge_status is None:
                return {"sha": "m1", "merged": True}
            raise CodeHostError(f"GitHub answered {merge_status}", retryable=False, status=merge_status)
        return pull

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    return calls


async def test_a_merge_names_the_reviewed_commit_and_squashes(monkeypatch):
    calls = _github(monkeypatch, None, {})

    state, sha, head, _ = await code_hosts.of().merge_pull_request("o/r", 7, "abc")

    assert (state, sha, head) == ("merged", "m1", "abc")
    assert calls[0] == ("PUT", "/repos/o/r/pulls/7/merge", {"sha": "abc", "merge_method": "squash"})


async def test_a_merge_says_what_kind_of_change_it_is_in_the_merge_commit(monkeypatch):
    calls = _github(monkeypatch, None, {})

    await code_hosts.of().merge_pull_request("o/r", 7, "abc", kind="feature")

    assert calls[0][2] == {"sha": "abc", "merge_method": "squash", "commit_message": "Version: feature"}


async def test_a_merge_commit_carries_its_provenance_as_trailers_after_its_version_line(monkeypatch):
    calls = _github(monkeypatch, None, {})
    signed = Provenance(COMMIT, task="t-1", version="1.2.3")

    await code_hosts.of().merge_pull_request("o/r", 7, "abc", kind="fix", provenance=signed)

    message = calls[0][2]["commit_message"]
    assert message == "Version: fix\nMeta-Harness-Version: 1.2.3\nMeta-Harness-Task: t-1"
    assert versioning.kind_of("Some task (#7)", message) == "fix", "the version line still counts"


@pytest.mark.parametrize(
    ("status", "pull", "expected"),
    [
        (409, {"head": {"sha": "new"}, "mergeable_state": "clean"}, ("head_changed", "new")),
        (405, {"head": {"sha": "abc"}, "mergeable_state": "dirty", "mergeable": False}, ("conflict", "abc")),
        (405, {"head": {"sha": "abc"}, "mergeable_state": "blocked", "mergeable": True}, ("blocked", "abc")),
    ],
)
async def test_githubs_refusals_become_the_loops_next_step(monkeypatch, status, pull, expected):
    _github(monkeypatch, status, pull)

    state, _, head, _ = await code_hosts.of().merge_pull_request("o/r", 7, "abc")

    assert (state, head) == expected


async def test_any_other_merge_error_is_raised(monkeypatch):
    _github(monkeypatch, 500, {})
    with pytest.raises(CodeHostError):
        await code_hosts.of().merge_pull_request("o/r", 7, "abc")


@pytest.mark.db
async def test_a_merge_records_the_merged_event(store, monkeypatch):  # noqa: F811
    _github(monkeypatch, None, {})
    emitted = []
    ids = []
    monkeypatch.setattr(
        activities.events,
        "emit",
        lambda kind, payload, **f: (emitted.append((kind, payload)), ids.append((f["event_id"], f["schema_version"]))),
    )
    request = MergeRequest(
        task_id="t-1",
        repo="o/r",
        pr_url="https://github.com/o/r/pull/7",
        branch="mh/t-1",
        base="main",
        head_sha="abc",
    )

    result = await ActivityEnvironment().run(activities.merge_pr, request)

    assert result.state == "merged" and result.merge_sha == "m1"
    [(kind, payload)] = emitted
    jsonschema.validate(payload, by_key()[(kind, 2)].json_schema)
    assert kind == "pull_request_merged"
    assert {k: payload[k] for k in ("pr_url", "repo", "head_sha", "merge_sha")} == {
        "pr_url": "https://github.com/o/r/pull/7",
        "repo": "o/r",
        "head_sha": "abc",
        "merge_sha": "m1",
    }
    assert payload["provenance"] == {"kind": "commit", "version": meta_harness.__version__, "task": "t-1"}
    # One event per pull request, with the id the goal sweep makes for the same merge: a task reopened after its
    # pull request merged merges a second one, whose event the first one's must not take the place of.
    assert ids == [(activities.events.stable_id("t-1", "pull_request_merged", "https://github.com/o/r/pull/7"), 2)]


@pytest.mark.db
async def test_a_merge_the_code_host_refuses_records_no_merged_event(store, monkeypatch):  # noqa: F811
    async def merge_pull_request(repo, number, head_sha, base, kind="", provenance=None):
        return "blocked", "", head_sha, "405: At least 1 approving review is required"

    async def pull_request_files(repo, number):
        return [{"path": "src/app.py", "previous_path": None}]

    async def none(repo, ref):
        return []

    emitted = []
    monkeypatch.setattr(activities.events, "emit", lambda kind, payload, **fields: emitted.append(kind))
    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", staticmethod(merge_pull_request))
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(none))
    monkeypatch.setattr(code_hosts.GitHub, "required_checks", staticmethod(none))
    request = MergeRequest(
        task_id="t-1", repo="o/r", pr_url="https://github.com/o/r/pull/7", branch="mh/t-1", base="main", head_sha="abc"
    )

    result = await ActivityEnvironment().run(activities.merge_pr, request)

    assert (result.state, result.merge_sha) == ("blocked", "")
    assert "pull_request_merged" not in emitted, "the pull request is still open"


async def test_auto_merge_is_read_from_the_goal_as_the_planner_has_it(monkeypatch):
    from meta_harness.planner import client

    class Goals:
        def __init__(self, api_key=None, **kwargs):
            assert api_key == "svc"

        def get(self, goal_id):
            return {"id": goal_id, "auto_merge": goal_id == "g-on"}

    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    monkeypatch.setattr(client, "GoalsClient", Goals)

    assert await ActivityEnvironment().run(activities.goal_auto_merge, "g-on") is True
    assert await ActivityEnvironment().run(activities.goal_auto_merge, "g-off") is False


async def test_a_system_health_fix_merges_by_itself_at_any_hour_as_any_goals_does(monkeypatch):
    """A System health fix waited for off hours to merge, and met a merge conflict there. It merges as soon as it
    is ready now, and goal_merge_opens, kept for running workflows, names no later time."""
    from meta_harness.planner import client

    class Goals:
        def __init__(self, api_key=None, **kwargs):
            pass

        def get(self, goal_id):
            return {"id": goal_id, "auto_merge": goal_id != "g-asks", "audience": "sysadmin"}

    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    monkeypatch.setattr(client, "GoalsClient", Goals)
    assert await ActivityEnvironment().run(activities.goal_auto_merge, "g-fix") is True
    assert await ActivityEnvironment().run(activities.goal_auto_merge, "g-asks") is False
    assert await ActivityEnvironment().run(activities.goal_merge_opens, "g-fix") == ""
    assert await ActivityEnvironment().run(activities.goal_merge_opens, "g-asks") == ""


def _behind(monkeypatch, behind_by: int, update_status: int | None, heads: list[str], merged: dict | None = None):
    """A code host whose base is behind_by commits ahead of the branch; GETs of the pull request return heads
    in turn, and a merge of the base into the branch returns merged."""
    calls = []

    async def github(repo, permissions, method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if "/compare/" in path:
            return {"behind_by": behind_by}
        if path.endswith("/merges"):
            if update_status:
                raise CodeHostError("GitHub answered 409: merge conflict", retryable=False, status=update_status)
            return {"sha": "with-base"} if merged is None else merged
        if method == "PUT":
            return {"sha": "m1", "merged": True}
        return {"head": {"sha": heads.pop(0) if len(heads) > 1 else heads[0], "ref": "mh/t-1"}}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    return calls


async def test_a_branch_that_holds_the_base_merges_at_once(monkeypatch):
    calls = _behind(monkeypatch, 0, None, ["abc"])
    state, sha, head, _ = await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main")
    assert (state, sha, head) == ("merged", "m1", "abc")
    assert calls[0] == ("GET", "/repos/o/r/compare/main...abc", None)


async def test_a_branch_behind_its_base_gets_the_base_and_goes_back_to_checks_and_review(monkeypatch):
    calls = _behind(monkeypatch, 2, None, ["abc"])
    state, sha, head, detail = await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main")
    assert (state, sha, head) == ("head_changed", "", "with-base")
    assert "merged the latest main into the branch: 2 new commits" in detail
    merge_in = {"base": "mh/t-1", "head": "main", "commit_message": "Merge main into mh/t-1"}
    assert ("POST", "/repos/o/r/merges", merge_in) in calls
    assert not any(path.endswith("/merge") for _, path, _ in calls), "it does not merge before the new head is checked"


async def test_the_commit_that_brings_the_base_in_carries_its_provenance_as_trailers(monkeypatch):
    calls = _behind(monkeypatch, 2, None, ["abc"])
    signed = Provenance(COMMIT, task="t-1", version="1.2.3")

    await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main", kind="fix", provenance=signed)

    [message] = [body["commit_message"] for _, path, body in calls if path.endswith("/merges")]
    assert message == "Merge main into mh/t-1\n\nMeta-Harness-Version: 1.2.3\nMeta-Harness-Task: t-1"
    assert not any(path.endswith("/update-branch") for _, path, _ in calls), "update-branch writes its own message"


async def test_a_head_that_moved_before_the_base_is_brought_in_is_a_new_head_and_nothing_is_merged(monkeypatch):
    calls = _behind(monkeypatch, 2, None, ["newer"])
    state, _, head, _ = await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main")
    assert (state, head) == ("head_changed", "newer")
    assert not any(method != "GET" for method, _, _ in calls)


async def test_a_base_already_in_the_branch_when_merged_in_goes_on_to_the_merge(monkeypatch):
    _behind(monkeypatch, 1, None, ["abc"], merged={})
    state, sha, head, _ = await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main")
    assert (state, sha, head) == ("merged", "m1", "abc")


async def test_a_base_that_does_not_merge_in_cleanly_is_a_conflict_for_a_fix_run(monkeypatch):
    _behind(monkeypatch, 1, 409, ["abc"])
    state, _, head, _ = await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main")
    assert (state, head) == ("conflict", "abc")


async def test_one_merge_at_a_time_per_repo():
    order = []

    async def merge(name: str, repo: str, hold: float) -> None:
        async with activities.merge_lock(repo):
            order.append(f"{name} in")
            await asyncio.sleep(hold)
            order.append(f"{name} out")

    first = asyncio.create_task(merge("a", "o/r", 1.5))
    while "a in" not in order:
        await asyncio.sleep(0.01)
    await asyncio.gather(first, merge("b", "o/r", 0), merge("c", "o/other", 0))
    assert order.index("a out") < order.index("b in"), order
    assert order.index("c in") < order.index("a out"), "another repo's merge does not wait"


async def test_a_check_a_later_merge_canceled_is_judged_by_the_same_check_on_the_newer_base(monkeypatch):
    from meta_harness.code_hosts import CheckRun
    from meta_harness.run_service.shared import MergeChecksRequest

    runs = {
        "m1": [CheckRun("tests", "completed", PASSED, ""), CheckRun("deploy", "completed", STOPPED, "", stop=CANCELED)],
        "m2": [CheckRun("deploy", "completed", PASSED, "")],
    }

    async def check_runs(repo, sha):
        return runs[sha]

    async def newest_containing(repo, base, sha):
        return "m2"

    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(code_hosts.GitHub, "newest_containing", staticmethod(newest_containing))
    monkeypatch.setattr(activities.events, "emit", lambda *a, **k: None)
    request = MergeChecksRequest(repo="o/r", merge_sha="m1", base="main", task_id="t-1")

    result = await ActivityEnvironment().run(activities.wait_merge_checks, request)
    assert result.state == "passed"

    runs["m2"] = [CheckRun("deploy", "completed", FAILED, "apply failed")]
    result = await ActivityEnvironment().run(activities.wait_merge_checks, request)
    assert result.state == "failed" and [f.name for f in result.failed] == ["deploy"]


@pytest.mark.parametrize("repair_on", [True, False])
@pytest.mark.parametrize("status", ["major_outage", "partial_outage"])
async def test_a_merges_check_that_failed_in_an_actions_outage_is_left_to_the_bases_repair(
    monkeypatch, status, repair_on
):
    """Another merge landed first, so nothing runs the check again on this one, and it fails on both commits. No fix
    run is paid for what the outage may have caused: the base's repair runs the check again once Actions is back. With
    that repair off nobody would, so the failure stays the task's."""
    from meta_harness import outside
    from meta_harness.code_hosts import CheckRun
    from meta_harness.run_service import base_repair
    from meta_harness.run_service.shared import MergeChecksRequest

    page = {"Actions": status}
    looked: list[str] = []

    def failed(ended: str) -> list[CheckRun]:
        return [CheckRun("deploy", "completed", FAILED, "apply failed", 7, completed_at=ended)]

    runs = {"m0": [], "m1": failed("2026-12-30T20:00:00Z"), "m2": failed("2026-12-30T20:05:00Z")}

    async def status_page() -> dict[str, str]:
        return page

    async def check_runs(repo: str, sha: str) -> list[CheckRun]:
        return runs[sha]

    async def newest(repo: str, base: str, sha: str = "") -> str:
        return "m2"

    async def parent_of(repo: str, sha: str) -> str:
        return "m0"

    async def nobody(task_id: str) -> None:
        return None

    async def look(repo: str, base: str, task_id: str, goal_id: str) -> base_repair.Base:
        looked.append(repo)
        return base_repair.Base(base_repair.RUNNING, "m2")

    monkeypatch.setattr(outside, "_status_page", status_page)
    for name, read in (("check_runs", check_runs), ("newest_containing", newest), ("branch_head", newest)):
        monkeypatch.setattr(code_hosts.GitHub, name, staticmethod(read))
    monkeypatch.setattr(code_hosts.GitHub, "parent_of", staticmethod(parent_of))
    monkeypatch.setattr(base_repair, "watch", lambda *args: None)
    monkeypatch.setattr(base_repair, "merged_by", lambda repo, sha: "")
    monkeypatch.setattr(activities, "look_at_base", look)
    monkeypatch.setattr(activities, "merge_wait_minutes", lambda: 60 if repair_on else 0)
    monkeypatch.setattr(activities, "_who_pays", nobody)
    monkeypatch.setattr(activities, "_live", lambda repo, result, skipped=(): {})
    monkeypatch.setattr(activities.events, "emit", lambda *args, **kwargs: None)
    request = MergeChecksRequest(repo="o/r", merge_sha="m1", base="main", task_id="t-1")

    async def ends() -> tuple[str, str, list[str], list[str]]:
        found = await ActivityEnvironment().run(activities.wait_merge_checks, request)
        return found.state, found.cause, [f.name for f in found.failed], [s.name for s in found.stopped]

    if not repair_on:
        assert await ends() == ("failed", "", ["deploy"], []) and looked == []
        return
    held = ("passed", "checks_stopped_outside", [], ["deploy"])
    assert await ends() == held and looked == ["o/r"], "and its repair is started"

    # Actions is back and the check has not run again yet, so what it said is still the outage's.
    page.clear()
    assert await ends() == held

    # It ran again and failed: now it is the work's.
    runs["m2"] = failed("2999-01-01T00:00:00Z")
    assert await ends() == ("failed", "", ["deploy"], [])


async def test_a_wait_for_a_merges_checks_ends_there_once_its_worker_stops(monkeypatch):
    """A deploy stops the worker while a merge's checks run. The wait does not hold the worker until they end: it
    sends how long it has waited and ends, for its next attempt."""
    from meta_harness.code_hosts import CheckRun
    from meta_harness.run_service.shared import MergeChecksRequest

    env = ActivityEnvironment()
    waited: list[int] = []
    env.on_heartbeat = waited.append
    reads: list[str] = []

    async def check_runs(repo: str, sha: str) -> list[CheckRun]:
        reads.append(sha)
        env.worker_shutdown()
        return [CheckRun("deploy", *(("in_progress", None) if len(reads) == 1 else ("completed", PASSED)), "")]

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(activities.asyncio, "sleep", no_wait)

    with pytest.raises(ApplicationError) as stopped:
        await env.run(activities.wait_merge_checks, MergeChecksRequest(repo="o/r", merge_sha="m1", base="main"))

    assert stopped.value.type == "WorkerShutdown" and not stopped.value.non_retryable
    assert (reads, waited) == (["m1"], [0]), "it reads the checks no more on the worker that stops"


def _compares(monkeypatch, diffs: dict[str, list[dict] | None]):
    """GitHub's compare of the base and each head: the files the pull request changes there."""

    async def github(repo, permissions, method, path, **kwargs):
        head = path.rsplit("...", 1)[-1]
        return {} if diffs[head] is None else {"files": diffs[head]}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))


APP = {"filename": "app.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"}


async def test_a_head_that_only_gained_the_base_has_the_same_diff(monkeypatch):
    _compares(monkeypatch, {"old": [APP], "new": [dict(APP)]})
    assert await code_hosts.of().same_diff("o/r", "main", "old", "new")


async def test_a_change_the_base_only_moved_down_its_file_is_the_same_diff(monkeypatch):
    """PR #1018 was reviewed three times: main changed other lines in its files, which only moved its hunks."""
    moved = {**APP, "patch": "@@ -30,2 +31,2 @@ def run():\n-a\n+b\n c"}
    _compares(monkeypatch, {"old": [{**APP, "patch": "@@ -3,2 +3,2 @@ def run():\n-a\n+b\n c"}], "new": [moved]})
    assert await code_hosts.of().same_diff("o/r", "main", "old", "new")
    assert await code_hosts.of().moved_files("o/r", "main", "old", "new") == []


async def test_a_base_that_changed_lines_beside_the_change_names_its_file(monkeypatch):
    other = {"filename": "said.py", "status": "modified", "patch": "@@ -1 +1 @@\n-x\n+y"}
    near = {**other, "patch": "@@ -1,2 +1,2 @@\n-x\n+y\n changed by main"}
    _compares(monkeypatch, {"old": [APP, other], "new": [APP, near]})
    assert await code_hosts.of().moved_files("o/r", "main", "old", "new") == ["said.py"]
    assert not await code_hosts.of().same_diff("o/r", "main", "old", "new")


@pytest.mark.parametrize(
    "new",
    [
        [{**APP, "patch": "@@ -1 +1 @@\n-a\n+c"}],  # a commit changed the pull request's own lines
        [APP, {"filename": "new.py", "status": "added", "patch": "@@ -0,0 +1 @@\n+x"}],  # or added a file
    ],
)
async def test_a_head_whose_own_change_differs_is_not_the_same_diff(monkeypatch, new):
    _compares(monkeypatch, {"old": [APP], "new": new})
    assert not await code_hosts.of().same_diff("o/r", "main", "old", "new")


@pytest.mark.parametrize(
    "old",
    [None, [{"filename": "logo.png", "status": "modified"}], [APP] * code_hosts.github.COMPARE_FILES],
)
async def test_a_diff_that_cannot_be_read_whole_is_never_called_the_same(monkeypatch, old):
    _compares(monkeypatch, {"old": old, "new": old})
    assert not await code_hosts.of().same_diff("o/r", "main", "old", "new")


LOGO = {"filename": "logo.png", "status": "modified", "sha": "b1"}
MOVED = {"filename": "docs/new.md", "status": "renamed", "previous_filename": "docs/old.md", "sha": "c1"}


async def test_a_file_with_no_patch_is_the_same_while_its_content_and_its_path_are(monkeypatch):
    """GitHub gives no patch for a picture, a large file or a pure rename, and one such file said nothing of the rest."""
    _compares(monkeypatch, {"old": [APP, LOGO, MOVED], "new": [dict(APP), dict(LOGO), dict(MOVED)]})
    assert await code_hosts.of().moved_files("o/r", "main", "old", "new") == []


@pytest.mark.parametrize(
    "new",
    [
        [APP, {**LOGO, "sha": "b2"}, MOVED],  # another picture
        [APP, {**LOGO, "status": "removed"}, MOVED],
        [APP, LOGO, {**MOVED, "previous_filename": "docs/other.md"}],  # moved from elsewhere
        [APP, LOGO, {**MOVED, "sha": "c2"}],  # moved, and its content is another
        [APP, LOGO],  # not moved any more
        [APP, {**LOGO, "patch": "@@ -1 +1 @@\n-a\n+b"}, MOVED],
    ],
)
async def test_a_file_with_no_patch_that_changed_leaves_the_change_unread(monkeypatch, new):
    _compares(monkeypatch, {"old": [APP, LOGO, MOVED], "new": new})
    assert await code_hosts.of().moved_files("o/r", "main", "old", "new") is None
    assert not await code_hosts.of().same_diff("o/r", "main", "old", "new")


async def test_merge_pr_holds_a_change_to_ci_or_deploy_files_for_an_operator(monkeypatch):
    """A workflow runs with the repo's secrets and a deploy applies as the project's owner, so a pull request
    that changes one does not merge on a model's review alone; an operator's own merge goes through."""
    merges = []

    async def merge_pull_request(repo, number, head_sha, base, kind="", provenance=None):
        merges.append(number)
        return "merged", "m1", head_sha, ""

    async def pull_request_files(repo, number):
        return [
            {"path": "src/app.py", "previous_path": None},
            {"path": "docs/moved.sh", "previous_path": "deploy/vm/boot.sh"},
            {"path": ".github/workflows/deploy.yml", "previous_path": None},
        ]

    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", staticmethod(merge_pull_request))
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    monkeypatch.setattr(activities.events, "emit", lambda *a, **k: None)
    request = MergeRequest(
        task_id="t-1", repo="o/r", pr_url="https://github.com/o/r/pull/7", branch="mh/t-1", base="main", head_sha="abc"
    )

    held = await ActivityEnvironment().run(activities.merge_pr, request)

    assert held.state == "blocked" and merges == [] and held.held == "operator"
    assert held.detail.startswith("held for an operator: it changes .github/workflows/deploy.yml, deploy/vm/boot.sh")
    assert "use Merge on the task's page" in held.detail

    # The supervisor's merge of an auto-merge goal's task is asked for, and is still not an operator's.
    request.asked_for = True
    assert (await ActivityEnvironment().run(activities.merge_pr, request)).state == "blocked" and merges == []

    request.by_operator = True
    assert (await ActivityEnvironment().run(activities.merge_pr, request)).state == "merged" and merges == [7]


async def test_a_change_to_the_file_the_deploy_runs_to_name_the_version_is_held_too():
    held = [
        p
        for p in ("src/meta_harness/versioning.py", "src/meta_harness/display.py")
        if p.startswith(activities.OPERATOR_MERGE_PATHS)
    ]
    assert held == ["src/meta_harness/versioning.py"]


def test_the_files_that_define_the_controls_are_held_with_the_controls():
    """A change that loosens the gate, the push gate, the review, the sandbox, the image, the egress list or the
    config production runs with would otherwise merge on a code review alone, through the gap it opens."""
    assert set(activities.HELD_PATHS) == {
        ".github/",
        "deploy/",
        "src/meta_harness/versioning.py",
        "src/meta_harness/run_service/activities.py",
        "src/meta_harness/code_hosts/",
        "src/meta_harness/run_service/security_review.py",
        "src/meta_harness/run_service/repo_holder.py",
        "src/meta_harness/run_service/merge_as.py",
        "src/meta_harness/run_service/merge_credit.py",
        "src/meta_harness/planner/former_devs.py",
        "src/meta_harness/logins.py",
        "src/meta_harness/prompts.py",
        "src/meta_harness/tasks/workflow_changes.py",
        "src/meta_harness/tasks/approvals.py",
        "src/meta_harness/tasks/approval_api.py",
        "src/meta_harness/tasks/pushes.py",
        "src/meta_harness/run_service/change_gate.py",
        "src/meta_harness/run_service/change_facts.py",
        "src/meta_harness/run_service/sandbox.py",
        "src/meta_harness/run_service/workflows.py",
        "src/meta_harness/tasks/service.py",
        "src/meta_harness/owners.py",
        "src/meta_harness/auth.py",
        "src/meta_harness/access_levels.py",
        "src/meta_harness/acting.py",
        "src/meta_harness/planner/muxxy_devs.py",
        "src/meta_harness/planner/change_authors.py",
        "src/meta_harness/planner/trust.py",
        "src/meta_harness/planner/trust_api.py",
        "src/meta_harness/planner/users.py",
        "src/meta_harness/supervisor/rules.py",
        "src/meta_harness/supervisor/remedies/raise_limit.py",
        "src/meta_harness/planner/store.py",
        "images/",
        "samples/temporal-run-task/Makefile",
        "samples/temporal-run-task/egress-proxy/",
        "samples/temporal-run-task/stack.sh",
        "config/",
        "src/meta_harness/config/kinds.py",
        "src/meta_harness/config/trust.py",
    }
    assert all(activities.HELD_PATHS.values()), "each held path names the control it holds"
    root = Path(meta_harness.__file__).parents[2]
    for path in activities.HELD_PATHS:
        if path.endswith("/"):
            assert (root / path).is_dir(), path
        elif not path.endswith("-"):
            assert (root / path).is_file(), path
    assert prompts.FOLDER.is_relative_to(root / "config"), "the security review's prompt is held with config/"
    assert prompts.exists(security_review.TEMPLATE)


async def test_a_pull_request_github_may_not_list_whole_is_held(monkeypatch):
    """GitHub lists 3000 of a pull request's files at most, so a held file past that would go unseen."""

    async def pull_request_files(repo, number):
        return [{"path": f"src/f{i}.py", "previous_path": None} for i in range(security_review.MAX_FILES)]

    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    assert await activities.operator_merge_paths("o/r", 7) == [activities.UNLISTED]

    async def fewer(repo, number):
        return (await pull_request_files(repo, number))[:-1]

    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(fewer))
    assert await activities.operator_merge_paths("o/r", 7) == []


async def test_merge_pr_says_when_the_base_came_in_without_changing_the_diff(monkeypatch):
    async def merge_pull_request(repo, number, head_sha, base, kind="", provenance=None):
        return "head_changed", "", "new", "merged the latest main into the branch: 2 new commits"

    moved: list[str] = []

    async def moved_files(repo, base, before, after):
        assert (base, before, after) == ("main", "abc", "new")
        return moved

    async def pull_request_files(repo, number):
        return [{"path": "src/app.py", "previous_path": None}]

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(activities.events, "emit", lambda kind, payload, **fields: emitted.append((kind, payload)))
    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", staticmethod(merge_pull_request))
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    monkeypatch.setattr(code_hosts.GitHub, "moved_files", staticmethod(moved_files))
    request = MergeRequest(
        task_id="t-1", repo="o/r", pr_url="https://github.com/o/r/pull/7", branch="mh/t-1", base="main", head_sha="abc"
    )

    result = await ActivityEnvironment().run(activities.merge_pr, request)

    assert result.state == "head_changed" and result.head_sha == "new" and result.same_diff
    ((kind, payload),) = [e for e in emitted if e[0] == "base_brought_in"]
    assert payload["review_stands"] is True and payload["moved"] == []
    assert payload["said"]["text"].startswith(
        "Muxxy merged the latest main into pull request #7, and the pull request's own changes are the same as at its "
        "last review."
    )

    # The base changed lines beside the change in a file: the review runs again, and the step names the file.
    moved.append("src/app.py")
    emitted.clear()
    result = await ActivityEnvironment().run(activities.merge_pr, request)
    assert not result.same_diff and result.moved == ["src/app.py"]
    ((kind, payload),) = [e for e in emitted if e[0] == "base_brought_in"]
    assert payload["review_stands"] is False
    assert "main had changed lines next to the pull request's own changes in src/app.py" in payload["said"]["text"]


async def _judged(monkeypatch, merge: list, newer: list | None):
    """The merge commit m1's checks as _merge_runs judges them, with the base's newest commit m2 (None: no newer)."""
    from meta_harness.run_service.shared import MergeChecksRequest

    async def check_runs(repo, sha):
        return merge if sha == "m1" else newer

    async def newest_containing(repo, base, sha):
        return "m1" if newer is None else "m2"

    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(code_hosts.GitHub, "newest_containing", staticmethod(newest_containing))
    request = MergeChecksRequest(repo="o/r", merge_sha="m1", base="main", task_id="t-1")
    return [(r.name, r.status, r.ended) for r in await activities._merge_runs(request)]


async def test_a_failed_merge_check_is_judged_by_the_same_check_on_a_newer_commit(monkeypatch):
    from meta_harness.code_hosts import CheckRun

    failed = [CheckRun("tests", "completed", PASSED, ""), CheckRun("deploy", "completed", FAILED, "")]
    # No newer commit: the failure stands.
    assert await _judged(monkeypatch, failed, None) == [
        ("tests", "completed", PASSED),
        ("deploy", "completed", FAILED),
    ]
    # The newer commit's deploy passed: so did this merge's.
    newer = [CheckRun("deploy", "completed", PASSED, "")]
    assert ("deploy", "completed", PASSED) in await _judged(monkeypatch, failed, newer)
    # It failed there too: it failed.
    newer = [CheckRun("deploy", "completed", FAILED, "apply failed")]
    assert ("deploy", "completed", FAILED) in await _judged(monkeypatch, failed, newer)
    # The newer commit's checks are still starting: wait for its deploy.
    assert ("deploy", "queued", None) in await _judged(monkeypatch, failed, [])
    assert ("deploy", "queued", None) in await _judged(
        monkeypatch, failed, [CheckRun("tests", "in_progress", None, "")]
    )
    # They finished and never ran a deploy: the failure stands.
    assert ("deploy", "completed", FAILED) in await _judged(
        monkeypatch, failed, [CheckRun("tests", "completed", PASSED, "")]
    )


async def test_the_wait_and_what_a_person_is_shown_hold_the_same_merge_checks_for_the_newer_commit(monkeypatch):
    """A merge commit's check that did not pass waits for the newer commit's run when that commit holds it. The task's
    wait (_merge_runs) and the Checks tab (planner/merge_checks.py) ask one rule, failures.newer_holds, for every
    ending the code host gives."""
    from meta_harness import check_endings
    from meta_harness.code_hosts import CheckRun
    from meta_harness.planner import merge_checks

    stops = [
        value
        for name, value in vars(check_endings).items()
        if name.isupper() and isinstance(value, str) and value not in (PASSED, FAILED, STOPPED)
    ]
    assert stops, "the code host's stops are read from check_endings"
    newer = [CheckRun("tests", "completed", PASSED, "")]

    async def check_details(repo, sha):
        return [{"name": "tests", "status": "completed", "conclusion": "success", "ended": PASSED}]

    for ended, stop in [(FAILED, ""), *((STOPPED, stop) for stop in [*stops, ""])]:
        run = CheckRun("deploy", "completed", ended, "", stop=stop)
        [waits] = [
            status == "queued" for name, status, _ in await _judged(monkeypatch, [run], newer) if name == "deploy"
        ]
        monkeypatch.setattr(code_hosts.GitHub, "check_details", staticmethod(check_details))
        shown = {"name": "deploy", "status": "completed", "conclusion": "failure", "ended": ended, "stop": stop}
        [judged] = await merge_checks.judged("o/r", "m1", [shown])
        assert waits == (judged["status"] == "queued") == (ended != FAILED), (ended, stop)


async def test_the_bases_health_is_its_newest_commits_checks(monkeypatch):
    from meta_harness.code_hosts import CheckRun
    from meta_harness.run_service.shared import BaseHealthRequest

    runs: list = []

    async def branch_head(repo, branch):
        return "abc123"

    async def check_runs(repo, sha):
        return runs

    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(branch_head))
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))

    async def health():
        result = await ActivityEnvironment().run(activities.base_health, BaseHealthRequest(repo="o/r", base="main"))
        return result.state, result.sha, result.checks

    assert await health() == ("healthy", "abc123", []), "a base that runs no checks is healthy"
    runs[:] = [CheckRun("tests", "completed", PASSED, ""), CheckRun("deploy", "in_progress", None, "")]
    assert await health() == ("running", "abc123", ["deploy"])
    runs[:] = [CheckRun("tests", "completed", FAILED, "x"), CheckRun("deploy", "in_progress", None, "")]
    assert await health() == ("failed", "abc123", ["tests"]), "a failure counts before the rest finish"
    # A deploy a later merge replaced is canceled: no sign the base is broken.
    runs[:] = [CheckRun("tests", "completed", PASSED, ""), CheckRun("deploy", "completed", STOPPED, "", stop=CANCELED)]
    assert (await health())[0] == "healthy"
    local = await ActivityEnvironment().run(
        activities.base_health, BaseHealthRequest(repo="/tmp/origin.git", base="main")
    )
    assert local.state == "healthy"


async def test_a_merge_that_was_refused_because_it_already_merged_says_merged(monkeypatch):
    """The first merge's answer was lost and the call is made again: GitHub refuses a merged pull request with
    405. The task must close as merged, not wait as blocked with its work already on the base."""
    calls = _github(monkeypatch, 405, {"merged": True, "merge_commit_sha": "m9", "head": {"sha": "abc"}})

    assert await code_hosts.of().merge_pull_request("o/r", 7, "abc") == ("merged", "m9", "abc", "")
    assert [c[0] for c in calls] == ["PUT", "GET"]


async def test_a_merged_pull_request_gets_no_base_brought_into_its_branch(monkeypatch):
    calls = []

    async def github(repo, permissions, method, path, **kwargs):
        calls.append((method, path))
        if "/compare/" in path:
            return {"behind_by": 2}
        return {"merged": True, "merge_commit_sha": "m9", "head": {"sha": "abc", "ref": "mh/t-1"}}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))

    assert await code_hosts.of().merge_pull_request("o/r", 7, "abc", "main") == ("merged", "m9", "abc", "")
    assert not any(path.endswith("/merges") for _, path in calls), "nothing is merged into a merged branch"
    assert await code_hosts.of().bring_base_in("o/r", 7, "main", "abc") == ("current", "", "abc", "")


async def test_pending_suites_counts_only_github_actions_suites_that_have_not_completed(monkeypatch, pending_suites):
    async def github(repo, permissions, method, path, **kwargs):
        if path == "/repos/o/r/actions/runs":
            assert kwargs["params"]["head_sha"] == "abc" and kwargs["params"]["event"] == "dynamic"
            # A Dependabot update's suite, and another dynamic run's, which is not Dependabot's.
            return {
                "workflow_runs": [
                    {"check_suite_id": 91, "event": "dynamic", "path": "dynamic/dependabot/dependabot-updates"},
                    {"check_suite_id": 92, "event": "dynamic", "path": "dynamic/pages/pages-build-deployment"},
                ]
            }
        assert path == "/repos/o/r/commits/abc/check-suites"
        return {
            "check_suites": [
                {"id": 91, "app": {"slug": "github-actions"}, "status": "queued"},
                {"id": 92, "app": {"slug": "github-actions"}, "status": "completed"},
                {"app": {"slug": "github-actions"}, "status": "queued"},
                {"app": {"slug": "github-actions"}, "status": "completed"},
                {"app": {"slug": "github-actions"}, "status": "pending"},
                # An app that gets a suite on every push and may never report.
                {"app": {"slug": "some-app"}, "status": "queued"},
            ]
        }

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))

    assert await pending_suites("o/r", "abc") == 2
