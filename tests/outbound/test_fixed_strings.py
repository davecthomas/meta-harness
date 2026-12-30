"""The strings this code writes for people are held to the rules its models are held to.

The outbound pipeline's deslop stage looks only at model-written text: a fixed string in this code is posted
as it is. So the same scanner reads those strings here, in CI, where a finding fails the change that wrote
it. Every string of three words or more under src/ and console/src is scanned, each as one line, and a hit
the scanner decides by itself is a finding, as in the writing pass (run_service/writing.py).

Left out: docstrings, SQL, schema migrations, test files, and the strings written for a model to read (a
prompt, a response schema's descriptions), which MODEL_FACING names. A long sentence that tells a model
what to do is no fault of style a person meets.
"""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from meta_harness import prompts
from meta_harness.config import skills
from meta_harness.health import event_checks
from meta_harness.run_service import writing

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "meta_harness"
CONSOLE = ROOT / "console" / "src"
MIN_WORDS = 3
# A top-level name that holds text for a model, wherever it is: a prompt, or a response schema.
MODEL_NAME = re.compile(r"prompt|schema", re.IGNORECASE)
# The other top-level names whose strings a model reads and no person does, by file. "*" is the whole file.
MODEL_FACING: dict[str, set[str]] = {
    # The scripted model of the zero-cost end-to-end check.
    "run_service/fake_gateway.py": {"*"},
    # What each path a sysadmin merges holds, for the security review's prompt and the planning run's.
    "run_service/activities.py": {"HELD_PATHS"},
    # A shell script an image runs.
    "config/programs.py": {"LIST_SCRIPT"},
}
SQL = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|WITH|CREATE|ALTER|DROP|LOCK|NOTIFY|LISTEN|SET)\b")
# A query to GitHub's GraphQL API (code_hosts/github.py), which no person reads.
GRAPHQL = re.compile(r"^\s*(query|mutation)\s*[({]")
# What a string's computed parts are scanned as: one plain word.
FILLED = "X"


def _top_level_name(node: ast.stmt) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
    return next((t.id for t in targets if isinstance(t, ast.Name)), "")


def _docstrings(tree: ast.Module) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _spoken_phrases(tree: ast.Module) -> set[int]:
    """The strings passed as `phrases` to a `Spoken(...)` call, by keyword or as the second positional argument.
    They are what a person would say, so the scan does not judge them."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "Spoken":
            given = [kw.value for kw in node.keywords if kw.arg == "phrases"] + node.args[1:2]
            found |= {id(n) for value in given for n in ast.walk(value) if isinstance(n, (ast.Constant, ast.JoinedStr))}
    return found


def _strings(node: ast.AST, skip: set[int]) -> list[tuple[int, str]]:
    """Each string under node with its line: a plain one as it is, an f-string whole, its computed parts
    filled in, so a sentence is scanned as the sentence a person reads."""
    if isinstance(node, ast.JoinedStr):
        parts = [str(v.value) if isinstance(v, ast.Constant) else FILLED for v in node.values]
        return [(node.lineno, "".join(parts))]
    if isinstance(node, ast.Constant):
        return [(node.lineno, node.value)] if isinstance(node.value, str) and id(node) not in skip else []
    return [found for child in ast.iter_child_nodes(node) for found in _strings(child, skip)]


def python_strings() -> list[tuple[str, int, str]]:
    """(file, line, text) for each string in src/ that a person may read."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        name = path.relative_to(SRC).as_posix()
        exempt = MODEL_FACING.get(name, set())
        if "migrations" in path.parts or "*" in exempt:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstrings(tree) | _spoken_phrases(tree)
        for statement in tree.body:
            top = _top_level_name(statement)
            if top in exempt or MODEL_NAME.search(top):
                continue
            found += [(f"src/meta_harness/{name}", line, text) for line, text in _strings(statement, skip)]
    return [(file, line, text) for file, line, text in found if not SQL.match(text) and not GRAPHQL.match(text)]


QUOTED = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'|`((?:[^`\\]|\\.)*)`')
JSX_TEXT = re.compile(r">([^<>{}\n]+)<")


def console_strings(leave_out: re.Pattern[str] | None = None) -> list[tuple[str, int, str]]:
    """(file, line, text) for each quoted string and each run of JSX text in the console's source. leave_out: what to
    read as blank, such as comments."""
    found = []
    for path in sorted([*CONSOLE.rglob("*.ts"), *CONSOLE.rglob("*.tsx")]):
        if ".test." in path.name:
            continue
        source = path.read_text(encoding="utf-8")
        if leave_out:
            source = leave_out.sub(lambda match: re.sub(r"[^\n]", " ", match.group()), source)
        name = f"console/src/{path.relative_to(CONSOLE).as_posix()}"
        for match in [*QUOTED.finditer(source), *JSX_TEXT.finditer(source)]:
            text = next(group for group in match.groups() if group is not None)
            line = source.count("\n", 0, match.start()) + 1
            found.append((name, line, re.sub(r"\$\{[^}]*\}", FILLED, text)))
    return found


