"""A run that was promised a database stops its tests at once when it is gone.

On 2026-11-29 a task's sandbox lost its database to the kernel's memory limit a minute into a test run. Every
database test after that waited out a connection timeout and skipped, hundreds of them, and the agent went on
running tests against nothing. The sandbox now sets MH_REQUIRE_DATABASE=1, and tests/conftest.py stops the run.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# A port nothing listens on: the connection is refused at once.
NOWHERE = "postgresql://mh:mh@127.0.0.1:9/mh"


def _run(required: bool) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("MH_REQUIRE_DATABASE", "MH_TEST_DATABASE_URL")}
    env["MH_DATABASE_URL"] = NOWHERE
    if required:
        env["MH_REQUIRE_DATABASE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_display_copies.py"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_a_required_database_that_is_gone_stops_the_run_and_says_what_to_do():
    ended = _run(required=True)
    assert ended.returncode == 3, ended.stdout + ended.stderr
    assert "The test database cannot be reached" in ended.stdout + ended.stderr
    assert "Stop running tests" in ended.stdout + ended.stderr


def test_without_the_requirement_the_other_tests_still_run():
    ended = _run(required=False)
    assert ended.returncode == 0, ended.stdout + ended.stderr
