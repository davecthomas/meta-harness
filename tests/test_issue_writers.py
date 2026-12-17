"""Every issue Muxxy files goes through one builder (AGENTS.md, planner/issue_builder.py).

Outside the tracker adapters (`trackers/`), only the builder asks a tracker to create an issue or an epic and files
through `filings.once` and `filings.settle`, and only `planner/filings.py` asks a tracker to move an issue to its
pick-up status (`make_ready`). Each filer that did these itself filed, moved and assigned in its own way, and
recorded a move that did not happen in its own place or nowhere.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"

BUILDER = "planner/issue_builder.py"
FILINGS = "planner/filings.py"
# What each name may be used by, outside trackers/: a tracker's call, or the filing functions.
ALLOWED = {
    "create_issue": {BUILDER},
    "create_epic": {BUILDER},
    "make_ready": {FILINGS},
    "filings.once": {BUILDER},
    "filings.settle": {BUILDER},
}


def _named(node: ast.AST) -> str:
    """The name a call or a reference uses, as ALLOWED keys it, or ""."""
    if isinstance(node, ast.Attribute):
        if node.attr in ("once", "settle"):
            owner = node.value
            if (isinstance(owner, ast.Name) and owner.id == "filings") or (
                isinstance(owner, ast.Attribute) and owner.attr == "filings"
            ):
                return f"filings.{node.attr}"
            return ""
        return node.attr if node.attr in ALLOWED else ""
    return ""


def _uses(source: str) -> list[tuple[str, int]]:
    """Each use of a name in ALLOWED, with its line: a call of it, a reference passed to a call (as to
    functools.partial), a getattr that reads it by its name, and an import of a filing function."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            for part in (node.func, *node.args, *(keyword.value for keyword in node.keywords)):
                if name := _named(part):
                    found.append((name, node.lineno))
            if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
                wanted = node.args[1]
                if isinstance(wanted, ast.Constant) and wanted.value in ALLOWED:
                    found.append((str(wanted.value), node.lineno))
        elif isinstance(node, ast.Attribute) and (name := _named(node)).startswith("filings."):
            found.append((name, node.lineno))
        elif isinstance(node, ast.ImportFrom) and (node.module or "").endswith("filings"):
            found += [
                (f"filings.{alias.name}", node.lineno) for alias in node.names if alias.name in ("once", "settle")
            ]
    return found


def _outside(path: str, source: str) -> list[str]:
    """Each use in the file at PATH (from src/meta_harness) that its name does not allow there."""
    if path.startswith("trackers/"):
        return []
    return sorted({f"{path}:{line} {name}" for name, line in _uses(source) if path not in ALLOWED[name]})


def test_only_the_issue_builder_files_an_issue_and_only_filings_moves_one() -> None:
    found = [
        use for path in sorted(SRC.rglob("*.py")) for use in _outside(str(path.relative_to(SRC)), path.read_text())
    ]
    assert not found, f"file every issue through issue_builder.write, and move one through filings.move: {found}"


def test_the_scan_finds_each_way_to_file_or_move_an_issue_outside_its_place() -> None:
    planted = """
import functools
from meta_harness.planner.filings import once
from meta_harness.planner import filings, issue_builder

async def file(writer, tracker, repo):
    create = functools.partial(writer.create_issue, repo, "Fix it", "Fix it.", [])
    await tracker.create_epic(repo, "Epic", "All of it.", [])
    made = getattr(writer, "create_epic", None)
    await filings.once("key", writer, repo, "text", create)
    await issue_builder.filings.settle(writer, "jira:VL-1")
    await tracker.make_ready("jira:VL-1")
    moved = getattr(tracker, "make_ready")
    return lambda: writer.create_issue(repo, "t", "b", [])
"""
    found = {use.split(" ", 1)[1] for use in _outside("planner/anywhere.py", planted)}
    assert found == {"create_issue", "create_epic", "make_ready", "filings.once", "filings.settle"}
    assert len(_outside("planner/anywhere.py", planted)) == 9
    assert {use.split(" ", 1)[1] for use in _outside(BUILDER, planted)} == {"make_ready"}
    assert {use.split(" ", 1)[1] for use in _outside(FILINGS, planted)} == {
        "create_issue",
        "create_epic",
        "filings.once",
        "filings.settle",
    }
    assert _outside("trackers/router.py", planted) == [], "an adapter calls its own tracker"


def test_a_setting_that_shares_a_name_is_not_a_call() -> None:
    """A goal's create_epic is the owner's choice of an epic, stored with the goal."""
    stored = "conn.execute('INSERT ...', (goal.title, goal.create_epic))\nif goal.create_epic:\n    pass\n"
    assert _outside("planner/store.py", stored) == []
