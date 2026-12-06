"""The code host is one interface with one adapter (docs/specs/service-classes/09-code-host.md).

`run_service/code_host.py` is a module of functions that four services import, and whose access a call uses is a
hidden value. NOT_MOVED lists the files that still import it. The list only shrinks: what reads an issue's text
alone is in `issue_text.py`, and a call to the host goes through the adapter once it is built.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
IMPORTS = re.compile(
    r"run_service import [^\n]*\bcode_host\b|run_service\.code_host\b|"
    r"from meta_harness\.run_service import \(\s[^)]*\bcode_host\b",
    re.S,
)

NOT_MOVED = {
    "health/verifying.py",
    "planner/actions.py",
    "planner/base_fix.py",
    "planner/merge_checks.py",
    "planner/restart_checks_api.py",
    "planner/security_alerts.py",
    "planner/service.py",
    "planner/sweep.py",
    "planner/tracker_progress.py",
    "run_service/activities.py",
    "run_service/base_activities.py",
    "run_service/base_checks.py",
    "run_service/base_repair.py",
    "run_service/pause_activities.py",
    "run_service/restart_activities.py",
    "run_service/resume_activities.py",
    "supervisor/loop.py",
}


def _importing() -> set[str]:
    return {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "code_host.py" and IMPORTS.search(path.read_text())
    }


def test_no_new_file_imports_the_code_host_module() -> None:
    new = sorted(_importing() - NOT_MOVED)
    assert not new, f"read an issue's text with issue_text, and call the host through its adapter: {new}"


def test_a_file_that_moved_is_taken_out_of_the_list() -> None:
    moved = sorted(NOT_MOVED - _importing())
    assert not moved, f"these no longer import the code host module: take them out of NOT_MOVED: {moved}"
