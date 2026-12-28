"""Skills: packaged instructions, with the scripts and references they use, that a run's agent loads.

A skill is a directory in the usual shape: `SKILL.md`, whose frontmatter names the skill and says what it is for,
and the files beside it. The meta-harness keeps skills as a configuration kind, `skills`, so they are imported
once by an admin, versioned and rolled back like the rest, and available to every goal's runs. A harness profile
names the skills its runs load (`skills: [...]`); the run service sends their content with each run, and the
harness server loads exactly those, and nothing from the task's repo.

The document:

    {"skills": {"<name>": {"description": str, "source": {...}, "files": {"<path>": "<text>"}}}}

`source` says where the skill came from (`{"kind": "git", "url", "ref", "path", "commit"}`, `{"kind": "upload"}`
or `{"kind": "shipped"}`). Its content is stored with the version, so a run gets exactly what was approved,
whatever its source does later.

A locked skill is one the control plane itself depends on: it runs the skill's script in its own process, puts
the skill's text in its prompts, or blocks a pull request on what the skill finds (design-and-scope). So
what the skill holds is decided by a pull request, never by a save.
config/skills/locked.json names the locked skills. Each is always the shipped files, with `"locked": true`
in its source: a save that changes or removes one is refused, an import under its name is refused, and a
deploy sets the stored copy to the shipped files (store.sync_locked). Every other skill is imported, changed
and removed as an admin sees fit, and runs only inside a per-run sandbox, which holds no credential.

A skill may build on a locked one: `builds_on: <name>` in its frontmatter. Wherever it reaches a model, in a prompt
or in a run's skills, the shared skill's text comes first (composed). The shared skill may build on another, whose
text then follows it: every review skill builds on review-core, which builds on plain-finding. So rules several skills
share are written once.

This module checks a document, reads a skill from a directory or from a git repository, and lists what a
git repository offers an import: its branches and tags, and its directories that hold a SKILL.md. Nothing
here saves.
"""

import ipaddress
import json
import logging
import re
import socket
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import errors
from meta_harness import environment

log = logging.getLogger("meta_harness.settings")

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# What one skill may hold. A skill is instructions and small scripts; anything bigger is not one.
MAX_FILES = 200
MAX_FILE_BYTES = 256 * 1024
MAX_SKILL_BYTES = 2 * 1024 * 1024
# Only https: a git URL may name a local path or another protocol, which the planner's process must not read.
GIT_URL = re.compile(r"^https://[A-Za-z0-9.\-]+(:[0-9]+)?/[^\s]+$")
GIT_TIMEOUT_SECONDS = 60
# Directories never taken into a skill: version control and caches.
SKIPPED = {".git", "__pycache__", "node_modules", ".venv"}
# The file under config/skills/ that names the locked skills, and the locked skills a release renamed.
LOCKED_FILE = "locked.json"
# The skill whose rules.md holds the design and scope rules every change is held to: the rules Muxxy proposes to
# each repo's AGENTS.md (planner/lessons.py).
RULES_SKILL = "design-and-scope"
RULES_FILE = "rules.md"
# The frontmatter key that names the locked skill a skill builds on: its text comes first wherever the skill reaches
# a model (composed), so rules several skills share are written once.
BUILDS_ON = "builds_on"
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)


class SkillError(errors.YoursToFix, ValueError):
    """A skill that cannot be read or imported. The message says why."""


def skills_dir() -> Path:
    """The shipped skills, config/skills/<name>/, which seed the kind's first version."""
    return Path(environment.MH_SKILLS_DIR() or REPO_ROOT / "config" / "skills")


def locked() -> set[str]:
    """The names of the locked skills: those config/skills/locked.json lists that ship as a directory there.
    Empty when the file is missing or cannot be read: `check_locked` stops a service that starts so."""
    root = skills_dir()
    try:
        names = json.loads((root / LOCKED_FILE).read_text(encoding="utf-8")).get("locked")
    except (OSError, ValueError, AttributeError):
        return set()
    if not isinstance(names, list):
        return set()
    return {name for name in names if isinstance(name, str) and (root / name / "SKILL.md").is_file()}


