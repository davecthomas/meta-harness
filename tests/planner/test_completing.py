"""Completing an issue (planner/completing.py): the drafting Fix with AI's routes use, without a model or a database.
Each section's text is pinned as it was written before the drafting moved out of the routes (planner/fix_issue.py)."""

import pytest

from meta_harness.planner import completing
from meta_harness.planner.tracker import Issue, acceptance_checks, issue_paths


def _issue(body: str = "") -> Issue:
    return Issue(
        ref="github:o/r#1",
        repo="o/r",
        number=1,
        title="t",
        body=body,
        labels=[],
        state="open",
        checks=acceptance_checks(body),
        paths=issue_paths(body),
    )


def test_the_shipped_fixing_settings_pass_their_check(monkeypatch):
    completing.check_settings()
    monkeypatch.setattr(completing, "settings", lambda: {"engine": "claude", "model": "", "body_chars": 1})
    with pytest.raises(RuntimeError, match="issue_fixing.model"):
        completing.check_settings()


def test_a_doubted_part_goes_under_its_own_heading_and_paths_get_a_paths_line():
    issue = Issue(ref="github:o/r#1", repo="o/r", number=1, title="t", body="", labels=[], state="open")
    issue.checks = ["make test"]
    assert completing.heading_for("acceptance_checks", issue) == "More acceptance checks"
    assert completing.heading_for("paths", issue) == "Paths"
    assert completing.section_text("paths", "src/a,\n docs") == "Paths: src/a, docs"
    assert completing.section_text("paths", "Paths: src/a") == "Paths: src/a"
    assert completing.section_text("acceptance_checks", "make test\n* make lint") == "- make test\n* make lint"
    sized = {"missing": ["testable_outcome"], "doubts": [{"part": "acceptance_checks", "reason": "old parser"}]}
    assert completing.marked_parts(sized) == {"acceptance_checks": "old parser", "testable_outcome": ""}


def test_the_models_parts_are_written_as_they_were():
    checks = {
        "acceptance_checks": [
            "uv run pytest -q tests/planner/test_fix_issue.py",
            " `uv run ruff check .` ",
            "",
            "uv  run pytest -q tests/planner/test_fix_issue.py",
        ]
    }
    assert completing.draft_text("acceptance_checks", checks) == (
        "- `uv run pytest -q tests/planner/test_fix_issue.py`\n- `uv run ruff check .`"
    )
    paths = {"paths": ["src/sizing_card.py", " `docs` ", "", "src/sizing_card.py"]}
    assert completing.draft_text("paths", paths) == "Paths: src/sizing_card.py, docs"
    assert completing.draft_text("paths", {"paths": []}) == ""
    outcome = {"testable_outcome": " The card  shows\n the size. "}
    assert completing.draft_text("testable_outcome", outcome) == "The card shows the size."


def test_a_persons_parts_are_written_as_they_were_and_an_empty_one_is_refused():
    written = completing.section_text("acceptance_checks", "make test\n* make lint\n\n- `uv run pytest -q`\n")
    assert written == "- make test\n* make lint\n- `uv run pytest -q`"
    assert completing.section_text("paths", "src/a,\n docs, \nconsole/src") == "Paths: src/a, docs, console/src"
    assert completing.section_text("paths", " Paths: src/a, docs \n") == "Paths: src/a, docs"
    assert completing.section_text("testable_outcome", " The card shows the size. ") == "The card shows the size."
    with pytest.raises(ValueError, match="paths is empty"):
        completing.section_text("paths", " \n ")


def test_a_plan_adds_only_the_checks_and_paths_the_issue_does_not_hold():
    issue = _issue("Fix it.\n\nPaths: src/a\n\n## Acceptance checks\n\n- `make test`\n\nSee docs/guide.md.")
    checks = ["make test", "uv run pytest -q tests/a", " npm test "]
    paths = ["src/a", "docs/guide.md", "console/src"]

    adds = completing.plan_adds(issue, checks, paths)

    assert adds == {
        "acceptance_checks": "- `uv run pytest -q tests/a`\n- `npm test`",
        "paths": "Paths: console/src",
    }
    assert completing.plan_adds(issue, ["make test"], ["src/a"]) == {}, "what it holds is added once"
    assert list(completing.plan_adds(_issue(), [], ["src/b"])) == ["paths"]
