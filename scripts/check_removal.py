"""Checks whether removing tests would lose protection: it breaks lines they run, one at a time, and names each break
that only the tests to be removed notice.

Run it in a git worktree of its own, since it edits source files and puts each back. It takes two steps:

    uv run python scripts/check_removal.py map MAP.json
    uv run python scripts/check_removal.py check MAP.json REMOVED.txt [--part 1/4]

`map` runs the tests once and writes which test runs which line, and how long each test takes. `check` reads the tests
to remove, one `tests/file.py::test_name` per line. It exits 0 only when each of them noticed a break and a test that
stays noticed every one of those too. The parts of a check can run at once, each in a worktree of its own.

A pass is half of the rule. Someone also reads each test and names the kept test that checks the same result, since a
break here is a coarse one. It never tries a wrong amount, a changed constant, a changed sentence or one half of a
condition left out, and it never breaks code that a test runs only in a process of its own.
"""

import argparse
import ast
import json
import os
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

SOURCE = Path("src/meta_harness")
# A line that more test functions than this run is left alone: running them all for each break takes too long.
MOST_TESTS = 150
RAN_OUT = "the tests that stay ran out of time"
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
    """Runs pytest on this worktree's source. With no database it stops, since a skipped test notices nothing."""
    env = {k: v for k, v in os.environ.items() if k != "COVERAGE_CORE"}
    env |= {"PYTHONPATH": str(repo / "src"), "PYTHONDONTWRITEBYTECODE": "1", "MH_REQUIRE_DATABASE": "1"}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args]
    return subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True, timeout=limit)


def _cases(repo: Path, report: Path) -> Iterator[tuple[str, str, float]]:
    """Each row of pytest's report: its test function, how it ended and its seconds."""
    for case in ET.parse(report).iter("testcase"):
        parts = [*case.get("classname", "").split("."), case.get("name", "")]
        for cut in range(len(parts), 0, -1):
            file = "/".join(parts[:cut]) + ".py"
            if (repo / file).is_file():
                kinds = {child.tag for child in case}
                ended = "failed" if kinds & {"failure", "error"} else "skipped" if "skipped" in kinds else "passed"
                yield function_of("::".join([file, *parts[cut:]])), ended, float(case.get("time", 0))
                break


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def make_map(repo: Path, to: Path, workers: str) -> None:
    """Runs the tests once and writes the commit they ran on, the test functions that run each line, each test
    function's seconds and which did not pass. A line that runs at import is left out, since every test runs it."""
    from coverage import CoverageData

    covered = repo / ".coverage"
    covered.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder, "report.xml")
        spread = ["-n", workers] if workers != "0" else ["-n", "0", "--dist", "no"]
        ran = _pytest(
            repo, *spread, f"--cov={SOURCE}", "--cov-context=test", "--cov-report=", f"--junitxml={report}", "tests"
        )
        print(ran.stdout[-600:])
        if ran.returncode not in (0, 1) or not covered.exists():
            raise SystemExit(f"The tests did not run to the end. Fix what stopped them, then map again. {ran.stderr}")
        seconds: dict[str, float] = {}
        not_passed: set[str] = set()
        for test, how, took in _cases(repo, report):
            seconds[test] = seconds.get(test, 0) + took
            if how != "passed":
                not_passed.add(test)
    coverage = CoverageData(str(covered))
    coverage.read()
    lines: dict[str, dict[str, list[str]]] = {}
    for path in coverage.measured_files():
        module = Path(path).resolve().relative_to(repo.resolve() / SOURCE).as_posix()
        lines[module] = {
            str(line): sorted({function_of(c) for c in contexts})
            for line, contexts in coverage.contexts_by_lineno(path).items()
            if contexts and "" not in contexts
        }
    if not any(lines.values()):
        raise SystemExit("Coverage recorded no test names, so nothing could be checked. Map again with --workers auto.")
    commit = _git(repo, "rev-parse", "HEAD")
    made = {"commit": commit, "lines": lines, "seconds": seconds, "not_passed": sorted(not_passed)}
    to.write_text(json.dumps(made))
    print(f"{len(seconds)} test functions and {len(lines)} source files are in {to}")


