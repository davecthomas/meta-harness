"""A run's files on their way to another server and back.

The main server clones a run's repo and pushes what the run changed. When the run's sandbox is on a server that
holds only task sandboxes, its files go there as a tar before the sandbox starts (`pack_out`, `unpack_out`), and its
workspace comes back as one once the run has ended (`pack_back`, `unpack_back`). Both servers use this module: one
packs, the other unpacks.

A tar is treated as hostile, since a run may have written what is in it, or tried to:

- Packing follows no link, so a run that swaps a folder for a link while its files are read cannot have a file of
  the server's sent as its own. A hard-linked file is written as a plain file.
- Unpacking takes files, folders and symlinks. It refuses a tar with anything else in it, hard links included, one
  that names a path outside the workspace or under a link, one that holds more than the run's disk limit, and one that
  was cut short. It unpacks into a new folder beside the workspace, then swaps the two, so a workspace is never left
  half written.

Neither holds a file whole in memory. The tar waits in a file with no name (`spool`), which goes when it is closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import shutil
import stat
import tarfile
import tempfile
from collections.abc import AsyncIterable, AsyncIterator, Collection, Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import IO, Self

from meta_harness import code_hosts, errors
from meta_harness.run_service import disk_watch, sandbox

# How much of a file is read or sent at once.
PIECE_BYTES = 1024 * 1024
# The most files, folders and symlinks a tar may hold, and the most bytes of names git may list for one: a run could
# write empty files until reading their names took all of a server's memory.
MOST_MEMBERS = 1_000_000
NAMES_BYTES = 128 * 1024 * 1024
# The longest name a member of a tar may have, link targets included. Linux allows 4,096 bytes.
LONGEST_NAME = 8 * 1024
PLAIN = (tarfile.REGTYPE, tarfile.AREGTYPE)
TAKEN = (*PLAIN, tarfile.DIRTYPE, tarfile.SYMTYPE)
LONG_NAMES = (tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK)


class FilesError(errors.OutsideError):
    """A run's files could not be packed, sent or unpacked."""


class OverLimit(FilesError):
    """The run's files hold more than its disk limit. Its text is disk_watch.over's: what they hold, and the limit."""

    answers_with = 413


class Unpackable(FilesError):
    """What the run left can never be packed, such as a git repository inside its workspace: each try ends the same."""

    answers_with = 422


def folder_of(ref: str, run_id: str) -> Path:
    """The run's own folder, which holds its workspace, its clone's git folder and the repos it reads."""
    return sandbox.workspace_for(ref, run_id).parent


def _counted(ref: str, run_id: str) -> set[str]:
    """The names of the run's folders that count toward its disk limit: the two disk_watch.used measures. A clone's
    git folder does not count, so a repo with a long history runs here as it does on the main server."""
    return {sandbox.workspace_for(ref, run_id).name, sandbox.reads_dir_for(ref, run_id).name}


@contextlib.asynccontextmanager
async def spool(ref: str, run_id: str) -> AsyncIterator[IO[bytes]]:
    """An empty file on the run's disk for its tar. It has no name, so nothing is left of it once it is closed."""
    file = await asyncio.to_thread(open_spool, ref, run_id)
    try:
        yield file
    finally:
        file.close()


def open_spool(ref: str, run_id: str) -> IO[bytes]:
    """`spool`, for a caller that closes it itself."""
    folder = folder_of(ref, run_id)
    folder.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryFile(dir=folder)


async def pieces(file: IO[bytes]) -> AsyncIterator[bytes]:
    """The file from its start, a piece at a time."""
    await asyncio.to_thread(file.seek, 0)
    while piece := await asyncio.to_thread(file.read, PIECE_BYTES):
        yield piece


async def keep(file: IO[bytes], arriving: AsyncIterable[bytes], limit: int | None = None) -> None:
    """Writes a tar to the file as it arrives. limit: the run's disk limit, for a tar that may not fill this server's
    disk. One with small files is larger than they are, so it may be twice that.

    Raises:
        OverLimit: More arrived.
        FilesError: The disk took no more.
    """
    size = 0
    async for piece in arriving:
        size += len(piece)
        if limit is not None and size > 2 * limit + PIECE_BYTES:
            _hold(size, limit)
        try:
            await asyncio.to_thread(file.write, piece)
        except OSError as err:
            raise FilesError(f"The run's files could not be kept: {err}.", "Muxxy tries again.") from err


