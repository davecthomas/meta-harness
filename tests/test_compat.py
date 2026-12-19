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
SRC = ROOT / "src" / "meta_harness"
CONSOLE = ROOT / "console" / "src"

# Each piece by its file and the name it goes by there, with the condition that ends it. A file that names plan_only
# has an entry by that name.
LEGACY: dict[str, str] = {
    "src/meta_harness/planner/migrations/0123_goal_plan_only_follows_stop.sql::goal_plan_only_follows_stop": (
        "The trigger keeps planner.goal.plan_only in step with stops_after for code from before that reads it. Ends "
        "once the pull request that took plan_only out of the code is deployed: a migration drops the trigger, its "
        "function and the plan_only column."
    ),
    "src/meta_harness/planner/goal_types.py::plan_only": (
        "asked_stop reads a request's plan_only when it names no stops_after: a New goal page loaded before "
        "stops_after, its form half filled, is not reloaded by a new version, and its Plan only must not build. Ends "
        "with the migration that drops the plan_only column."
    ),
    "src/meta_harness/planner/service.py::plan_only": (
        "GoalIn.plan_only, the field asked_stop reads. Ends with the migration that drops the plan_only column."
    ),
    'src/meta_harness/planner/actions.py::"findings": {"blocking": grouped["blocking"]': (
        "The plan decision's findings in actions._around, for a page loaded before the review served its own groups "
        "(review_run.current), so it still draws the plan's open findings. Ends with the migration that drops the "
        "plan_only column."
    ),
    'src/meta_harness/planner/document_review.py::"settled": settled': (
        "The document review's groups.settled, for a page loaded before fixed and dismissed findings were told apart, "
        "so it still draws the findings no longer open. Ends with the migration that drops the plan_only column."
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
    "src/meta_harness/scheduler/admission.py::_before_kinds": (
        "A task with no kind, which a task client from before kinds made, is a document's review by its ref and its "
        "fix by the goal's served document_fix. Ends once no tasks.task row with no kind is queued or blocked."
    ),
    "src/meta_harness/planner/sweep.py::_fix_before_kinds": (
        "A canceled task with no kind is a fix's when its issue was filed as a fix of the goal's document, so the "
        "sweep never makes it again from its issue. Ends once no tasks.task row with no kind is canceled in an open "
        "goal."
    ),
    "src/meta_harness/supervisor/loop.py::_fix_before_kinds": (
        "A task with no kind is a reviewing goal's fix when it is the task of the fix under way. Ends once no "
        "tasks.task row with no kind is open."
    ),
    "src/meta_harness/planner/service.py::fixes_before_kinds": (
        "A goal's issue whose task has no kind is a fix issue when a fix of its document was filed as it, so no plan "
        "plans over it. Ends once no planner.document_fix row names a task with no kind."
    ),
    "src/meta_harness/run_service/document_fix.py::_before_kinds": (
        "A request with no kind, from a run workflow from before kinds or for a task with none, is a document's fix "
        'when its fix\'s row names its task, for a docs task or one whose type is "" (a worker from before the type '
        "was passed): the row gives its one path and its seed. Ends once no run workflow from before kinds is running "
        "and no tasks.task row with no kind is open."
    ),
    "src/meta_harness/run_service/activities.py::_kind_before_kinds": (
        "A request with no kind is a review when it is a planning task pinned to a profile with no create_issue tool, "
        "of the document when its title starts with shared.DOCUMENT_REVIEW_TITLE, and a fix by its row. Ends once no "
        "run workflow from before kinds is running and no tasks.task row with no kind is open."
    ),
    "src/meta_harness/run_service/workflows.py::HELD_WORDS": (
        "A merge's answer with no held says who it waits on in its detail's first words (held_of), from a worker from "
        "before MergeResult.held was sent or a history recorded before it. Ends once no run workflow from before then "
        "is running."
    ),
    "src/meta_harness/planner/document_fix.py::_OLD_UNREAD": (
        "The lead the code before kept on a fix's why when its document could not be read after it merged. Ends once "
        "no planner.document_fix row's why starts with it."
    ),
}


def test_each_piece_of_compat_code_is_still_there():
    gone = [entry for entry in LEGACY if entry.split("::")[1] not in (ROOT / entry.split("::")[0]).read_text()]
    assert gone == [], f"{gone} are gone: take them off LEGACY"


def test_no_code_names_plan_only_but_what_legacy_lists():
    """A goal's stop is its stops_after column alone. The database keeps plan_only in step with it for code from
    before (LEGACY's first entry), and only the reader of an older page's request names it, so the migration that
    drops the column finds no other code that names it (tests/test_migrations_only_add.py)."""
    files = [*SRC.rglob("*.py"), *CONSOLE.rglob("*.ts"), *CONSOLE.rglob("*.tsx")]
    found = sorted(str(path.relative_to(ROOT)) for path in files if re.search(r"\bplan_only\b", path.read_text()))
    listed = sorted(entry.split("::")[0] for entry in LEGACY if entry.endswith("::plan_only"))
    assert found == listed, (
        f"{sorted(set(found) - set(listed))} name plan_only. Ask goal_types where a goal stops (stop_of) and how it "
        "ended (ending). A request names its stop as stops_after."
    )
