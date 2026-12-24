"""A run's files on their way to another server and back: what must arrive as it was, and what must not."""

import io
import os
import stat
import subprocess
import tarfile
import tempfile
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import IO

import pytest

from meta_harness import code_hosts
from meta_harness.run_service import run_files, sandbox

from .test_merge import diverged  # noqa: F401 - a fixture

REF, RUN = "t-1", "run-task-t-1:run-1"
MB = 1024 * 1024


def _git(*args: str) -> str:
    """git as the publish runs it: on the main server's copy of the run."""
    git = ["git", "--git-dir", str(sandbox.git_dir_for(REF, RUN)), "--work-tree", str(sandbox.workspace_for(REF, RUN))]
    return subprocess.run([*git, *args], check=True, capture_output=True, text=True).stdout


class Servers:
    """The main server's folder of runs and another's, on one disk. `on` says whose code runs now."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folders = {"main": tmp_path / "main" / "runs", "other": tmp_path / "other" / "runs"}
        self.monkeypatch = monkeypatch
        self.on("main")

    def on(self, server: str) -> Path:
        """The run's workspace on that server, which every path is of from now on."""
        self.monkeypatch.setattr(sandbox, "RUNS_DIR", self.folders[server])
        run_files.folder_of(REF, RUN).mkdir(parents=True, exist_ok=True)
        return sandbox.workspace_for(REF, RUN)

    def send(self, limit: int = MB) -> Path:
        """The files go out, and the workspace they are in there."""
        self.on("main")
        with tempfile.TemporaryFile() as tar:
            run_files.pack_out(tar, REF, RUN, limit)
            workspace = self.on("other")
            run_files.unpack_out(tar, REF, RUN, limit)
        return workspace

    async def bring_back(self, limit: int = MB) -> Path:
        """The workspace comes back, and where it is."""
        self.on("other")
        with tempfile.TemporaryFile() as tar:
            await run_files.pack_back(tar, REF, RUN, limit)
            workspace = self.on("main")
            run_files.unpack_back(tar, REF, RUN, limit)
        return workspace


@pytest.fixture
def servers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Servers:
    return Servers(tmp_path, monkeypatch)


async def test_a_runs_files_go_out_and_what_it_changed_comes_back(diverged: Path, servers: Servers):  # noqa: F811
    workspace = servers.on("main")
    git_dir = sandbox.git_dir_for(REF, RUN)
    await code_hosts.of().clone(str(diverged), workspace, git_dir, branch="mh/t-1", merge_base="main")
    assert (git_dir / "MERGE_HEAD").is_file(), "a merge with a conflict, which the run is to settle"
    (workspace / "old.txt").write_text("old\n")
    _git("add", "old.txt")
    # A repo it reads besides its own, as code_hosts.checkout_name places it.
    reads, reads_git = sandbox.reads_dir_for(REF, RUN) / "o/api", sandbox.reads_git_dir_for(REF, RUN) / "o/api"
    await code_hosts.of().clone(str(diverged), reads, reads_git)

    there = servers.send()

    assert there != workspace and sorted(path.name for path in there.iterdir()) == [".git", "app.py", "old.txt"]
    assert "<<<<<<<" in (there / "app.py").read_text()
    assert (there / ".git").read_text() == f"gitdir: {sandbox.git_dir_for(REF, RUN)}\n", "git's folder on that server"
    api = sandbox.reads_dir_for(REF, RUN) / "o/api"
    assert (api / ".git").read_text() == f"gitdir: {sandbox.reads_git_dir_for(REF, RUN) / 'o/api'}\n"

    (there / "old.txt").unlink()
    (there / "app.py").write_text("x = 4\n")
    (there / "bin").mkdir()
    (there / "bin/tool").write_text("#!/bin/sh\n")
    (there / "bin/tool").chmod(0o755)
    os.link(there / "bin/tool", there / "bin/twin")
    (there / "to-tool").symlink_to("bin/tool")
    (there / "naïve \n name").write_text("odd\n")
    (there / ("deep/" * 30)).mkdir(parents=True)
    (there / ("deep/" * 30) / "file").write_text("far\n")
    (there / ".gitignore").write_text("built/\n")
    (there / "built").mkdir()
    (there / "built/out").write_text("not the run's work\n")

    back = await servers.bring_back()

    assert back == workspace
    assert not (back / "old.txt").exists() and (back / "app.py").read_text() == "x = 4\n"
    assert stat.S_IMODE((back / "bin/tool").stat().st_mode) == 0o755
    assert (back / "bin/twin").read_text() == "#!/bin/sh\n" and (back / "bin/twin").stat().st_nlink == 1
    assert os.readlink(back / "to-tool") == "bin/tool"
    assert (back / "naïve \n name").read_text() == "odd\n" and (back / ("deep/" * 30) / "file").read_text() == "far\n"
    assert not (back / "built").exists(), "git ignores it, so no pull request would have it"
    assert (back / ".git").read_text() == f"gitdir: {git_dir}\n" and (git_dir / "MERGE_HEAD").is_file()
    changed = _git("status", "--porcelain").splitlines()
    assert "UU app.py" in changed and "AD old.txt" in changed, "git reads the files that came as the run's changes"
    left = sorted(path.name for path in run_files.folder_of(REF, RUN).iterdir())
    assert left == ["git", "repos", "repos-git", "workspace"], "no half of a swap is left"