def findings(strings: list[tuple[str, int, str]]) -> list[str]:
    """The scanner's decided hits in the strings, each as a line naming its file, the words and the fix. All
    the strings go through one run of the shipped scanner, one string to a line."""
    kept = [(file, line, " ".join(text.split())) for file, line, text in strings]
    # A string that opens a code fence would mask the strings after it.
    kept = [(f, n, t) for f, n, t in kept if len(t.split()) >= MIN_WORDS and not t.startswith(("```", "~~~", "---"))]
    document = "\n\n".join(text for _, _, text in kept)
    config = writing.settings()
    scanner = skills.skills_dir() / config["skill"] / config["scanner"]
    done = subprocess.run(  # noqa: S603 - the shipped scanner, on this repository's own strings
        [sys.executable, "-I", str(scanner), "--compact"],
        input=document,
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    found = []
    for hit in writing.decided(json.loads(done.stdout)):
        file, line, text = kept[(int(hit["line"]) - 1) // 2]
        fix = f" Fix: {hit['fix']}." if hit.get("fix") else ""
        found.append(f'{file}:{line}: "{hit["match"]}" ({hit.get("category_name")}) in "{text[:120]}".{fix}')
    return found


# A rate says "per": "$5 per month", "3 per day". An amount, written or computed, followed by "a month" reads as
# a rate said loosely. A time phrase that is no rate keeps its "a": "a week ago", "for a day".
RATE_WITH_A = re.compile(
    rf"(?:\$?\d[\d,.]*|\$?\b{FILLED})\s+an?\s+(?:month|day|week|hour|task)\b(?!\s+(?:ago|later|before|after|earlier))"
)


def rates_with_a(strings: list[tuple[str, int, str]]) -> list[str]:
    """Each string that writes a rate with "a" in place of "per", as a line naming its file and the words."""
    return [
        f'{file}:{line}: "{match.group(0)}" in "{" ".join(text.split())[:120]}". Fix: say "per"'
        for file, line, text in strings
        for match in RATE_WITH_A.finditer(text)
    ]


def _fail(found: list[str]) -> str:
    return (
        f"{len(found)} of the strings this code writes for people break the writing rules "
        "(config/skills/no-ai-slop2/WRITING-RULES.md). Reword each one. A string only a model reads is named "
        "in MODEL_FACING in this file instead:\n" + "\n".join(found)
    )


def test_the_strings_the_control_plane_writes_for_people_keep_the_writing_rules():
    strings = python_strings()
    assert len(strings) > 1000, "the scan found too few strings to trust: check how it reads src/"
    found = findings(strings)
    assert not found, _fail(found)


def test_the_strings_the_console_shows_keep_the_writing_rules():
    strings = console_strings()
    assert len(strings) > 1000, "the scan found too few strings to trust: check how it reads console/src"
    found = findings(strings)
    assert not found, _fail(found)


def test_every_rate_the_code_writes_for_people_says_per():
    found = rates_with_a([*python_strings(), *console_strings()])
    assert not found, f'{len(found)} strings write a rate with "a" where it says "per":\n' + "\n".join(found)


def test_the_rate_check_fails_a_and_passes_per_and_time_phrases():
    planted = [
        ("a.tsx", 1, "Seats cost $5 a month."),
        ("a.py", 2, "Seen 3 a day."),
        ("a.py", 3, f"Spent {FILLED} an hour."),
        ("b.tsx", 4, "Seats cost $5 per month."),
        ("b.py", 5, "4 per day a week ago, and a day later 3 per day."),
        ("b.py", 6, "A defect stays high for a day after it goes quiet."),
    ]
    assert [line.split(":")[0] for line in rates_with_a(planted)] == ["a.tsx", "a.py", "a.py"]


def test_the_scan_finds_a_planted_string_and_leaves_model_facing_text_and_names_alone():
    planted = [
        ("a.py", 3, "This is a robust and seamless way to save."),
        ("a.py", 9, "The meta-harness opened the pull request for you."),
        ("b.tsx", 4, "Saved the goal."),
    ]
    found = findings(planted)
    assert len(found) == 2 and all(line.startswith("a.py:3:") for line in found)
    assert '"robust"' in found[0] and '"seamless"' in found[1]

    scanned = {(file, text) for file, _, text in python_strings()}

    assert all(prompts.source("goal-update")[:40] not in text for _, text in scanned)
    assert any("Try again" in text for _, text in scanned), "an error's remedy is a string for people"


def test_the_scan_leaves_a_spoken_entrys_phrases_alone_and_reads_its_says():
    source = (
        "a = Spoken(says='This is a robust and seamless way to save.', phrases=('a robust seamless way to save',))\n"
        "b = Spoken('Saved the goal for you.', ('a robust seamless way to save',))\n"
        "c = Other(says='Hold a robust seamless thing.', phrases=('a robust seamless way to save',))\n"
    )
    tree = ast.parse(source)
    strings = _strings(tree, _spoken_phrases(tree))
    texts = [text for _, text in strings]
    assert texts.count("a robust seamless way to save") == 1, "only a Spoken call's phrases are left out"
    found = findings([("a.py", line, text) for line, text in strings])
    assert found and all(line.startswith(("a.py:1:", "a.py:3:")) for line in found)
    assert any("a.py:1:" in line for line in found)


# The words a person reads for Muxxy's machine and for where it works on a task are "server" and "task sandbox"
# (VL-16872). A path, a dotted name and a placeholder in braces are names in code, so they pass.
OLD_WORDS = re.compile(r"\bVMs?\b|(?<![\w/.-])(?:[Ss]lots?|(?<!ask )[Ss]andbox(?:es)?)\b(?![\w/=-]|\.\w)")
PLACEHOLDER = re.compile(r"\{[^{}]*\}")
COMMENT = re.compile(r"/\*.*?\*/|(?<![:\"'`])//[^\n]*", re.DOTALL)
LOGGED = {"debug", "info", "warning", "error", "exception", "critical", "log", "print"}
# The calls whose first argument names a piece of work for the log (passes.py, work.py).
NAMED_WORK = {"part", "once", "awaited", "when_due", "for_deployment"}
# The other strings no page shows, by file. "*" is the whole file.
NO_PAGE_SHOWS: dict[str, set[str]] = {
    # The name of a request's field, in the answer to a call no page makes.
    "src/meta_harness/costs/api.py": {"slots is a positive whole number."},
    # The pattern that also reads a stop recorded before "task" was in its sentence.
    "src/meta_harness/supervisor/failures.py": {r"\bits (?:task )?sandbox stopped working: "},
    # What the egress check prints to the job that runs it.
    "src/meta_harness/run_service/egress_check.py": {"*"},
    # Why a read has a pace, for whoever reads the code.
    "console/src/features/admin/api.ts": {"so an ask's progress shows as the deploy brings the VM to it"},
}


def _unshown_lines(path: Path) -> set[int]:
    """The lines of each call that logs or prints, and of each name of a piece of work. A log line keeps its words
    once merged, since System health knows a problem by them."""
    found: set[int] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        kept = node if called in LOGGED else node.args[0] if called in NAMED_WORK and node.args else None
        if kept is not None:
            found.update(range(kept.lineno, (kept.end_lineno or kept.lineno) + 1))
    return found


def old_words(strings: list[tuple[str, int, str]]) -> list[str]:
    """Each string of two words or more that says "VM", "slot" or "sandbox" without "task", as a line naming its
    file and the words. A pass's name in the log passes when event_checks.NAMES gives the one people see."""
    found: list[str] = []
    unshown: dict[str, set[int]] = {}
    for file, line, text in strings:
        match = OLD_WORDS.search(PLACEHOLDER.sub(FILLED, text))
        kept = NO_PAGE_SHOWS.get(file, set())
        if not match or len(text.split()) < 2 or "*" in kept or text in kept or text in event_checks.NAMES:
            continue
        if file.endswith(".py"):
            if file not in unshown:
                unshown[file] = _unshown_lines(ROOT / file)
            if line in unshown[file]:
                continue
        found.append(f'{file}:{line}: "{match.group(0)}" in "{" ".join(text.split())[:120]}"')
    return found


def test_every_text_for_people_says_server_and_task_sandbox():
    found = old_words(python_strings()) + old_words(console_strings(COMMENT))
    assert not found, 'Say "server" for "VM", and "task sandbox" for "sandbox" or "slot":\n' + "\n".join(found)


@pytest.mark.parametrize(
    ("text", "caught"),
    [
        ("Resize the VM now", True),
        ("Slots on the server", True),
        ("Waiting for a free sandbox", True),
        ("Sandboxes in use", True),
        ("All 12 task sandboxes are in use.", False),
        ("Task sandboxes in use", False),
        ("{sandboxes} in use.", False),
        ("run deploy/vm/host-firewall.sh as root", False),
        ("slot.given_at IS NULL", False),
    ],
)
def test_the_old_words_are_caught_and_the_new_ones_and_names_in_code_pass(text: str, caught: bool):
    assert bool(old_words([("a file", 1, text)])) is caught