def delete(folder: Path) -> None:
    """Deletes a folder. A run can leave one its owner may not write to, which is opened up first: nothing of the run's
    is running by then."""
    try:
        shutil.rmtree(folder)
    except PermissionError:
        for place, folders, _ in os.walk(folder):
            for path in (os.path.join(place, name) for name in folders):
                if not os.path.islink(path):
                    os.chmod(path, 0o700)
        shutil.rmtree(folder)


class _Packer:
    """Writes paths under one open folder into a tar, following no link."""

    def __init__(self, into: IO[bytes], limit: int) -> None:
        self.tar = tarfile.open(fileobj=into, mode="w", format=tarfile.GNU_FORMAT, encoding="utf-8")
        self.limit, self.size = limit, 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: object, *rest: object) -> None:
        if kind is None:
            self.tar.close()

    def tree(self, root: Path, under: str = "", counted: bool = True, leave_out: Collection[str] = ()) -> None:
        """Everything in a folder, or in the one named under it, by its path from the folder. leave_out: names that do
        not go, wherever they are."""
        found = [under] if under else []
        for place, folders, files in os.walk(root / under, onerror=_raise):
            folders[:] = [name for name in folders if name not in leave_out]
            names = (*folders, *(name for name in files if name not in leave_out))
            found += [os.path.relpath(os.path.join(place, name), root) for name in names]
        self.paths(root, found, counted)

    def paths(self, folder: Path, paths: Iterable[str], counted: bool = True) -> None:
        """Each path under the folder that is there. One that is gone, or reached only through a link, is left out, and
        so is one that is no file, folder or symlink."""
        root = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for path in paths:
                self._add(root, path, counted)
        finally:
            os.close(root)

    def _add(self, root: int, path: str, counted: bool) -> None:
        *folders, last = path.split("/")
        with contextlib.ExitStack() as opened:
            try:
                parent = root
                for folder in folders:
                    parent = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    opened.callback(os.close, parent)
                found = os.stat(last, dir_fd=parent, follow_symlinks=False)
                target = os.readlink(last, dir_fd=parent) if stat.S_ISLNK(found.st_mode) else ""
                file: IO[bytes] | None = None
                if stat.S_ISREG(found.st_mode):
                    # Read from what was opened, whatever has its name by now.
                    file = open(os.open(last, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent), "rb")
                    opened.enter_context(file)
                    found = os.fstat(file.fileno())
            except (FileNotFoundError, NotADirectoryError):
                return
            except PermissionError as err:
                raise Unpackable(f"The run left {path!r} with no right to read it.", "Retry the task.") from err
            except OSError as err:
                if err.errno == errno.ELOOP:
                    # A link where a file or a folder was asked for.
                    return
                raise
            member = tarfile.TarInfo(path)
            member.mode, member.mtime = stat.S_IMODE(found.st_mode), max(0, int(found.st_mtime))
            if target:
                member.type, member.linkname = tarfile.SYMTYPE, target
            elif stat.S_ISDIR(found.st_mode):
                member.type = tarfile.DIRTYPE
            elif file is not None and stat.S_ISREG(found.st_mode):
                member.size = found.st_size
                if counted:
                    self.size += member.size
                    _hold(self.size, self.limit)
            else:
                return
            self.tar.addfile(member, file)


def _raise(err: OSError) -> None:
    """For os.walk, which leaves out a folder it cannot read."""
    raise err


def _hold(size: int, limit: int) -> None:
    """Raises OverLimit once a run's files hold more than its limit, in the words its disk watch has for it."""
    if why := disk_watch.over(size, 0, limit):
        raise OverLimit(why)


