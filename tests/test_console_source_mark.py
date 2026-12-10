"""Every test file that reads the console's source has the console_source mark, and needs no database.

A pull request that changes only console/src skips the control plane's tests (deploy/checks_scope.py). The
console's own check runs the tests marked console_source in their place, with no Postgres, and fails when one
skips (.github/workflows/control-plane.yml). A file that reads console/src without the mark never ran on such a
pull request, and one that needs the database skipped there: on Dec 10 every test in tests/planner/test_needs.py
skipped that way, and two console-only pull requests merged what those tests forbid and turned main red.

A file reads the console's source when it builds a path into console/src (`ROOT / "console" / "src"`,
`ROOT / "console/src/said.ts"`, `Path("console/src/...")`), or imports from a test file that does.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
MARK = "console_source"
# Fixtures that open the test database: a test that takes one skips with no Postgres.
DATABASE_FIXTURES = {"conn", "migrated"}


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _builds_console_path(tree: ast.AST) -> bool:
    """Whether the module builds a path into console/src."""
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            right = _text(node.right)
            if right is not None and right.startswith("console/src"):
                return True
            left = node.left
            if (
                right is not None
                and (right == "src" or right.startswith("src/"))
                and isinstance(left, ast.BinOp)
                and isinstance(left.op, ast.Div)
                and _text(left.right) == "console"
            ):
                return True
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "Path":
            first = _text(node.args[0]) if node.args else None
            if first is not None and first.startswith("console/src"):
                return True
    return False


def _imported(path: Path, tree: ast.AST) -> set[Path]:
    """The test files this module imports from."""
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if node.level:
            base = path.parent
            for _ in range(node.level - 1):
                base = base.parent
            found.add(base / (node.module.replace(".", "/") + ".py"))
        elif node.module.startswith("tests."):
            found.add(ROOT / (node.module.replace(".", "/") + ".py"))
    return found


def _modules() -> dict[Path, ast.AST]:
    return {path: ast.parse(path.read_text(encoding="utf-8")) for path in sorted(TESTS.rglob("test_*.py"))}


def _readers(modules: dict[Path, ast.AST]) -> set[Path]:
    """The test files that read the console's source, directly or through a test file they import from."""
    readers = {path for path, tree in modules.items() if _builds_console_path(tree)}
    while True:
        more = {path for path, tree in modules.items() if path not in readers and _imported(path, tree) & readers}
        if not more:
            return readers
        readers |= more


def _marked(tree: ast.Module) -> bool:
    """Whether the module sets `pytestmark` to the console_source mark."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "pytestmark" for t in node.targets):
            return MARK in ast.unparse(node.value)
    return False


def _needs_database(tree: ast.AST) -> list[str]:
    """What in the module opens the test database: the db mark, or a fixture that connects."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "db" and ast.unparse(node.value) == "pytest.mark":
            found.append(f"line {node.lineno}: pytest.mark.db")
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for arg in node.args.args:
                if arg.arg in DATABASE_FIXTURES:
                    found.append(f"line {node.lineno}: {node.name} takes {arg.arg}")
        if isinstance(node, ast.ImportFrom) and any(alias.name in DATABASE_FIXTURES for alias in node.names):
            found.append(f"line {node.lineno}: imports the {', '.join(a.name for a in node.names)} fixture")
    return found


def _names(paths: set[Path]) -> list[str]:
    return sorted(path.relative_to(ROOT).as_posix() for path in paths)


def test_every_test_file_that_reads_the_consoles_source_has_the_mark():
    modules = _modules()
    readers = _readers(modules)
    marked = {path for path, tree in modules.items() if _marked(tree)}
    assert len(readers) >= 9, f"the check found too few files that read console/src to trust: {_names(readers)}"
    assert not readers - marked, (
        f"these test files read console/src without `pytestmark = pytest.mark.{MARK}`: {_names(readers - marked)}. "
        "Add the mark, so a console-only pull request runs them in the console's check."
    )
    assert not marked - readers, (
        f"these test files have the {MARK} mark but read nothing under console/src: {_names(marked - readers)}. "
        "Take the mark off, so the console's check runs only what reads the console."
    )


def test_a_file_that_reads_the_consoles_source_needs_no_database():
    modules = _modules()
    needs = {
        path.relative_to(ROOT).as_posix(): found
        for path, tree in modules.items()
        if _marked(tree) and (found := _needs_database(tree))
    }
    assert not needs, (
        f"these files have the {MARK} mark and open the database: {needs}. The console's check has no Postgres, so "
        "those tests would skip there. Move them to a file without the mark."
    )


def test_the_check_finds_a_path_into_the_console_built_each_way():
    def reads(source: str) -> bool:
        return _builds_console_path(ast.parse(source))

    assert reads('ROOT / "console" / "src"')
    assert reads('Path(__file__).parents[1] / "console/src/components/status.ts"')
    assert reads('Path("console/src/said.ts").read_text()')
    assert reads('ROOT / "console" / "src/theme.ts"')
    assert not reads('body = "Fix it.\\n\\nPaths: console/src/features/goals"'), "an issue's text reads no file"
    assert not reads('tmp_path / "console" / "data.test.tsx"'), "a file the test wrote itself"
    assert not reads('scope(["console/src/api.ts"])'), "a changed path handed to a function"
