"""Every module of the package imports first, alone, in a Python of its own.

A module that takes a name from a module that imports it back fails with "partially initialized module" when it is
imported first, and works when something else imported the other one before it. The test suite imports modules in an
order that hides such a loop, so a single test file run alone, or a service whose imports change order, meets it.
Each module is imported here in a new interpreter, so a loop shows whatever else a test imported first. A loop is
broken by moving what both modules need down to a module that imports neither, never by an import inside a function.
"""

import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"
# Imports the module named first on the command line, from the folder the Python starts in.
IMPORT = "import importlib, sys; importlib.import_module(sys.argv[1])"
FRAME = re.compile(r'File "(?P<path>[^"]+\.py)", line \d+, in <module>')
PARTIAL = re.compile(r"partially initialized module '(?P<module>[\w.]+)'")


def _modules(root: Path) -> list[str]:
    """Every module under root, by its dotted name: a package by its folder's name."""
    names = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        names.append(".".join(parts))
    return names


def _import_alone(module: str, root: Path = ROOT) -> str:
    """What a new Python wrote when importing the module first failed, or "" when it imported."""
    done = subprocess.run(
        [sys.executable, "-c", IMPORT, module], cwd=root, capture_output=True, text=True, timeout=120, check=False
    )
    return "" if done.returncode == 0 else done.stderr


def _loop(stderr: str, root: Path = ROOT) -> str:
    """The import loop a failed import met, from its traceback: "a -> b -> a", the module that was only partly
    imported first and last. A failure that is no loop gives the chain of imports and its last line."""
    chain: list[str] = []
    for found in FRAME.finditer(stderr):
        path = Path(found["path"])
        if path.is_relative_to(root):
            parts = path.relative_to(root).with_suffix("").parts
            chain.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    lines = stderr.strip().splitlines()
    last = lines[-1] if lines else "no output"
    partial = PARTIAL.search(last)
    if partial and partial["module"] in chain:
        start = chain.index(partial["module"])
        return " -> ".join([*chain[start:], partial["module"]])
    return " -> ".join([*chain, last])


def test_every_module_imports_first_in_a_python_of_its_own():
    modules = _modules(ROOT)
    assert "meta_harness.planner.goal_moves" in modules and "meta_harness.planner.sweep" in modules
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        failed = {module: err for module, err in zip(modules, pool.map(_import_alone, modules)) if err}
    assert not failed, "\n".join(f"{module} does not import first: {_loop(err)}" for module, err in failed.items())


def test_the_check_finds_a_loop_and_names_it(tmp_path: Path):
    package = tmp_path / "looped"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "first.py").write_text("from looped.second import SECOND\n\nFIRST = 1\n")
    (package / "second.py").write_text("from looped.first import FIRST\n\nSECOND = 2\n")
    (package / "alone.py").write_text("ALONE = 3\n")

    assert _modules(tmp_path) == ["looped", "looped.alone", "looped.first", "looped.second"]
    assert _import_alone("looped.alone", tmp_path) == ""
    failed = _import_alone("looped.first", tmp_path)
    assert failed
    assert _loop(failed, tmp_path) == "looped.first -> looped.second -> looped.first"


def test_a_failure_that_is_no_loop_gives_its_chain_and_its_error(tmp_path: Path):
    package = tmp_path / "broken"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "top.py").write_text("import broken.under\n")
    (package / "under.py").write_text("raise RuntimeError('a setting is missing')\n")

    failed = _import_alone("broken.top", tmp_path)

    assert _loop(failed, tmp_path) == "broken.top -> broken.under -> RuntimeError: a setting is missing"
