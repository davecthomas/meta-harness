"""Provenance: what the meta-harness says about each thing it writes on a code host or a tracker.

Every pull request description, review, comment, issue and commit the meta-harness writes carries where it
came from: the meta-harness version that wrote it, the kind of post, and as many of its goal, task, run,
model and operator as are known where it is written. A reader can tell from the post alone that a model
wrote it, which one, and which task in the console to open for the rest.

Text for people to read ends with one line, plain enough for any tracker to show as it is:

    Provenance: meta-harness 0.49.0; kind review; task t-12; model claude-opus-5-5

A commit ends with git trailers instead, which `git log --format=%(trailers)` reads:

    Meta-Harness-Version: 0.49.0
    Meta-Harness-Task: t-12
    Meta-Harness-Run: run-task-t-12:run-1

The line and the trailers name the model alone (display.model_name): a reader knows no harness profile. A post from
before that names the pair, harness:pi-review/claude:claude-opus-5-5, and `parse` and `parse_trailers` read both. The
event record keeps the pair (`payload`).

The line is added after the writing pass, so the pass never rewrites it, and `parse` reads it back.

A comment on a tracker where Muxxy signs in with a person's account (outbound/stages.py `says_posted_by`) ends with
one readable line instead, since the tracker shows that person as its author:

    Posted by Muxxy for task "Fix the login page" (https://<console>/tasks/t-12)

as a Markdown link, which the tracker's adapter converts.

The link carries the task's id. With only a goal it names the goal the same way, with neither only Muxxy, and with
no console address to link to it names the id. Nothing reads it back: Muxxy reads no comments of such a tracker.
"""

import re
from dataclasses import dataclass

import meta_harness
from meta_harness import console_links, display

PULL_REQUEST = "pull_request"
REVIEW = "review"
COMMENT = "comment"
ISSUE = "issue"
COMMIT = "commit"
KINDS = (PULL_REQUEST, REVIEW, COMMENT, ISSUE, COMMIT)

PREFIX = "Provenance:"
# Each field in the order the line and the trailers give it, with its trailer's name.
FIELDS = {
    "goal": "Meta-Harness-Goal",
    "task": "Meta-Harness-Task",
    "run": "Meta-Harness-Run",
    "model": "Meta-Harness-Model",
    "round": "Meta-Harness-Round",
    "by": "Meta-Harness-By",
    "filing": "Meta-Harness-Filing",
}
VERSION_TRAILER = "Meta-Harness-Version"
# The trailer GitHub reads a co-author from.
CO_AUTHOR_TRAILER = "Co-authored-by"
LINE = re.compile(r"^Provenance:[ \t]*meta-harness[ \t]+(\S+)(.*)$", re.MULTILINE)
# Who a comment under a person's account says posted it, and the line that says it (`posted_line`).
POSTED_BY = "Posted by Muxxy"
POSTED_LINE = re.compile(r"^Posted by Muxxy(?: for (?:task|goal) .+)?$", re.MULTILINE)
# What a name in the posted line is written with in place of what Markdown would read as code, a link or its end.
NAME_AS_WRITTEN = str.maketrans({'"': "'", "`": "'", "[": "(", "]": ")"})
TRAILER = re.compile(r"^(Meta-Harness-[A-Za-z]+):[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class Provenance:
    """Where one post came from. Empty fields are left out of what is written."""

    kind: str
    goal: str = ""
    task: str = ""
    run: str = ""
    model: str = ""
    round: int | None = None
    # The person a post speaks for, such as the author of a line comment from the console. On Muxxy's own repo their
    # email is written as their GitHub login (meta_harness/logins.py).
    by: str = ""
    # The mark of the filing an issue is (planner/filings.py): a second try of the work that files it finds it.
    filing: str = ""
    version: str = ""
    # Whom a merge commit credits beside its author, each as git names one, `name <address>` (merge_credit.py).
    co_authors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"provenance kind must be one of {', '.join(KINDS)}, not {self.kind!r}")

    def fields(self) -> dict[str, str]:
        """The version, then each known field, in order, as text with no line breaks or semicolons. The model is as
        the record holds it, with its harness profile: what people read comes from `written`."""
        values = {"version": self.version or meta_harness.__version__}
        for name in FIELDS:
            value = getattr(self, name)
            if value is not None and str(value).strip():
                values[name] = _clean(str(value))
        return values


def _clean(value: str) -> str:
    return " ".join(value.replace(";", ",").split())


def written(p: Provenance) -> dict[str, str]:
    """The fields as a post or a commit gives them to people: the model by its name alone."""
    values = p.fields()
    if "model" in values:
        values["model"] = display.model_name(values["model"])
    return values


def line(p: Provenance) -> str:
    """The provenance line for text people read."""
    values = written(p)
    parts = [f"meta-harness {values.pop('version')}", f"kind {p.kind}"]
    parts += [f"{name} {value}" for name, value in values.items()]
    return f"{PREFIX} {'; '.join(parts)}"


def stamp(text: str, p: Provenance) -> str:
    """The text with its provenance line at the end. A provenance line already at its end is replaced, so a
    text stamped twice carries one."""
    body = text.rstrip()
    last = body.rsplit("\n", 1)
    if LINE.fullmatch(last[-1].strip()):
        body = last[0].rstrip() if len(last) > 1 else ""
    return f"{body}\n\n{line(p)}" if body else line(p)


