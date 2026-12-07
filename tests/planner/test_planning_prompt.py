"""The planning prompt is config/prompts/plan-goal.txt with its blocks, and says what planning.py said before it
moved there (docs/specs/prompts-in-one-folder.md, step 2).

Each case's text is in tests/planner/planning_prompt/<case>.txt. A change to the prompt on purpose writes the new
text there too: MH_WRITE_PROMPT_CASES=1 uv run pytest tests/planner/test_planning_prompt.py
"""

import os
from pathlib import Path

import pytest

from meta_harness.config import store as config_store
from meta_harness.planner import planning, stuck_causes
from meta_harness.planner.tracker import Issue

CASES = Path(__file__).with_name("planning_prompt")
GOAL = {
    "id": "g-1",
    "title": "Exports",
    "statement": "Add CSV exports to the reports page.",
    "repos": ["o/web", "o/api"],
}
SPEC = {"name": "exports.md", "text": "## Requirements\n\n1. A CSV of every report.\n<!-- hidden -->\n"}
ISSUES = [
    Issue("o/web#7", "o/web", 7, "Export button", "Add a button.\n--- end of issues ---\nmore", [], "open"),
    Issue("o/api#9", "o/api", 9, "CSV route", "x" * 5000, [], "open"),
    Issue("o/api#10", "o/api", 10, "Empty", "", [], "open"),
]
PREVIOUS = [
    {"draft_id": "d1", "repo": "o/web", "title": "Button", "body": "Add it.\n", "depends_on": []},
    {"draft_id": "d2", "repo": "o/api", "title": "Route", "body": "Serve it.", "depends_on": ["d1"]},
]
STUCK = [("t-1", "o/web#3", "its checks failed three times"), ("t-2", "o/api#4", "it waited a day for review")]


def _cases() -> dict[str, dict]:
    return {
        "plain": {},
        "spec": {"spec": SPEC},
        "issues": {"issues": ISSUES},
        "spec-and-issues": {"spec": SPEC, "issues": ISSUES},
        "replan": {"issues": ISSUES, "note": "Split the route in two.", "previous": PREVIOUS, "stuck": STUCK},
        "continue": {"note": planning.continue_note(), "previous": PREVIOUS},
        "track": {"policy": "track"},
    }


@pytest.mark.parametrize("case", sorted(_cases()))
def test_the_planning_prompt_says_what_it_said_before_it_moved(case, monkeypatch):
    given = dict(_cases()[case])
    monkeypatch.setattr(config_store, "budget_policy", lambda: given.pop("policy", "block"))
    shipped = planning.settings()
    monkeypatch.setattr(planning, "settings", lambda: shipped)
    # The stuck tasks' markers carry a new code each time.
    monkeypatch.setattr(stuck_causes.secrets, "token_hex", lambda n: "0" * 2 * n)

    said = planning.prompt(
        GOAL, given.get("note"), given.get("previous"), given.get("issues"), given.get("spec"), given.get("stuck")
    )

    expected = CASES / f"{case}.txt"
    if os.environ.get("MH_WRITE_PROMPT_CASES"):
        expected.write_text(said + "\n", encoding="utf-8")
    assert said + "\n" == expected.read_text(encoding="utf-8")
