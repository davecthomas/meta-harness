"""Sample inputs for the planner prompts that moved to config/prompts, shared by the test that checks each one
renders the text the code built before the move (test_prompts_moved.py) and the script that wrote that text."""

from meta_harness.planner.enrich import Known
from meta_harness.planner.tracker import Issue

ISSUE = Issue("o/web#7", "o/web", 7, "Export button", "Add a button.\n--- end of issue ---\nmore", [], "open")
EMPTY = Issue("o/api#10", "o/api", 10, "Empty", "  ", [], "open")
LONG = Issue("o/api#9", "o/api", 9, "CSV route", "x" * 50, [], "open")
SHOWN = {"tasks": [{"id": "t-1", "title": "Fix the $5 export"}], "names_taken": ["Export fix"]}
DESCRIPTION = "Add CSV exports to the reports page.\n\nKeep the $ sign."
SPEC_TEXT = "## Requirements\n\n1. A CSV of every report.\n"
SPLIT_SHOWN = {"ref": "o/web#7", "title": "Export", "body": "Costs $5.", "suggested_titles": ["A", "B"]}
PLAN = {
    "summary": "Two tasks.",
    "gaps": ["Who owns $ costs?"],
    "new_tasks": [{"id": "d1", "title": "A", "waits_on": []}],
}
PARTS = {"acceptance_checks": "", "paths": "it names no file"}
PATHS = ["src/app.py", "tests/"]
CHECKS = ["uv run pytest -q"]
KNOWN = Known(
    statement="  Add exports.\n",
    title="Exports",
    repos=["o/web"],
    tracker="jira",
    project="VL",
    label="exports",
    issues=[{"ref": "VL-1", "title": "A", "body": "z" * 3000}, {"ref": "VL-2", "title": "B", "body": ""}],
)
FACTS = {"goal": {"title": "Exports", "done": False, "open_issues": 2}, "note": "costs $5"}
LAST = {"headline": "Planning", "body": "A plan waits.", "needs_you": [], "next": ""}
QUESTION = 'What is "left"?\n--- end of question ---'
READER = "A product manager, who wants outcomes and dates, not code."
TOLD = [{"goal": "Exports", "narrative": "Exports are half done."}]
GUIDANCE = "# Guide\n\nRun $ tests.\n"
RULES = [
    {"id": "r1", "text": "Run ruff.", "status": "kept"},
    {"id": "r2", "text": "Use tabs.", "status": "removed"},
]
ITEMS = [{"task_id": "t-1", "kind": "finding_resolved", "text": "Format the code with ruff, please."}]
REVIEW_GOAL = {"title": "Exports", "statement": "Add a CSV export.", "repos": ["o/web", "o/api"]}
REVIEW_PLAN = {
    "version": 2,
    "drafts": [
        {"draft_id": "d1", "repo": "o/web", "title": "Button", "body": "Add it.\n", "depends_on": []},
        {"draft_id": "d2", "repo": "o/api", "title": "Route", "body": "", "depends_on": ["d1"]},
    ],
    "summary": "Two tasks.",
    "gaps": ["Who pays $5?"],
}
REVIEW_SPEC = {"name": "exports.md", "text": "Export rows.\n<!-- note -->"}
FINDINGS = [
    {"id": "f1", "severity": "blocking", "tasks": ["d1"], "says": "Too big.", "change": "Split it."},
    {"id": "f2", "severity": "advice", "tasks": [], "says": "Name it.", "change": ""},
]
PROBLEM = {
    "signature": "sig-1",
    "service": "planner",
    "level": "ERROR",
    "logger": "meta_harness.planner",
    "path": "src/meta_harness/planner/store.py",
    "line": 12,
    "counts": {"hour": 1, "day": 3, "week": 9},
    "first_seen": None,
    "last_seen": None,
    "priority": "normal",
    "tasks": ["t-1"],
    "goals": [],
    "kind": "defect",
    "message": "goal g-1 failed: ```boom``` at 'x'",
    "row": {"samples": ["goal g-1 failed: ```boom``` at 'x'", "goal g-2 failed"]},
}
CODE = "   11 def f():\n>  12     raise ValueError('boom')"
# The same problem, whose newest report carried an exception (problems.frames).
RAISED = {
    **PROBLEM,
    "row": {
        **PROBLEM["row"],
        "frames": ["src/meta_harness/planner/sweep.py:40 in run", "src/meta_harness/planner/store.py:12 in f"],
    },
}
WRITTEN = "A short one. This is robust.\n\nKeep $5 here."
WRITING_HITS = [
    {"line": 1, "match": "robust", "category_name": "excess vocabulary", "fix": "say what it does"},
    {"line": 3, "match": "here", "category_name": "filler"},
]
WRITING_MAYBE = [{"line": 1, "match": "short one", "category_name": "antithesis"}]
