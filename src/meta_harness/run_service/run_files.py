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
- Every check reads the members tarfile lists, which are the ones it then unpacks, or the bytes of the tar. None is a
  method tarfile is to call: which of those it calls changes between Python's patch releases.

Neither holds a file whole in memory. A tar that arrived waits in a file with no name (`spool`), which goes when it is
closed. The one that comes back is sent as it is packed, so the run's server needs no disk for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import io
import itertools
import math
import os
import shutil
import stat
import tarfile
import tempfile
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Collection, Generator, Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import IO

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
# The longest name of one file or folder a disk takes, in bytes, and the most folders a file may be inside: Python makes
# a file's folders with a call inside a call for each, and stops at about a thousand.
LONGEST_PART = 255
DEEPEST = 256
# The most bytes of headers tarfile may read before it gives a member: its own, and its long name and link target.
HEADER_BYTES = 1024 * 1024
# A tar is made of blocks of this many bytes. What a file holds is filled up to a whole one with zeros.
BLOCK = 512
PLAIN = (tarfile.REGTYPE, tarfile.AREGTYPE)
TAKEN = (*PLAIN, tarfile.DIRTYPE, tarfile.SYMTYPE)
# How much of a name, or of what the system said of one, an error shows.
NAME_SHOWN = 200
# The folder an old one waits in while a new one takes its place (_swap).
OLD = ".old-"


class FilesError(errors.OutsideError):
    """A run's files could not be packed, sent or unpacked."""


class OverLimit(FilesError):
    """The run's files hold more than its disk limit. Its text is disk_watch.over's: what they hold, and the limit."""

    answers_with = 413


class NotTaken(FilesError):
    """A tar of a run's files is cut short, or holds what no run's files may. The disk it goes to is not why."""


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

    def opened() -> IO[bytes]:
        folder = folder_of(ref, run_id)
        folder.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryFile(dir=folder)

    file = await asyncio.to_thread(opened)
    try:
        yield file
    finally:
        file.close()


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
    """Gives the paths under one open folder as members of a tar, following no link: each member's header, then what its
    file holds. The headers are in GNU's format, whose long names are members of their own, so none is a pax header.

    content: whether a file's bytes are given too. Without them this only reads what the headers say, which finds a file
    that cannot be read and files past the limit."""

    def __init__(self, limit: int, content: bool = True) -> None:
        self.limit, self.content, self.size = limit, content, 0

    def tree(
        self, root: Path, under: str = "", counted: bool = True, leave_out: Collection[str] = ()
    ) -> Iterator[bytes]:
        """Everything in a folder, or in the one named under it, by its path from the folder. leave_out: names that do
        not go, wherever they are."""
        found = [under] if under else []
        for place, folders, files in os.walk(root / under, onerror=_raise):
            folders[:] = [name for name in folders if name not in leave_out]
            names = (*folders, *(name for name in files if name not in leave_out))
            found += [os.path.relpath(os.path.join(place, name), root) for name in names]
        yield from self.paths(root, found, counted)

    def paths(self, folder: Path, paths: Iterable[str], counted: bool = True) -> Iterator[bytes]:
        """Each path under the folder that is there. One that is gone, or reached only through a link, is left out, and
        so is one that is no file, folder or symlink."""
        root = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for path in paths:
                yield from self._member(root, path, counted)
        finally:
            os.close(root)

    def _member(self, root: int, path: str, counted: bool) -> Iterator[bytes]:
        *folders, last = path.split("/")
        shown = path[:NAME_SHOWN]
        if len(folders) > DEEPEST:
            raise Unpackable(
                f"The run left {shown!r} inside more than {DEEPEST} folders.",
                "Make the task put its files in fewer folders.",
            )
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
                raise Unpackable(f"The run left {shown!r} with no right to read it.", "Retry the task.") from err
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
            yield member.tobuf(tarfile.GNU_FORMAT, "utf-8", "surrogateescape")
            if file is None or not self.content:
                return
            left = member.size
            while left:
                piece = file.read(min(left, PIECE_BYTES))
                if not piece:
                    raise OSError(f"{shown!r} got shorter while it was read")
                left -= len(piece)
                yield piece
            yield bytes(-member.size % BLOCK)


