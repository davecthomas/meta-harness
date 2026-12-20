# Created by the meta-harness in run t-bbc77e617650:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Only two places cancel a RunTask workflow: the scheduler's stop of a task flagged to cancel, and the Task
Manager's end at a pull request. Every other cancel goes through the Task API's `request_cancel`."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "meta_harness"
# (file, function) pairs allowed to cancel a workflow.
ALLOWED = {("scheduler/service.py", "cancel_run_task"), ("supervisor/loop.py", "end_at_pull_request")}


def _cancels_workflow(call: ast.Call) -> bool:
    """Whether the call is `<something>.get_workflow_handle(...).cancel(...)`."""
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "cancel"
        and isinstance(func.value, ast.Call)
        and isinstance(func.value.func, ast.Attribute)
        and func.value.func.attr == "get_workflow_handle"
    )


def _handle_names(tree: ast.AST) -> set[str]:
    """Names bound to a workflow handle, so `handle.cancel()` is seen too."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            name = getattr(node.value.func, "attr", "") or getattr(node.value.func, "id", "")
            if name in ("get_workflow_handle", "get_workflow_handle_for", "_handle"):
                names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return names


def offenders(source: str, path: str) -> list[str]:
    """The functions in `source` that cancel a workflow and are not allowed to."""
    tree = ast.parse(source)
    found: list[str] = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        handles = _handle_names(func)
        for node in ast.walk(func):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr != "cancel":
                continue
            held = isinstance(node.func.value, ast.Name) and node.func.value.id in handles
            if (held or _cancels_workflow(node)) and (path, func.name) not in ALLOWED:
                found.append(f"{path}:{func.name}")
    return sorted(set(found))


def test_only_two_places_cancel_a_run_task_workflow() -> None:
    bad: list[str] = []
    for file in SRC.rglob("*.py"):
        bad += offenders(file.read_text(), file.relative_to(SRC).as_posix())
    assert not bad, f"these cancel a RunTask workflow directly; call the Task API's cancel instead: {bad}"


def test_the_guard_fails_a_direct_cancel() -> None:
    source = "async def stop(client, task_id):\n    await client.get_workflow_handle(task_id).cancel()\n"
    assert offenders(source, "x.py") == ["x.py:stop"]
    held = "async def stop(client, task_id):\n    handle = client.get_workflow_handle(task_id)\n    await handle.cancel()\n"
    assert offenders(held, "x.py") == ["x.py:stop"]
