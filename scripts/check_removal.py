"""Checks whether removing tests would lose protection: it breaks the lines they run, one at a time, and names each
break that only the tests to be removed notice.

Run it in a git worktree of its own, since it edits source files and puts each back. It takes two steps:

    uv run python scripts/check_removal.py map DATA
    uv run python scripts/check_removal.py check DATA REMOVED.txt [--part 1/4]

`map` runs the tests once and writes to DATA which test runs which line, and how long each test takes. `check` reads
the tests to remove, one `tests/file.py::test_name` per line, and exits 1 when a break would go unnoticed. The parts of
a check can run at once, each in a worktree of its own and with its own MH_TEST_DATABASE_URL.

A pass is half of the rule. Someone also reads each test and names the kept test that checks the same result.
"""

import argparse
import ast
import json
import os
import random
import re
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SOURCE = Path("src/meta_harness")
# A line that more test functions than this run is left alone: running them all for each break takes too long.
MOST_TESTS = 150
RAN_OUT = "ran out of time"
OPPOSITE = {
    ast.Eq: "!=",
    ast.NotEq: "==",
    ast.Lt: ">=",
    ast.GtE: "<",
    ast.Gt: "<=",
    ast.LtE: ">",
    ast.In: "not in",
    ast.NotIn: "in",
    ast.Is: "is not",
    ast.IsNot: "is",
}


@dataclass(frozen=True)
class Break:
    """One edit that makes a line wrong: the bytes from start to end of a source file become new."""

    module: str
    line: int
    start: int
    end: int
    new: str


@dataclass(frozen=True)
class Result:
    """What noticed one break: a test to be removed, and a test that stays. Either is empty when none did."""

    test: str
    broken: Break
    removed: str
    kept: str

    @property
    def lost(self) -> bool:
        """Whether the break would go unnoticed. Kept tests that ran out of time have shown nothing."""
        return bool(self.removed) and self.kept in ("", RAN_OUT)


def function_of(context: str) -> str:
    """The test function of a coverage context or a test id: without its phase and its row of a table."""
    return context.split("|")[0].split("[")[0]


def breaks(module: str, source: str) -> Iterator[Break]:
    """Each edit to try in a module: a comparison turned round, `and` for `or`, a dropped `not`, a branch never taken,
    a result of None and a call left out."""
    starts = [0]
    for line in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(line.encode()))
    for node in ast.walk(ast.parse(source)):
        place: ast.expr
        match node:
            case ast.Compare(ops=[op]) if type(op) in OPPOSITE:
                sides = ast.unparse(node.left), ast.unparse(node.comparators[0])
                place, new = node, f"({sides[0]} {OPPOSITE[type(op)]} {sides[1]})"
            case ast.BoolOp():
                other = " or " if isinstance(node.op, ast.And) else " and "
                place, new = node, "(" + other.join(f"({ast.unparse(v)})" for v in node.values) + ")"
            case ast.UnaryOp(op=ast.Not()):
                place, new = node, f"bool({ast.unparse(node.operand)})"
            case ast.If():
                place, new = node.test, "False"
            case ast.Return(value=ast.expr() as value) if not (isinstance(value, ast.Constant) and value.value is None):
                place, new = value, "None"
            case ast.Expr(value=ast.Call() | ast.Await() as value):
                place, new = value, "None"
            case _:
                continue
        if "\n" in new or place.end_lineno is None or place.end_col_offset is None:
            continue
        start = starts[place.lineno - 1] + place.col_offset
        yield Break(module, node.lineno, start, starts[place.end_lineno - 1] + place.end_col_offset, new)


def _pytest(repo: Path, *args: str, limit: float | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "COVERAGE_CORE"} | {"PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args]
    return subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True, timeout=limit)


