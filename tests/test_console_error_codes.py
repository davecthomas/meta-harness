"""The console tells one refusal from another by the error's code (errors.code), never by its words, which are for
people and may change. Each code it reads (ERROR_CODES in console/src/client.ts) names a refusal of the error family
here, so a renamed class fails this test, where the console would otherwise lose its branch without a word."""

import ast
import importlib
import re
from pathlib import Path

import pytest

from meta_harness import errors

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "console/src/client.ts"
SRC = ROOT / "src" / "meta_harness"


def _console_codes() -> list[str]:
    """The codes the console's pages branch on."""
    source = CLIENT.read_text(encoding="utf-8")
    start = source.index("export const ERROR_CODES = [")
    return re.findall(r'"([A-Za-z_]+)"', source[start : source.index("] as const;", start)])


def _modules_defining(name: str) -> list[str]:
    """Every module of the services that defines a class of this name."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(isinstance(node, ast.ClassDef) and node.name == name for node in tree.body):
            parts = path.relative_to(SRC).with_suffix("").parts
            found.append(".".join(("meta_harness", *(parts[:-1] if parts[-1] == "__init__" else parts))))
    return found


def _refusal(module: str, name: str) -> bool:
    """Whether the module's class of this name is a refusal of the family that answers with this code."""
    found = getattr(importlib.import_module(module), name)
    return (
        isinstance(found, type)
        and issubclass(found, errors.MuxxyError)
        and found.code() == name
        and 400 <= found.answers_with < 500
    )


def test_the_console_reads_some_code():
    assert _console_codes(), "ERROR_CODES lists no code: the test below would hold nothing"


@pytest.mark.parametrize("code", _console_codes())
def test_each_code_the_console_reads_names_a_refusal_of_the_family(code: str):
    modules = _modules_defining(code)
    assert modules, f"no error class is named {code}: the console's branch on it never runs"
    assert any(_refusal(module, code) for module in modules), f"{code} is no refusal of the family with that code"
