"""One status for a task on every page (shown.py)."""

import ast
import re
from pathlib import Path

import pytest

from meta_harness import shown

pytestmark = pytest.mark.console_source

STATUS_TS = Path(__file__).parents[1] / "console/src/components/status.ts"


def _task(status: str = "running", **more) -> dict:
    return {"id": "t-1", "status": status, **more}


@pytest.mark.parametrize(
    "task,goal,expected",
    [
        (_task("queued"), "active", "queued"),
        (_task("queued"), "paused", "paused_with_goal"),
        # 2026-12-05: a blocked task of a paused goal said "Blocked until" an issue that had closed.
        (_task("blocked"), "paused", "paused_with_goal"),
        (_task("running"), "active", "running"),
        (_task("running"), "paused", "pausing"),
        (_task("running", reason_kind="paused_with_goal"), "paused", "paused_with_goal"),
        (_task("running", pr_url="https://x/pull/1"), "active", "in_review"),
        # A review goes on while the goal is paused, and says so.
        (_task("running", pr_url="https://x/pull/1"), "paused", "in_review"),
        (_task("running", pr_url="https://x/pull/1", reason_kind="merge_checks_waiting"), "active", "merged"),
        (_task("running", waiting_on="budget"), "active", "needs_budget"),
        (
            _task("running", waiting_on="budget", budget_request={"manager": {"raising": True}}),
            "active",
            "raising_budget",
        ),
        (_task("running", waiting_on="review"), "paused", "review_window"),
        (_task("running", waiting_on="operator_review"), "active", "person_reviewing"),
        (_task("running", waiting_on="workflow_change"), "active", "needs_approval"),
        (_task("running", waiting_on="sandbox", reason_kind="waiting_for_sandbox"), "active", "waiting_for_sandbox"),
        # A change to Muxxy's own repo whose review passed is not ready to merge while a person has yet to approve it.
        (_task("ready", approval={"waits": True}), "active", "needs_approval"),
        (_task("ready", approval={"waits": False, "sent_back": True}), "active", "sent_back"),
        (_task("ready", approval={"waits": False, "sent_back": False}), "active", "ready"),
        (_task("failed"), "paused", "failed"),
        (_task("closed", reason_kind="paused_with_goal"), "paused", "closed"),
        (_task("failed", standing={"owner": "outside"}), "active", "waits_outside"),
        (_task("queued", held={"kind": "outside"}), "paused", "waits_outside"),
        (_task("review_unresolved"), "paused", "review_unresolved"),
        (_task("queued"), None, "queued"),
    ],
)
def test_a_task_shows_one_status_from_its_own_state_and_its_goals(task, goal, expected):
    assert shown.of_task(task, goal) == expected


@pytest.mark.parametrize(
    "task,waits",
    [
        (_task("running", pr_url="https://x/pull/1", reason_kind="waiting_for_checks"), True),
        (_task("running", pr_url="https://x/pull/1", reason_kind="merge_checks_waiting"), True),
        (_task("running", pr_url="https://x/pull/1", reason_kind="back_to_checks"), True),
        # It waits for a person before its checks matter.
        (_task("running", reason_kind="waiting_for_checks", waiting_on="budget"), False),
        (_task("running", pr_url="https://x/pull/1"), False),
        (_task("running", reason_kind="waiting_for_sandbox"), False),
        (_task("ready", standing={"situation": "merge_waiting", "checks_pending": True}), True),
        # GitHub has not said yet whether it can merge: no check is waited for.
        (_task("ready", standing={"situation": "merge_waiting", "checks_pending": False}), False),
        (_task("ready", standing={"situation": "merge_waiting"}), False),
        (_task("ready", standing={"owner": "supervisor", "situation": "checks_missing_waiting"}), True),
        (_task("ready", standing={"owner": "operator", "situation": "ready"}), False),
        (_task("ready"), False),
        (_task("queued"), False),
        # A kind a task kept from before it ended says nothing about now.
        (_task("failed", reason_kind="waiting_for_checks"), False),
        (_task("closed", reason_kind="merge_checks_waiting"), False),
    ],
)
def test_a_task_waits_for_checks_only_while_its_next_step_does(task, waits):
    assert shown.waits_for_checks(task) is waits


def test_each_wait_for_checks_is_a_kind_or_a_situation_the_code_records():
    from meta_harness.supervisor import rules

    assert set(shown.CHECK_WAITS) <= set(shown.WAITING_KINDS)
    assert set(shown.CHECK_SITUATIONS) <= {name for rule in rules.RULES.values() for name in rule.situations}