def make_map(repo: Path, data: Path, workers: str) -> None:
    """Runs the tests once and writes ctx.json (module, line, the test functions that run it) and times.json (each test
    function's seconds). A line that runs at import is left out, since every test runs it."""
    from coverage import CoverageData

    data.mkdir(parents=True, exist_ok=True)
    report, covered = data / "junit.xml", repo / ".coverage"
    covered.unlink(missing_ok=True)
    ran = _pytest(
        repo, "-n", workers, f"--cov={SOURCE}", "--cov-context=test", "--cov-report=", f"--junitxml={report}", "tests"
    )
    print(ran.stdout[-600:])
    if ran.returncode not in (0, 1) or not covered.exists():
        raise SystemExit(f"The tests did not run to the end. Fix what stopped them, then run map again. {ran.stderr}")
    coverage = CoverageData(str(covered))
    coverage.read()
    lines: dict[str, dict[str, list[str]]] = {}
    for path in coverage.measured_files():
        module = Path(path).resolve().relative_to(repo / SOURCE).as_posix()
        by_line = coverage.contexts_by_lineno(path)
        lines[module] = {
            str(line): sorted({function_of(c) for c in contexts})
            for line, contexts in by_line.items()
            if contexts and "" not in contexts
        }
    seconds: dict[str, float] = {}
    for case in ET.parse(report).iter("testcase"):
        parts = case.get("classname", "").split(".")
        for cut in range(len(parts), 0, -1):
            file = "/".join(parts[:cut]) + ".py"
            if (repo / file).is_file():
                name = function_of("::".join([file, *parts[cut:], case.get("name", "")]))
                seconds[name] = seconds.get(name, 0) + float(case.get("time", 0))
                break
    (data / "ctx.json").write_text(json.dumps(lines))
    (data / "times.json").write_text(json.dumps(seconds))
    print(f"{len(seconds)} test functions and {len(lines)} source files are in {data}")


