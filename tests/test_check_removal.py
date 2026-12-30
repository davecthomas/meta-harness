"""scripts/check_removal.py, run on a small repo of its own: whether tests can go with nothing lost."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/check_removal.py"
WHO = ["-c", "user.name=t", "-c", "user.email=t@example.com"]

PRICES = """\
def total(prices, off):
    if off:
        return sum(prices) - off
    return sum(prices)
"""
TESTS = """\
import time
import pytest
from meta_harness.prices import total

SEEN = []

@pytest.mark.parametrize("prices", [[1, 2], [3]])
def test_a_total(prices):
    assert total(prices, 0) == 3

def test_a_total_again():
    assert total([1, 2], 0) == 3

def test_a_discount_comes_off():
    assert total([3], 1) == 2

def test_that_fails_whatever_the_code_does():
    assert total([3], 1) == 5

def test_that_leaves_a_mark():
    total([3], 1)
    SEEN.append(1)

def test_that_fails_after_the_mark():
    time.sleep(0.1)
    total([3], 1)
    assert not SEEN

def test_that_skips():
    pytest.skip("no database")
"""


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=100)


@pytest.fixture(scope="module")
def small(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A worktree of a repo with one source file, its tests and their map."""
    main, linked = tmp_path_factory.mktemp("repo") / "main", tmp_path_factory.mktemp("linked") / "copy"
    for name, text in {
        "pyproject.toml": "[tool.pytest.ini_options]\n",
        "src/meta_harness/__init__.py": "",
        "src/meta_harness/prices.py": PRICES,
        "tests/conftest.py": "",
        "tests/test_prices.py": TESTS,
    }.items():
        (main / name).parent.mkdir(parents=True, exist_ok=True)
        (main / name).write_text(text)
    for args in (["init", "-q"], ["add", "."], [*WHO, "commit", "-qm", "x"], ["worktree", "add", "-q", str(linked)]):
        made = _run(["git", *args], main)
        assert made.returncode == 0, made.stderr
    mapped = _run([sys.executable, str(SCRIPT), "map", "map.json", "--workers", "0"], linked)
    assert "7 test functions" in mapped.stdout, mapped.stdout + mapped.stderr
    return linked