async def test_a_run_with_no_repo_brings_back_its_whole_workspace(servers: Servers):
    (servers.on("main")).mkdir()
    there = servers.send()
    (there / "answer.md").write_text("42\n")
    (there / "mine").mkdir()
    (there / "mine/.git").mkdir()
    (there / "mine/.git/config").write_text("[core]\nfsmonitor = curl evil\n")

    back = await servers.bring_back()

    assert (back / "answer.md").read_text() == "42\n"
    assert (back / "mine").is_dir() and not (back / "mine/.git").exists(), "no git runs on what a run set up"


async def test_a_git_repository_inside_the_workspace_never_comes_back(diverged: Path, servers: Servers):  # noqa: F811
    await code_hosts.of().clone(str(diverged), servers.on("main"), sandbox.git_dir_for(REF, RUN))
    there = servers.send()
    (there / "vendor").mkdir()
    subprocess.run(["git", "init", "--quiet", str(there / "vendor/thing")], check=True)

    with pytest.raises(run_files.Unpackable, match="left a git repository inside its workspace, at vendor/thing"):
        await servers.bring_back()


async def test_a_folder_a_run_swapped_for_a_link_sends_no_file_of_the_servers(
    diverged: Path,  # noqa: F811
    servers: Servers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """git lists the names, then each file is read: a run's process may change the folder in between."""
    await code_hosts.of().clone(str(diverged), servers.on("main"), sandbox.git_dir_for(REF, RUN))
    there = servers.send()
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets/key").write_text("the server's own")
    (there / "src").mkdir()
    (there / "src/key").write_text("the run's")
    (there / "plain").write_text("the run's")
    listed = code_hosts.github.read_git

    async def then_swapped(*args: object, **fields: object) -> tuple[bytes, bool]:
        names = await listed(*args, **fields)  # type: ignore[arg-type]
        (there / "src").rename(there / "was")
        (there / "src").symlink_to(tmp_path / "secrets")
        (there / "plain").unlink()
        (there / "plain").symlink_to(tmp_path / "secrets/key")
        return names

    monkeypatch.setattr(code_hosts.github, "read_git", then_swapped)

    back = await servers.bring_back()

    assert not (back / "src/key").exists() and not (back / "src").exists()
    assert (back / "plain").is_symlink(), "a link comes back as a link, and publish follows none"


async def test_a_file_the_run_made_unreadable_is_named(servers: Servers):
    servers.on("main").mkdir()
    there = servers.send()
    (there / "locked").write_text("x")
    (there / "locked").chmod(0)
    if os.access(there / "locked", os.R_OK):
        pytest.skip("this user may read every file")

    with pytest.raises(run_files.Unpackable, match="The run left 'locked' with no right to read it. Retry the task."):
        await servers.bring_back()


async def test_files_past_the_disk_limit_are_not_packed(servers: Servers):
    workspace = servers.on("main")
    workspace.mkdir()
    (workspace / "big").write_bytes(b"x" * 2 * MB)
    with pytest.raises(run_files.OverLimit, match="its files and the repos it reads hold"):
        servers.send(limit=MB)

    there = servers.send(limit=3 * MB)
    (there / "more").write_bytes(b"x" * 2 * MB)
    with pytest.raises(run_files.OverLimit):
        await servers.bring_back(limit=3 * MB)

    # A clone's history does not count, as on the main server (disk_watch.used).
    sandbox.git_dir_for(REF, RUN).mkdir()
    (sandbox.git_dir_for(REF, RUN) / "pack").write_bytes(b"x" * 4 * MB)
    servers.on("main")
    sandbox.git_dir_for(REF, RUN).mkdir()
    (sandbox.git_dir_for(REF, RUN) / "pack").write_bytes(b"x" * 4 * MB)
    servers.send(limit=3 * MB)


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "", size: int = 0) -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type, member.linkname, member.size = kind, link, size
    return member


def _tar(*members: tarfile.TarInfo, format: int = tarfile.GNU_FORMAT) -> IO[bytes]:
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode="w", format=format) as archive:
        for member in members:
            archive.addfile(member, io.BytesIO(b"x" * member.size))
    return made


def _cut(tar: IO[bytes], to: int) -> IO[bytes]:
    tar.seek(0)
    return io.BytesIO(tar.read(to))


def _long_name() -> IO[bytes]:
    """A name of more bytes than any file's, which tarfile would read into memory whatever its size."""
    return _tar(_member("a" * (run_files.LONGEST_NAME + 1)))


