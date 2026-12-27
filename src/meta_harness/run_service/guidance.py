"""The repository's guidance a run follows: its AGENTS.md files, read at the task's base commit
(docs/technical-design.md, "Repository guidance").

A run gets the root AGENTS.md and the AGENTS.md of each folder on the way to the task's paths, its `Paths:` lines.
A folder with no AGENTS.md gives its CLAUDE.md. The text comes from the commit the task's branch started from, so a
task that edits AGENTS.md does not change its own instructions. It is read from the clone the run already has, with
no call to the code host. The harness puts it at the end of the run's system prompt, after Muxxy's own rules, with
the lines that say whose rules win where.

A coding run whose task holds the repo's claim is also asked to write the root file: the file itself when the repo has
none, and the rules the planner has for it (planner/repo_rules.py). A rule people decided is in force before the file
says it, so every run is given it with the guidance until then.
"""

import asyncio

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from temporalio import activity

from meta_harness import clients, db, prompts
from meta_harness.issue_text import issue_paths
from meta_harness.planner import repo_rules
from meta_harness.run_service import events
from meta_harness.run_service.shared import HarnessRequest
from meta_harness.work import Work

# The most guidance a run carries, in bytes of the files' text. This repo's own AGENTS.md is about 13 KB.
LIMIT_BYTES = 32 * 1024
NAMES = ("AGENTS.md", "CLAUDE.md")
# The version of guidance_write_asked an ask is recorded at: v2 names the decisions (events/types.py).
ASK_VERSION = 2


@dataclass(frozen=True)
class Rule:
    """One rule of the repo as the planner gives it to a run. A rule Muxxy learned says the tasks it came from. A rule
    people decided says its decision, the heading it goes under and the lines of the file it takes the place of."""

    text: str
    origin: str = repo_rules.LEARNED
    tasks: tuple[str, ...] = ()
    decision: str = ""
    title: str = ""
    heading: str = ""
    lines: tuple[str, ...] = ()

    @classmethod
    def read(cls, row: dict[str, Any]) -> "Rule":
        """A rule from the planner's answer. One that names no origin is from a planner that had learned ones only."""
        return cls(
            text=row["text"],
            origin=row.get("origin") or repo_rules.LEARNED,
            tasks=tuple(row.get("tasks") or ()),
            decision=row.get("decision") or "",
            title=row.get("title") or "",
            heading=row.get("heading") or "",
            lines=tuple(row.get("lines") or ()),
        )


def _learned(rule: Rule) -> str:
    return f"- {rule.text} (from {', '.join(rule.tasks)})" if rule.tasks else f"- {rule.text}"


def _decided(rule: Rule) -> str:
    said = [prompts.render("guidance-decision", rule=rule.text, title=rule.title)]
    if rule.heading:
        said.append(prompts.render("guidance-decision-under", heading=rule.heading))
    said += [prompts.render("guidance-decision-over", line=line) for line in rule.lines]
    # Under the rule's own line, so they read as facts about it. A prompt is given without its outer spaces.
    return "\n  ".join(part.text for part in said)


class Kind(NamedTuple):
    """How a run is asked to write one kind of rule. name: what the run's log calls it. asks: the prompt over the
    rules. line: how one reads."""

    name: str
    asks: str
    line: Callable[[Rule], str]


# Each kind of rule by its origin, in the order a run is asked for them.
KINDS = {
    repo_rules.DECIDED: Kind("decided", "guidance-decisions", _decided),
    repo_rules.STANDARD: Kind("standard", "guidance-standards", lambda rule: f"- {rule.text}"),
    repo_rules.LEARNED: Kind("learned", "guidance-rules-v2", _learned),
}


def _by_kind(rules: Sequence[Rule]) -> list[tuple[Kind, list[Rule]]]:
    """The rules under their kinds, each kind that has any."""
    sorted_out = [(kind, [rule for rule in rules if rule.origin == origin]) for origin, kind in KINDS.items()]
    return [(kind, mine) for kind, mine in sorted_out if mine]


def add() -> str:
    """What a coding run in a repo with no AGENTS.md or CLAUDE.md at its root is asked, when its task holds the
    claim (config/prompts/guidance-add.txt)."""
    return f"{prompts.render('guidance-add').text}\n{prompts.render('guidance-end').text}"