def test_every_name_a_task_can_show_has_a_label_in_the_console():
    labels = set(re.findall(r"^  ([a-z_]+): \{ label:", STATUS_TS.read_text(), re.M))
    assert not set(shown.NAMES) - labels


CONSOLE = Path(__file__).parents[1] / "console/src"
# A badge drawn from a task's or an issue's own stored status, with no served `shown` beside it.
RAW_BADGE = re.compile(r"<StatusBadge status=\{[^\n]*?\b(task_status|(?:task|t|i|issue|read)\??\.status)\b[^\n]*?/>")


def test_no_page_draws_a_tasks_badge_from_its_stored_status_alone():
    """Every page shows the served status (statusOf, or a row's `shown`): 2026-12-05 the Table said Blocked and
    the Board said Paused for one task, each by its own rule."""
    found = []
    for path in sorted(CONSOLE.rglob("*.tsx")):
        if ".test." in path.name:
            continue
        for line in path.read_text().splitlines():
            hit = RAW_BADGE.search(line)
            if hit and "shown" not in hit.group(0) and "statusOf(" not in hit.group(0):
                found.append(f"{path.relative_to(CONSOLE)}: {line.strip()[:120]}")
    assert found == []


def test_the_consoles_old_rules_for_a_tasks_label_are_gone():
    source = "\n".join(p.read_text() for p in CONSOLE.rglob("*.ts*") if ".test." not in p.name)
    for rule in ("withGoalPaused", "waitingStatus", "listedStatus", "cardStatus", "shownStatus("):
        assert rule not in source, rule


def test_a_pause_tells_every_page_that_the_goals_tasks_and_issues_changed():
    from meta_harness.events.types import CHANGES

    assert {"goal", "task", "issue", "needs"} <= set(CHANGES["goal_changed"])


# --- A task's stage and whether a model works on it (shown.stage, shown.working) ---------------------------------

PR = "https://github.com/o/r/pull/7"
SRC = Path(__file__).parents[1] / "src/meta_harness"


@pytest.mark.parametrize(
    "task,expected",
    [
        (_task("queued"), "queued"),
        (_task("blocked"), "queued"),
        (_task("running"), "running"),
        (_task("taken_over"), "running"),
        # 2026-12-09: a task with a pull request, open or merged, showed under Running. It is in review until it
        # ends: through a fix round, the merge, and the wait for the merge commit's checks.
        (_task("running", pr_url=PR), "review"),
        (_task("running", pr_url=PR, reason_kind="fixing_findings"), "review"),
        (_task("running", pr_url=PR, reason_kind="merge_checks_waiting"), "review"),
        (_task("running", pr_url=PR, reason_kind="merge_checks_fixing"), "review"),
        (_task("taken_over", pr_url=PR), "review"),
        (_task("queued", pr_url=PR), "review"),
        (_task("ready", pr_url=PR), "review"),
        (_task("closed", pr_url=PR), "done"),
        (_task("failed", pr_url=PR), "stopped"),
        (_task("canceled"), "stopped"),
        (_task("review_unresolved", pr_url=PR), "stopped"),
    ],
)
def test_a_tasks_stage_follows_its_change(task, expected):
    assert shown.stage(task) == expected


def test_every_task_status_has_a_stage_in_the_table():
    from meta_harness.tasks import store

    staged = {status for _, statuses, _ in shown._STAGE_RULES for status in statuses}
    assert set(store.TRANSITIONS) == staged


def test_the_statuses_not_over_are_every_task_status_but_the_ones_over():
    # shown.py cannot import the Task API's store, which imports it, so this test keeps the two lists in step.
    from meta_harness.tasks import store

    assert set(shown.OVER) <= set(store.TRANSITIONS)
    assert set(shown.NOT_OVER) == set(store.TRANSITIONS) - set(shown.OVER)


