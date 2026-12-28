"""A goal's specification picked from its repo: the documents a repo holds, and one's text.

    GET /v1/repos/{owner}/{name}/spec-files            the repo's Markdown and text files, by path
    GET /v1/repos/{owner}/{name}/spec-files/text?path= one file's text

A specification is most often a document already in the repo: a PRD or a design document under docs/. The New
goal page lists the repo's documents for the operator to pick from, reads the one picked, and sends its text as
the goal's specification (specs.py), as it does a file loaded from disk. So the goal keeps the text it was
planned from, whatever the file becomes later.

Both calls read the repo's default branch through the code host (code_hosts/), with `contents: read` or the access
the goal acts as, and only a repo in the registry. A file is offered by its extension, and one too long to be a specification is refused
with what to do. Folders of other people's code are left out of the list, since a specification is never there.
"""

from meta_harness import errors
from meta_harness import spoken
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Depends, FastAPI, Query

from meta_harness import code_hosts, display, local_repos
from meta_harness.planner import document_lives, specs

EXTENSIONS = specs.EXTENSIONS
# Folders whose documents are someone else's, or built: never a goal's specification.
SKIPPED = {"node_modules", "vendor", "dist", "build", ".git", ".venv", "site-packages", "third_party"}
# The most files offered. A repo with more says so, and its file is still read by its typed path.
MAX_FILES = 2000


@dataclass(frozen=True)
class SpecFile:
    """A specification file read from a repo: the repo as the registry spells it, its path, its name and its text."""

    repo: str
    path: str
    name: str
    text: str

    def as_data(self) -> dict[str, str]:
        """The file as the text route answers it."""
        return {"repo": self.repo, "path": self.path, "name": self.name, "text": self.text}


def refuse_local(repo: str) -> None:
    """Refuses a folder on this machine: its files are loaded from disk, never read from GitHub."""
    if local_repos.is_local(repo):
        raise errors.YoursToFix(
            f"{repo} is a folder on this machine, not a repo on GitHub: load the specification as a file"
        )


def failed(repo: str, what: str, err: code_hosts.CodeHostError) -> errors.MuxxyError:
    """The error for a read of the code host that failed: 404 when the file is not there."""
    if err.status == 404:
        return errors.NotThere(
            f"{repo} has no {what} on its default branch: pick another file, or load the specification as a file"
        )
    return errors.OutsideError(
        f"{what} of {repo} could not be read from GitHub ({err}). Try again in a minute, or load the specification as a file"
    )


async def read_file(repo: str, path: str) -> SpecFile:
    """One file of a repo's default branch, read with the access the work in effect holds, to be a goal's
    specification. The one reader for the text route, the draft and the create route, so each refuses alike.

    Raises:
        YoursToFix: The path is not a Markdown or text file, or the file is a folder, binary, empty or too long.
        NotThere: The repo has no such file.
        OutsideError: GitHub could not be read.
    """
    refuse_local(repo)
    checked = specs.file_path(path)
    if checked is None:
        raise errors.YoursToFix(
            f"a specification is a Markdown or text file ({', '.join(EXTENSIONS)}), by its path in the repo: {path.strip().lstrip('/')!r} is not one"
        )
    path = checked
    try:
        found = await code_hosts.of().file(repo, path)
    except code_hosts.CodeHostError as err:
        raise failed(repo, path, err) from err
    try:
        text = document_lives.text_of(found)
    except document_lives.NotText as err:
        said_of = {
            document_lives.FOLDER: f"{path} in {repo} is a folder, not a file: pick a file in it",
            # GitHub leaves the content out of a file over a megabyte.
            document_lives.TOO_LARGE: f"{path} is too large to be a specification ({display.number(specs.MAX_CHARS)} characters at most): split it into one file per goal",
            document_lives.BINARY: f"{path} is not a text file: pick the Markdown or text file that holds the specification",
            document_lives.EMPTY: f"{path} is empty: pick the file that holds the specification",
        }
        raise errors.YoursToFix(said_of[err.reason]) from err
    if len(text) > specs.MAX_CHARS:
        raise errors.YoursToFix(
            f"{path} is {display.number(len(text))} characters, and a specification holds "
            f"{display.number(specs.MAX_CHARS)} at most: split it into one file per goal"
        )
    return SpecFile(repo, path, path.rsplit("/", 1)[-1], text)


def offered(path: str) -> bool:
    """Whether a path is a document a specification could be: by its extension, outside the skipped folders."""
    parts = path.split("/")
    return path.lower().endswith(EXTENSIONS) and not any(part in SKIPPED for part in parts[:-1])


def _order(path: str) -> tuple[int, int, str]:
    """Documents under docs/ first, then the shallowest: where a specification most often is."""
    return (0 if path.lower().startswith(("docs/", "doc/", "specs/", "spec/")) else 1, path.count("/"), path.lower())


def register(
    app: FastAPI,
    operator: Callable[..., str],
    readable: Callable[[list[str], str], Awaitable[list[str]]],
) -> None:
    """Adds the routes. readable(names, who) gives each repo's name if the caller may read it, or answers 404,
    and names whose access the calls use."""

    async def repo_of(owner: str, name: str, who: str) -> str:
        [repo] = await readable([f"{owner}/{name}"], who)
        refuse_local(repo)
        return repo

    @app.get(
        "/v1/repos/{owner}/{name}/spec-files",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the repo's Markdown and text files, the likeliest specifications first.",
                (
                    "list the spec files in the repo",
                    "which files could be a specification",
                    "show the repo's spec files",
                ),
                takes={"repo": spoken.Input.repo()},
            )
        ),
    )
    async def spec_files(owner: str, name: str, who: str = Depends(operator)) -> dict:
        """The repo's Markdown and text files on its default branch, the likeliest specifications first."""
        repo = await repo_of(owner, name, who)
        try:
            tree = await code_hosts.of().tree(repo)
        except code_hosts.CodeHostError as err:
            raise failed(repo, "file list", err) from err
        paths = sorted(
            (
                str(entry["path"])
                for entry in (tree or {}).get("tree") or []
                if entry.get("type") == "blob" and offered(str(entry.get("path") or ""))
            ),
            key=_order,
        )
        return {
            "repo": repo,
            "files": [{"path": path} for path in paths[:MAX_FILES]],
            # GitHub cut its answer short, or the repo holds more than are offered: the rest are typed by path.
            "complete": not (tree or {}).get("truncated") and len(paths) <= MAX_FILES,
        }

    @app.get(
        "/v1/repos/{owner}/{name}/spec-files/text",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The route returns a file's text, which can't be said. Pick the file when you start a goal from a spec."
            )
        ),
    )
    async def spec_file_text(
        owner: str, name: str, path: str = Query(min_length=1, max_length=500), who: str = Depends(operator)
    ) -> dict:
        """One document's text, to be the goal's specification."""
        repo = await repo_of(owner, name, who)
        return (await read_file(repo, path)).as_data()
