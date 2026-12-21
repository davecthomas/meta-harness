"""Keeping a run's work: a commit in its run folder, never pushed, that the next run goes on from. A run paused with
its goal keeps it, and so does the last run of a task retried after a failure that was not the work's."""

import json
import subprocess

import httpx
from temporalio.testing import ActivityEnvironment

from meta_harness.run_service import pause_activities, sandbox
from meta_harness.tasks.client import TaskClient
from meta_harness import code_hosts, remote

WORKFLOW = "run-task-t-pause"
RUN = f"{WORKFLOW}:run-1"


def _repo(tmp_path, monkeypatch):
    """A run's workspace and separate git directory, as a clone leaves them, with one commit."""
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    ref = WORKFLOW.removeprefix("run-task-")
    workspace, git_dir = sandbox.workspace_for(ref, RUN), sandbox.git_dir_for(ref, RUN)
    workspace.mkdir(parents=True)
    git = ["git", f"--git-dir={git_dir}", f"--work-tree={workspace}"]
    subprocess.run(["git", "init", "--quiet", f"--separate-git-dir={git_dir}", str(workspace)], check=True)
    (workspace / "a.txt").write_text("first\n")
    subprocess.run([*git, "add", "a.txt"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "base"], check=True)
    (git_dir / code_hosts.CLONE_DONE).write_text("")
    return workspace, git


async def _keep() -> bool:
    env = ActivityEnvironment()
    env.info = env.info.__class__(**{**env.info.__dict__, "workflow_id": WORKFLOW})
    return await env.run(pause_activities.keep_paused_work, RUN)


async def test_a_paused_runs_changes_are_committed_and_not_pushed(tmp_path, monkeypatch):
    workspace, git = _repo(tmp_path, monkeypatch)
    (workspace / "a.txt").write_text("first\nsecond\n")
    (workspace / "new.txt").write_text("new\n")

    assert await _keep() is True

    log = subprocess.run([*git, "log", "--format=%an %s"], capture_output=True, text=True, check=True).stdout
    assert log.splitlines()[0] == f"meta-harness {pause_activities.KEPT_MESSAGE}"
    assert subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True).stdout == ""


async def test_a_paused_run_that_changed_nothing_keeps_nothing(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch)
    assert await _keep() is False


async def test_a_run_with_no_clone_keeps_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    assert await _keep() is False


async def test_a_run_whose_clone_never_finished_keeps_nothing(tmp_path, monkeypatch):
    # Its workspace may lack the repository's files: kept, the next run would go on from deleting them.
    workspace, git = _repo(tmp_path, monkeypatch)
    (sandbox.git_dir_for(WORKFLOW.removeprefix("run-task-"), RUN) / code_hosts.CLONE_DONE).unlink()
    (workspace / "a.txt").unlink()

    assert await _keep() is False
    assert subprocess.run([*git, "log", "--format=%s"], capture_output=True, text=True).stdout == "base\n"


async def test_a_run_kept_already_is_still_kept(tmp_path, monkeypatch):
    # A retry of the activity, or a task retried again before its next run started, finds the work it kept.
    workspace, git = _repo(tmp_path, monkeypatch)
    (workspace / "a.txt").write_text("first\nsecond\n")

    assert await _keep() is True
    assert await _keep() is True

    log = subprocess.run([*git, "log", "--format=%s"], capture_output=True, text=True, check=True).stdout
    assert log.splitlines() == [pause_activities.KEPT_MESSAGE, "base"], "kept once"


def test_the_task_client_sends_a_goals_pause_as_a_message():
    sent: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append({"path": request.url.path, **json.loads(request.content)})
        return httpx.Response(202, json={"id": 1})

    tasks = TaskClient(base_url="http://tasks.test", api_key="k")
    tasks.http = remote.SyncRemote(
        "tasks", httpx.Client(base_url="http://tasks.test", transport=httpx.MockTransport(answer))
    )
    assert tasks.message("t-1", "pause") == {"id": 1}
    assert sent == [{"path": "/v1/tasks/t-1/messages", "text": "", "when": "pause"}]


def test_the_worker_runs_the_activity_that_keeps_a_paused_runs_work():
    from pathlib import Path

    from meta_harness.run_service import worker

    source = Path(worker.__file__).read_text(encoding="utf-8")
    assert worker.keep_paused_work is pause_activities.keep_paused_work
    assert pause_activities.keep_paused_work in worker.ACTIVITIES and "activities=list(ACTIVITIES)" in source


async def test_a_commit_that_fails_says_why(tmp_path, monkeypatch):
    from temporalio.exceptions import ApplicationError

    from meta_harness import code_hosts

    workspace, _ = _repo(tmp_path, monkeypatch)
    (workspace / "a.txt").write_text("changed\n")
    real = code_hosts.github.run_git

    async def refuse(git_dir, workspace, *args, **kwargs):
        if "commit" in args:
            raise code_hosts.CodeHostError("disk full", retryable=False)
        return await real(git_dir, workspace, *args, **kwargs)

    monkeypatch.setattr(code_hosts.github, "run_git", refuse)
    try:
        await _keep()
    except ApplicationError as err:
        assert "disk full" in str(err) and err.non_retryable
    else:
        raise AssertionError("a failed commit must not pass for kept work")