class Check:
    """Whether the tests that stay notice what the tests to be removed notice."""

    def __init__(self, repo: Path, data: Path, removed: list[str]) -> None:
        self.repo = repo
        self.removed = removed
        self.lines: dict[str, dict[str, list[str]]] = json.loads((data / "ctx.json").read_text())
        self.seconds: dict[str, float] = json.loads((data / "times.json").read_text())
        if unknown := [t for t in removed if t not in self.seconds]:
            raise SystemExit(f"The map has no such test. Correct the list, or run map again: {', '.join(unknown)}")

    def _first_failure(self, tests: list[str]) -> str:
        """The first of the tests that fails, RAN_OUT, or nothing when every one passes."""
        names = self.repo / ".check_removal_ids"
        names.write_text("\n".join(tests))
        limit = max(300.0, 4 * sum(self.seconds.get(t, 0) for t in tests))
        try:
            ran = _pytest(self.repo, "-x", "--tb=no", "-rfE", "--timeout=60", f"@{names}", limit=limit)
        except subprocess.TimeoutExpired:
            return RAN_OUT
        finally:
            names.unlink()
        if ran.returncode == 0:
            return ""
        if found := re.search(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", ran.stdout, re.M):
            return found[1]
        if "Timeout" in ran.stdout + ran.stderr:
            return RAN_OUT
        raise SystemExit(f"pytest ran no test: {ran.stdout[-300:]} {ran.stderr[-300:]}")

    def to_try(self, each: int) -> dict[str, list[Break]]:
        """For each test to remove, up to `each` breaks of the lines it runs, the same ones every time."""
        going = set(self.removed)
        found: dict[str, list[Break]] = {test: [] for test in self.removed}
        for module, lines in sorted(self.lines.items()):
            ours = {int(n): going & set(t) for n, t in lines.items() if len(t) <= MOST_TESTS and going & set(t)}
            if ours:
                for one in breaks(module, (self.repo / SOURCE / module).read_text()):
                    for test in ours.get(one.line, ()):
                        found[test].append(one)
        pick = random.Random(7)
        return {test: pick.sample(all_, min(each, len(all_))) for test, all_ in found.items()}

    def _noticed(self, one: Break) -> tuple[str, str]:
        """The test to be removed that fails with the break in, and the test that stays that does."""
        path = self.repo / SOURCE / one.module
        tests = self.lines[one.module][str(one.line)]
        ours = [t for t in tests if t in self.removed]
        # Quickest first, since the first to fail settles it.
        rest = sorted((t for t in tests if t not in self.removed), key=lambda t: self.seconds.get(t, 0))
        whole = path.read_bytes()
        broken = whole[: one.start] + one.new.encode() + whole[one.end :]

        def fails(names: list[str]) -> str:
            path.write_bytes(broken)
            try:
                return self._first_failure(names)
            finally:
                path.write_bytes(whole)

        removed = fails(ours)
        while removed and rest:
            kept = fails(rest)
            if kept in ("", RAN_OUT):
                return removed, kept
            # A test that fails on the whole code too has noticed nothing: leave it out and ask the others.
            if not self._first_failure([function_of(kept)]):
                return removed, kept
            rest = [t for t in rest if t != function_of(kept)]
        return removed, ""

    def run(self, each: int, part: int, parts: int) -> list[Result]:
        """Tries this part's breaks. The tests to be removed must pass before anything is broken."""
        if failed := self._first_failure(self.removed):
            raise SystemExit(f"{failed} fails before anything is broken. Fix it, or take it off the list.")
        tried = self.to_try(each)
        first: dict[Break, str] = {}
        for test, all_ in tried.items():
            for one in all_:
                first.setdefault(one, test)
        for test in (t for t, all_ in tried.items() if not all_ and part == 1):
            print(f"NOT JUDGED {test}: each line it runs is run by over {MOST_TESTS} tests or has nothing to break")
        results = []
        for one, test in list(first.items())[part - 1 :: parts]:
            result = Result(test, one, *self._noticed(one))
            results.append(result)
            if result.lost:
                why = "the tests that stay ran out of time" if result.kept else "only this test notices"
                print(f"LOST {SOURCE / one.module}:{one.line} as {one.new[:90]} | {result.removed} | {why}", flush=True)
        return results


def _own_worktree(repo: Path) -> bool:
    """Whether repo is a linked git worktree with no change under src."""

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    linked = (
        Path(repo, git("rev-parse", "--git-dir")).resolve()
        != Path(repo, git("rev-parse", "--git-common-dir")).resolve()
    )
    return linked and not git("status", "--porcelain", "--", str(SOURCE))


def main(args: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("step", choices=["map", "check"])
    parser.add_argument("data", type=Path, help="the folder for the map")
    parser.add_argument("removed", type=Path, nargs="?", help="a file with the tests to remove, one per line")
    parser.add_argument("--workers", default="auto", help="how many tests map runs at once")
    parser.add_argument("--breaks", type=int, default=20, help="the most breaks to try for each test")
    parser.add_argument("--part", default="1/1", help="which part of the check to run, such as 2/4")
    asked = parser.parse_args(args)
    repo = Path.cwd()
    if asked.step == "map":
        make_map(repo, asked.data, asked.workers)
        return 0
    if asked.removed is None:
        parser.error("name the file with the tests to remove")
    if not _own_worktree(repo):
        parser.error("this edits files under src: run it in a git worktree of its own with no change there")
    # Being told to stop must still put the source file back.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))
    removed = [line.strip() for line in asked.removed.read_text().splitlines() if line.strip()]
    part, parts = (int(n) for n in asked.part.split("/"))
    results = Check(repo, asked.data, removed).run(asked.breaks, part, parts)
    lost = [r for r in results if r.lost]
    noticed = sum(1 for r in results if r.removed)
    print(f"{len(removed)} tests to remove: {len(results)} breaks tried, {noticed} noticed, {len(lost)} by them alone")
    return 1 if lost else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
