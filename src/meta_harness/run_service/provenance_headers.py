"""Provenance headers: a comment at the top of each file a run created, saying which run made it.

The provenance line and trailers on what the meta-harness posts to a code host
or tracker are in provenance.py; this module covers the files a run adds.

The publish activity calls `apply` on the host, after the run has ended and
before it commits, with the files the run added to the repository (not the
ones it changed, renamed or deleted). `config/provenance.json` decides what
the header says and which files take one:

- `text` is the header, with `$run_id`, `$task_id`, `$goal_id`, `$candidate`
  and `$repo` filled in (`none` for one the run does not have). It may span
  lines. `$candidate` is the run's model by its name alone
  (display.model_name), since a file's reader knows no harness profile.
- `styles` maps a comment syntax to the file names and extensions written in
  it: one marker (`#`) is a line comment, two (`<!-- -->`) open and close a
  block. A file in no style gets no header: JSON, for one, has no comments.
  MDX takes `{/* */}`, since it does not accept an HTML comment.
- `skip` lists glob patterns of files that never take one, such as minified
  or generated files.
- `enabled` is the default; `repos` turns it on or off for one repo, and a
  goal's own `provenance` setting, when set, outranks both (`wanted`). A
  registered repo's own File headers, set on the Repos page's Settings tab
  (`file_headers` in its entry of the repos document), outranks the file.

A header goes after what must stay first: a `#!` line, a Python coding line,
an XML declaration, an HTML doctype, a Markdown file's front matter, or a
Dockerfile's parser directives (`# syntax=`, `# escape=`, `# check=`), which
Docker reads only ahead of every ordinary comment. A
blank line follows it. A file that already starts with the header keeps it as
it is, so a retried publish adds nothing twice. Binary files, files that are
not UTF-8, links and files over MAX_BYTES are left as they are.
"""

import json
import re
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from string import Template
from typing import Any

from meta_harness import display
from meta_harness.run_service.paths import REPO_ROOT

CONFIG_PATH = REPO_ROOT / "config" / "provenance.json"
PLACEHOLDERS = ("run_id", "task_id", "goal_id", "candidate", "repo")
# A file larger than this is left without a header: the host does not rewrite large files.
MAX_BYTES = 1_000_000
MAX_TEXT_CHARS = 500
# What a placeholder reads as when the run has no such thing, such as a task id for a run started by hand.
MISSING = "none"
MARKDOWN = {".md", ".mdx", ".markdown"}
CODING_LINE = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*[-\w.]+")
DOCKERFILES = {"Dockerfile", "Containerfile"}
# A Dockerfile parser directive Docker knows; an unknown one is an ordinary comment, which ends the directives.
DOCKER_DIRECTIVE = re.compile(r"^#[ \t]*(syntax|escape|check)[ \t]*=", re.IGNORECASE)


@dataclass(frozen=True)
class Context:
    """What a header may name about the run that created the file."""

    run_id: str
    # The run's pair, harness:<profile>/<engine>:<model>. A header names its model alone (`render`).
    candidate: str
    task_id: str = ""
    goal_id: str = ""
    repo: str = ""


def settings() -> dict[str, Any]:
    """config/provenance.json, read on each use. Its `enabled` and `text` are the defaults of File headers and File
    header text on the Advanced settings (config/advanced.py)."""
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def text_problems(text: Any, styles: dict[str, Any] | None = None) -> list[str]:
    """What is wrong with a header's words, each said after "text": what the file's check and a save of File header
    text both hold. styles: the comment syntaxes the words go in, the file's when left out."""
    if not isinstance(text, str) or not text.strip():
        return ["is missing or empty: write the header's words in it"]
    if len(text) > MAX_TEXT_CHARS:
        return [f"is longer than {MAX_TEXT_CHARS} characters"]
    template = Template(text)
    if not template.is_valid():
        return ["has a $ that names no placeholder; write $$ for a dollar sign"]
    unknown = [key for key in template.get_identifiers() if key not in PLACEHOLDERS]
    if unknown:
        return [f"names {', '.join(Template.delimiter + key for key in unknown)}; it may name {PLACEHOLDERS}"]
    if styles is None:
        try:
            styles = settings().get("styles")
        except (OSError, ValueError):
            styles = {}
    pairs = [syntax.split() for syntax in (styles if isinstance(styles, dict) else {})]
    return [
        f"holds {pair[1]!r}, which would end a {' '.join(pair)!r} comment early"
        for pair in pairs
        if len(pair) == 2 and pair[1] in text
    ]