def subject(p: Provenance | None) -> tuple[str, str]:
    """What a posted line names: ("task", its id) when the post has a task, else ("goal", its id), else ("", "")."""
    for what in ("task", "goal"):
        named = _clean(getattr(p, what, "") or "")
        if named:
            return what, named
    return "", ""


def as_written(name: str) -> str:
    """A task's or a goal's name as a posted line quotes it: a double quote would end the quotes early and a backtick
    start code, so each reads as a single quote, and a bracket could start a link, so each reads as a parenthesis.
    Before the name is prepared (outbound/stages.py), so a credential redacted in it reads "[redacted]", as it does in
    the rest of the comment."""
    return " ".join(name.translate(NAME_AS_WRITTEN).split())


def posted_line(p: Provenance | None, name: str = "") -> str:
    """The line a comment posted under a person's account ends with: Muxxy as the one who posted it, and the task it
    is for, else its goal, by its name in quotes and a link to its page in the console. name: the name as it may be
    posted, `as_written` and then prepared (outbound/stages.py); none, or no console address to link to, names the
    id."""
    what, ident = subject(p)
    if not ident:
        return POSTED_BY
    link = console_links.page(what, ident)
    if not link:
        return f"{POSTED_BY} for {what} {ident}"
    # The name comes as written (`as_written`). The link is written as a Markdown link, which the tracker's adapter
    # converts, so the closing parenthesis is never taken as part of it.
    shown = " ".join(name.split())
    named = f'"{shown}"' if shown else ident
    return f"{POSTED_BY} for {what} {named} ([{link}]({link}))"


def sign(text: str, p: Provenance | None, name: str = "") -> str:
    """The text ending with its posted line (`posted_line`), and with no other: a posted line anywhere in it goes,
    as one in a part prepared on its own does, and so does a provenance line at its end. So a text signed twice, or
    made of signed parts, carries one."""
    from meta_harness.run_service import writing

    kept: list[str] = []
    lines = text.split("\n")
    # A posted line inside a code block is the block's text, and stays.
    fenced = {at for m in writing.FENCE.finditer(text) for at in _lines_of(text, m.start(), m.end())}
    for at, line in enumerate(lines):
        if at in fenced or not POSTED_LINE.fullmatch(line.strip()):
            kept.append(line)
        elif kept and not kept[-1].strip() and (at + 1 == len(lines) or not lines[at + 1].strip()):
            # The blank line that set it apart goes with it.
            kept.pop()
    # A text that began with a posted line begins with what came after it.
    body = "\n".join(kept).rstrip().lstrip("\n")
    while body:
        head, _, last = body.rpartition("\n")
        if not LINE.fullmatch(last.strip()):
            break
        body = head.rstrip()
    end = posted_line(p, name)
    return f"{body}\n\n{end}" if body else end


def _lines_of(text: str, start: int, end: int) -> range:
    """The numbers of the lines a span of the text covers, from the first to the last."""
    return range(text.count("\n", 0, start), text.count("\n", 0, max(start, end - 1)) + 1)


def trailers(p: Provenance) -> list[str]:
    """The provenance as git trailer lines, for a commit message."""
    values = written(p)
    found = [f"{VERSION_TRAILER}: {values.pop('version')}"]
    found += [f"{FIELDS[name]}: {value}" for name, value in values.items()]
    return found + [f"{CO_AUTHOR_TRAILER}: {author}" for author in p.co_authors]


def commit_message(message: str, p: Provenance, *more: str) -> str:
    """The commit message with the provenance trailers in its last paragraph, after any trailer lines given
    in more (such as `Version: fix`)."""
    block = "\n".join([*more, *trailers(p)])
    message = message.strip()
    return f"{message}\n\n{block}" if message else block


def parse(text: str) -> list[dict[str, str]]:
    """Each provenance line in the text, in order, as its fields: version, kind and the rest it names. The model is as
    the line has it: its name alone, or the pair in a line from before lines named the model alone."""
    found = []
    for match in LINE.finditer(text or ""):
        values = {"version": match.group(1).rstrip(";")}
        for part in match.group(2).split(";"):
            name, _, value = part.strip().partition(" ")
            if name and value.strip():
                values[name] = value.strip()
        found.append(values)
    return found


def summary_end(run_id: str) -> str:
    """The start of the opening run's record, immediately after the summary."""
    return f"\n## Run\n\n- Run: `{run_id}`"


def opening(description: str) -> dict[str, str]:
    """Which run opened a PR. A fix appended to someone else's description is not the opening post."""
    text = description.replace("\r\n", "\n")
    original = text.partition("\n## Fix round ")[0].partition("\n## Run for fix round ")[0]
    stamps = parse(original)
    if not stamps or stamps[-1].get("kind") != PULL_REQUEST:
        return {}
    stamp = stamps[-1]
    run = stamp.get("run")
    return stamp if run and summary_end(run) in original else {}


def parse_trailers(message: str) -> dict[str, str]:
    """A commit message's provenance trailers as fields: version and the rest it names. Empty when it has none. The
    model is as the trailer has it, as `parse` gives a line's."""
    names = {trailer: name for name, trailer in FIELDS.items()} | {VERSION_TRAILER: "version"}
    return {names[key]: value for key, value in TRAILER.findall(message or "") if key in names}


def payload(p: Provenance) -> dict[str, str]:
    """The provenance as an event payload's field, for the console: the kind with the fields written. The model
    stays the pair, as the event record keeps it, and the console names it alone."""
    return {"kind": p.kind, **p.fields()}
