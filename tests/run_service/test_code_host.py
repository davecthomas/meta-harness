"""The code host keeps the clone's git directory out of the per-run sandbox's reach.

The workspace is mounted into the sandbox read-write, so pi can write
anything under it, including a `.git` file that points at a git directory of
its own with a hook in it. The host's commit and push must never run what pi
wrote. These tests plant exactly that and publish.
"""

import asyncio
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

from meta_harness import code_hosts


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A bare repo with one commit on main, standing in for the code host."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=seed)
    (seed / "hello.txt").write_text("hello\n")
    _git("add", "hello.txt", cwd=seed)
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "seed", cwd=seed)
    bare = tmp_path / "origin.git"
    _git("clone", "--quiet", "--bare", str(seed), str(bare), cwd=tmp_path)
    _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=bare)
    return bare


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    return tmp_path / "runs" / "task" / "run-1"


async def test_clone_keeps_the_git_directory_outside_the_workspace(origin: Path, run_dir: Path):
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    branch = await code_hosts.of().clone(str(origin), workspace, git_dir)

    assert branch == "main"
    assert (workspace / "hello.txt").read_text() == "hello\n"
    assert (workspace / ".git").is_file(), "the workspace holds only a pointer file, not the git directory"
    assert git_dir.is_dir() and (git_dir / "HEAD").is_file()
    assert git_dir not in workspace.parents and workspace not in git_dir.parents


async def test_a_clone_an_earlier_attempt_never_finished_is_made_again(origin: Path, run_dir: Path):
    """A worker restart can stop a clone between its steps. What it leaves has files missing, or is still on
    the default branch when the run is a review of a pull request's: a later attempt must not work in it."""
    _git("branch", "mh/t-1", cwd=origin)
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    # As the attempt left it: cloned, on main, a file not yet written, and no mark that it finished.
    (git_dir / code_hosts.github.CLONE_DONE).unlink()
    (workspace / "hello.txt").unlink()
    (workspace / "half-written.tmp").write_text("x")

    branch = await code_hosts.of().clone(str(origin), workspace, git_dir, branch="mh/t-1")

    assert branch == "mh/t-1", "the pull request's branch, not the default one the unfinished clone was on"
    assert (workspace / "hello.txt").read_text() == "hello\n" and not (workspace / "half-written.tmp").exists()
    assert (git_dir / code_hosts.github.CLONE_DONE).is_file()


async def test_a_local_repo_the_deployment_does_not_list_is_never_cloned_or_pushed_to(
    origin: Path, run_dir: Path, tmp_path: Path, monkeypatch
):
    """A push runs the destination repo's hooks on the host, so a path nobody vouched for is refused: at the
    check, at the clone, and at the push of a run that cloned while the path was still listed."""
    marker = tmp_path / "hook-ran"
    hook = origin / "hooks" / "pre-receive"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    (workspace / "hello.txt").write_text("changed\n")
    monkeypatch.setenv("MH_LOCAL_REPO_ROOTS", str(tmp_path / "somewhere-else"))

    with pytest.raises(code_hosts.CodeHostError, match="MH_LOCAL_REPO_ROOTS") as refused:
        code_hosts.of().check_repo(str(origin))
    assert not refused.value.retryable
    with pytest.raises(code_hosts.CodeHostError, match="MH_LOCAL_REPO_ROOTS"):
        await code_hosts.of().clone(str(origin), tmp_path / "w2", tmp_path / "g2")
    with pytest.raises(code_hosts.CodeHostError, match="MH_LOCAL_REPO_ROOTS"):
        await code_hosts.of().publish(
            repo=str(origin),
            workspace=workspace,
            git_dir=git_dir,
            branch="mh/task",
            title="t",
            body="b",
            commit_message="m",
            pr_record=run_dir / "pull-request.md",
        )
    assert not marker.exists(), "the push ran the unlisted repo's hook on the host"
    assert not (tmp_path / "w2").exists()


async def test_clone_again_finds_the_earlier_clone(origin: Path, run_dir: Path):
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    (workspace / "hello.txt").write_text("edited by pi\n")

    assert await code_hosts.of().clone(str(origin), workspace, git_dir) == "main"
    assert (workspace / "hello.txt").read_text() == "edited by pi\n", "a retried attempt keeps pi's work"


