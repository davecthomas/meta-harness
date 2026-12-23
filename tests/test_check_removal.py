"""scripts/check_removal.py, run on a small repo of its own: whether tests can go with nothing lost."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/check_removal.py"

PRICES = """\
def total(prices, off):
    if off:
        return sum(prices) - off
    return sum(prices)
"""
TESTS = """\
import pytest
from meta_harness.prices import total

@pytest.mark.parametrize("prices", [[1, 2], [3]])
def test_a_total(prices):
    assert total(prices, 0) == 3

def test_a_total_again():
    assert total([1, 2], 0) == 3

def test_a_discount_comes_off():
    assert total([3], 1) == 2

def test_that_fails_whatever_the_code_does():
    assert total([3], 1) == 5
"""


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=100)


@pytest.fixture(scope="module")
def small(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A worktree of a repo with one source file, four tests and their map."""
    main, linked = tmp_path_factory.mktemp("repo") / "main", tmp_path_factory.mktemp("linked") / "copy"
    for name, text in {
        "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
        "src/meta_harness/__init__.py": "",
        "src/meta_harness/prices.py": PRICES,
        "tests/test_prices.py": TESTS,
    }.items():
        (main / name).parent.mkdir(parents=True, exist_ok=True)
        (main / name).write_text(text)
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "."], [*who, "commit", "-qm", "x"], ["worktree", "add", "-q", str(linked)]):
        made = _run(["git", *args], main)
        assert made.returncode == 0, made.stderr
    mapped = _run([sys.executable, str(SCRIPT), "map", "data", "--workers", "0"], linked)
    assert "4 test functions" in mapped.stdout, mapped.stdout + mapped.stderr
    return linked


def _check(repo: Path, *tests: str) -> subprocess.CompletedProcess[str]:
    (repo / "removed.txt").write_text("".join(f"tests/test_prices.py::{t}\n" for t in tests))
    return _run([sys.executable, str(SCRIPT), "check", "data", "removed.txt"], repo)


def test_a_repeated_test_can_go(small: Path) -> None:
    ran = _check(small, "test_a_total_again")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "1 noticed, 0 by them alone" in ran.stdout


def test_a_test_that_alone_notices_a_break_stays_and_the_source_is_put_back(small: Path) -> None:
    """A test that fails whatever the code does runs the same line, and does not count as noticing."""
    ran = _check(small, "test_a_discount_comes_off")
    assert ran.returncode == 1, ran.stdout + ran.stderr
    assert "LOST src/meta_harness/prices.py:3 as None | tests/test_prices.py::test_a_discount_comes_off" in ran.stdout
    assert (small / "src/meta_harness/prices.py").read_text() == PRICES


def test_two_tests_that_only_cover_each_other_cannot_both_go(small: Path) -> None:
    ran = _check(small, "test_a_total", "test_a_total_again")
    assert ran.returncode == 1 and "prices.py:4 as None" in ran.stdout, ran.stdout + ran.stderr


@pytest.mark.parametrize(
    ("test", "said"),
    [
        ("test_that_fails_whatever_the_code_does", "fails before anything is broken"),
        ("test_since_renamed", "The map has no such test"),
    ],
)
def test_a_list_it_cannot_judge_stops_with_what_to_do(small: Path, test: str, said: str) -> None:
    ran = _check(small, test)
    assert ran.returncode == 1 and said in ran.stderr, ran.stdout + ran.stderr


def test_it_edits_no_source_outside_a_worktree_of_its_own(small: Path) -> None:
    main = Path(_run(["git", "rev-parse", "--git-common-dir"], small).stdout.strip()).parent
    (main / "removed.txt").write_text("tests/test_prices.py::test_a_total\n")
    ran = _run([sys.executable, str(SCRIPT), "check", str(small / "data"), "removed.txt"], main)
    assert ran.returncode == 2 and "run it in a git worktree of its own" in ran.stderr


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_removal", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("line", "broken"),
    [
        ("x = 'é' and a == b", ["x = (('é') or (a == b))", "x = 'é' and (a != b)"]),
        ("x = not a", ["x = bool(a)"]),
        ("x = a in b", ["x = (a not in b)"]),
        ("save(a)", ["None"]),
        ("if a: pass", ["if False: pass"]),
        ("x = a + b", []),
    ],
)
def test_each_way_a_line_is_broken(line: str, broken: list[str]) -> None:
    raw = line.encode()
    made = [raw[: b.start] + b.new.encode() + raw[b.end :] for b in _script().breaks("m.py", line)]
    assert [m.decode() for m in made] == broken
