"""No module of the package meets an import loop, whichever module Python imports first.

A module that takes a name from a module that imports it back fails with "partially initialized module" when it is
imported first, and works when something else imported the other one before it. The test suite imports modules in an
order that hides such a loop, so a single test file run alone, or a service whose imports change order, meets it.

This test reads what each module imports when it is imported (not what its functions import later) and finds every
loop in one pass, so it finds a loop whatever a test imported first. An import is one of two kinds:

- It needs the other module whole: it takes a name from it (`from a.b import NAME`), or the module reads one of its
  names while it is imported (`b.NAME` in a decorator, a default, a class body or a line at the top).
- It needs the module only to have started: `import a.b`, or `from a import b` for a module b that is used only
  inside functions. Python finds a module that is partly imported, so a loop of these works.

A loop fails when one import in it needs a module whole, since that module can be the one imported first. A loop is
broken by moving what both modules need down to a module that imports neither, never by an import inside a function.

A second test imports every module, one after another, in one Python, so a module that fails to import for any other
reason is named too.
"""

import ast
import subprocess
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"


@dataclass(frozen=True)
class _Need:
    """One module's import of another: whole is True when it needs the other module fully imported."""

    whole: bool
    line: int


@dataclass
class _Module:
    """What one module imports when it is imported, read from its source."""

    name: str
    package: str
    needs: dict[str, _Need] = field(default_factory=dict)
    # The name each import binds and the module it stands for, so `b.NAME` is known as a read of module b.
    bound: dict[str, str] = field(default_factory=dict)


def _modules(root: Path) -> dict[str, Path]:
    """Every module under root, by its dotted name: a package by its folder's name."""
    names = {}
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        names[".".join(parts)] = path
    return names


def _contains(ancestor: str, module: str) -> bool:
    """Whether ancestor is a package that holds module, at any depth."""
    return module.startswith(f"{ancestor}.")