def check_settings(config: dict[str, Any] | None = None) -> None:
    """Raises RuntimeError naming what is wrong with config/provenance.json."""
    name = CONFIG_PATH.name
    if config is None:
        try:
            config = settings()
        except (OSError, ValueError) as err:
            raise RuntimeError(f"{name}: not readable ({err})") from err
    if not isinstance(config, dict):
        raise RuntimeError(f"{name}: must be an object")
    if not isinstance(config.get("enabled"), bool):
        raise RuntimeError(f"{name}: enabled must be true or false")
    text = config.get("text")
    styles = config.get("styles")
    if problems := text_problems(text, styles if isinstance(styles, dict) else {}):
        raise RuntimeError(f"{name}: text {problems[0]}")
    repos = config.get("repos", {})
    if not isinstance(repos, dict) or not all(isinstance(on, bool) for on in repos.values()):
        raise RuntimeError(f"{name}: repos must map each repo to true or false")
    skip = config.get("skip", [])
    if not isinstance(skip, list) or not all(isinstance(pattern, str) and pattern for pattern in skip):
        raise RuntimeError(f"{name}: skip must be a list of glob patterns")
    styles = config.get("styles")
    if not isinstance(styles, dict) or not styles:
        raise RuntimeError(f"{name}: styles must map each comment syntax to its files")
    seen: dict[str, str] = {}
    for syntax, files in styles.items():
        markers = syntax.split()
        if len(markers) not in (1, 2):
            raise RuntimeError(f"{name}: style {syntax!r} must be one line marker or an opening and closing pair")
        if not isinstance(files, list) or not all(isinstance(f, str) and f for f in files):
            raise RuntimeError(f"{name}: style {syntax!r} must list file names or extensions")
        for kind in files:
            key = kind.lower() if kind.startswith(".") else kind
            if key in seen:
                raise RuntimeError(f"{name}: {kind} is in both the {seen[key]!r} and the {syntax!r} styles")
            seen[key] = syntax


def wanted(repo: str, goal_choice: bool | None = None, config: dict[str, Any] | None = None) -> bool:
    """Whether a run's new files in repo take a header: the goal's choice when it made one, else the repo's own
    File headers on the Repos page (its entry's `file_headers`), else the repo's in the file's `repos`, else File
    headers on the Advanced settings, whose default is the file's `enabled`. config: a configuration to read in
    place of the file and the Advanced settings, `enabled` included."""
    if goal_choice is not None:
        return goal_choice
    from meta_harness.planner import repos as registry

    own = registry.own_file_headers(repo)
    if own is not None:
        return own
    repos = (settings() if config is None else config).get("repos") or {}
    if repo in repos:
        return bool(repos[repo])
    if config is not None:
        return bool(config.get("enabled"))
    from meta_harness.config import advanced

    return bool(advanced.value("file_headers"))


def render(context: Context, config: dict[str, Any] | None = None) -> str:
    """The header's words for this run, placeholders filled in: File header text on the Advanced settings, whose
    default is the file's `text`, or config's `text` when a configuration is given."""
    if config is None:
        from meta_harness.config import advanced

        text = str(advanced.value("file_header_text"))
    else:
        text = config["text"]
    values = {key: getattr(context, key) or MISSING for key in PLACEHOLDERS}
    if context.candidate:
        values["candidate"] = display.model_name(context.candidate)
    return Template(text).substitute(values).strip()


