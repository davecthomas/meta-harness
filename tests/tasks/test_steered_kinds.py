"""The console's Steer box and the Task API agree on which runs a message steers.

The Steer box shows only while a run of a kind in its STEERED list is going, and the API takes a steer only then
(tasks/steering.py, from shared.WORK_RUNS). If one list changed alone, the box would offer a steer the API refuses,
or the API would take one the box never offers.
"""

import json
import re
from pathlib import Path

import pytest

from meta_harness.run_service.shared import WORK_RUNS

pytestmark = pytest.mark.console_source

STEER_BOX = Path(__file__).resolve().parents[2] / "console/src/features/tasks/SteerBox.tsx"


def _steered() -> list[str]:
    """The kinds in the Steer box's STEERED list, as the console's source writes them."""
    found = re.search(r"const STEERED\s*=\s*(\[[^\]]*\])", STEER_BOX.read_text(encoding="utf-8"))
    assert found, f"no STEERED list in {STEER_BOX.name}: the check cannot compare it with shared.WORK_RUNS"
    return json.loads(found.group(1))


def test_the_steer_box_offers_a_steer_for_the_kinds_of_run_the_api_takes_one_for():
    assert sorted(_steered()) == sorted(WORK_RUNS), (
        f"STEERED in {STEER_BOX.name} is {_steered()}, and shared.WORK_RUNS is {list(WORK_RUNS)}. Change both."
    )