def pack_out(into: IO[bytes], ref: str, run_id: str, limit: int) -> None:
    """The run's four folders, as they are on the main server before its sandbox starts.

    Raises:
        OverLimit: The files that count toward its disk limit are past it already.
        FilesError: A file could not be read.
    """
    counted = _counted(ref, run_id)
    with _packing(), _Packer(into, limit) as packer:
        for folder in disk_watch.folders_of(ref, run_id):
            if folder.is_dir():
                packer.tree(folder.parent, folder.name, folder.name in counted)


async def pack_back(into: IO[bytes], ref: str, run_id: str, limit: int) -> None:
    """The run's workspace as it left it: every file git tracks or would add, that is still there. What git ignores
    stays, and so does the git folder, which the run could only read. A run with no repo has no git to ask, so all of
    its workspace goes but a repository it made there.

    Raises:
        Unpackable: The run left a git repository inside its workspace, which Muxxy runs no git in, more files than a
            tar may hold, or one that cannot be read.
        OverLimit: The files hold more than its disk limit.
        FilesError: git did not answer, or a file could not be read.
    """
    workspace, git_dir = sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id)
    listed: list[str] | None = None
    if git_dir.is_dir():
        # read_git makes the same check for a repository in the workspace as run_git, and gives the names' own bytes.
        ask = ("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        try:
            names, cut = await code_hosts.github.read_git(git_dir, workspace, *ask, limit=NAMES_BYTES)
        except code_hosts.CodeHostError as err:
            raise (FilesError if err.retryable else Unpackable)(str(err)) from err
        # Three times for a file in conflict, which git keeps in three versions. A folder's name ends in a slash.
        listed = list(dict.fromkeys(os.fsdecode(name).rstrip("/") for name in names.split(b"\0") if name))
        if cut or len(listed) > MOST_MEMBERS:
            raise Unpackable("The run left more files than Muxxy can take.", "Make the task write fewer files.")

    def pack() -> None:
        with _packing(), _Packer(into, limit) as packer:
            if listed is None:
                packer.tree(workspace, leave_out={".git"})
            else:
                packer.paths(workspace, listed)

    await asyncio.to_thread(pack)


@contextlib.contextmanager
def _packing() -> Iterator[None]:
    """Raises FilesError for a file that could not be read or written."""
    try:
        yield
    except (OSError, tarfile.TarError, ValueError) as err:
        raise FilesError(f"The run's files could not be packed: {err}.", "Muxxy tries again.") from err


class _Member(tarfile.TarInfo):
    """A member of a tar from the other server, checked as its header is read and before anything of it is used."""

    @classmethod
    def frombuf(cls, buf: bytes | bytearray, encoding: str, errors: str) -> Self:
        try:
            member = super().frombuf(buf, encoding, errors)
        except tarfile.EOFHeaderError:  # type: ignore[attr-defined]
            raise
        except tarfile.HeaderError as err:
            # tarfile takes a broken header past the first for the tar's end, and would leave out the rest.
            raise FilesError("The run's files were cut short on their way.", "Muxxy tries again.") from err
        if member.size < 0 or (member.type in LONG_NAMES and member.size > LONGEST_NAME):
            raise _refused(member.name, "has a size no file has")
        if member.type not in (*TAKEN, *LONG_NAMES):
            raise _refused(member.name, "is not a file, a folder or a symlink")
        return member


def _refused(name: str, why: str) -> FilesError:
    return FilesError(f"The run's files hold {name!r}, which {why}. Muxxy took none of them.", "Start the task again.")


def _checked(archive: tarfile.TarFile, limit: int, counted: Collection[str] | None, git: bool) -> list[tarfile.TarInfo]:
    """Every member of the tar, each checked before the first is unpacked. counted: the top folders whose files count
    toward the limit, all when None. git: whether a member may be named .git."""
    members: list[tarfile.TarInfo] = []
    for member in archive:
        if len(members) == MOST_MEMBERS:
            raise _refused(member.name, "is one file more than Muxxy can take")
        members.append(member)
    links = {member.name for member in members if member.issym()}
    seen: set[str] = set()
    size = 0
    for member in members:
        path = PurePosixPath(member.name)
        if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != member.name:
            raise _refused(member.name, "is no path inside its workspace")
        if not git and ".git" in path.parts:
            raise _refused(member.name, "is a git repository's own")
        if any(str(parent) in links for parent in path.parents):
            raise _refused(member.name, "is under a symlink")
        if member.name in seen:
            raise _refused(member.name, "is there twice")
        seen.add(member.name)
        if member.isfile() and (counted is None or path.parts[0] in counted):
            size += member.size
            _hold(size, limit)
        # A file or a folder its owner cannot read or remove would stop the push, or stay on the disk.
        member.mode |= 0o700 if member.isdir() else 0o600
    return members


@contextlib.contextmanager
def _unpacked(
    tar: IO[bytes], beside: Path, limit: int, counted: Collection[str] | None = None, git: bool = False
) -> Iterator[Path]:
    """The tar unpacked into a new folder beside the run's own, which goes with the block."""
    new = Path(tempfile.mkdtemp(prefix=".new-", dir=beside))
    try:
        tar.seek(0)
        with tarfile.open(fileobj=tar, mode="r:", tarinfo=_Member, encoding="utf-8") as archive:
            archive.extractall(new, members=_checked(archive, limit, counted, git), filter="tar")
        yield new
    except (OSError, tarfile.TarError, ValueError, OverflowError, RecursionError) as err:
        raise FilesError(f"The run's files could not be unpacked: {err}.", "Muxxy tries again.") from err
    finally:
        shutil.rmtree(new, ignore_errors=True)


def _swap(new: Path, final: Path) -> None:
    """Puts a new folder where an old one is, and deletes the old one. With no new one, only that."""
    old = Path(tempfile.mkdtemp(prefix=".old-", dir=final.parent))
    try:
        if final.exists():
            final.rename(old / final.name)
        if new.is_dir():
            new.rename(final)
    finally:
        delete(old)


def _point(workspace: Path, git_dir: Path) -> None:
    """Writes the .git file by which git in a workspace finds its git folder, at that folder's path on this server."""
    if workspace.is_dir() and not workspace.is_symlink():
        pointer = workspace / ".git"
        pointer.unlink(missing_ok=True)
        pointer.write_text(f"gitdir: {git_dir}\n", encoding="utf-8")


def unpack_out(tar: IO[bytes], ref: str, run_id: str, limit: int) -> None:
    """Puts the files the main server sent where the run's sandbox mounts them, in place of any an earlier try left.

    Raises:
        OverLimit, FilesError: The tar was refused, and the folders are as they were, or it could not be unpacked.
    """
    folders = disk_watch.folders_of(ref, run_id)
    with _unpacked(tar, folder_of(ref, run_id), limit, _counted(ref, run_id), git=True) as new:
        if extra := {found.name for found in new.iterdir()} - {folder.name for folder in folders}:
            raise _refused(min(extra), "is none of a run's folders")
        workspace, reads = sandbox.workspace_for(ref, run_id), sandbox.reads_dir_for(ref, run_id)
        git_dir, reads_git = sandbox.git_dir_for(ref, run_id), sandbox.reads_git_dir_for(ref, run_id)
        if (new / git_dir.name).is_dir():
            _point(new / workspace.name, git_dir)
        # The repos it reads, each at owner/name (code_hosts.checkout_name).
        for found in (new / reads_git.name).glob("*/*"):
            repo = found.relative_to(new / reads_git.name)
            _point(new / reads.name / repo, reads_git / repo)
        for folder in folders:
            _swap(new / folder.name, folder)


def unpack_back(tar: IO[bytes], ref: str, run_id: str, limit: int) -> None:
    """Puts the workspace the run left in place of the one that was sent out, on the main server. The git folder there
    is the one the clone made, so a merge in progress is still in progress.

    Raises:
        OverLimit, FilesError: The tar was refused, or could not be unpacked. The workspace is as it was.
    """
    workspace, git_dir = sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id)
    with _unpacked(tar, folder_of(ref, run_id), limit) as new:
        if git_dir.is_dir():
            _point(new, git_dir)
        new.chmod(0o755)
        _swap(new, workspace)