class Check:
    """Whether the tests that stay notice what the tests to be removed notice."""

    def __init__(self, repo: Path, made: Path, removed: list[str]) -> None:
        self.repo = repo
        self.removed = removed
        read = json.loads(made.read_text())
        self.lines: dict[str, dict[str, list[str]]] = read["lines"]
        self.seconds: dict[str, float] = read["seconds"]
        if unknown := [t for t in removed if t not in self.seconds]:
            raise SystemExit(f"The map has no such test. Correct the list, or map again: {', '.join(unknown)}")
        # A test that failed part-way has only its first lines in the map.
        if partly := [t for t in removed if t in read["not_passed"]]:
            raise SystemExit(f"These did not pass as the map was made. Fix them, then map again: {', '.join(partly)}")
        files = [str(SOURCE), ":(glob)**/conftest.py", *sorted({t.split("::")[0] for t in removed})]
        if changed := _git(repo, "diff", "--name-only", read["commit"], "--", *files):
            raise SystemExit(f"These changed since the map was made. Map again: {', '.join(changed.splitlines())}")

    def _outcomes(self, tests: list[str], stop: bool = False) -> dict[str, str] | None:
        """How each test function ended, the worst of its rows. None when they ran out of time. stop: end at the
        first failure."""
        limit = max(300.0, 4 * sum(self.seconds.get(t, 0) for t in tests))
        with tempfile.TemporaryDirectory() as folder:
            names, report = Path(folder, "names"), Path(folder, "report.xml")
            names.write_text("\n".join(tests))
            args = [
                "--timeout=60",
                f"--junitxml={report}",
                *(["-x"] if stop else []),
            ]
            try:
                ran = _pytest(self.repo, *args, f"@{names}", limit=limit)
            except subprocess.TimeoutExpired:
                return None
            if ran.returncode not in (0, 1) or not report.exists():
                raise SystemExit(f"pytest could not run the tests: {ran.stdout[-600:]} {ran.stderr[-600:]}")
            ended: dict[str, str] = {}
            for name, how, _ in _cases(self.repo, report):
                ended[name] = max(ended.get(name, how), how, key=["passed", "skipped", "failed"].index)
        if ran.returncode == 1 and "failed" not in ended.values():
            raise SystemExit(f"pytest failed and named no test: {ran.stdout[-600:]}")
        return ended

    @contextmanager
    def _broken(self, one: Break) -> Iterator[None]:
        """The source with the break in, put back whatever happens."""
        path = self.repo / SOURCE / one.module
        whole = path.read_bytes()
        try:
            path.write_bytes(whole[: one.start] + one.new.encode() + whole[one.end :])
            yield
        finally:
            path.write_bytes(whole)

    def _noticed(self, one: Break) -> tuple[list[str], str]:
        """The tests to be removed that notice the break, and the test that stays that does: RAN_OUT when they were
        too slow to say, empty when none does."""
        tests = self.lines[one.module][str(one.line)]
        ours = [t for t in tests if t in self.removed]
        with self._broken(one):
            ended = self._outcomes(ours)
        noticed = [t for t in ours if ended is None or ended.get(t) != "passed"]
        # Quickest first, since the first to notice settles it.
        rest = sorted((t for t in tests if t not in self.removed), key=lambda t: self.seconds.get(t, 0))
        while noticed and rest:
            with self._broken(one):
                ended = self._outcomes(rest, stop=True)
            if ended is None:
                return noticed, RAN_OUT
            kept = next((t for t in rest if ended.get(t) == "failed"), "")
            if not kept:
                return noticed, ""
            # A test notices the break only when, alone, it fails with it and passes without it. One that fails by
            # chance, or after another test, is left out and the others are asked.
            with self._broken(one):
                alone = self._outcomes([kept])
            if alone == {kept: "failed"} and self._outcomes([kept]) == {kept: "passed"}:
                return noticed, kept
            rest.remove(kept)
        return noticed, ""

    def _to_try(self, test: str) -> tuple[list[Break], int]:
        """Every break of the lines a test runs, those that the fewest tests that stay run first, and how many lines
        are left out as run by too many tests."""
        found: list[tuple[int, Break]] = []
        left_out = 0
        for module, lines in sorted(self.lines.items()):
            staying = {int(n): len(set(t) - set(self.removed)) for n, t in lines.items() if test in t}
            crowded = {n for n in staying if len(lines[str(n)]) > MOST_TESTS}
            left_out += len(crowded)
            if staying.keys() - crowded:
                for one in breaks(module, (self.repo / SOURCE / module).read_text()):
                    if one.line in staying and one.line not in crowded:
                        found.append((staying[one.line], one))
        return [one for _, one in sorted(found, key=lambda f: f[0])], left_out

    def run(self, each: int, tests: list[str]) -> bool:
        """Tries up to `each` breaks for each of the tests and prints what came of each test. Whether every one of
        them can go: it noticed a break, and a test that stays noticed each one it did."""
        ended = self._outcomes(self.removed) or {}
        if bad := [t for t in self.removed if ended.get(t) != "passed"]:
            raise SystemExit(f"Each test to remove must pass, in time, before anything is broken: {', '.join(bad)}")
        results: dict[Break, tuple[list[str], str]] = {}
        fine = True
        for test in tests:
            all_, left_out = self._to_try(test)
            lost = noticed = 0
            for one in all_[:each]:
                if one not in results:
                    results[one] = self._noticed(one)
                by, kept = results[one]
                noticed += test in by
                if test in by and kept in ("", RAN_OUT):
                    lost += 1
                    why = kept or "no test that stays notices"
                    print(f"  {SOURCE / one.module}:{one.line} as {one.new[:90]}: {why}")
            verdict = "LOST" if lost else "SAFE" if noticed else "NOT JUDGED"
            fine = fine and verdict == "SAFE"
            print(
                f"{verdict} {test}: {min(each, len(all_))} of {len(all_)} breaks tried, {noticed} noticed, {lost} of "
                f"them by no test that stays; {left_out} lines left out, each run by over {MOST_TESTS} tests",
                flush=True,
            )
        return fine