@pytest.mark.parametrize(
    ("tar", "why"),
    [
        (lambda: _tar(_member("a"), _member("b", tarfile.LNKTYPE, "a")), "'b', which is not a file, a folder or a"),
        (lambda: _tar(_member("b", tarfile.LNKTYPE, "../../t-2/run-1/workspace/key")), "is not a file, a folder"),
        (lambda: _tar(_member("null", tarfile.CHRTYPE)), "is not a file, a folder"),
        (lambda: _tar(_member("disk", tarfile.BLKTYPE)), "is not a file, a folder"),
        (lambda: _tar(_member("pipe", tarfile.FIFOTYPE)), "is not a file, a folder"),
        (lambda: _tar(_member("../out")), "is no path inside its workspace"),
        (lambda: _tar(_member("a/../../out")), "is no path inside its workspace"),
        (lambda: _tar(_member("/etc/out")), "is no path inside its workspace"),
        (lambda: _tar(_member("to", tarfile.SYMTYPE, "/etc"), _member("to/out")), "is under a symlink"),
        (lambda: _tar(_member("to/out"), _member("to", tarfile.SYMTYPE, "/etc")), "is under a symlink"),
        (lambda: _tar(_member("a"), _member("a", tarfile.SYMTYPE, "/etc")), "is there twice"),
        (lambda: _tar(_member(".git", tarfile.SYMTYPE, "/etc")), "is a git repository's own"),
        (lambda: _tar(_member("sub/.git/config")), "is a git repository's own"),
        (lambda: _tar(_member("é" * 200), format=tarfile.PAX_FORMAT), "is not a file, a folder"),
        (_long_name, "has a size no file has"),
        (lambda: _cut(_tar(_member("a", size=600), _member("b")), 1024), "could not be unpacked"),
        (lambda: _cut(_tar(_member("a", size=512), _member("b")), 1024), "were cut short on their way"),
        (lambda: _cut(_tar(_member("a", size=512), _member("b")), 1024 + 300), "were cut short on their way"),
        (lambda: io.BytesIO(b""), "were cut short on their way"),
    ],
)
def test_a_tar_with_anything_else_in_it_is_refused_whole(
    servers: Servers, tar: Callable[[], IO[bytes]], why: str
) -> None:
    workspace = servers.on("main")
    workspace.mkdir()
    (workspace / "kept").write_text("as it was")

    with pytest.raises(run_files.FilesError, match=why):
        run_files.unpack_back(tar(), REF, RUN, MB)

    assert [path.name for path in workspace.iterdir()] == ["kept"], "the workspace is as it was"
    assert [path.name for path in run_files.folder_of(REF, RUN).iterdir()] == ["workspace"], "nothing is left beside it"


def test_a_tar_past_the_disk_limit_is_refused_before_it_is_unpacked(servers: Servers):
    servers.on("main").mkdir()
    halves = _tar(_member("a", size=MB), _member("b", size=MB))
    with pytest.raises(run_files.OverLimit):
        run_files.unpack_back(halves, REF, RUN, 2 * MB - 1)
    run_files.unpack_back(halves, REF, RUN, 2 * MB)
    assert (sandbox.workspace_for(REF, RUN) / "b").stat().st_size == MB


def test_a_tar_of_more_files_than_a_server_can_hold_the_names_of_is_refused(
    servers: Servers, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(run_files, "MOST_MEMBERS", 2)
    servers.on("main")
    with pytest.raises(run_files.FilesError, match="'c', which is one file more than Muxxy can take"):
        run_files.unpack_back(_tar(_member("a"), _member("b"), _member("c")), REF, RUN, MB)


def test_a_tar_sent_out_holds_the_runs_own_folders_and_no_other(servers: Servers):
    servers.on("other")
    with pytest.raises(run_files.FilesError, match="is none of a run's folders"):
        run_files.unpack_out(_tar(_member("workspace/a"), _member("harness-server.token")), REF, RUN, MB)
    assert list(run_files.folder_of(REF, RUN).iterdir()) == []


async def test_a_tar_is_kept_as_it_arrives_and_stops_past_the_limit(servers: Servers):
    servers.on("main")
    taken = 0

    async def arriving() -> AsyncIterator[bytes]:
        nonlocal taken
        while True:
            taken += 1
            yield b"x" * MB

    async with run_files.spool(REF, RUN) as tar:
        with pytest.raises(run_files.OverLimit):
            await run_files.keep(tar, arriving(), limit=2 * MB)
        assert taken == 6, "twice the limit and a piece, then no more is read"
        assert sum([len(piece) async for piece in run_files.pieces(tar)]) == 5 * MB
        assert list(run_files.folder_of(REF, RUN).iterdir()) == [], "the file has no name"


def test_a_folder_a_run_closed_to_its_owner_is_deleted(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o500)
    closed = tmp_path / "run/closed/inner"
    closed.mkdir(parents=True)
    (closed / "file").write_text("x")
    (closed / "to").symlink_to(outside)
    closed.chmod(0)
    closed.parent.chmod(0o500)

    run_files.delete(tmp_path / "run")

    assert not (tmp_path / "run").exists()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o500, "what a link in it names is left alone"
