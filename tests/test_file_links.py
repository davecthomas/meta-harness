"""A link to a file on the code host is built in one place on each side: `code_hosts.file_url` in the services and
`fileUrl` (console/src/codeHost.ts) in the console, which codeHost.test.ts holds. So each one opens at its lines, a
file GitHub draws as a page included."""

import ast
import re
from pathlib import Path

import pytest

from meta_harness import code_hosts
from meta_harness.code_hosts import github

from source_strings import texts

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "meta_harness"
# The file that builds the link, by its path in src/meta_harness.
BUILDS = "code_hosts/github.py"


def _built(source: str) -> list[int]:
    """The lines of the source that build an address with a file's part in it, "/blob/", and a value beside it. A
    fixed address, such as the license's in a page's text (planner/public_pages.py), holds no value in its path."""
    built = re.compile(r"\{\}[^\s\"<>]*/blob/|/blob/[^\s\"<>]*\{\}")
    return sorted(line for line, text in texts(ast.parse(source)) if built.search(text))


@pytest.mark.parametrize(
    ("path", "line", "last", "ends"),
    [
        ("docs/specs/voice-routes-tasks.md", 25, 28, "docs/specs/voice-routes-tasks.md?plain=1#L25-L28"),
        ("docs/specs/voice-routes-tasks.md", 25, None, "docs/specs/voice-routes-tasks.md?plain=1#L25"),
        ("docs/Exports.RST", 3, 3, "docs/Exports.RST?plain=1#L3"),
        ("docs/a b#1.md", None, None, "docs/a%20b%231.md?plain=1"),
        ("src/exports.py", 12, 14, "src/exports.py#L12-L14"),
        ("Makefile", None, 4, "Makefile"),
    ],
)
def test_a_file_link_opens_at_its_lines(path: str, line: int | None, last: int | None, ends: str) -> None:
    assert code_hosts.file_url("o/r", "abc123", path, line, last) == f"https://github.com/o/r/blob/abc123/{ends}"


def test_only_one_function_builds_a_link_to_a_file() -> None:
    found = {str(path.relative_to(SRC)): _built(path.read_text()) for path in SRC.rglob("*.py")}
    assert found.pop(BUILDS), "the scan finds the one function that builds it"
    others = {name: lines for name, lines in found.items() if lines}
    assert not others, f"link to a file with code_hosts.file_url: {others}"


def test_the_scan_finds_each_way_a_file_builds_such_a_link() -> None:
    source = [
        'a = f"https://github.com/{repo}/blob/{sha}/{path}"',
        'b = "https://github.com/" + repo + "/blob/main/README.md"',
        'c = f"{host}/o/r/blob/main/{path}#L{line}"',
        'd = "<a href=\\"https://github.com/o/r/blob/main/LICENSE\\">the license</a>"',
        'e = f"<a href=\\"https://github.com/o/r/blob/main/LICENSE\\">{name}</a>"',
        "f = code_hosts.file_url(repo, sha, path, line)",
    ]
    assert _built("\n".join(source)) == [1, 2, 3]


def test_the_services_and_the_console_know_the_same_files_that_github_renders() -> None:
    held = re.search(r"const RENDERED = new Set\(\[(.*?)\]\)", (ROOT / "console/src/codeHost.ts").read_text(), re.S)
    assert held is not None, "console/src/codeHost.ts lists them as RENDERED"
    assert set(re.findall(r'"(\w+)"', held[1])) == github.RENDERED