def renamed() -> dict[str, str]:
    """The locked skills a release renamed, from config/skills/locked.json: {old name: new name}. A deploy moves each
    profile from the old name to the new one and drops the old skill (store.rename_skills). Only a pair whose new
    name is locked and whose old one is not counts. Empty when the file names none or cannot be read."""
    try:
        found = json.loads((skills_dir() / LOCKED_FILE).read_text(encoding="utf-8")).get("renamed") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(found, dict):
        return {}
    names = locked()
    return {
        old: new
        for old, new in found.items()
        if isinstance(old, str) and isinstance(new, str) and new in names and old not in names
    }


# A rule in rules.md: `- <the rule> <!-- <key> -->`. The key stays when the rule is reworded.
RULE_LINE = re.compile(r"^- (?P<text>\S.*?)\s*<!--\s*(?P<key>[a-z0-9][a-z0-9-]*)\s*-->\s*$")


def standard_rules() -> list[tuple[str, str]]:
    """The design and scope rules in the design-and-scope skill's rules.md, as (key, text): one per line that
    starts with `- `. Raises OSError when the file cannot be read, and ValueError for a rule with no key or a key
    used twice: lessons.check_settings stops the planner then."""
    text = (skills_dir() / RULES_SKILL / RULES_FILE).read_text(encoding="utf-8")
    found: list[tuple[str, str]] = []
    for line in text.splitlines():
        if not line.startswith("- "):
            continue
        match = RULE_LINE.match(line)
        if match is None:
            raise ValueError(f"a rule with no key: {line[:80]!r}. End it with its key, such as <!-- whole-task -->")
        if match["key"] in {key for key, _ in found}:
            raise ValueError(f"the key {match['key']} names two rules. Give each rule its own key")
        found.append((match["key"], match["text"]))
    return found


def _split(text: str) -> tuple[str, str]:
    """A SKILL.md's frontmatter, with its fences ("" when it has none), and the text after it."""
    match = _FRONTMATTER.match(text)
    head = match.group(0) if match else ""
    return head, text[len(head) :].strip()


def builds_on(text: str) -> str:
    """The skill a SKILL.md builds on (`builds_on:` in its frontmatter), or "" when it names none."""
    return frontmatter(text).get(BUILDS_ON, "")


def _shipped(name: str) -> str:
    """A shipped skill's SKILL.md as written.

    Raises:
        OSError: It cannot be read.
    """
    return (skills_dir() / name / "SKILL.md").read_text(encoding="utf-8")


def _bases(text: str) -> Iterator[str]:
    """The skills a SKILL.md builds on, nearest first: the one it names, then the one that skill names, and so on.
    Each name comes before its file is read, so a caller can refuse one that is not locked.

    Raises:
        SkillError: The skills build on each other in a circle.
        OSError: One of them cannot be read.
    """
    seen = [frontmatter(text).get("name", "")]
    while base := builds_on(text):
        seen.append(base)
        if base in seen[:-1]:
            raise SkillError(
                f"these skills build on each other in a circle: {', '.join(seen)}. Take the {BUILDS_ON} line out of one"
            )
        yield base
        text = _shipped(base)


def composed(text: str) -> str:
    """A SKILL.md's text with the text of each skill it builds on put first, after the frontmatter, so whoever reads
    the skill reads the shared rules too and no skill holds a copy of them. Its own text when it builds on none.
    The nearest skill comes first, then the one that builds on, then the skill's own text: a review reads the rules
    of every review, then how to word a finding, then what to look for in its subject. A skill it builds on is always
    the shipped file, never a stored copy: only a locked skill can be one (skill_errors), so a pull request decides
    what it says. Both ways a skill reaches a model take it from here: a prompt (shipped_text) and a run's skills
    (for_run).

    Raises:
        SkillError: The skills build on each other in a circle.
        OSError: A skill it builds on cannot be read.
    """
    shared = [_split(_shipped(base))[1] for base in _bases(text)]
    if not shared:
        return text
    head, own = _split(text)
    return head + "\n" + "\n\n".join([*shared, own]) + "\n"


