"""The planning prompt is config/prompts/plan-goal-v2.txt with its blocks, and says what planning.py said before it
moved there (docs/technical-design.md, "Prompts in one folder").

Each case's text is in tests/planner/planning_prompt/<case>.txt. A change to the prompt on purpose writes the new
text there too: MH_WRITE_PROMPT_CASES=1 uv run pytest tests/planner/test_planning_prompt.py
"""

import os
from pathlib import Path

import pytest

from meta_harness import issue_text, prompts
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
# Each repo's own checks: o/web runs two, and o/api, which it leaves out, runs none.
OWN = {"o/web": ["lint", "web tests"]}


def _cases() -> dict[str, dict]:
    return {
        "plain": {},
        "spec": {"spec": SPEC},
        "issues": {"issues": ISSUES},
        "spec-and-issues": {"spec": SPEC, "issues": ISSUES},
        "replan": {"issues": ISSUES, "note": "Split the route in two.", "previous": PREVIOUS, "stuck": STUCK},
        "continue": {"note": planning.continue_note(), "previous": PREVIOUS},
        "track": {"policy": "track"},
        # Review of VL-15379: a draft with no body, a note that ends in a new line, more issues than are shown.
        "blank-body": {
            "note": "Name the route.\n",
            "previous": [*PREVIOUS, {"draft_id": "d3", "repo": "o/api", "title": "Docs", "body": "", "depends_on": []}],
        },
        "cut": {"issues": ISSUES, "settings": {"max_issues": 2}},
    }


@pytest.mark.parametrize("case", sorted(_cases()))
def test_the_planning_prompt_says_what_it_said_before_it_moved(case, monkeypatch):
    given = dict(_cases()[case])
    monkeypatch.setattr(config_store, "budget_policy", lambda: given.pop("policy", "block"))
    shipped = {**planning.settings(), **given.pop("settings", {})}
    monkeypatch.setattr(planning, "settings", lambda: shipped)
    # The stuck tasks' markers carry a new code each time.
    monkeypatch.setattr(stuck_causes.secrets, "token_hex", lambda n: "0" * 2 * n)

    said = planning.prompt(
        GOAL,
        given.get("note"),
        given.get("previous"),
        given.get("issues"),
        given.get("spec"),
        given.get("stuck"),
        own=OWN,
    )

    expected = CASES / f"{case}.txt"
    if os.environ.get("MH_WRITE_PROMPT_CASES"):
        expected.write_text(said + "\n", encoding="utf-8")
    assert said + "\n" == expected.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("body", "lacks", "fields"),
    [
        ("Change src/export.py.\n\n## Acceptance checks\n\n- `make test`", "a Paths: line", "paths"),
        ("Add an export.\n\nPaths: src/export.py", "acceptance checks", "checks"),
        ("Change src/export.py. Run make test.", "acceptance checks and a Paths: line", "checks and paths"),
        ("Add an export.\n\nPaths: src/export.py\n\n## Acceptance checks\n\n- `make test`", "", ""),
        # An unread issue from someone with no write access: the note would tell of the text it hides.
        (planning.withheld(), "", ""),
    ],
    ids=["no paths", "no checks", "neither, but for a sentence", "both", "withheld"],
)
def test_the_issue_list_notes_what_each_issue_lacks_above_its_own_words(body: str, lacks: str, fields: str) -> None:
    checks, paths = issue_text.acceptance_checks(body), issue_text.issue_paths(body)
    issue = Issue("o/web#7", "o/web", 7, "Export", body, [], "open", checks=checks, paths=paths)

    said = planning.prompt(GOAL, None, None, [issue])

    note = (
        f"(Muxxy wrote this note: the issue lacks {lacks} in the form Muxxy reads. If you keep it, give {fields} "
        "in your plan_issue call, even when a sentence in the issue names them.)\n"
    )
    entry = said.split("--- issues ---\n")[1].split("\n\n--- end of issues ---")[0]
    assert entry == f"## o/web#7 (o/web): Export\n{note if lacks else ''}{body}"


def test_the_planning_prompt_names_each_repos_own_checks_and_asks_for_checks_narrowed_to_the_task():
    said = " ".join(planning.prompt(GOAL, None, None, own=OWN).split())

    assert "These are the checks on the newest commit of o/web's default branch: lint, web tests." in said
    assert "Muxxy found no checks on the newest commit of o/api's default branch." in said
    assert "Narrow each one to what the task changes" in said
    assert "repository's own test and lint commands, run on the files the task changes" in said
    assert "never write its whole test suite as an acceptance check" in said
    assert "The whole suite is those checks' to run, on every push." in said
    # A goal whose repos' checks were not read is told each runs none.
    assert said.count("Muxxy found no checks") == 1
    assert " ".join(planning.prompt(GOAL, None, None).split()).count("Muxxy found no checks") == 2


def test_the_planners_startup_fills_every_planning_prompt(monkeypatch):
    """Review of VL-15379: a prompt file missing, or whose names drifted from the code's, stops the planner at
    startup, before any goal is planned with it."""
    filled = []
    render = prompts.render

    def recorded(name: str, /, **values: str) -> prompts.Prompt:
        filled.append(name)
        return render(name, **values)

    monkeypatch.setattr(prompts, "render", recorded)
    planning.check_prompts(planning.settings())

    # The voice and the split rule it holds are filled too, from files of their own, and each repo's own checks.
    assert set(planning.PROMPTS) | {"own-checks", "own-checks-none"} <= set(filled)


def test_a_planning_prompt_that_cannot_be_filled_stops_the_planner(monkeypatch):
    render = prompts.render

    def broken(name: str, /, **values: str) -> prompts.Prompt:
        if name == "plan-goal-issues-cut":
            raise prompts.PromptError("plan-goal-issues-cut needs a value it did not get: shown")
        return render(name, **values)

    monkeypatch.setattr(prompts, "render", broken)

    with pytest.raises(RuntimeError, match="the planning prompt: plan-goal-issues-cut"):
        planning.check_prompts(planning.settings())
