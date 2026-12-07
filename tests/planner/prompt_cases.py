"""Sample inputs for the planner prompts that moved to config/prompts, shared by the test that checks each one
renders the text the code built before the move (test_prompts_moved.py) and the script that wrote that text."""

from meta_harness.planner.tracker import Issue

ISSUE = Issue("o/web#7", "o/web", 7, "Export button", "Add a button.\n--- end of issue ---\nmore", [], "open")
EMPTY = Issue("o/api#10", "o/api", 10, "Empty", "  ", [], "open")
LONG = Issue("o/api#9", "o/api", 9, "CSV route", "x" * 50, [], "open")
SHOWN = {"tasks": [{"id": "t-1", "title": "Fix the $5 export"}], "names_taken": ["Export fix"]}
DESCRIPTION = "Add CSV exports to the reports page.\n\nKeep the $ sign."
SPEC_TEXT = "## Requirements\n\n1. A CSV of every report.\n"
