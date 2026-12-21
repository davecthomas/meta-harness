"""Every activity acts as its task's GitHub access, never the GitHub App by accident.

The acting interceptor reads whose access an activity uses from the goal or the task its arguments name, and else from
the task whose workflow runs it. An activity whose argument was a bare id, such as resume_state(task_id), once named
nobody: a Merge or a Retry pressed on a goal that acts as a person then reached GitHub as the App, which has no
installation on that person's repos, and the task waited for a sysadmin (t-ff5a9592cbe1). These drive the interceptor
with a fake next interceptor and a patched activity.info(); no test reaches GitHub or the database.
"""

import dataclasses
import re
import inspect
import typing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from meta_harness import acting, work
from meta_harness.run_service import acting_interceptor, worker
from meta_harness.run_service.resume_activities import resume_state

TASK = "t-0123456789ab"
GOAL = "g-0123456789ab"
OTHER_GOAL = "g-ba9876543210"
WORKER = Path(worker.__file__)


class _Next:
    """The next interceptor: answers with whose access the activity ran as."""

    async def execute_activity(self, input: Any) -> str:
        return work.current().acts_as


@pytest.fixture
def operators(monkeypatch: pytest.MonkeyPatch) -> None:
    """The task's goal acts as rob; another goal acts as ann; anything else names nobody (the App)."""
    monkeypatch.setattr(acting, "of_task", lambda task_id: "rob" if task_id == TASK else "")
    monkeypatch.setattr(acting, "of_goal", lambda goal_id: {GOAL: "rob", OTHER_GOAL: "ann"}.get(goal_id or "", ""))
    monkeypatch.setattr(acting_interceptor.activity, "info", lambda: SimpleNamespace(workflow_id=TASK))


def _naming_nothing(fn: Any) -> list[Any]:
    """Arguments of the activity's shape that name no goal and no task: every id empty, every request bare."""
    hints = typing.get_type_hints(fn)
    args: list[Any] = []
    for name in inspect.signature(fn).parameters:
        kind = hints.get(name)
        if kind is str:
            args.append("" if name in ("task_id", "goal_id") else "x")
        elif dataclasses.is_dataclass(kind):
            bare = object.__new__(kind)
            for field in ("task_id", "goal_id"):
                if field in {f.name for f in dataclasses.fields(kind)}:
                    object.__setattr__(bare, field, "")
            args.append(bare)
        else:
            args.append(None)
    return args


async def _acts_as(fn: Any, args: list[Any]) -> str:
    inbound = acting_interceptor._Inbound(_Next())  # type: ignore[arg-type]
    return await inbound.execute_activity(SimpleNamespace(fn=fn, args=args))  # type: ignore[arg-type]


def test_the_worker_registers_the_activities_these_tests_cover():
    assert "activities=list(ACTIVITIES)" in WORKER.read_text(encoding="utf-8"), (
        "the worker registers worker.ACTIVITIES, so every activity it runs is one this file checks"
    )
    assert len(set(worker.ACTIVITIES)) == len(worker.ACTIVITIES)


@pytest.mark.parametrize("fn", worker.ACTIVITIES, ids=lambda fn: fn.__name__)
async def test_an_activity_whose_arguments_name_nothing_acts_as_its_workflows_task(fn, operators):
    assert await _acts_as(fn, _naming_nothing(fn)) == "rob", (
        f"{fn.__name__} would reach GitHub as the GitHub App while its task's goal acts as a person"
    )


async def test_a_merge_pressed_on_a_persons_goal_reads_its_pull_request_as_them(operators):
    # resume_state(task_id) is the first activity of a workflow a Merge or a Retry starts.
    assert await _acts_as(resume_state, [TASK]) == "rob"


async def test_a_goal_or_a_task_the_arguments_name_comes_first(operators):
    by_goal = next(fn for fn in worker.ACTIVITIES if fn.__name__ == "goal_auto_merge")
    assert await _acts_as(by_goal, [OTHER_GOAL]) == "ann"
    assert acting.named_by(by_goal, [OTHER_GOAL]) == (OTHER_GOAL, "")
    asks = next(fn for fn in worker.ACTIVITIES if fn.__name__ == "asks_nobody")
    assert acting.named_by(asks, [GOAL, TASK]) == (GOAL, TASK)


async def test_a_local_starters_workflow_names_no_task_and_is_not_looked_up(monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(acting, "of_task", lambda task_id: asked.append(task_id or "") or "")
    monkeypatch.setattr(acting_interceptor.activity, "info", lambda: SimpleNamespace(workflow_id="run-task-demo"))
    assert await _acts_as(resume_state, [""]) == ""
    assert asked == [""], "a REF the local starter gave its workflow is no task id"


async def test_arguments_that_name_another_task_come_before_the_workflows_own(monkeypatch):
    """A Merge press's first step names its task, and the interceptor reads it from the argument, not the workflow."""
    monkeypatch.setattr(acting, "of_task", lambda task_id: {TASK: "rob", "t-other": "ann"}.get(task_id or "", ""))
    monkeypatch.setattr(acting, "of_goal", lambda goal_id: "")
    monkeypatch.setattr(acting_interceptor.activity, "info", lambda: SimpleNamespace(workflow_id=TASK))
    assert await _acts_as(resume_state, ["t-other"]) == "ann", "named_by, not the fallback"
    assert await _acts_as(resume_state, [""]) == "rob", "the fallback, when the argument names none"


# The run service's code that sets whose work it is itself, each with why: it reads Muxxy's own repo, where the App is
# whose access counts, or names a payer and no access. Any other would set its own access and skip the interceptor.
SETS_ITS_OWN_WORK = {
    "change_gate.py": "reads whether a change to Muxxy's own repo may merge, as the deployment",
    "guidance.py": "claims the writing of a repo's AGENTS.md, as the deployment",
    "merge_credit.py": "credits a merge to Muxxy's own repo, as the deployment",
}
# A call that sets whose access work uses, or makes work of its own.
OWN_WORK = re.compile(r"\.acting\(|Work\.for_deployment\(|Work\.as_user\(|Work\.for_task\(|Work\.for_goal\(|\bWork\(")


def test_no_activity_sets_whose_access_it_uses_but_the_interceptor():
    folder = WORKER.parent
    found = {
        path.name
        for path in folder.glob("*.py")
        if path.name != "acting_interceptor.py" and OWN_WORK.search(path.read_text(encoding="utf-8"))
    }
    assert found == set(SETS_ITS_OWN_WORK), (
        "an activity's access is the interceptor's to set (acting.of_activity): name a new exception here with why"
    )