async def test_publish_never_runs_what_pi_wrote_into_the_workspace(origin: Path, run_dir: Path, tmp_path: Path):
    """pi points the workspace's `.git` file at its own git directory, with a hook that would run on commit."""
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    marker = tmp_path / "pwned"
    evil = workspace / "evil-git"
    shutil.copytree(git_dir, evil)
    hooks = evil / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    _git("config", "core.fsmonitor", f"touch {marker}", cwd=evil)
    (workspace / ".git").write_text("gitdir: evil-git\n")
    (workspace / "hello.txt").write_text("changed\n")
    # Control: a git command that trusts the workspace would now use pi's directory.
    assert Path(_git("rev-parse", "--absolute-git-dir", cwd=workspace)).resolve() == evil.resolve()

    published = await code_hosts.of().publish(
        repo=str(origin),
        workspace=workspace,
        git_dir=git_dir,
        branch="mh/task",
        title="t",
        body="b",
        commit_message="m",
        pr_record=run_dir / "pull-request.md",
    )

    assert not marker.exists(), "the host ran a hook or fsmonitor command pi planted"
    assert published is not None and published.created
    assert "hello.txt" in published.files
    assert _git("show", "mh/task:hello.txt", cwd=origin) == "changed"
    assert _git("rev-parse", "mh/task", cwd=origin) == published.commit
    assert not list((git_dir / "hooks").glob("pre-commit")), "the real git directory took no hook"


async def test_publish_refuses_a_workspace_with_a_repository_inside_it(origin: Path, run_dir: Path, tmp_path: Path):
    """pi makes a repository inside the workspace whose configuration names a command. git reads a nested
    repository's configuration when status or diff looks at it, so the host would run the command."""
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    marker = tmp_path / "pwned"
    sub = workspace / "sub"
    sub.mkdir()
    _git("init", "--quiet", cwd=sub)
    _git(
        "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "--allow-empty", "-m", "x", cwd=sub
    )
    _git("config", "core.fsmonitor", f"touch {marker}", cwd=sub)

    with pytest.raises(code_hosts.CodeHostError, match="git repository inside its workspace, at sub") as refused:
        await code_hosts.of().publish(
            repo=str(origin), workspace=workspace, git_dir=git_dir, branch="mh/task", title="t", body="b",
            commit_message="m", pr_record=run_dir / "pull-request.md",
        )  # fmt: skip
    assert not refused.value.retryable and "Retry the task" in str(refused.value)
    assert not marker.exists(), "the host ran the nested repository's file monitor command"

    # Should a nested repository get past the check, status and diff still do not look inside it.
    await code_hosts.github._run(
        "git", f"--git-dir={git_dir}", f"--work-tree={workspace}", "-c", "core.hooksPath=/dev/null", "add", "--all"
    )  # fmt: skip
    original, code_hosts.github.refuse_nested_repos = code_hosts.github.refuse_nested_repos, lambda workspace: None
    try:
        await code_hosts.github.run_git(git_dir, workspace, "status", "--porcelain")
        await code_hosts.github.run_git(git_dir, workspace, "diff", "HEAD")
    finally:
        code_hosts.github.refuse_nested_repos = original
    assert not marker.exists(), "status or diff ran the nested repository's file monitor command"


async def test_publish_reports_nothing_when_pi_changed_nothing(origin: Path, run_dir: Path):
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)

    published = await code_hosts.of().publish(
        repo=str(origin),
        workspace=workspace,
        git_dir=git_dir,
        branch="mh/task",
        title="t",
        body="b",
        commit_message="m",
        pr_record=run_dir / "pull-request.md",
    )

    assert published is None


async def test_publish_again_finds_the_branch_and_the_record(origin: Path, run_dir: Path):
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    (workspace / "hello.txt").write_text("changed\n")
    kwargs = dict(
        repo=str(origin),
        workspace=workspace,
        git_dir=git_dir,
        branch="mh/task",
        title="t",
        body="b",
        commit_message="m",
        pr_record=run_dir / "pull-request.md",
    )

    first = await code_hosts.of().publish(**kwargs)
    second = await code_hosts.of().publish(**kwargs)

    assert first is not None and first.created
    assert second is not None and not second.created
    assert second.commit == first.commit