class _Reader(ast.NodeVisitor):
    """Reads one module's code that runs when it is imported: its top lines, class bodies, decorators, defaults,
    and annotations unless they are postponed. A function's body runs later, so its imports are not read."""

    def __init__(self, module: _Module, known: set[str], postponed: bool) -> None:
        self.module = module
        self.known = known
        self.postponed = postponed

    def need(self, target: str, whole: bool, line: int) -> None:
        """Record that the module needs target, keeping the stronger need when it imports target twice. A module's
        own packages start before it does, so needing one only to have started asks nothing. A module inside a
        package cannot start before the package does, so the package never finds it partly imported."""
        name = self.module.name
        if target not in self.known or target == name:
            return
        if _contains(target, name) and not whole:
            return
        if _contains(name, target):
            whole = False
        before = self.module.needs.get(target)
        if before is None or (whole and not before.whole):
            self.module.needs[target] = _Need(whole, line)

    def started(self, dotted: str, line: int) -> None:
        """`import a.b.c` starts a, a.b and a.b.c, in that order."""
        parts = dotted.split(".")
        for end in range(1, len(parts) + 1):
            self.need(".".join(parts[:end]), False, line)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.started(alias.name, node.lineno)
            if alias.asname:
                self.module.bound[alias.asname] = alias.name
            else:
                top = alias.name.split(".")[0]
                self.module.bound[top] = top

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        source = node.module or ""
        if node.level:
            base = self.module.package.split(".")
            base = base[: len(base) - node.level + 1]
            source = ".".join([*base, source] if source else base)
        self.started(source, node.lineno)
        for alias in node.names:
            submodule = f"{source}.{alias.name}"
            if submodule in self.known:
                self.need(submodule, False, node.lineno)
                self.module.bound[alias.asname or alias.name] = submodule
            else:
                self.need(source, True, node.lineno)

    def visit_If(self, node: ast.If) -> None:
        # What only a type checker reads never runs.
        checking = ast.unparse(node.test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING")
        if not checking:
            self.visit(node.test)
            for statement in node.body:
                self.visit(statement)
        for statement in node.orelse:
            self.visit(statement)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit_arguments_at_def(node.args)
        if node.returns and not self.postponed:
            self.visit(node.returns)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit_arguments_at_def(node.args)

    def visit_arguments_at_def(self, args: ast.arguments) -> None:
        """A function's defaults are read when it is defined, and so are its annotations unless postponed."""
        for default in [*args.defaults, *args.kw_defaults]:
            if default is not None:
                self.visit(default)
        if not self.postponed:
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg is not None and arg.annotation is not None:
                    self.visit(arg.annotation)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if not self.postponed:
            self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        self.visit(node.target)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        """`b.NAME`, read while the module is imported, needs b whole: and `a.b.NAME` needs a.b too."""
        chain: list[str] = []
        inner: ast.expr = node
        while isinstance(inner, ast.Attribute):
            chain.insert(0, inner.attr)
            inner = inner.value
        if isinstance(inner, ast.Name) and inner.id in self.module.bound:
            current = self.module.bound[inner.id]
            for attr in chain:
                # A package holds a module as a name only once that module is imported whole.
                if f"{current}.{attr}" not in self.known:
                    self.need(current, True, node.lineno)
                    break
                current = f"{current}.{attr}"
                self.need(current, True, node.lineno)
        self.generic_visit(node)


def _read(name: str, path: Path, known: set[str]) -> _Module:
    """What the module at path needs of the other known modules when it is imported."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    postponed = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )
    module = _Module(name, package)
    _Reader(module, known, postponed).visit(tree)
    return module


def _graph(root: Path) -> dict[str, _Module]:
    """Every module under root, with what it needs of the others."""
    paths = _modules(root)
    known = set(paths)
    return {name: _read(name, path, known) for name, path in paths.items()}


def _groups(graph: dict[str, _Module]) -> list[set[str]]:
    """The groups of modules that reach each other through imports (Tarjan's strongly connected components)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    groups: list[set[str]] = []

    def visit(start: str) -> None:
        # Iterative, so a long chain of imports cannot reach Python's recursion limit.
        work = [(start, iter(sorted(graph[start].needs)))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while work:
            node, targets = work[-1]
            target = next(targets, None)
            if target is not None:
                if target not in index:
                    index[target] = low[target] = len(index)
                    stack.append(target)
                    on_stack.add(target)
                    work.append((target, iter(sorted(graph[target].needs))))
                elif target in on_stack:
                    low[node] = min(low[node], index[target])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                group = set()
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    group.add(member)
                    if member == node:
                        break
                groups.append(group)

    for name in sorted(graph):
        if name not in index:
            visit(name)
    return groups


def _path(graph: dict[str, _Module], start: str, end: str, within: set[str]) -> list[str]:
    """The shortest chain of imports from start to end, through modules in within."""
    came: dict[str, str | None] = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == end:
            break
        for target in sorted(graph[node].needs):
            if target in within and target not in came:
                came[target] = node
                queue.append(target)
    chain = [end]
    while (previous := came[chain[-1]]) is not None:
        chain.append(previous)
    return chain[::-1]


def _loops(graph: dict[str, _Module]) -> list[str]:
    """Every import loop that fails when one of its modules is imported first, as "a -> b -> a": the module that
    was only partly imported first and last, and the line that needed it whole."""
    found = []
    for group in _groups(graph):
        for name in sorted(group):
            for target, need in sorted(graph[name].needs.items()):
                if need.whole and target in group:
                    chain = " -> ".join([*_path(graph, target, name, group), target])
                    found.append(f"{chain} (line {need.line} of {name} needs {target} whole)")
    return found


# Imports each module named after it, in turn, in one Python, and writes a line for each that fails. What a module
# prints while it is imported is dropped, so only failures reach the output.
IMPORT_EACH = """
import contextlib, importlib, io, sys
for name in sys.argv[1:]:
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            importlib.import_module(name)
    except BaseException as err:
        print(f"{name}: {type(err).__name__}: {err}")
"""


def _import_each(modules: list[str], root: Path) -> list[str]:
    """The modules a new Python fails to import, one after another, with each one's error. One Python for them all:
    a Python for each module cost about 90 seconds of CPU."""
    done = subprocess.run(
        [sys.executable, "-c", IMPORT_EACH, *modules],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def _imports_first(root: Path, module: str) -> bool:
    """Whether a new Python imports the module first: what the loop check must agree with."""
    return not _import_each([module], root)


def test_no_module_meets_an_import_loop_whichever_is_imported_first():
    graph = _graph(ROOT)
    assert len(graph) > 250 and "meta_harness.planner.goal_moves" in graph and "meta_harness.planner.sweep" in graph
    loops = _loops(graph)
    assert not loops, "Import loops that fail when the first module named is imported first:\n" + "\n".join(loops)


def test_every_module_imports():
    failed = _import_each(sorted(_modules(ROOT)), ROOT)
    assert not failed, "Modules that fail to import:\n" + "\n".join(failed)


def _package(root: Path, name: str, files: dict[str, str]) -> None:
    """Write a throwaway package under root."""
    package = root / name
    package.mkdir()
    (package / "__init__.py").write_text(files.pop("__init__", ""))
    for module, text in files.items():
        (package / f"{module}.py").write_text(text)


def test_a_loop_that_takes_a_name_is_found_and_named_and_python_agrees(tmp_path: Path):
    _package(
        tmp_path,
        "looped",
        {
            "first": "from looped.second import SECOND\n\nFIRST = 1\n",
            "second": "from looped.first import FIRST\n\nSECOND = 2\n",
            "alone": "ALONE = 3\n",
        },
    )

    assert sorted(_modules(tmp_path)) == ["looped", "looped.alone", "looped.first", "looped.second"]
    assert _loops(_graph(tmp_path)) == [
        "looped.second -> looped.first -> looped.second (line 1 of looped.first needs looped.second whole)",
        "looped.first -> looped.second -> looped.first (line 1 of looped.second needs looped.first whole)",
    ]
    assert not _imports_first(tmp_path, "looped.first") and _imports_first(tmp_path, "looped.alone")


def test_a_loop_of_modules_used_only_in_functions_works_and_python_agrees(tmp_path: Path):
    _package(
        tmp_path,
        "fine",
        {
            "first": "from fine import second\n\n\ndef first() -> int:\n    return second.SECOND\n",
            "second": "import fine.first\n\nSECOND = 2\n\n\ndef again() -> object:\n    return fine.first.first\n",
        },
    )

    assert _loops(_graph(tmp_path)) == []
    assert _imports_first(tmp_path, "fine.first") and _imports_first(tmp_path, "fine.second")


def test_a_name_read_while_importing_needs_the_module_whole_and_python_agrees(tmp_path: Path):
    _package(
        tmp_path,
        "read",
        {
            "first": "from read import second\n\nFIRST = second.SECOND\n",
            "second": "from read import first\n\nSECOND = 2\n",
        },
    )

    assert _loops(_graph(tmp_path)) == [
        "read.second -> read.first -> read.second (line 3 of read.first needs read.second whole)"
    ]
    assert not _imports_first(tmp_path, "read.second")


def test_an_import_in_a_function_or_for_the_type_checker_is_not_read(tmp_path: Path):
    _package(
        tmp_path,
        "dodged",
        {
            "first": "from dodged.second import SECOND\n\nFIRST = 1\n",
            "second": (
                "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    from dodged.first import FIRST\n\n"
                "SECOND = 2\n\n\ndef later() -> int:\n    from dodged.first import FIRST\n\n    return FIRST\n"
            ),
        },
    )

    assert _loops(_graph(tmp_path)) == []
    assert _graph(tmp_path)["dodged.second"].needs == {}


def test_a_module_that_fails_to_import_is_named_with_its_error(tmp_path: Path):
    _package(
        tmp_path,
        "broken",
        {"top": "import broken.under\n", "under": "raise RuntimeError('a setting is missing')\n"},
    )

    assert _import_each(["broken", "broken.top", "broken.under"], tmp_path) == [
        "broken.top: RuntimeError: a setting is missing",
        "broken.under: RuntimeError: a setting is missing",
    ]
