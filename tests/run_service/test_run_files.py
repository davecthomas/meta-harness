"""A run's files on their way to another server and back: what must arrive as it was, and what must not."""

import io
import os
import stat
import subprocess
import tarfile
import tempfile
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import IO, Any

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
            async for piece in run_files.pack_back(REF, RUN, limit):
                tar.write(piece)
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


async def test_what_stops_a_tar_is_said_before_its_first_piece(servers: Servers):
    """The agent answers with it then. Once a piece has gone, all it can do is stop."""
    servers.on("main").mkdir()
    there = servers.send()
    (there / "a").write_bytes(b"a" * run_files.PIECE_BYTES * 3)
    (there / "b").write_bytes(b"b" * MB)
    with pytest.raises(run_files.OverLimit):
        await anext(run_files.pack_back(REF, RUN, 4 * MB - 1))
    (there / "b").unlink()
    (there / "/".join(["d"] * (run_files.DEEPEST + 1))).mkdir(parents=True)
    (there / "/".join(["d"] * (run_files.DEEPEST + 1)) / "file").write_text("x")
    with pytest.raises(run_files.Unpackable, match="inside more than 256 folders. Make the task put"):
        await anext(run_files.pack_back(REF, RUN, 4 * MB))


async def test_a_tar_is_packed_as_it_is_sent_and_takes_no_disk(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    servers.on("main").mkdir()
    there = servers.send()
    (there / "big").write_bytes(b"x" * 8 * run_files.PIECE_BYTES)

    def file(*args: object, **fields: object) -> None:
        pytest.fail("it was written to a file first")

    monkeypatch.setattr(tempfile, "TemporaryFile", file)
    sizes = [len(piece) async for piece in run_files.pack_back(REF, RUN, 100 * MB)]
    assert len(sizes) > 8 and max(sizes) < 3 * run_files.PIECE_BYTES


@pytest.mark.parametrize("change", ("shorter", "longer than the limit"))
async def test_files_that_change_on_the_way_never_make_a_whole_tar(servers: Servers, change: str):
    """A process the run left may still write. What was sent by then must not read as all the run left."""
    servers.on("main").mkdir()
    there = servers.send()
    for name in "abcd":
        (there / name).write_bytes(name.encode() * 2 * run_files.PIECE_BYTES)
    sent = io.BytesIO()
    pieces = run_files.pack_back(REF, RUN, 9 * MB)
    sent.write(await anext(pieces))
    for name in "abcd":
        if change == "shorter":
            os.truncate(there / name, 10)
        else:
            os.truncate(there / name, 8 * MB)
    with pytest.raises(run_files.FilesError, match="got shorter while" if change == "shorter" else "over the limit"):
        async for piece in pieces:
            sent.write(piece)

    servers.on("main")
    with pytest.raises(run_files.FilesError, match="were cut short on their way"):
        run_files.unpack_back(sent, REF, RUN, 100 * MB)


async def test_a_tar_nobody_reads_to_its_end_leaves_no_file_open(servers: Servers):
    servers.on("main").mkdir()
    there = servers.send()
    (there / "big").write_bytes(b"x" * 8 * run_files.PIECE_BYTES)
    before = len(os.listdir("/dev/fd"))
    pieces = run_files.pack_back(REF, RUN, 100 * MB)
    await anext(pieces)
    assert len(os.listdir("/dev/fd")) > before
    await pieces.aclose()
    assert len(os.listdir("/dev/fd")) == before


@pytest.mark.parametrize("cap", ("MOST_MEMBERS", "NAMES_BYTES"))
async def test_a_run_that_left_more_files_than_a_tar_may_hold_is_told_so(
    diverged: Path,  # noqa: F811
    servers: Servers,
    monkeypatch: pytest.MonkeyPatch,
    cap: str,
):
    await code_hosts.of().clone(str(diverged), servers.on("main"), sandbox.git_dir_for(REF, RUN))
    there = servers.send()
    listed = sum(1 for _ in there.iterdir()) - 1
    # As many as there are, and room for the names of those. Then one more file.
    monkeypatch.setattr(
        run_files, cap, listed if cap == "MOST_MEMBERS" else sum(len(p.name) + 1 for p in there.iterdir())
    )
    assert [piece async for piece in run_files.pack_back(REF, RUN, MB)]
    (there / "one-more-file").write_text("x")
    with pytest.raises(run_files.Unpackable, match="more files than Muxxy can take. Make the task write fewer files."):
        await anext(run_files.pack_back(REF, RUN, MB))


def _member(
    name: str, kind: bytes = tarfile.REGTYPE, link: str = "", size: int = 0, pax: dict[str, str] | None = None
) -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type, member.linkname, member.size, member.pax_headers = kind, link, size, pax or {}
    return member


def _tar(*members: tarfile.TarInfo, format: int = tarfile.GNU_FORMAT, pax: dict[str, str] | None = None) -> IO[bytes]:
    """pax: what a pax header says of every member."""
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode="w", format=format, pax_headers=pax) as archive:
        for member in members:
            archive.addfile(member, io.BytesIO(b"x" * member.size))
    return made