def _typed_out(statuses: tuple[str, ...]) -> list[str]:
    """Every list of plain strings outside shown.py that holds all of these statuses: one typed out by hand."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "shown.py" and path.parent == SRC:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Tuple | ast.List | ast.Set) and node.elts:
                words = {elt.value for elt in node.elts if isinstance(elt, ast.Constant)}
                if len(words) == len(node.elts) and set(statuses) <= words:
                    found.append(f"{path.relative_to(SRC)}:{node.lineno}")
    return found


def test_no_module_types_out_the_statuses_not_over_by_hand():
    # Six lists in the planner and the supervisor once typed out the statuses not over by hand. A new task status
    # had to reach each one, or a goal could be met with work left and Cancel could go missing. A list that holds
    # every one of them is built from shown.NOT_OVER instead.
    assert _typed_out(shown.NOT_OVER) == []


def test_no_module_types_out_the_statuses_whose_workflow_runs_by_hand():
    # Seven lists typed out running and taken_over by hand, and the scheduler's stop read running alone: a cancel
    # flagged a taken-over task and its run never stopped. A list that holds both is built from shown.LIVE instead.
    assert _typed_out(shown.LIVE) == []


def test_the_statuses_whose_workflow_runs_are_not_over():
    assert set(shown.LIVE) < set(shown.NOT_OVER)


def test_a_model_works_on_a_task_while_it_runs_and_holds_for_nothing():
    assert shown.working(_task("running", reason_kind="run_started"))
    # A fix round works, and stays in review.
    fixing = _task("running", pr_url=PR, reason_kind="fixing_findings")
    assert shown.working(fixing) and shown.stage(fixing) == "review"
    # A budget hold that lifts writes no kind, and the run goes on.
    assert shown.working(_task("running"))
    assert not shown.working(_task("running", pr_url=PR, reason_kind="waiting_for_checks"))
    assert not shown.working(_task("running", pr_url=PR, reason_kind="merge_checks_waiting"))
    assert not shown.working(_task("running", waiting_on="budget"))
    assert not shown.working(_task("running", waiting_on="sandbox", reason_kind="waiting_for_sandbox"))
    assert not shown.working(_task("ready", pr_url=PR))
    # A kind nobody sorted is not work: a card never says Working for a wait.
    assert not shown.working(_task("running", reason_kind="a_new_wait"))


def test_every_kind_the_run_workflow_writes_on_a_running_task_is_working_or_waiting():
    """A new kind is sorted when it is written, so a card never shows a wait as work or work as a wait."""
    source = (SRC / "run_service/workflows.py").read_text()
    kinds = set()
    for call in re.finditer(r'_task_status\(\s*"running".*?\)\n', source, re.S):
        if kind := re.search(r"kind=(.*?)(?:,\s*facts=|,\s*$|\)\s*$)", call.group(0), re.S | re.M):
            kinds |= set(re.findall(r'"([a-z_]+)"', kind.group(1)))
    assert {"run_started", "waiting_for_checks", "merge_checks_waiting", "fixing_findings"} <= kinds
    assert kinds - set(shown.WORKING_KINDS) - set(shown.WAITING_KINDS) == set()
    assert not set(shown.WORKING_KINDS) & set(shown.WAITING_KINDS)


# What shows or counts tasks by where they stand reads their stage (shown.stage, a task's `stage`, or the `stage`
# filter), never its stored status as running: the status is the run workflow's state. These files read that state
# itself, each for what only a live workflow can do.
WORKFLOW_STATE_READERS = {
    # A live workflow's controls: steer, cancel, the turn in progress, its plan.
    "console/src/features/tasks/TaskPage.tsx",
    # The reviews a live workflow is running now.
    "console/src/features/tasks/reviewing.tsx",
    # A live workflow waiting for an operator to pick an attempt.
    "src/meta_harness/planner/service.py",
    # A live workflow held for budget.
    "src/meta_harness/planner/budget_api.py",
}
RUNNING_STATUS = re.compile(
    r"""status["']?\]?\)?\s*(?:==|!=|===|!==)\s*["']running["']|status\s*=\s*'running'|statuses:\s*\[\s*["']running"""
)


def test_what_shows_tasks_by_where_they_stand_reads_their_stage():
    root = Path(__file__).parents[1]
    paths = [*sorted((root / "src/meta_harness/planner").rglob("*.py")), *sorted((root / "console/src").rglob("*.ts*"))]
    found = [
        f"{rel}: {line.strip()[:120]}"
        for path in paths
        if ".test." not in path.name and (rel := str(path.relative_to(root))) not in WORKFLOW_STATE_READERS
        for line in path.read_text().splitlines()
        if RUNNING_STATUS.search(line)
    ]
    assert found == []
    # The list names only files that still read the state.
    assert all(RUNNING_STATUS.search((root / rel).read_text()) for rel in WORKFLOW_STATE_READERS)