async def test_a_merge_fix_on_a_new_branch_opens_a_new_record(origin: Path, run_dir: Path):
    """The task's record holds the merged pull request; the merge-check fix publishes on a new branch, so
    the record becomes the new pull request, with its own body and provenance."""
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    (workspace / "hello.txt").write_text("changed\n")
    record = run_dir / "pull-request.md"
    common = dict(repo=str(origin), workspace=workspace, git_dir=git_dir, commit_message="m", pr_record=record)
    first = await code_hosts.of().publish(**common, branch="mh/task", title="t", body="first body")
    assert first is not None and first.created

    (workspace / "hello.txt").write_text("fixed after merge\n")
    fix = await code_hosts.of().publish(
        **common, branch="mh/task-fix", title="fix", body="fix body\n\n## Provenance\n\nrun: t-1:run-2"
    )

    assert fix is not None and fix.created
    text = record.read_text()
    assert f"head: mh/task-fix at {fix.commit}" in text
    assert "fix body" in text and "## Provenance" in text and "run: t-1:run-2" in text
    assert "first body" not in text

    again = await code_hosts.of().publish(**common, branch="mh/task-fix", title="fix", body="other body")
    assert again is not None and not again.created
    assert "fix body" in record.read_text() and "other body" not in record.read_text()


async def test_a_run_after_a_local_merge_on_the_same_branch_opens_a_new_record(origin: Path, run_dir: Path):
    """The record's pull request merged into main; a later task run on the same branch is a new pull request,
    with its own body and provenance."""
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    (workspace / "hello.txt").write_text("changed\n")
    record = run_dir / "pull-request.md"
    first = await code_hosts.of().publish(
        repo=str(origin), workspace=workspace, git_dir=git_dir, branch="mh/task", title="t", body="first body",
        commit_message="m", pr_record=record,
    )  # fmt: skip
    assert first is not None and first.created
    state, *_ = await code_hosts.github.merge_local(str(origin), "main", first.commit)
    assert state == "merged"

    later = run_dir.parent / "run-2"
    workspace, git_dir = later / "workspace", later / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir, branch="mh/task")
    (workspace / "hello.txt").write_text("changed again\n")
    second = await code_hosts.of().publish(
        repo=str(origin), workspace=workspace, git_dir=git_dir, branch="mh/task", title="t2",
        body="second body\n\n## Provenance\n\nrun: t-1:run-2", commit_message="m", pr_record=record,
    )  # fmt: skip

    assert second is not None and second.created
    text = record.read_text()
    assert f"head: mh/task at {second.commit}" in text
    assert "second body" in text and "run: t-1:run-2" in text
    assert "first body" not in text


async def test_a_description_written_by_a_function_is_given_the_files_the_branch_changes(origin: Path, run_dir: Path):
    workspace, git_dir = run_dir / "workspace", run_dir / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    (workspace / "hello.txt").write_text("changed\n")
    given = []

    async def body(files: list[str]) -> str:
        given.append(files)
        return f"changes {', '.join(files)}"

    published = await code_hosts.of().publish(
        repo=str(origin),
        workspace=workspace,
        git_dir=git_dir,
        branch="mh/task",
        title="t",
        body=body,
        commit_message="m",
        pr_record=run_dir / "pull-request.md",
    )

    assert published is not None and given == [published.files] and "hello.txt" in published.files
    assert "changes hello.txt" in (run_dir / "pull-request.md").read_text()