def _cut(tar: IO[bytes], to: int) -> IO[bytes]:
    tar.seek(0)
    return io.BytesIO(tar.read(to))


def _changed(tar: IO[bytes], at: int) -> IO[bytes]:
    """The tar with one byte changed."""
    tar.seek(0)
    whole = bytearray(tar.read())
    whole[at] ^= 1
    return io.BytesIO(bytes(whole))


def _header(member: tarfile.TarInfo) -> bytes:
    return member.tobuf(tarfile.GNU_FORMAT, "utf-8", "surrogateescape")


def _raw(*parts: bytes) -> IO[bytes]:
    """A tar of these bytes and its end, for one tarfile would not write."""
    return io.BytesIO(b"".join(parts) + bytes(tarfile.RECORDSIZE))


def _claims(size: int) -> bytes:
    """The header of a name that says it has this many bytes. tarfile reads them all before it gives the member."""
    return _header(_member("././@LongLink", tarfile.GNUTYPE_LONGNAME, size=size))


def _holes() -> IO[bytes]:
    """A file with holes whose list of them goes on and on, each block saying there is another."""
    header = bytearray(_header(_member("holes", tarfile.GNUTYPE_SPARSE)))
    header[482] = 1
    header[148:156] = b" " * 8
    header[148:156] = b"%06o\0 " % sum(header)
    more = (b"00000000001\0" * 2 * 21).ljust(tarfile.BLOCKSIZE, b"\1")
    return _raw(bytes(header), more * (4 * run_files.HEADER_BYTES // tarfile.BLOCKSIZE))


PAX = tarfile.PAX_FORMAT


@pytest.fixture(params=["as it is here", "calls no method of ours"])
def reader(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tarfile a hostile tar is read with. Python 3.12.11 calls a TarInfo subclass's frombuf for each header, and
    3.12.15 does not, so a check there held on one and was never made on the other. The second reader is given no
    subclass, on any Python: a check that is a method tarfile has to call fails here."""
    if request.param == "calls no method of ours":
        opened = tarfile.open

        def plain(*args: Any, tarinfo: object = None, **fields: Any) -> tarfile.TarFile:
            return opened(*args, **fields)

        monkeypatch.setattr(tarfile, "open", plain)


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
        # Names that sort between a link and what is under it, and one far under it.
        (
            lambda: _tar(
                _member("to/a/b/out"), _member("to-day"), _member("to.md"), _member("to", tarfile.SYMTYPE, ".")
            ),
            "'to/a/b/out', which is under a symlink",
        ),
        (lambda: _tar(_member("a"), _member("a", tarfile.SYMTYPE, "/etc")), "is there twice"),
        (lambda: _tar(_member(".git", tarfile.SYMTYPE, "/etc")), "is a git repository's own"),
        (lambda: _tar(_member("sub/.git/config")), "is a git repository's own"),
        # tarfile's isfile() is true of these two, and it unpacks a type it does not know as a file.
        (lambda: _tar(_member("holes", tarfile.GNUTYPE_SPARSE)), "is not a file, a folder"),
        (lambda: _tar(_member("whole", tarfile.CONTTYPE)), "is not a file, a folder"),
        (lambda: _tar(_member("new", b"Z")), "is not a file, a folder"),
        (lambda: _tar(_member("d", tarfile.DIRTYPE, size=512)), "has a size no file has"),
        (lambda: _tar(_member("to", tarfile.SYMTYPE, "a", size=512)), "has a size no file has"),
        (lambda: _tar(_member("a" * (run_files.LONGEST_NAME + 1))), "has a size no file has"),
        (lambda: _tar(_member("a/" + "b" * 256 + "/c")), "is a longer name than a disk takes"),
        (lambda: _tar(_member("é" * 128)), "is a longer name than a disk takes"),
        (lambda: _tar(_member("d/" * (run_files.DEEPEST + 1) + "f")), "is inside more folders than Muxxy can take"),
        (lambda: _tar(_member("to", tarfile.SYMTYPE, "a" * (run_files.LONGEST_NAME + 1))), "has a size no file has"),
        # What a pax header says of a member is what tarfile unpacks, whatever the member's own header says.
        (lambda: _tar(_member("a", pax={"path": "../out"}), format=PAX), "'../out', which is no path inside"),
        (lambda: _tar(_member("a"), format=PAX, pax={"path": "../out"}), "'../out', which is no path inside"),
        (lambda: _tar(_member("a", pax={"size": str(20 * MB)}), format=PAX), "were cut short on their way"),
        (lambda: _tar(_member("a", pax={"size": "-512"}), format=PAX), "were cut short on their way"),
        (lambda: _tar(_member("a", pax={"size": "1024"}), _member("b", size=512), format=PAX), "is not a file, a fol"),
        (lambda: _tar(_member("a", pax={"GNU.sparse.map": "9,1", "GNU.sparse.size": "10"}), format=PAX), "is not a f"),
        (lambda: _tar(_member("a", pax={"comment": "x"}), format=PAX), "is not a file, a folder"),
        (lambda: _tar(_member("é" * 100), format=PAX), "is not a file, a folder"),
        # Each ends early, or is broken on the way: read as whole, it would delete the files it no longer names.
        (lambda: _cut(_tar(_member("a", size=600), _member("b")), 1024), "were cut short on their way"),
        (lambda: _cut(_tar(_member("a", size=512), _member("b")), 1024), "were cut short on their way"),
        (lambda: _cut(_tar(_member("a", size=512), _member("b")), 1024 + 300), "were cut short on their way"),
        (lambda: _cut(_tar(_member("a", size=512), _member("b")), 1024 + 512), "were cut short on their way"),
        (lambda: _cut(_tar(_member("a")), 512 + 512), "were cut short on their way"),
        (lambda: _cut(_tar(_member("a")), 512 + 1023), "were cut short on their way"),
        (lambda: _changed(_tar(_member("a"), _member("b"), _member("c")), 0), "were cut short on their way"),
        (lambda: _changed(_tar(_member("a"), _member("b"), _member("c")), 512), "were cut short on their way"),
        (lambda: _changed(_tar(_member("a")), tarfile.RECORDSIZE - 1), "were cut short on their way"),
        (lambda: _raw(_header(_member("a")), _header(_member("b", size=-512))), "were cut short on their way"),
        (lambda: _raw(_header(_member("b", size=-512))), "were cut short on their way"),
        (lambda: _raw(_header(_member("a")), _claims(5), b"name".ljust(512, b"\0")), "were cut short on their way"),
        (lambda: _raw(b"no tar at all".ljust(512)), "were cut short on their way"),
        (lambda: io.BytesIO(bytes(512)), "were cut short on their way"),
        (lambda: io.BytesIO(b""), "were cut short on their way"),
    ],
)
@pytest.mark.usefixtures("reader")
def test_a_tar_with_anything_else_in_it_is_refused_whole(
    servers: Servers, tar: Callable[[], IO[bytes]], why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = servers.on("main")
    workspace.mkdir()
    (workspace / "kept").write_text("as it was")

    def unpacks(*args: object, **fields: object) -> None:
        pytest.fail("it was unpacked, and only what tarfile or the system refuses by itself would be refused")

    hostile = tar()
    monkeypatch.setattr(tarfile.TarFile, "extractall", unpacks)
    with pytest.raises(run_files.FilesError, match=why) as refused:
        run_files.unpack_back(hostile, REF, RUN, MB)

    assert len(str(refused.value)) < 500, "a name as long as the tar likes is not said whole"
    assert [path.name for path in workspace.iterdir()] == ["kept"], "the workspace is as it was"
    assert [path.name for path in run_files.folder_of(REF, RUN).iterdir()] == ["workspace"], "nothing is left beside it"


@pytest.mark.parametrize(
    "tar",
    [
        # One read of 20 GB, of which the tar holds none.
        lambda: _raw(_claims(20 * 1024 * MB)),
        # One read of what it does hold.
        lambda: _raw(_claims(4 * MB), b"n" * 4 * MB, _header(_member("a"))),
        # Many reads, each small, before the member they are of.
        _holes,
        lambda: _raw(*[_claims(64 * 1024) + b"n" * 64 * 1024] * 64, _header(_member("a"))),
        # A name of a name of a name: tarfile calls itself for each.
        lambda: _raw(_claims(0) * 1500, _header(_member("a"))),
    ],
)
@pytest.mark.usefixtures("reader")
def test_what_a_header_claims_is_not_read_into_memory(servers: Servers, tar: Callable[[], IO[bytes]]):
    """tarfile gives a member only once it has read its name and all else that comes before it."""
    servers.on("main").mkdir()

    class Watched(io.BytesIO):
        taken = 0

        def read(self, size: int | None = -1, /) -> bytes:
            got = super().read(size)
            self.taken += len(got)
            return got

    watched = Watched(tar().read())
    with pytest.raises(run_files.FilesError, match="were cut short on their way"):
        run_files.unpack_back(watched, REF, RUN, 100 * MB)
    assert watched.taken <= run_files.HEADER_BYTES


def test_the_longest_name_and_the_most_folders_a_tar_may_have_are_unpacked(servers: Servers):
    servers.on("main").mkdir()
    names = "a" * run_files.LONGEST_PART, "d/" * run_files.DEEPEST + "f"
    run_files.unpack_back(_tar(*(_member(name) for name in names)), REF, RUN, MB)
    assert all((sandbox.workspace_for(REF, RUN) / name).is_file() for name in names)


def test_an_error_of_the_disks_does_not_repeat_a_whole_name(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    def fails(*args: object, **fields: object) -> None:
        raise OSError(28, "No space left on device", "/runs/" + "n" * 4000)

    servers.on("main").mkdir()
    monkeypatch.setattr(tarfile.TarFile, "extractall", fails)
    with pytest.raises(run_files.FilesError, match="could not be unpacked: .*No space left on device") as failed:
        run_files.unpack_back(_tar(_member("a")), REF, RUN, MB)
    assert len(str(failed.value)) < 400


def _half_swapped(monkeypatch: pytest.MonkeyPatch, raises: BaseException) -> None:
    """The second rename of a swap, which puts the new workspace in place, raises this."""
    rename = Path.rename

    def renames(self: Path, target: Path) -> Path:
        if self.name.startswith(".new-"):
            raise raises
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", renames)


def test_a_swap_whose_second_half_fails_puts_the_workspace_back(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    workspace = servers.on("main")
    workspace.mkdir()
    (workspace / "kept").write_text("as it was")
    with monkeypatch.context() as failing:
        _half_swapped(failing, OSError(5, "Input/output error"))
        with pytest.raises(run_files.FilesError, match="Input/output error"):
            run_files.unpack_back(_tar(_member("new")), REF, RUN, MB)
    assert (workspace / "kept").read_text() == "as it was"
    assert [path.name for path in run_files.folder_of(REF, RUN).iterdir()] == ["workspace"]


def test_a_workspace_a_stopped_process_left_aside_is_put_back_first(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    class Killed(BaseException):
        """What no code of ours answers, as a process that is killed."""

    workspace = servers.on("main")
    workspace.mkdir()
    (workspace / "kept").write_text("as it was")
    with monkeypatch.context() as failing:
        _half_swapped(failing, Killed())
        with pytest.raises(Killed):
            run_files.unpack_back(_tar(_member("new")), REF, RUN, MB)
    assert not workspace.exists(), "it waits beside its place"

    # A tar that is refused changes nothing, so what is there after it was put back.
    with pytest.raises(run_files.FilesError):
        run_files.unpack_back(_tar(_member("../out")), REF, RUN, MB)
    assert (workspace / "kept").read_text() == "as it was"
    assert [path.name for path in run_files.folder_of(REF, RUN).iterdir()] == ["workspace"]

    run_files.unpack_back(_tar(_member("new")), REF, RUN, MB)
    assert [path.name for path in workspace.iterdir()] == ["new"]


def test_files_that_went_out_are_there_only_once_all_of_them_are(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    for folder in (servers.on("main"), sandbox.reads_dir_for(REF, RUN), sandbox.git_dir_for(REF, RUN)):
        folder.mkdir(parents=True)
    swap, seen = run_files._swap, []

    def swaps(new: Path, final: Path) -> None:
        seen.append((final.name, run_files.are_here(REF, RUN)))
        swap(new, final)

    monkeypatch.setattr(run_files, "_swap", swaps)
    servers.send()
    assert seen == [("repos", False), ("git", False), ("repos-git", False), ("workspace", False)]
    assert run_files.are_here(REF, RUN)


def test_names_beside_a_link_are_not_under_it(servers: Servers):
    servers.on("main").mkdir()
    beside = [_member(name) for name in ("to-day", "to.md", "too", "a/to/file")]
    run_files.unpack_back(_tar(_member("to", tarfile.SYMTYPE, "a"), *beside), REF, RUN, MB)
    workspace = sandbox.workspace_for(REF, RUN)
    assert sorted(path.name for path in workspace.iterdir()) == ["a", "to", "to-day", "to.md", "too"]


def test_a_file_of_a_run_is_not_one_its_owner_runs_as(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    extractall = tarfile.TarFile.extractall

    def unfiltered(self: tarfile.TarFile, path: Path, members: list[tarfile.TarInfo], filter: str) -> None:
        extractall(self, path, members, filter="fully_trusted")

    monkeypatch.setattr(tarfile.TarFile, "extractall", unfiltered)
    servers.on("main").mkdir()
    everyones = _member("tool")
    everyones.mode = 0o6777
    run_files.unpack_back(_tar(everyones), REF, RUN, MB)
    assert stat.S_IMODE((sandbox.workspace_for(REF, RUN) / "tool").stat().st_mode) == 0o755


def test_a_run_that_deleted_everything_brings_back_an_empty_workspace(servers: Servers):
    workspace = servers.on("main")
    workspace.mkdir()
    (workspace / "old").write_text("x")
    run_files.unpack_back(_tar(), REF, RUN, MB)
    assert list(workspace.iterdir()) == []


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


def test_a_tar_of_more_names_than_a_server_can_hold_is_refused(servers: Servers, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(run_files, "NAMES_BYTES", 6)
    servers.on("main")
    named = _member("aa"), _member("b", tarfile.SYMTYPE, "aa")
    run_files.unpack_back(_tar(*named), REF, RUN, MB)
    with pytest.raises(run_files.FilesError, match="'cc', which is one name more than Muxxy can take"):
        run_files.unpack_back(_tar(*named, _member("cc")), REF, RUN, MB)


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
