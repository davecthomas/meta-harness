"""The repository's guidance a run follows: its AGENTS.md files, read at the task's base commit
(docs/technical-design.md, "Repository guidance").

A run gets the root AGENTS.md and the AGENTS.md of each folder on the way to the task's paths, its `Paths:` lines.
A folder with no AGENTS.md gives its CLAUDE.md. The text comes from the commit the task's branch started from, so a
task that edits AGENTS.md does not change its own instructions. It is read from the clone the run already has, with
no call to the code host. The harness puts it at the end of the run's system prompt, after Muxxy's own rules, with
the lines that say whose rules win where.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from meta_harness import db, prompts
from meta_harness.issue_text import issue_paths
from meta_harness.work import Work

# The most guidance a run carries, in bytes of the files' text. This repo's own AGENTS.md is about 13 KB.
LIMIT_BYTES = 32 * 1024
NAMES = ("AGENTS.md", "CLAUDE.md")


def add() -> str:
    """What a coding run in a repo with no AGENTS.md or CLAUDE.md at its root is asked, when its task holds the
    claim (config/prompts/guidance-add.txt)."""
    return f"{prompts.render('guidance-add').text}\n{prompts.render('guidance-end').text}"


def write_ask(missing: bool, rules: list[str], standard: list[str] | None = None, file: str = "AGENTS.md") -> str:
    """What a coding run is asked to write into the repo's root guidance file, `file`: an AGENTS.md when the repo
    has none, Muxxy's standard design and scope rules the repo has not been offered yet, and the rules Muxxy learned
    from earlier work there, each with the tasks it came from."""
    standard = standard or []
    if not rules and not standard:
        return add() if missing else ""
    file = "AGENTS.md" if missing else file
    start = prompts.render("guidance-add") if missing else prompts.render("guidance-rules-start-v2", file=file)
    lines = [start.text]
    if standard:
        lines += [prompts.render("guidance-standards", file=file).text, *(f"- {rule}" for rule in standard)]
    if rules:
        lines += [prompts.render("guidance-rules-v2", file=file).text, *(f"- {rule}" for rule in rules)]
    lines.append(prompts.render("guidance-end").text)
    return "\n".join(lines)


Git = Callable[..., Awaitable[str]]


def claim(repo: str, task_id: str, run_id: str, ended: Callable[[str], bool]) -> bool:
    """Whether this task may write the repo's AGENTS.md now: the first task to ask claims it, and keeps it for its
    later runs while it is open, so two pull requests never both write the file. Once the holding task has ended,
    merged or not (`ended`), the next task to ask takes the claim over."""
    asking = Work.for_deployment("the claim to write a repo's AGENTS.md")
    with db.session(asking, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO run_service.guidance_writer (repo, task_id, run_id) VALUES (%s, %s, %s) "
            "ON CONFLICT (repo) DO UPDATE SET run_id = EXCLUDED.run_id, claimed_at = now() "
            "WHERE guidance_writer.task_id = EXCLUDED.task_id RETURNING task_id",
            (repo, task_id, run_id),
        ).fetchone()
        if row is not None:
            return True
        held = conn.execute("SELECT task_id FROM run_service.guidance_writer WHERE repo = %s", (repo,)).fetchone()
    if held is None or not ended(str(held[0])):
        return False
    with db.session(asking, autocommit=True) as conn:
        # Taken over only from the task that was read as ended: another run taking it first wins.
        row = conn.execute(
            "UPDATE run_service.guidance_writer SET task_id = %s, run_id = %s, claimed_at = now() "
            "WHERE repo = %s AND task_id = %s RETURNING task_id",
            (task_id, run_id, repo, held[0]),
        ).fetchone()
    return row is not None


@dataclass
class Guidance:
    """What a run is given: the text for its system prompt, and which files went into it."""

    base: str = ""
    # Each file given, root first: {"path", "blob"}.
    files: list[dict[str, str]] = field(default_factory=list)
    # Files the limit left out, and files cut at it.
    left_out: list[str] = field(default_factory=list)
    cut: list[str] = field(default_factory=list)
    text: str = ""
    # The root file as read, for the planner's check of the rules Muxxy added to it. Empty when there is none.
    root_path: str = ""
    root_blob: str = ""
    root_text: str = ""

    def record(self, run_id: str) -> dict:
        """The run_guidance event's payload: what the run was given, so anyone can see it afterwards."""
        return {"run_id": run_id, "base": self.base, "files": self.files, "left_out": self.left_out, "cut": self.cut}


