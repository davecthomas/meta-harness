"""The code that keeps something from before working, each piece once, with what ends it.

A deploy runs old and new code side by side, and rows and runs from before a change outlive it
(docs/technical-design.md, "Deploys"). So a change keeps a piece of code for what came before it: a column old code
reads, a row an older version wrote, a request from a worker that started before the deploy. Each piece is listed
here with the condition that ends it. The pull request that meets the condition deletes the piece and its entry, so
the list only shrinks: a new entry is a finding of the design-and-scope scan, as NOT_MOVED's is.
"""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[1]
# Where the pieces are: the control plane's code and the console's, which the console's own check runs this file for.
SOURCES = (ROOT / "src" / "meta_harness", ROOT / "console" / "src")

# Each piece by its file and the name it goes by there, with the condition that ends it. A file that names plan_only
# has an entry by that name.
LEGACY: dict[str, str] = {
    "src/meta_harness/planner/goal_types.py::plan_only": (
        "asked_stop reads a request's plan_only when it names no stops_after: a New goal page loaded before 1.93.0 "
        "(PR #1840), its form half filled, is not reloaded by a new version and sends plan_only alone, and its Plan "
        "only must not build. Ends once no New goal page loaded before 1.93.0 can still be open."
    ),
    "src/meta_harness/planner/service.py::plan_only": (
        "GoalIn.plan_only, the field asked_stop reads. Ends with asked_stop's read of it."
    ),
    "console/src/components/status.ts::Accepted with open findings": (
        "The ending labels in the status table copy said.ENDINGS, for a page that draws a goal's ending with no "
        "served words: a goal's dot in the history tree (GoalHistory.tsx, StatusIcon). Ends once each such page "
        "takes the goal's ending_said, as its badge does (goalLabel)."
    ),
    "src/meta_harness/planner/goal_types.py::runs": (
        "A goal from a document that stores no stage is from before the review and improve stages, and runs neither. "
        "Ends once no planner.goal row of goal_type spec has a null stage."
    ),
    "src/meta_harness/planner/goal_types.py::type_from": (
        "A row that stores no type works as its fields make it. The create route stores a type on every goal, and "
        "every goal from before types had its type stored at a planner start, so only store.create from a test makes "
        "such a row. Ends once store.NewGoal requires goal_type."
    ),
    "src/meta_harness/run_service/document_fix.py::_before_kinds": (
        "A request with no kind is a document's fix when its fix's row names its task, for a docs task or one whose "
        'type is "" (a worker from before the type was passed): the row gives its one path and its seed. The run '
        "workflow records the task's kind when it starts (load_task), so a workflow that started before tasks "
        "migration 0025 stored every task's kind may carry none. Ends once no run workflow that started before that "
        "migration's deploy is running."
    ),
    "src/meta_harness/run_service/activities.py::_kind_before_kinds": (
        "A request with no kind is a review when it is a planning task pinned to a profile with no create_issue tool, "
        "of the document when its title starts with shared.DOCUMENT_REVIEW_TITLE, and a fix by its row. The run "
        "workflow records the task's kind when it starts (load_task), so a workflow that started before tasks "
        "migration 0025 stored every task's kind may carry none. Ends once no run workflow that started before that "
        "migration's deploy is running."
    ),
    "src/meta_harness/run_service/workflows.py::HELD_WORDS": (
        "A merge's answer with no held says who it waits on in its detail's first words (held_of), in a history "
        "recorded before MergeResult.held was sent. Ends once no run workflow that started before PR #1847's deploy "
        "(1.93.3) is running."
    ),
    "src/meta_harness/planner/lessons_api.py::repo_guidance_decided": (
        "A run service from before asks for a repo's decided rules as each run starts, and it restarts last in a "
        "deploy: the route answers that there are none. Ends once production runs a release whose run service does not "
        "ask."
    ),
    "src/meta_harness/planner/repo_rules.py::ORIGINS": (
        "The reads leave out a planner.repo_rule row whose origin is `decision`, which an earlier release wrote. Ends "
        "once no such row is left."
    ),
    "src/meta_harness/planner/document_fix.py::_OLD_UNREAD": (
        "The lead the code before kept on a fix's why when its document could not be read after it merged. Ends once "
        "no planner.document_fix row's why starts with it."
    ),
}


def test_each_piece_of_compat_code_is_still_there():
    files = {entry: ROOT / entry.split("::")[0] for entry in LEGACY}
    elsewhere = [entry for entry, path in files.items() if not any(path.is_relative_to(s) for s in SOURCES)]
    assert elsewhere == [], f"{elsewhere} name no file of the control plane or the console"
    gone = [entry for entry, path in files.items() if entry.split("::")[1] not in path.read_text()]
    assert gone == [], f"{gone} are gone: take them off LEGACY"


def test_each_piece_goes_by_a_name():
    """A name stays while its code does: a fragment of code, with its quotes and brackets, breaks on a reformat. A
    piece with no name of its own goes by the words it holds."""
    unnamed = [entry for entry in LEGACY if not re.fullmatch(r"[A-Za-z_][\w ]*", entry.split("::")[1])]
    assert unnamed == [], f"{unnamed}: key each by the name of its function, constant or field"


def test_no_code_names_plan_only_but_what_legacy_lists():
    """A goal's stop is its stops_after column alone, and planner.goal has no plan_only (migration 0124). Only the
    reader of an older page's request names it, so no code reads or writes a column that is gone."""
    files = [*SOURCES[0].rglob("*.py"), *SOURCES[1].rglob("*.ts"), *SOURCES[1].rglob("*.tsx")]
    found = sorted(str(path.relative_to(ROOT)) for path in files if re.search(r"\bplan_only\b", path.read_text()))
    listed = sorted(entry.split("::")[0] for entry in LEGACY if entry.endswith("::plan_only"))
    assert found == listed, (
        f"{sorted(set(found) - set(listed))} name plan_only. Ask goal_types where a goal stops (stop_of) and how it "
        "ended (ending). A request names its stop as stops_after."
    )
