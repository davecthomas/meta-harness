"""The architectural-coherence skill's scan (config/skills/architectural-coherence/coherence-scan.py): what a
change added to a list of exceptions, read from a real git repository made for the test."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from meta_harness.config import skills

SCRIPT = skills.skills_dir() / "architectural-coherence" / "coherence-scan.py"

GUARD = '''"""The one client. NOT_MOVED lists the files still to move, and the list only shrinks."""

NOT_MOVED = {
    "old/a.py",
    "old/b.py",
}
ALLOWED: set[str] = {"edge.py"}
COUNTS = {"x.py": 9}
'''

ROUTES = """NOT_MOVED = {
    "api.py": 3,
    "auth.py": 1,
}
"""

CONSOLE = """const NOT_MOVED = new Set([
  "pages/Goals.tsx",
  "pages/Tasks.tsx",
]);
"""


def _load():
    spec = importlib.util.spec_from_file_location("coherence_scan", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """A repository whose main branch holds three guarded lists, with a branch checked out on top of it."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "console").mkdir()
    (tmp_path / "tests" / "test_client.py").write_text(GUARD)
    (tmp_path / "tests" / "test_routes.py").write_text(ROUTES)
    (tmp_path / "console" / "data.test.tsx").write_text(CONSOLE)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "switch", "-q", "-c", "change")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _scan(repo: Path) -> dict:
    found = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--base", "main"], cwd=repo, capture_output=True, text=True, check=True
    )
    return json.loads(found.stdout)


def test_a_change_that_adds_no_entry_reports_nothing(repo: Path):
    (repo / "tests" / "test_client.py").write_text(GUARD.replace('    "old/b.py",\n', ""))
    (repo / "tests" / "test_routes.py").write_text(ROUTES.replace('"api.py": 3', '"api.py": 2'))

    found = _scan(repo)

    assert found["findings"] == [] and found["counts"] == {"decided": 0, "candidates": 0}
    assert found["lists_checked"] == 3, "the two lists of test_client.py and the one of test_routes.py"


def test_a_file_added_to_a_not_moved_list_is_a_decided_finding_committed_or_not(repo: Path):
    (repo / "tests" / "test_client.py").write_text(GUARD.replace('"old/b.py",', '"old/b.py",\n    "new/c.py",'))
    before = _scan(repo)
    _git(repo, "commit", "-q", "-am", "stray")
    after = _scan(repo)

    for found in (before, after):
        [finding] = found["findings"]
        assert (finding["file"], finding["list"], finding["decides"]) == ("tests/test_client.py", "NOT_MOVED", True)
        assert finding["added"] == ["new/c.py"] and (finding["before"], finding["after"]) == (2, 3)
        assert found["counts"] == {"decided": 1, "candidates": 0}


def test_a_count_that_rises_and_a_new_counted_file_are_decided(repo: Path):
    (repo / "tests" / "test_routes.py").write_text(ROUTES.replace('"api.py": 3', '"api.py": 5, "new.py": 1'))

    [finding] = _scan(repo)["findings"]

    assert finding["raised"] == {"api.py": [3, 5]} and finding["added"] == ["new.py"] and finding["decides"]


def test_an_entry_added_to_an_allowed_list_is_a_candidate_and_another_constant_is_left_alone(repo: Path):
    changed = GUARD.replace('{"edge.py"}', '{"edge.py", "proxy.py"}').replace('{"x.py": 9}', '{"x.py": 9, "y.py": 1}')
    (repo / "tests" / "test_client.py").write_text(changed)

    found = _scan(repo)

    [finding] = found["findings"]
    assert (finding["list"], finding["tier"], finding["decides"], finding["added"]) == (
        "ALLOWED",
        "candidate",
        False,
        ["proxy.py"],
    )
    assert found["counts"] == {"decided": 0, "candidates": 1}


def test_a_typescript_list_is_read_and_a_list_new_with_the_change_is_not_compared(repo: Path):
    (repo / "console" / "data.test.tsx").write_text(CONSOLE.replace("]);", '  "pages/New.tsx",\n]);'))
    (repo / "tests" / "test_new_guard.py").write_text('NOT_MOVED = {"a.py", "b.py"}\n')

    found = _scan(repo)

    [finding] = found["findings"]
    assert (finding["file"], finding["added"]) == ("console/data.test.tsx", ["pages/New.tsx"])
    assert found["lists_checked"] == 2, "the new guard's list is read, and has nothing to be compared with"


def test_the_report_names_each_entry_and_an_unknown_base_is_said(repo: Path):
    (repo / "tests" / "test_client.py").write_text(GUARD.replace('"old/b.py",', '"old/b.py",\n    "new/c.py",'))
    scan = _load()

    text = scan.report(scan.scan("main"))
    missing = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--base", "origin/none", "--report"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )

    assert text.splitlines() == [
        "coherence-scan: 1 decided, 0 to confirm, in 2 lists this change touches",
        "- [decided] tests/test_client.py: NOT_MOVED gained 'new/c.py'",
    ]
    assert missing.returncode == 1 and "git knows no commit origin/none" in missing.stdout