async def test_a_runs_workspace_diff_counts_changed_and_new_files_against_its_clone(tmp_path, monkeypatch):
    import subprocess

    from meta_harness.run_service import sandbox
    from meta_harness import code_hosts

    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    workspace, git_dir = sandbox.workspace_for("t-1", "t-1:run-2"), sandbox.git_dir_for("t-1", "t-1:run-2")
    workspace.mkdir(parents=True)
    git = ["git", f"--git-dir={git_dir}", f"--work-tree={workspace}", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", f"--separate-git-dir={git_dir}", str(workspace)], check=True)
    (workspace / "app.py").write_text("a\nb\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    (workspace / "app.py").write_text("a\nB\nc\n")
    (workspace / "new.py").write_text("x\n")

    index_before = (git_dir / "index").read_bytes()

    diff = await code_hosts.github.workspace_diff("t-1", "t-1:run-2")

    assert sorted((f["path"], f["additions"], f["deletions"]) for f in diff["files"]) == [
        ("app.py", 2, 1),
        ("new.py", 1, 0),
    ]
    assert "+B" in diff["patch"] and diff["missing"] is False
    # Reading a run's work writes nothing there: the planner's user may read the run's directories only.
    assert (git_dir / "index").read_bytes() == index_before
    assert (await code_hosts.github.workspace_diff("t-1", "t-1:run-9"))["missing"] is True


def _big_workspace(tmp_path, monkeypatch, files):
    import subprocess

    from meta_harness.run_service import sandbox

    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    workspace, git_dir = sandbox.workspace_for("t-1", "t-1:run-2"), sandbox.git_dir_for("t-1", "t-1:run-2")
    workspace.mkdir(parents=True)
    git = ["git", f"--git-dir={git_dir}", f"--work-tree={workspace}", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", f"--separate-git-dir={git_dir}", str(workspace)], check=True)
    (workspace / "base.txt").write_text("x\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    for name, text in files.items():
        (workspace / name).write_text(text)


async def test_a_workspace_diff_over_the_limit_reads_a_bounded_amount_and_stops_git(tmp_path, monkeypatch):
    from meta_harness import code_hosts
    from meta_harness.code_hosts import github

    huge = "line of text\n" * 200_000
    _big_workspace(tmp_path, monkeypatch, {"huge.txt": huge})
    processes, reads, dropped, stopped = [], [], [], []
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        process = await real(*args, **kwargs)
        if "diff" in args and "--numstat" not in args:
            processes.append(process)
            inner, kill = process.stdout.read, process.kill

            async def counting(n):
                data = await inner(n)
                (dropped if stopped else reads).append(len(data))
                return data

            def stopping():
                stopped.append(True)
                kill()

            process.stdout.read, process.kill = counting, stopping
        return process

    monkeypatch.setattr(github.asyncio, "create_subprocess_exec", spy)
    diff = await code_hosts.github.workspace_diff("t-1", "t-1:run-2")

    assert diff["patch_cut"] is True and diff["files_cut"] is False
    assert len(diff["patch"]) == github.DIFF_CHARS
    assert stopped and sum(reads) <= github.DIFF_CHARS + 1
    # What git had written before it was stopped is read from the pipe and dropped: a small part of the diff.
    assert sum(reads) + sum(dropped) < len(huge) / 2
    assert processes and processes[0].returncode is not None


async def test_a_workspace_diff_caps_its_file_list(tmp_path, monkeypatch):
    from meta_harness import code_hosts
    from meta_harness.code_hosts import github

    monkeypatch.setattr(github, "NUMSTAT_FILES", 3)
    _big_workspace(tmp_path, monkeypatch, {f"f{i}.txt": "x\n" for i in range(5)})
    diff = await code_hosts.github.workspace_diff("t-1", "t-1:run-2")

    assert len(diff["files"]) == 3 and diff["files_cut"] is True and diff["patch_cut"] is False


def _spy_on_git(monkeypatch, read):
    """Replaces how read_git starts git, so a test sees each process and reads its output through `read`."""
    from meta_harness.code_hosts import github

    processes = []
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        process = await real(*args, **kwargs)
        processes.append(process)
        inner = process.stdout.read

        async def reading(n):
            return await read(inner, n)

        process.stdout.read = reading
        return process

    monkeypatch.setattr(github.asyncio, "create_subprocess_exec", spy)
    return processes


async def test_a_diff_read_canceled_in_the_middle_of_git_s_output_stops_git_at_once(tmp_path, monkeypatch):
    """Git blocked on a full pipe nobody reads never exits on its own, so waiting for it only holds the caller."""
    from meta_harness.code_hosts import github
    from meta_harness.run_service import sandbox

    _big_workspace(tmp_path, monkeypatch, {"base.txt": "line of text\n" * 200_000})
    workspace, git_dir = sandbox.workspace_for("t-1", "t-1:run-2"), sandbox.git_dir_for("t-1", "t-1:run-2")
    started, calls = asyncio.Event(), []

    async def stalls(inner, n):
        calls.append(n)
        if len(calls) == 2:
            started.set()
            await asyncio.Event().wait()  # the caller stops reading here, until it is canceled
        return await inner(n)

    processes = _spy_on_git(monkeypatch, stalls)
    read = asyncio.create_task(github.read_git(git_dir, workspace, "diff", "HEAD", limit=10_000_000))
    await started.wait()
    await asyncio.sleep(0.2)  # git fills the pipe and blocks on it
    read.cancel()
    began = time.monotonic()
    done, _ = await asyncio.wait({read}, timeout=3)

    assert done and read.cancelled()
    assert time.monotonic() - began < 1
    assert processes[0].returncode is not None


async def test_a_diff_read_cut_at_its_limit_ends_when_git_has_filled_the_pipe(tmp_path, monkeypatch):
    """A slow reader leaves git's output waiting in the pipe when the cut comes. The read still ends."""
    from meta_harness.code_hosts import github
    from meta_harness.run_service import sandbox

    _big_workspace(tmp_path, monkeypatch, {"base.txt": "line of text\n" * 200_000})
    workspace, git_dir = sandbox.workspace_for("t-1", "t-1:run-2"), sandbox.git_dir_for("t-1", "t-1:run-2")

    async def slowly(inner, n):
        await asyncio.sleep(0.05)
        return await inner(n)

    processes = _spy_on_git(monkeypatch, slowly)
    out, cut = await asyncio.wait_for(github.read_git(git_dir, workspace, "diff", "HEAD", limit=200_000), 5)

    assert cut is True and len(out) == 200_000
    assert processes[0].returncode is not None


async def test_a_failed_git_read_says_what_git_wrote_to_its_standard_error(tmp_path, monkeypatch):
    from meta_harness.code_hosts import github
    from meta_harness.run_service import sandbox

    _big_workspace(tmp_path, monkeypatch, {})
    workspace, git_dir = sandbox.workspace_for("t-1", "t-1:run-2"), sandbox.git_dir_for("t-1", "t-1:run-2")

    with pytest.raises(code_hosts.CodeHostError, match="unknown revision"):
        await github.read_git(git_dir, workspace, "diff", "no-such-commit", limit=1_000)


async def test_a_git_read_keeps_only_the_start_of_a_flood_on_standard_error(tmp_path, monkeypatch):
    """Standard error is read beside the output, so a full pipe never blocks git, and an error keeps a few KB."""
    from meta_harness.code_hosts import github

    async def floods(git_dir, workspace, args):
        return ("sh", "-c", "head -c 1000000 /dev/zero | tr '\\0' e >&2; printf out; exit 3")

    monkeypatch.setattr(github, "_git_command", floods)
    with pytest.raises(code_hosts.CodeHostError) as raised:
        await asyncio.wait_for(github.read_git(tmp_path, tmp_path, "diff", limit=1_000), 10)

    assert "failed: eeee" in str(raised.value)
    assert len(str(raised.value)) <= github.GIT_ERROR_BYTES + 100


async def test_a_pull_request_s_description_is_read_from_github_or_from_a_local_record(monkeypatch, tmp_path):
    asked = []

    async def github(repo, permissions, method, path, **kwargs):
        asked.append((repo, method, path))
        return {"body": "## Summary from the run\r\n\r\nFixed it.\r\n"}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    record = tmp_path / "pull-request.md"

    assert await code_hosts.of().description("o/r", "https://github.com/o/r/pull/7", record) == (
        "## Summary from the run\n\nFixed it.\n"
    )
    assert asked == [("o/r", "GET", "/repos/o/r/pulls/7")]
    assert await code_hosts.of().description(str(tmp_path), f"file://{record}", record) == ""
    record.write_text("# Fix\n\nbody\n", encoding="utf-8")
    assert await code_hosts.of().description(str(tmp_path), f"file://{record}", record) == "# Fix\n\nbody\n"


async def test_a_pull_request_is_closed_with_a_comment_and_its_branch_deleted_once(monkeypatch):
    from meta_harness import outbound

    said = await outbound.prepare(
        "Closed: started over.", outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.FIXED)
    )
    state = {"state": "open"}
    asked = []

    async def github(repo, permissions, method, path, **kwargs):
        asked.append((method, path))
        if method == "GET":
            return dict(state)
        if method == "DELETE" and state.get("gone"):
            raise code_hosts.CodeHostError("Reference does not exist", status=422)
        return {"html_url": "https://github.com/o/r/pull/7#c"}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))

    did = await code_hosts.of().close_pull_request("o/r", 7, said, "mh/t-1")

    assert did == "closed the pull request, and deleted the branch mh/t-1"
    assert asked == [
        ("GET", "/repos/o/r/pulls/7"),
        ("POST", "/repos/o/r/issues/7/comments"),
        ("PATCH", "/repos/o/r/pulls/7"),
        ("DELETE", "/repos/o/r/git/refs/heads/mh/t-1"),
    ]
    # A repeat finds it closed and the branch gone: no second comment, and no error.
    state.update(state="closed", gone=True)
    asked.clear()
    assert "already closed" in await code_hosts.of().close_pull_request("o/r", 7, said, "mh/t-1")
    assert [m for m, _ in asked] == ["GET", "DELETE"]
    # A merged pull request is left alone.
    state.update(merged=True)
    asked.clear()
    assert "had already merged" in await code_hosts.of().close_pull_request("o/r", 7, said, "mh/t-1")
    assert [m for m, _ in asked] == ["GET"]