def _own_worktree(repo: Path) -> bool:
    """Whether repo is a linked git worktree with no change under src."""
    own, shared = (Path(repo, _git(repo, "rev-parse", which)).resolve() for which in ("--git-dir", "--git-common-dir"))
    return own != shared and not _git(repo, "status", "--porcelain", "--", str(SOURCE))


def main(args: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("step", choices=["map", "check"])
    parser.add_argument("map", type=Path, help="the file that map writes and check reads")
    parser.add_argument("removed", type=Path, nargs="?", help="a file with the tests to remove, one per line")
    parser.add_argument("--workers", default="auto", help="how many tests map runs at once")
    parser.add_argument("--breaks", type=int, default=20, help="the most breaks to try for each test")
    parser.add_argument("--part", default="1/1", help="which part of the tests to check, such as 2/4")
    asked = parser.parse_args(args)
    repo = Path.cwd()
    if not _own_worktree(repo):
        parser.error("this edits files under src: run it in a git worktree of its own with no change there")
    if asked.step == "map":
        make_map(repo, asked.map, asked.workers)
        return 0
    if asked.removed is None:
        parser.error("name the file with the tests to remove")
    # Being told to stop, or a closed terminal, must still put the source file back.
    for told in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(told, lambda *_: sys.exit("stopped"))
    removed = [line.strip() for line in asked.removed.read_text().splitlines() if line.strip()]
    part, parts = (int(n) for n in asked.part.split("/"))
    return 0 if Check(repo, asked.map, removed).run(asked.breaks, removed[part - 1 :: parts]) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