def folders(paths: list[str]) -> list[str]:
    """The folders on the way to the task's paths, below the root, nearest the paths first. A path that names a
    file counts as a folder too: git finds no AGENTS.md under it, so it adds nothing."""
    found: set[str] = set()
    for path in paths:
        parts = [part for part in path.split("/") if part and part not in (".", "..")]
        for depth in range(1, len(parts) + 1):
            found.add("/".join(parts[:depth]))
    return sorted(found, key=lambda folder: (-folder.count("/"), folder))


async def base_of(git: Git) -> str:
    """The base commit of a run, from the clone `git` runs in: where the clone's branch meets the repo's default
    branch. That is the clone's own commit for a coding run, and the commit a pull request's branch started from for a
    review or fix run."""
    try:
        return await git("merge-base", "HEAD", "origin/HEAD")
    except Exception:  # noqa: BLE001 - a clone with no default branch to meet reads at its own commit
        return await git("rev-parse", "HEAD")


async def read(git: Git, prompt: str) -> Guidance:
    """The guidance for a run whose prompt is `prompt`, at the base commit (base_of) of the clone `git` runs in.
    `git(*args)` runs one git command in the run's clone and returns its output."""
    base = await base_of(git)
    nested = folders(issue_paths(prompt))
    wanted = [name for name in NAMES] + [f"{folder}/{name}" for folder in nested for name in NAMES]
    listed = await git("ls-tree", "-r", base, "--", *wanted)
    blobs: dict[str, str] = {}
    for line in listed.splitlines():
        meta, _, path = line.partition("\t")
        kind_blob = meta.split()
        if len(kind_blob) == 3 and kind_blob[1] == "blob":
            blobs[path] = kind_blob[2]

    def one(folder: str) -> str | None:
        """The folder's guidance file: its AGENTS.md, else its CLAUDE.md."""
        for name in NAMES:
            path = f"{folder}/{name}" if folder else name
            if path in blobs:
                return path
        return None

    root = one("")
    # Root first; then, while there is room, the nested files nearest the task's paths.
    chosen = [path for path in [root, *(one(folder) for folder in nested)] if path]
    if not chosen:
        return Guidance(base=base)
    found = Guidance(base=base)
    texts: dict[str, str] = {}
    room = LIMIT_BYTES
    for path in chosen:
        data = (await git("cat-file", "blob", blobs[path])).encode()
        if len(data) > room:
            if path != root:
                found.left_out.append(path)
                continue
            data = data[:room]
            found.cut.append(path)
        room -= len(data)
        texts[path] = data.decode(errors="ignore")
        if path == root:
            found.root_path, found.root_blob, found.root_text = path, blobs[path], texts[path]
    # Written root first, then from the folder farthest from the task's paths to the nearest, so the file that
    # speaks for the nearest folder comes last.
    order = sorted(texts, key=lambda path: (path != root, path.count("/")))
    found.files = [{"path": path, "blob": blobs[path]} for path in order]
    found.text = _framed(order, texts, found.left_out, found.cut)
    return found


def _framed(order: list[str], texts: dict[str, str], left_out: list[str], cut: list[str]) -> str:
    """The guidance as the run reads it, between markers that name its files."""
    # The preamble: Muxxy's rules win on how the run works; the repo's on how its code is written.
    lines = [prompts.render("guidance-start", files=", ".join(order)).text, prompts.render("guidance-preamble").text]
    if cut or left_out:
        missing = [
            prompts.render("guidance-cut", path=path, kb=str(LIMIT_BYTES // 1024)).text for path in cut
        ] + left_out
        lines.append(prompts.render("guidance-not-all", missing=", ".join(missing)).text)
    for path in order:
        lines += ["", f"=== {path} ===", texts[path].rstrip()]
    lines.append(prompts.render("guidance-end").text)
    return "\n".join(lines)