def write_ask(missing: bool, rules: Sequence[Rule], file: str = "AGENTS.md") -> str:
    """What a coding run is asked to write into the repo's root guidance file, `file`: an AGENTS.md when the repo
    has none, the rules people decided, Muxxy's standard design and scope rules the repo has not been offered yet, and
    the rules Muxxy learned from earlier work there."""
    if not rules:
        return add() if missing else ""
    file = "AGENTS.md" if missing else file
    start = prompts.render("guidance-add") if missing else prompts.render("guidance-rules-start-v2", file=file)
    lines = [start.text]
    for kind, mine in _by_kind(rules):
        lines += [prompts.render(kind.asks, file=file).text, *(kind.line(rule) for rule in mine)]
    lines.append(prompts.render("guidance-end").text)
    return "\n".join(lines)


def asked(run_id: str, file: str, missing: bool, rules: Sequence[Rule]) -> dict[str, Any]:
    """The guidance_write_asked event's payload, at ASK_VERSION: what the run was asked to write."""
    of = {origin: [rule for rule in rules if rule.origin == origin] for origin in KINDS}
    return {
        "run_id": run_id,
        "file": file,
        "missing": missing,
        "learned": [{"text": rule.text, "tasks": list(rule.tasks)} for rule in of[repo_rules.LEARNED]],
        "standard": [rule.text for rule in of[repo_rules.STANDARD]],
        "decisions": [{"id": rule.decision, "title": rule.title, "text": rule.text} for rule in of[repo_rules.DECIDED]],
    }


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
    # The text of each file, in the order the run reads them.
    texts: dict[str, str] = field(default_factory=dict)
    # The root file as read, for the planner's check of the rules Muxxy added to it. Empty when there is none.
    root_path: str = ""
    root_blob: str = ""
    root_text: str = ""

    @property
    def text(self) -> str:
        """The guidance as the run reads it, empty when the repo has none."""
        return self.told()

    def told(self, decided: Sequence[Rule] = ()) -> str:
        """The guidance as the run reads it, between markers that name its files, with the rules people decided that
        the root file does not say yet. Empty when there is neither."""
        if not self.texts and not decided:
            return ""
        # The preamble: Muxxy's rules win on how the run works; the repo's on how its code is written.
        named = ", ".join(self.texts) or "decided rules"
        lines = [prompts.render("guidance-start", files=named).text, prompts.render("guidance-preamble").text]
        if self.cut or self.left_out:
            cut = [prompts.render("guidance-cut", path=path, kb=str(LIMIT_BYTES // 1024)).text for path in self.cut]
            lines.append(prompts.render("guidance-not-all", missing=", ".join([*cut, *self.left_out])).text)
        for path, text in self.texts.items():
            lines += ["", f"=== {path} ===", text.rstrip()]
        if decided:
            lines += ["", prompts.render("guidance-decided", file=self.root_path or "AGENTS.md").text]
            lines += [_decided(rule) for rule in decided]
        lines.append(prompts.render("guidance-end").text)
        return "\n".join(lines)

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
    found.texts = {path: texts[path] for path in order}
    return found


class Ask(NamedTuple):
    """What a coding run is asked to write into the root file: the words it reads, and the rules in them."""

    text: str = ""
    rules: Sequence[Rule] = ()


async def ask_to_write(tag: str, request: HarnessRequest, found: Guidance) -> Ask:
    """What a coding run is asked to write into AGENTS.md, when its task holds the repo's claim: the file itself
    when the repo has none, and the rules the planner has for it (planner/repo_rules.py). Recorded on the task as
    guidance_write_asked, so Agent Chat can say which rules a change to the file came from."""
    if not request.adds_guidance or not request.task_id:
        return Ask()
    waiting = await _waiting(tag, request.repo, found, request.task_id)
    # The rules go into the root file the run read, AGENTS.md or CLAUDE.md, so a repo's own file keeps speaking
    # for it; a repo with neither gets an AGENTS.md.
    missing = not found.root_path
    file = found.root_path or "AGENTS.md"
    if not missing and not waiting:
        return Ask()
    try:
        claimed = await asyncio.to_thread(claim, request.repo, request.task_id, request.run_id, _ended)
    except Exception as err:  # noqa: BLE001 - a later coding run asks again
        activity.logger.warning(
            "%s could not claim adding %s's AGENTS.md: %s", tag, request.repo, err, extra={"problem": "work"}
        )
        return Ask()
    if not claimed:
        print(f"{tag} another task is writing {request.repo}'s AGENTS.md", flush=True)
        return Ask()
    rules: list[Rule] = []
    if waiting:
        try:
            taken = await asyncio.to_thread(
                lambda: clients.planner().repo_guidance_take(request.repo, request.task_id, [r["id"] for r in waiting])
            )
            rules = [Rule.read(row) for row in taken]
        except Exception as err:  # noqa: BLE001 - a later coding run is given them
            activity.logger.warning(
                "%s could not take %s's waiting rules: %s", tag, request.repo, err, extra={"problem": "work"}
            )
    if not missing and not rules:
        return Ask()
    adding = [f"{len(mine)} {kind.name} rule{'s' if len(mine) != 1 else ''}" for kind, mine in _by_kind(rules)]
    print(
        f"{tag} the run writes {request.repo}'s {file}" + (f", adding {' and '.join(adding)}" if adding else ""),
        flush=True,
    )
    # A task sent back with no pull request numbers its runs from 1 again, so the workflow run is in the event id.
    again = activity.info().workflow_run_id if activity.in_activity() else None
    try:
        await asyncio.to_thread(
            events.append,
            "guidance_write_asked",
            asked(request.run_id, file, missing, rules),
            schema_version=ASK_VERSION,
            task_id=request.task_id,
            run_id=request.run_id,
            event_id=events.stable_id(request.run_id, "guidance_write_asked", since=again),
        )
    except Exception as err:  # noqa: BLE001 - the run is still asked; only the record of it is missing
        activity.logger.warning(
            "%s could not record the rules the run is asked to write: %s", tag, err, extra={"problem": "work"}
        )
    return Ask(write_ask(missing, rules, file), rules)


def _ended(task_id: str) -> bool:
    """Whether a task has ended, merged or not, so its claim on a repo's AGENTS.md passes on. A task that cannot be
    read keeps it."""
    from meta_harness.tasks.store import TERMINAL

    try:
        return str(clients.tasks().get(task_id).get("status") or "") in TERMINAL
    except Exception:  # noqa: BLE001 - asked again on the next coding run
        return False


async def _waiting(tag: str, repo: str, found: Guidance, task_id: str) -> list[dict]:
    """Tells the planner the repo's AGENTS.md as this coding run read it, and returns the rules waiting to go in,
    with the ones already proposed with the run's task. None when no planner is set, as in a run service on its
    own, or it cannot be reached."""
    if not clients.has_key():
        return []
    try:
        return await asyncio.to_thread(
            lambda: clients.planner().repo_guidance_seen(
                repo, found.root_blob, found.root_text, task_id, found.root_path
            )
        )
    except Exception as err:  # noqa: BLE001 - the run goes on; the next coding run tells it again
        activity.logger.warning(
            "%s could not tell the planner %s's AGENTS.md: %s", tag, repo, err, extra={"problem": "work"}
        )
        return []


async def decided(tag: str, repo: str, found: Guidance, writing: Sequence[Rule] = ()) -> list[Rule]:
    """The rules people decided for the repo that this run's copy of the root file does not say, less the ones the run
    is asked to write (writing), which it reads there. None when the planner cannot be asked: the run goes on
    without them, as it does without the rest of its guidance."""
    if not clients.has_key():
        return []
    try:
        rows = await asyncio.to_thread(lambda: clients.planner().repo_guidance_decided(repo))
    except Exception as err:  # noqa: BLE001 - the run can still do its task
        activity.logger.warning(
            "%s could not read the rules people decided for %s: %s", tag, repo, err, extra={"problem": "work"}
        )
        return []
    known = {rule.text for rule in writing}
    rules = [rule for rule in map(Rule.read, rows) if rule.text not in known]
    return [rule for rule in rules if not repo_rules.settled(found.root_text, rule.text, rule.lines)]