def shipped_text(name: str) -> str:
    """A shipped skill's text, without its frontmatter, with the text of each skill it builds on first (composed):
    what a model is given. Never the stored copy: the control plane puts this in a prompt, so a pull request decides
    what it says (the skill is locked).

    Raises:
        SkillError: The skills it builds on build on each other in a circle.
        OSError: The file, or one it builds on, cannot be read.
    """
    return _split(composed(_shipped(name)))[1]


def check_locked(needed: list[str]) -> None:
    """Raises RuntimeError when config/skills/locked.json is unusable, or does not lock a skill the control
    plane depends on, or a skill one of those builds on, or when those build on each other in a circle. needed:
    the names of those skills."""
    path = skills_dir() / LOCKED_FILE
    try:
        names = json.loads(path.read_text(encoding="utf-8")).get("locked")
    except (OSError, ValueError, AttributeError) as err:
        raise RuntimeError(f'{path}: cannot be read ({err}). It holds {{"locked": ["<skill name>", ...]}}') from err
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise RuntimeError(f'{path}: locked must be a list of skill names, such as {{"locked": ["{needed[0]}"]}}')
    absent = sorted(name for name in names if not (skills_dir() / name / "SKILL.md").is_file())
    if absent:
        raise RuntimeError(
            f"{path}: locks {', '.join(absent)}, which config/skills/ does not hold. Add the skill's directory "
            "there, or take the name out of the list"
        )
    unlocked = sorted(set(needed) - set(names))
    if unlocked:
        raise RuntimeError(
            f"{path}: {', '.join(unlocked)} must be locked, since Muxxy runs its script and puts its text in "
            "prompts. Add the name to the list"
        )
    for name in needed:
        above = name
        try:
            for base in _bases(_shipped(name)):
                if base not in names:
                    raise RuntimeError(
                        f"{path}: {base} must be locked, since {above} builds on it and Muxxy puts {above}'s text in "
                        "prompts. Add the name to the list"
                    )
                above = base
        except SkillError as err:
            raise RuntimeError(f"{skills_dir()}: {err}") from err


def locked_errors(skills: dict[str, Any]) -> list[str]:
    """What a skills document does to the locked skills that it may not: change one, remove one, or call
    another skill locked. A renamed skill keeps its old locked copy until the deploy drops it."""
    names = locked()
    reasons = []
    if names:
        shipped = seed_skills()["skills"]
        for name in sorted(names):
            if skills.get(name) != shipped[name]:
                did = "changed" if name in skills else "removed"
                reasons.append(
                    f"{name} is locked and cannot be {did} here: Muxxy runs its script and uses its text. Leave it "
                    f"as it is, and change it with a pull request to config/skills/{name}/"
                )
    for name, skill in skills.items():
        source = skill.get("source") if isinstance(skill, dict) else None
        if name not in names and name not in renamed() and isinstance(source, dict) and source.get("locked"):
            reasons.append(
                f"{name}: only a skill named in config/skills/{LOCKED_FILE} can be locked. Remove locked from its source"
            )
    return reasons