def style_for(path: str, config: dict[str, Any] | None = None) -> tuple[str, str] | None:
    """The comment markers for a file, (open, close), close empty for a line comment; None when the file
    takes no header: in no style, or matched by `skip`."""
    config = settings() if config is None else config
    posix = PurePosixPath(path)
    if any(fnmatch(path, pattern) or fnmatch(posix.name, pattern) for pattern in config.get("skip") or []):
        return None
    for syntax, files in config["styles"].items():
        names = {f for f in files if not f.startswith(".")}
        suffixes = {f.lower() for f in files if f.startswith(".")}
        if posix.name in names or (posix.suffix and posix.suffix.lower() in suffixes):
            markers = syntax.split()
            return markers[0], markers[1] if len(markers) == 2 else ""
    return None


def header_lines(text: str, style: tuple[str, str]) -> list[str]:
    """The header as comment lines in a style."""
    opening, closing = style
    lines = text.splitlines()
    if not closing:
        return [f"{opening} {line}".rstrip() for line in lines]
    if len(lines) == 1:
        return [f"{opening} {lines[0]} {closing}"]
    return [opening, *lines, closing]


def _is_dockerfile(path: PurePosixPath) -> bool:
    return path.name in DOCKERFILES or path.suffix.lower() == ".dockerfile"


def _preamble(lines: list[str], path: PurePosixPath) -> int:
    """How many of a file's first lines must stay ahead of a header."""
    suffix = path.suffix.lower()
    if _is_dockerfile(path):
        kept = 0
        while kept < len(lines) and DOCKER_DIRECTIVE.match(lines[kept]):
            kept += 1
        return kept
    kept = 0
    if lines and lines[0].startswith("#!"):
        kept = 1
    if kept < len(lines) and kept < 2 and CODING_LINE.match(lines[kept]):
        kept += 1
    elif kept == 0 and len(lines) > 1 and CODING_LINE.match(lines[1]):
        # Python reads a coding declaration on line two after any comment or blank line, not only a shebang.
        first = lines[0].strip()
        if not first or first.startswith("#"):
            kept = 2
    if kept == 0 and lines:
        first = lines[0].lstrip().lower()
        if first.startswith("<?xml"):
            kept = 1
            if len(lines) > 1 and lines[1].lstrip().lower().startswith("<!doctype"):
                kept = 2
        elif first.startswith("<!doctype"):
            kept = 1
        elif suffix in MARKDOWN and lines[0].strip() == "---":
            closing = next((i for i, line in enumerate(lines[1:], 1) if line.strip() in ("---", "...")), None)
            if closing is not None:
                kept = closing + 1
    return kept


def stamped(content: str, path: str, header: list[str]) -> str | None:
    """content with the header added at its top, or None when it already starts with it."""
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    body = content[len(bom) :]
    newline = "\r\n" if "\r\n" in body else "\n"
    lines = body.splitlines(keepends=True)
    kept = _preamble([line.rstrip("\r\n") for line in lines], PurePosixPath(path))
    head, rest = "".join(lines[:kept]), "".join(lines[kept:])
    if head and not head.endswith("\n"):
        head += newline
    block = newline.join(header) + newline
    if rest.startswith(block):
        return None
    return bom + head + block + (newline + rest if rest else "")


def apply(workspace: Path, files: list[str], context: Context, config: dict[str, Any] | None = None) -> list[str]:
    """Adds the header to each of files, paths relative to workspace, that takes one. Returns the files that
    carry it afterwards, in order, ones that already did included."""
    text = render(context, config)
    config = settings() if config is None else config
    root = workspace.resolve()
    carried: list[str] = []
    for name in files:
        style = style_for(name, config)
        if style is None:
            continue
        path = workspace / name
        try:
            if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if len(data) > MAX_BYTES or b"\0" in data:
            continue
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        result = stamped(content, name, header_lines(text, style))
        if result is not None:
            path.write_bytes(result.encode("utf-8"))
        carried.append(name)
    return carried
