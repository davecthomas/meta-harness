"""A workflow step fails when the command it runs fails.

The control plane's test step piped pytest into `tee` with no `pipefail`, so the step ended with `tee`'s
status and a pull request with a failed test passed the check. This reads every workflow and fails a step
that pipes a command into `tee` before setting `pipefail`.
"""

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
STEP = re.compile(r"^ {6}- ", re.MULTILINE)
PIPED = re.compile(r"^(?P<command>[^#\n]*?)\|\s*tee\b", re.MULTILINE)
# A line whose own status says nothing: it only prints.
PRINTS = re.compile(r"^\s*(run:\s*)?echo\b")


def unguarded(text: str) -> list[str]:
    """Each line of a workflow that pipes a command into tee in a step with no pipefail before it."""
    found = []
    for step in STEP.split(text):
        for match in PIPED.finditer(step):
            if PRINTS.match(match["command"]) or "pipefail" in step[: match.start()]:
                continue
            found.append(match.group(0).strip())
    return found


def test_a_step_that_pipes_a_command_into_tee_sets_pipefail_first() -> None:
    faults = {
        path.name: lines for path in sorted(WORKFLOWS.glob("*.yml")) if (lines := unguarded(path.read_text("utf-8")))
    }
    assert not faults, (
        f"these steps end with tee's status, so a failed command passes the check: {faults}. "
        "Put `set -o pipefail` on the line before each."
    )


def test_the_check_reads_a_step_with_and_without_pipefail() -> None:
    bare = "      - run: uv run pytest -q | tee out.txt\n"
    guarded = "      - run: |\n          set -o pipefail\n          uv run pytest -q | tee out.txt\n"
    printing = '      - run: |\n          echo "it did not finish" | tee failed.txt\n'
    assert unguarded(bare) == ["run: uv run pytest -q | tee"]
    assert unguarded(guarded) == [] and unguarded(printing) == []
    assert unguarded(guarded + bare) == ["run: uv run pytest -q | tee"], "one step's pipefail covers no other"