def frontmatter(text: str) -> dict[str, str]:
    """The SKILL.md frontmatter's top-level `key: value` lines, unquoted. Empty when there is none."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    found = {}
    for line in text[3:end].splitlines():
        key, colon, value = line.partition(":")
        if colon and key and not key.startswith((" ", "\t")):
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] == '"':
                # A double-quoted YAML string: its quotes go, and its escaped quotes are quotes.
                value = value[1:-1].replace('\\"', '"')
            found[key.strip()] = value.strip("'")
    return found


def _safe(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith("/") and ".." not in parts and "\\" not in path


def skill_errors(name: str, skill: Any) -> list[str]:
    """What is wrong with one skill."""
    if not NAME.match(name):
        return [f"{name}: a skill's name is lowercase letters, digits and hyphens, at most 63"]
    if not isinstance(skill, dict):
        return [f"{name}: a skill is an object"]
    files = skill.get("files")
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        return [f"{name}: files must map each path to its text"]
    reasons = []
    if "SKILL.md" not in files:
        reasons.append(f"{name}: add a SKILL.md; every skill needs one")
    else:
        head = frontmatter(files["SKILL.md"])
        if head.get("name") != name:
            reasons.append(f"{name}: its SKILL.md names it {head.get('name')!r}; the two must match")
        if not head.get("description"):
            reasons.append(f"{name}: its SKILL.md has no description, which is how an agent knows when to use it")
        base = head.get(BUILDS_ON)
        if base and (base == name or base not in locked()):
            reasons.append(
                f"{name}: its SKILL.md builds on {base}, which is not a skill Muxxy ships locked. Name a locked "
                f"skill on its {BUILDS_ON} line, or take the line out"
            )
    if not isinstance(skill.get("description"), str) or not skill.get("description"):
        reasons.append(f"{name}: description is required")
    if len(files) > MAX_FILES:
        reasons.append(f"{name}: {len(files)} files is more than a skill may hold ({MAX_FILES})")
    unsafe = sorted(path for path in files if not _safe(path))
    if unsafe:
        reasons.append(
            f"{name}: these paths leave the skill: {', '.join(unsafe[:5])}. Give each file a relative path inside it"
        )
    big = sorted(path for path, text in files.items() if len(text.encode()) > MAX_FILE_BYTES)
    if big:
        reasons.append(
            f"{name}: files over {MAX_FILE_BYTES // 1024} KB: {', '.join(big[:5])}. Make them smaller, or leave them out"
        )
    total = sum(len(text.encode()) for text in files.values())
    if total > MAX_SKILL_BYTES:
        reasons.append(
            f"{name}: {total // 1024} KB in all is more than a skill may hold ({MAX_SKILL_BYTES // 1024} KB)"
        )
    return reasons


def check_skills(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    """Problems with a skills document, given the other kinds' active documents: a skill a harness profile
    names cannot go."""
    skills = document.get("skills")
    if not isinstance(skills, dict):
        return ["skills must be an object of skills, by name"]
    reasons = []
    for name, skill in skills.items():
        reasons += skill_errors(name, skill)
    reasons += locked_errors(skills)
    profiles = (others.get("profiles") or {}).get("profiles", {})
    for profile, spec in profiles.items():
        for name in (spec or {}).get("skills") or []:
            if name not in skills:
                reasons.append(f"harness profile {profile} names skill {name}: remove it from the profile first")
    return reasons


def read_dir(root: Path) -> dict[str, str]:
    """Every text file under a skill's directory, by its path relative to it.

    Raises:
        SkillError: A file is not text, or the directory holds more than a skill may.
    """
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in SKIPPED for part in relative.parts) or path.is_symlink() or not path.is_file():
            continue
        if len(files) >= MAX_FILES:
            raise SkillError(
                f"{root.name} holds more than {MAX_FILES} files, more than a skill may. Pick a directory with fewer"
            )
        try:
            files[relative.as_posix()] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as err:
            raise SkillError(
                f"{relative.as_posix()} is not text, and a skill holds text files only. Remove it from the directory"
            ) from err
    return files


def from_files(files: dict[str, str], source: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """A skill from its files: its name and its entry for the document.

    Raises:
        SkillError: There is no SKILL.md, or it names no skill.
    """
    if "SKILL.md" not in files:
        raise SkillError("the skill has no SKILL.md. Add one at the top of its directory")
    head = frontmatter(files["SKILL.md"])
    name = head.get("name") or ""
    if not name:
        raise SkillError("its SKILL.md names no skill. Add a `name:` line to its frontmatter")
    skill = {"description": head.get("description") or "", "source": source, "files": files}
    reasons = skill_errors(name, skill)
    if reasons:
        raise SkillError("; ".join(reasons))
    return name, skill


def seed_skills() -> dict[str, Any]:
    """The shipped skills, each a directory under config/skills/, as the kind's first version."""
    found: dict[str, Any] = {}
    root = skills_dir()
    if root.is_dir():
        names = locked()
        for directory in sorted(p for p in root.iterdir() if p.is_dir() and (p / "SKILL.md").is_file()):
            name, skill = from_files(read_dir(directory), {"kind": "shipped"})
            if name in names:
                skill["source"] = {"kind": "shipped", "locked": True}
            found[name] = skill
    return {"skills": found}