def _tar(members: Iterable[bytes]) -> Generator[bytes, None, None]:
    """What a _Packer gives as a whole tar, in pieces of about PIECE_BYTES. Its end comes only after the last member, so
    a tar whose packing stopped on the way is read as cut short (_members)."""
    piece = bytearray()
    for part in itertools.chain(members, (bytes(2 * BLOCK),)):
        piece += part
        if len(piece) >= PIECE_BYTES:
            yield bytes(piece)
            piece.clear()
    if piece:
        yield bytes(piece)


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
    counted, packer = _counted(ref, run_id), _Packer(limit)
    there = [folder for folder in disk_watch.folders_of(ref, run_id) if folder.is_dir()]
    trees = (packer.tree(folder.parent, folder.name, folder.name in counted) for folder in there)
    with _packing():
        for piece in _tar(itertools.chain.from_iterable(trees)):
            into.write(piece)


async def pack_back(ref: str, run_id: str, limit: int) -> AsyncGenerator[bytes, None]:
    """The run's workspace as it left it, a tar in pieces, packed as it is sent: every file git tracks or would add,
    that is still there. What git ignores stays, and so does the git folder, which the run could only read. A run with
    no repo has no git to ask, so all of its workspace goes but a repository it made there.

    Each error is raised before the first piece, unless a process the run left changes its files while they are read. The
    pieces then stop with no end to the tar, which `unpack_back` reads as cut short.

    Raises:
        Unpackable: The run left a git repository inside its workspace, which Muxxy runs no git in, more files or
            folders than a tar may hold, or a file that cannot be read.
        OverLimit: The files hold more than its disk limit.
        FilesError: git did not answer, or a file could not be read.
    """
    workspace, git_dir = sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id)
    listed: list[str] | None = None
    if git_dir.is_dir():
        # read_git makes the same check for a repository in the workspace as run_git, and gives the names' own bytes.
        ask = ("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        try:
            names, cut = await code_hosts.read_git(git_dir, workspace, *ask, limit=NAMES_BYTES)
        except code_hosts.CodeHostError as err:
            raise (FilesError if err.retryable else Unpackable)(str(err)) from err
        # Three times for a file in conflict, which git keeps in three versions. A folder's name ends in a slash.
        listed = list(dict.fromkeys(os.fsdecode(name).rstrip("/") for name in names.split(b"\0") if name))
        if cut or len(listed) > MOST_MEMBERS:
            raise Unpackable("The run left more files than Muxxy can take.", "Make the task write fewer files.")

    def members(content: bool) -> Iterator[bytes]:
        packer = _Packer(limit, content)
        return packer.tree(workspace, leave_out={".git"}) if listed is None else packer.paths(workspace, listed)

    def packed() -> Generator[bytes, None, None]:
        with _packing():
            for _ in members(content=False):
                pass
            yield from _tar(members(content=True))

    tar = packed()
    try:
        while piece := await asyncio.to_thread(next, tar, b""):
            yield piece
    finally:
        # A caller that went away can leave a thread still making a piece. The tar closes itself once that ends.
        with contextlib.suppress(ValueError):
            tar.close()


@contextlib.contextmanager
def _packing() -> Iterator[None]:
    """Raises FilesError for a file that could not be read or written."""
    try:
        yield
    except (OSError, tarfile.TarError, ValueError) as err:
        raise FilesError(f"The run's files could not be packed: {_said(err)}.", "Muxxy tries again.") from err


def _said(err: Exception) -> str:
    """What the system said of a file, cut: it repeats the file's whole name, which the run chose."""
    return str(err)[:NAME_SHOWN]


class _Bounded(io.BufferedIOBase):
    """A tar as tarfile reads it. While it lists the members it may read HEADER_BYTES for each, and no more: it takes
    what comes before a member into memory at the size a header claims, or for as long as one says there is more, and
    only then gives the member to be checked."""

    def __init__(self, tar: IO[bytes]) -> None:
        self.tar, self.size = tar, tar.seek(0, os.SEEK_END)
        self.room: float = HEADER_BYTES
        tar.seek(0)

    def read(self, size: int | None = -1, /) -> bytes:
        if size is None or not 0 <= size <= min(self.room, HEADER_BYTES):
            raise _cut_short()
        self.room -= size
        return self.tar.read(size)

    def seek(self, to: int, whence: int = os.SEEK_SET, /) -> int:
        return self.tar.seek(to, whence)

    def tell(self) -> int:
        return self.tar.tell()


def _refused(name: str, why: str) -> NotTaken:
    return NotTaken(
        f"The run's files hold {name[:NAME_SHOWN]!r}, which {why}. Muxxy took none of them.", "Start the task again."
    )


def _cut_short() -> NotTaken:
    """For a tar that does not read to its end: it stopped on the way, or its headers are broken."""
    return NotTaken("The run's files were cut short on their way.", "Muxxy tries again.")


@contextlib.contextmanager
def _reading() -> Iterator[None]:
    """Raises the one FilesError for a broken tar, whatever tarfile raises for it: that changes with its release."""
    try:
        yield
    except (FilesError, OSError):
        raise
    except Exception as err:  # noqa: BLE001 - tarfile raises ValueError and RecursionError for some, beside its own
        raise _cut_short() from err


def _members(archive: tarfile.TarFile, tar: _Bounded) -> Iterator[tarfile.TarInfo]:
    """Each member as tarfile reads it, and at the end that this was the whole tar. tarfile takes a header it cannot
    read for the end, and would give fewer members with no error: the rest would read as files the run deleted.

    Raises:
        FilesError: The tar holds less than its headers say, or something other than its end after the last member.
    """
    end = 0
    listed = iter(archive)
    while True:
        tar.room = HEADER_BYTES
        with _reading():
            member = next(listed, None)
        if member is None:
            break
        blocks = -(-member.size // BLOCK) if member.type in PLAIN else 0
        end = member.offset_data + blocks * BLOCK
        if member.size < 0 or end > tar.size:
            raise _cut_short()
        yield member
    # A tar ends with two blocks of zeros, and more of them to fill its last record.
    if tar.size - end < 2 * BLOCK:
        raise _cut_short()
    tar.room = math.inf
    tar.seek(end)
    while piece := tar.read(HEADER_BYTES):
        if piece.count(0) != len(piece):
            raise _cut_short()


def _checked(
    members: Iterable[tarfile.TarInfo], limit: int, counted: Collection[str] | None, git: bool
) -> list[tarfile.TarInfo]:
    """Every member of the tar, each checked before the first is unpacked. counted: the top folders whose files count
    toward the limit, all when None. git: whether a member may be named .git."""
    taken: dict[str, tarfile.TarInfo] = {}
    size = names = 0
    for member in members:
        path = PurePosixPath(member.name)
        lengths = [len(os.fsencode(name)) for name in (member.name, member.linkname)]
        names += sum(lengths)
        if len(taken) == MOST_MEMBERS:
            raise _refused(member.name, "is one file more than Muxxy can take")
        # Its type, since tarfile's isfile() is true of a file with holes too, whose size is not what the tar holds. A pax
        # header can give holes to a plain file.
        if member.type not in TAKEN or member.issparse():
            raise _refused(member.name, "is not a file, a folder or a symlink")
        if max(lengths) > LONGEST_NAME or (member.size and member.type not in PLAIN):
            raise _refused(member.name, "has a size no file has")
        if names > NAMES_BYTES:
            raise _refused(member.name, "is one name more than Muxxy can take")
        if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != member.name:
            raise _refused(member.name, "is no path inside its workspace")
        if max(len(os.fsencode(part)) for part in path.parts) > LONGEST_PART:
            raise _refused(member.name, "is a longer name than a disk takes")
        if len(path.parts) - 1 > DEEPEST:
            raise _refused(member.name, "is inside more folders than Muxxy can take")
        if not git and ".git" in path.parts:
            raise _refused(member.name, "is a git repository's own")
        if member.name in taken:
            raise _refused(member.name, "is there twice")
        if counted is None or path.parts[0] in counted:
            size += member.size
            _hold(size, limit)
        # A pax header can say anything of a member, and _Packer writes none. What it said was checked above.
        if member.pax_headers:
            raise _refused(member.name, "is not a file, a folder or a symlink")
        # A file or a folder its owner cannot read or remove would stop the push, or stay on the disk. Nobody else may
        # write to it, and nothing runs as its owner.
        member.mode = member.mode & 0o755 | (0o700 if member.isdir() else 0o600)
        taken[member.name] = member
    # Sorted like this, what is under a link comes right after it. Each folder of each name would be too many to look up.
    for above, below in itertools.pairwise(sorted(f"{name}/" for name in taken)):
        if below.startswith(above) and taken[above[:-1]].issym():
            raise _refused(below[:-1], "is under a symlink")
    return list(taken.values())


@contextlib.contextmanager
def _unpacked(
    tar: IO[bytes], beside: Path, limit: int, counted: Collection[str] | None = None, git: bool = False
) -> Iterator[Path]:
    """The tar unpacked into a new folder beside the run's own, which goes with the block."""
    new: Path | None = None
    try:
        _put_back(beside)
        new = Path(tempfile.mkdtemp(prefix=".new-", dir=beside))
        bounded = _Bounded(tar)
        with _reading():
            archive = tarfile.open(fileobj=bounded, mode="r:", encoding="utf-8")
        with archive:
            members = _checked(_members(archive, bounded), limit, counted, git)
            # The filter changes nothing that _checked has not.
            archive.extractall(new, members=members, filter="tar")
        yield new
    except (OSError, tarfile.TarError, ValueError, OverflowError, RecursionError) as err:
        raise FilesError(f"The run's files could not be unpacked: {_said(err)}.", "Muxxy tries again.") from err
    finally:
        if new is not None:
            shutil.rmtree(new, ignore_errors=True)


def _swap(new: Path, final: Path) -> None:
    """Puts a new folder where an old one is, then deletes the old one. With no new one, only that. The old one is there
    until the new one is in its place: a swap that fails puts it back, and one that was cut off leaves it for the next
    unpacking to put back (_put_back)."""
    old = Path(tempfile.mkdtemp(prefix=OLD, dir=final.parent))
    try:
        if final.exists():
            final.rename(old / final.name)
        if new.is_dir():
            new.rename(final)
    except OSError:
        _put_back(final.parent)
        raise
    delete(old)


def _put_back(beside: Path) -> None:
    """Ends each swap that was left half done: the folder it moved aside goes back when nothing took its place, and is
    deleted when something did."""
    for old in beside.glob(f"{OLD}*"):
        for folder in old.iterdir():
            if not (beside / folder.name).exists():
                folder.rename(beside / folder.name)
        delete(old)


def _point(workspace: Path, git_dir: Path) -> None:
    """Writes the .git file by which git in a workspace finds its git folder, at that folder's path on this server."""
    if workspace.is_dir() and not workspace.is_symlink():
        pointer = workspace / ".git"
        pointer.unlink(missing_ok=True)
        pointer.write_text(f"gitdir: {git_dir}\n", encoding="utf-8")


def are_here(ref: str, run_id: str) -> bool:
    """Whether a run's files are on this server, all of them: `unpack_out` puts its workspace in place last, an empty
    one for a run with no repo."""
    return sandbox.workspace_for(ref, run_id).is_dir()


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
        (new / workspace.name).mkdir(exist_ok=True)
        if (new / git_dir.name).is_dir():
            _point(new / workspace.name, git_dir)
        # The repos it reads, each at owner/name (code_hosts.checkout_name).
        for found in (new / reads_git.name).glob("*/*"):
            repo = found.relative_to(new / reads_git.name)
            _point(new / reads.name / repo, reads_git / repo)
        for folder in sorted(folders, key=lambda folder: folder == workspace):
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
