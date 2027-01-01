"""A goal's current work is read through planner/membership.py.

A task's goal_id says which goal made it, and stays when its issue leaves that goal. So code that reads a goal's
tasks by goal_id for current work (what needs a person, the goal's standing, its progress, the Task Manager's
moves) takes them through `membership.current`, which leaves out the tasks whose issue left. Spend and history
read every task the goal made, and are named here with why.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
# The readers of every task a goal made, by file and function: spend, history, and the goal's own lifecycle.
EVERY_TASK = {
    ("planner/auto_split.py", "stopped"): "joins each task to the goal's held links itself",
    ("planner/budget_api.py", "figures"): "spend: the goal's budget counts every task it paid for",
    ("planner/budget_api.py", "changed"): "spend: the goal's budget counts every task it paid for",
    ("planner/cancel_issues.py", "with_open_pull_request"): "the goal's lifecycle: an ended goal's open pull requests",
    ("planner/follow_on.py", "merged"): "history: what the goal's merged work left to do",
    ("planner/former_devs.py", "_end"): "the goal's lifecycle: a former Muxxy dev's work on Muxxy's own repo ends",
    ("planner/lanes.py", "lanes"): "history: an issue's build, one the goal stopped or let go too",
    ("planner/narratives.py", "_goal_facts"): "history: the goal's story",
    ("planner/planning_spend.py", "runs"): "spend: the goal's planning runs, and what they cost",
    ("planner/service.py", "goal_cancel_effects"): "the goal's lifecycle: what canceling the goal stops",
    ("planner/service.py", "issues_view"): "joins each task to the goal's held links itself",
    ("planner/service.py", "goal_spend"): "spend: where the goal's money went",
    ("planner/service.py", "tell_running"): "the goal's lifecycle: its running tasks hear of a change to it",
    ("planner/sweep.py", "_make_pull_request_task"): "a pull request goal's one task, in any status, is made once",
    ("planner/sweep.py", "_complete_pull_request_goal"): "a pull request goal is met by its one task, in any status",
    ("planner/sweep.py", "cancel_goal_tasks"): "the goal's lifecycle: a canceled goal's work stops",
    ("planner/sweep.py", "_note_set_aside"): "joins each task to the goal's held links itself (aside.note)",
    ("planner/sweep.py", "_hold_for_people"): "joins each task to the goal's held links itself",
    ("planner/sweep.py", "_unended_task_ids"): "joins each task to the goal's held links itself",
    ("planner/sweep.py", "_cancel_for_closed_issues"): "joins each task to the goal's closed links itself",
    ("planner/sweep.py", "_watch_pull_requests"): "the goal's lifecycle: a pull request it opened merges or closes",
    ("planner/tracker_progress.py", "write"): "joins each task to the goal's held links itself",
    ("planner/updates.py", "_now"): "joins each task to the goal's held links itself (updates.facts)",
}


def _goal_reads(tree: ast.AST) -> list[tuple[str, ast.Call, list[ast.AST]]]:
    """Each call that lists a goal's tasks (tasks.list with a goal, cost_facts.every_task with a goal), with the
    function it is in and the nodes above it."""
    found = []

    def walk(node: ast.AST, function: str, above: list[ast.AST]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Call) and _lists_a_goals_tasks(node):
            found.append((function, node, above))
        for child in ast.iter_child_nodes(node):
            walk(child, function, [*above, node])

    walk(tree, "", [])
    return found


def _lists_a_goals_tasks(call: ast.Call) -> bool:
    args = call.args
    func = call.func
    named = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
    # asyncio.to_thread(tasks.list, statuses, goal_id, ...): the listing is its first argument.
    if named == "to_thread" and args and isinstance(args[0], ast.Attribute) and args[0].attr == "list":
        return len(args) > 2 and not (isinstance(args[2], ast.Constant) and args[2].value is None)
    if named == "list" and isinstance(func, ast.Attribute) and _is_tasks(func.value):
        return len(args) > 1 and not (isinstance(args[1], ast.Constant) and args[1].value is None)
    if named == "every_task":
        return len(args) > 1 and not (isinstance(args[1], ast.Constant) and args[1].value is None)
    return False


def _is_tasks(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "tasks") or (
        isinstance(node, ast.Attribute) and node.attr == "tasks"
    )


def _through_membership(above: list[ast.AST]) -> bool:
    """Whether the listing is the argument of membership.current, or its answer is."""
    for node in reversed(above):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr == "current":
            return True
        # asyncio.to_thread(membership.current, ...): off the event loop, as the planner's async code reads.
        if node.args and isinstance(node.args[0], ast.Attribute) and node.args[0].attr == "current":
            return True
    return False


def _readers() -> list[tuple[str, str, int, bool]]:
    found = []
    for path in sorted([*(SRC / "planner").glob("*.py"), *(SRC / "supervisor").glob("*.py")]):
        tree = ast.parse(path.read_text())
        for function, call, above in _goal_reads(tree):
            found.append((str(path.relative_to(SRC)), function, call.lineno, _through_membership(above)))
    return found


def test_every_reader_of_a_goals_current_work_leaves_out_the_tasks_whose_issue_left():
    unnamed = [
        f"{file}:{line} {function}"
        for file, function, line, through in _readers()
        if not through and (file, function) not in EVERY_TASK
    ]
    assert unnamed == [], (
        "these read a goal's tasks by goal_id: take them through membership.current, or name them in EVERY_TASK "
        "with why they need every task the goal made"
    )


def test_each_reader_of_every_task_named_is_still_there():
    named = {(file, function) for file, function, _, _ in _readers()}
    assert set(EVERY_TASK) <= named, f"no longer there: {sorted(set(EVERY_TASK) - named)}"