def _private_address(host: str) -> str | None:
    """An address the host's name resolves to that is not a public one (private, loopback, link-local, such as
    the cloud's metadata server), or None. A name that does not resolve is left for git to report."""
    try:
        found = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return None
    for *_, sockaddr in found:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            return str(address)
    return None


def _check_url(url: str) -> None:
    """Refuses a git URL that is not https on a public host by name.

    Raises:
        SkillError: The URL is not https, or its host is an address, a private name or resolves inside a network.
    """
    host = url.split("/")[2].split(":")[0].lower() if GIT_URL.match(url) else ""
    # A public git host by name: never an address, this machine or a private network's name.
    private = not re.search(r"[a-z]", host) or "." not in host or host.endswith((".internal", ".local", ".localhost"))
    if not host or private:
        raise SkillError("import a skill from an https:// git URL on a public host, such as github.com")
    if inside := _private_address(host):
        raise SkillError(
            f"{host} is at {inside}, an address inside a private network. Import the skill from a public git "
            "host, such as github.com"
        )


def _git(command: list[str], url: str, ref: str | None) -> str:
    """A git command's output. It never asks for a password and never follows a redirect: a public host must
    not send it on to an address inside the network.

    Raises:
        SkillError: git failed or took too long; the message says which, with git's last line.
    """
    env = environment.for_child({"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"})
    env |= {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.followRedirects", "GIT_CONFIG_VALUE_0": "false"}
    try:
        return subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, env=env
        ).stdout
    except subprocess.TimeoutExpired as err:
        raise SkillError(f"reading {url} took longer than {GIT_TIMEOUT_SECONDS} seconds. Try again") from err
    except subprocess.CalledProcessError as err:
        reason = (err.stderr or "").strip().splitlines()[-1:] or ["git failed"]
        raise SkillError(f"could not read {url}{f' at {ref}' if ref else ''}: {reason[0]}") from err


def _clone(url: str, ref: str | None, clone: Path, *, files: bool) -> None:
    """A shallow clone of one branch or tag. files=False takes the tree without the files' contents."""
    command = ["git", "clone", "--quiet", "--depth", "1", "--no-tags", "--single-branch"]
    command += [] if files else ["--filter=blob:none", "--no-checkout"]
    command += ["--branch", ref] if ref else []
    _git([*command, "--", url, str(clone)], url, ref)


def from_git(url: str, ref: str | None, path: str | None) -> tuple[str, dict[str, Any]]:
    """A skill read from a directory of a git repository at a branch, tag or commit, as of now. The commit it
    was read at is kept in its source, so the import says exactly what was taken.

    Raises:
        SkillError: The URL is not https, the repository or ref cannot be read, or the path holds no skill.
    """
    _check_url(url)
    if path and not _safe(path):
        raise SkillError("give a path relative to the repository's top, inside the repository")
    with tempfile.TemporaryDirectory(prefix="mh-skill-") as work:
        clone = Path(work) / "repo"
        _clone(url, ref, clone, files=True)
        commit = _git(["git", "-C", str(clone), "rev-parse", "HEAD"], url, ref).strip()
        root = (clone / path) if path else clone
        if not (root / "SKILL.md").is_file():
            raise SkillError(
                f"{path or 'the repository top'} holds no SKILL.md. Pick the directory that holds the skill's SKILL.md"
            )
        source = {"kind": "git", "url": url, "ref": ref or "", "path": path or "", "commit": commit}
        return from_files(read_dir(root), source)


