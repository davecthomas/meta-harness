# Created by the meta-harness in run t-ee813fbb19c8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The plan steps ask `plan_pass.planning(goal)`, never the goal's status, whether a plan is being made."""

import re
from pathlib import Path

from meta_harness.planner import plan_pass

PLANNER = Path(__file__).parents[2] / "src" / "meta_harness" / "planner"
STEPS = (
    "plan_pass",
    "plan_api",
    "yolo",
    "actions",
    "needs",
    "updates",
    "suggestions",
    "plan_view",
    "plan_review",
)
# goal["status"] == "planning", goal.get("status") != "planning", and the same with a membership test.
COMPARES = re.compile(r"""status["']?\)?\]?\s*(==|!=|in|not in)\s*\(?\s*["']planning["']""")


def found(source: str) -> list[str]:
    return [line.strip() for line in source.splitlines() if COMPARES.search(line)]


def test_no_plan_step_compares_status_with_planning() -> None:
    bad = {name: hits for name in STEPS if (hits := found((PLANNER / f"{name}.py").read_text()))}
    assert not bad, f"ask plan_pass.planning(goal) instead: {bad}"


def test_the_check_catches_a_comparison() -> None:
    assert found('if goal["status"] == "planning":')
    assert found('if goal.get("status") != "planning":')
    assert not found("if plan_pass.planning(goal):")


def test_planning_is_status_or_intake() -> None:
    assert plan_pass.planning({"status": "planning"})
    assert plan_pass.planning({"status": "active", "intake_at": "2025-01-01T00:00:00+00:00"})
    assert not plan_pass.planning({"status": "active", "intake_at": None})