def _check(repo: Path, *tests: str, options: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    (repo / "removed.txt").write_text("".join(f"tests/test_prices.py::{t}\n" for t in tests))
    return _run([sys.executable, str(SCRIPT), "check", "map.json", "removed.txt", *options], repo)


def test_a_repeated_test_can_go(small: Path) -> None:
    ran = _check(small, "test_a_total_again")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "SAFE tests/test_prices.py::test_a_total_again: 2 of 2 breaks tried, 1 noticed, 0 of them" in ran.stdout


def test_a_test_that_alone_notices_a_break_stays_and_the_source_is_put_back(small: Path) -> None:
    """Two others run the same line and fail with it broken: one fails whatever the code does, and one only after
    another test. Neither notices."""
    ran = _check(small, "test_a_discount_comes_off")
    assert ran.returncode == 1, ran.stdout + ran.stderr
    assert "src/meta_harness/prices.py:3 as None: no test that stays notices" in ran.stdout
    assert "LOST tests/test_prices.py::test_a_discount_comes_off" in ran.stdout
    assert (small / "src/meta_harness/prices.py").read_text() == PRICES


def test_two_tests_that_only_cover_each_other_cannot_both_go(small: Path) -> None:
    ran = _check(small, "test_a_total", "test_a_total_again")
    assert ran.returncode == 1 and "prices.py:4 as None" in ran.stdout, ran.stdout + ran.stderr
    assert ran.stdout.count("LOST") == 2


def test_a_test_that_notices_nothing_is_not_judged_and_never_passes(small: Path) -> None:
    ran = _check(small, "test_a_total_again", "test_that_leaves_a_mark", options=("--part", "2/2"))
    assert ran.returncode == 1, ran.stdout + ran.stderr
    assert "NOT JUDGED tests/test_prices.py::test_that_leaves_a_mark" in ran.stdout
    assert "test_a_total_again" not in ran.stdout, "the first part's"


def test_it_says_how_many_breaks_it_left_untried(small: Path) -> None:
    ran = _check(small, "test_a_total_again", options=("--breaks", "1"))
    assert "test_a_total_again: 1 of 2 breaks tried" in ran.stdout, ran.stdout + ran.stderr


@pytest.mark.parametrize(
    ("test", "said"),
    [
        ("test_that_fails_whatever_the_code_does", "did not pass as the map was made"),
        ("test_that_skips", "did not pass as the map was made"),
        ("test_since_renamed", "The map has no such test"),
    ],
)
def test_a_list_it_cannot_judge_stops_with_what_to_do(small: Path, test: str, said: str) -> None:
    ran = _check(small, test)
    assert ran.returncode == 1 and said in ran.stderr, ran.stdout + ran.stderr


@pytest.mark.parametrize("changed", ["src/meta_harness/prices.py", "tests/test_prices.py", "tests/conftest.py"])
def test_a_map_made_before_what_a_listed_test_runs_changed_is_refused(small: Path, changed: str) -> None:
    file = small / changed
    was = file.read_text()
    file.write_text("# New.\n" + was)
    assert _run(["git", *WHO, "commit", "-qam", "y"], small).returncode == 0
    ran = _check(small, "test_a_total_again")
    file.write_text(was)
    assert _run(["git", *WHO, "commit", "-qam", "z"], small).returncode == 0
    assert ran.returncode == 1 and f"Map again: {changed}" in ran.stderr, ran.stdout + ran.stderr


def test_a_test_that_failed_as_the_map_was_made_is_refused(small: Path) -> None:
    """It ran only its first lines then, so the map does not hold the rest of what it checks."""
    made = small / "map.json"
    kept = made.read_text()
    assert json.loads(kept)["not_passed"] == [
        f"tests/test_prices.py::test_that_{end}"
        for end in ("fails_after_the_mark", "fails_whatever_the_code_does", "skips")
    ]
    made.write_text(json.dumps(json.loads(kept) | {"not_passed": ["tests/test_prices.py::test_a_total_again"]}))
    ran = _check(small, "test_a_total_again")
    made.write_text(kept)
    assert ran.returncode == 1 and "did not pass as the map was made" in ran.stderr


@pytest.mark.parametrize("test", ["test_that_fails_whatever_the_code_does", "test_that_skips"])
def test_a_test_that_no_longer_passes_is_refused_before_anything_is_broken(small: Path, test: str) -> None:
    made = small / "map.json"
    kept = made.read_text()
    made.write_text(json.dumps(json.loads(kept) | {"not_passed": []}))
    ran = _check(small, test)
    made.write_text(kept)
    assert ran.returncode == 1 and "must pass, in time, before anything is broken" in ran.stderr


def test_it_edits_no_source_outside_a_worktree_of_its_own_or_over_a_change(small: Path) -> None:
    main = Path(_run(["git", "rev-parse", "--git-common-dir"], small).stdout.strip()).parent
    (main / "removed.txt").write_text("tests/test_prices.py::test_a_total\n")
    ran = _run([sys.executable, str(SCRIPT), "check", str(small / "map.json"), "removed.txt"], main)
    assert ran.returncode == 2 and "run it in a git worktree of its own" in ran.stderr
    prices = small / "src/meta_harness/prices.py"
    prices.write_text(PRICES + "# mine\n")
    ran = _check(small, "test_a_total_again")
    changed = prices.read_text()
    prices.write_text(PRICES)
    assert ran.returncode == 2 and changed == PRICES + "# mine\n"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_removal", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_a_stop_as_the_break_is_written_puts_the_source_back(small: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script, write = _script(), Path.write_bytes
    monkeypatch.chdir(small)
    check = script.Check(small, small / "map.json", ["tests/test_prices.py::test_a_total"])
    writes: list[bytes] = []

    def stopped(path: Path, data: bytes) -> int:
        writes.append(data)
        done = write(path, data)
        if len(writes) == 1:
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(Path, "write_bytes", stopped)
    with pytest.raises(KeyboardInterrupt), check._broken(script.Break("prices.py", 2, 0, 3, "")):
        pass
    assert len(writes) == 2 and (small / "src/meta_harness/prices.py").read_text() == PRICES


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