def git_source(url: str, ref: str | None) -> dict[str, Any]:
    """What a git repository offers an import, as of now: its branches and tags, its default branch, and the
    directories that hold a SKILL.md at ref (the default branch when None), by their path in the repository.
    A SKILL.md at the top is not listed, since an empty path reads it.
    Every one is listed: a list cut short would make the import refuse a name the repository has.

    Raises:
        SkillError: The URL is not https on a public host, the repository cannot be read, or it has no such ref.
    """
    _check_url(url)
    listed = _git(["git", "ls-remote", "--symref", "--", url, "HEAD", "refs/heads/*", "refs/tags/*"], url, None)
    branches: set[str] = set()
    tags: set[str] = set()
    default = None
    for line in listed.splitlines():
        head, _, name = line.partition("\t")
        if head.startswith("ref: refs/heads/") and name == "HEAD":
            default = head.removeprefix("ref: refs/heads/")
        elif name.startswith("refs/heads/"):
            branches.add(name.removeprefix("refs/heads/"))
        elif name.startswith("refs/tags/"):
            tags.add(name.removeprefix("refs/tags/").removesuffix("^{}"))
    ref = ref or None
    if ref and ref not in branches and ref not in tags:
        raise SkillError(f"{url} has no branch or tag named {ref}. Pick one of its branches or tags")
    paths: list[str] = []
    if branches or tags:
        with tempfile.TemporaryDirectory(prefix="mh-skill-") as work:
            clone = Path(work) / "repo"
            _clone(url, ref, clone, files=False)
            tree = _git(["git", "-C", str(clone), "ls-tree", "-r", "-z", "--name-only", "HEAD"], url, ref)
        for name in tree.split("\0"):
            parts = PurePosixPath(name).parts
            if len(parts) > 1 and parts[-1] == "SKILL.md" and not SKIPPED.intersection(parts):
                paths.append("/".join(parts[:-1]))
    return {
        "branches": sorted(branches),
        "tags": sorted(tags),
        "default_branch": default,
        "ref": ref or default,
        "paths": sorted(paths),
    }


def for_run(skills: dict[str, Any], names: list[str]) -> list[dict[str, Any]]:
    """The skills a run loads, as the harness server takes them: each one's name and files, its SKILL.md with the
    text of each skill it builds on first (composed), as a prompt gives it. A renamed skill's old name loads the new
    one (renamed), since a running task keeps the profile it was routed with. A name the document still lacks is
    left out, with an error that names it.

    Raises:
        SkillError: The skills one builds on build on each other in a circle.
        OSError: A skill builds on one that cannot be read.
    """
    moves = renamed()
    wanted: list[str] = []
    for name in names:
        # The old copy stays loaded while the stored skills lack the new one: store.rename_skills logs why.
        new = moves.get(name)
        if new and (new in skills or name not in skills):
            name = new
        if name not in wanted:
            wanted.append(name)
    missing = [name for name in wanted if name not in skills]
    if missing:
        log.error(
            "a run's profile names skills the configuration lacks: %s. The run goes on without them. Import them "
            "on the Skills page, or take them off the profile",
            ", ".join(missing),
            extra={"problem": "setup", "fix_at": "config:skills"},
        )
    loaded = []
    for name in wanted:
        if name in skills:
            files = skills[name]["files"]
            if builds_on(files.get("SKILL.md", "")):
                files = {**files, "SKILL.md": composed(files["SKILL.md"])}
            loaded.append({"name": name, "files": files})
    return loaded
