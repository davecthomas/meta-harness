"""A run the agent ends with its needs_work tool: the work needs a change that is not on the base branch yet. Its
task fails with a cause of its own, which Muxxy waits out and asks nobody about, and nothing the run changed is
published. A run that ends blocked records the cause of the wall its blocked tool says it met: sandbox_blocked for a
sandbox that refused what the work needs, sandbox_broke for one that stopped working."""

import uuid

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from meta_harness import said
from meta_harness.planner import actions
from meta_harness.run_service.shared import RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask
from meta_harness.supervisor import failures, moves, rules

from .test_replay import _task_activities
from .test_review_loop import ALREADY, CLEAN, QUEUE, Script, _run, env  # noqa: F401 - env is a fixture

CHANGE = "the tasks client that another task adds"


async def _failed_task(env: WorkflowEnvironment, script: Script) -> dict:  # noqa: F811 - env is the fixture imported above
    """Runs a Task API task of a goal to its failure, and returns the task as the task service then holds it."""
    statuses: list[TaskStatusRequest] = []

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    activities = [
        a
        for a in [*script.activities(), *_task_activities(True, "g-1")]
        if _Definition.from_callable(a).name != "set_task_status"
    ]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*activities, set_task_status]):
        with pytest.raises(WorkflowFailureError):
            await env.client.execute_workflow(
                RunTask.run,
                RunTaskInput(task="", repo="", task_id="t-1"),
                id=f"run-task-test-{uuid.uuid4().hex[:8]}",
                task_queue=QUEUE,
            )
    last = statuses[-1]
    return {
        "id": "t-1",
        "goal_id": "g-1",
        "status": last.status,
        "status_reason": last.reason,
        "reason_kind": last.reason_kind,
        "reason_facts": last.reason_facts,
    }


async def test_a_run_that_needs_unmerged_work_records_its_cause_and_publishes_nothing(env):  # noqa: F811 - env is the fixture imported above
    script = Script(run_needs_work={"what": CHANGE})

    task = await _failed_task(env, script)

    assert (task["status"], task["reason_kind"]) == ("failed", "needs_work")
    assert task["reason_facts"] == {"run": 1, "change": CHANGE}
    assert CHANGE in task["status_reason"]
    # One run, offered the tool, and nothing of it pushed: no stronger model, no review, no pull request.
    assert len(script.runs) == 1 and script.runs[0].needs_work
    assert script.publish_requests == [] and script.prompts == []
    read = failures.of(task)
    assert (read.cause, read.lift, read.unmerged, read.kind) == ("needs_work", failures.WAIT, True, failures.TRANSIENT)
    assert CHANGE in said.say(task["status_reason"], {}, "needs_work", task["reason_facts"]).text


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
async def test_the_task_manager_waits_for_the_change_and_no_need_asks_anyone(autonomy: str):
    task = {
        "id": "t-1",
        "status": "failed",
        "status_reason": f"run 1 needs work that is not on the base branch yet: {CHANGE}",
        "reason_kind": "needs_work",
        "reason_facts": {"run": 1, "change": CHANGE},
    }
    read = failures.of(task)
    facts = rules.Facts(
        "failed",
        goal="active",
        autonomy=autonomy,
        failure=read.kind,
        lift=read.lift,
        unmerged=read.unmerged,
        drives_left=True,
        retry_due=True,
        failed_long_ago=True,
    )

    decision = rules.decide(facts)

    assert (decision.owner, decision.action, decision.kind) == ("supervisor", "wait", "waits_for_work")
    assert moves.taken_at_yolo("failed", facts) is None, "a new run would stop the same way"
    assert not actions.waits_on_operator(task), "before the Task Manager has looked"
    standing = {"owner": decision.owner, "situation": decision.situation, "kind": decision.kind}
    assert not actions.waits_on_operator({**task, "standing": standing}), "once it has"
    assert actions.after_failure(task) == ""


REFUSED = {"what": "the sandbox refused api.example.com with a 403", "needs": "egress to api.example.com"}
BROKEN = {"what": 'every bash, read and ls call returns only "..."', "needs": "a sandbox whose tools answer"}


async def test_a_run_the_sandbox_refused_records_sandbox_blocked_with_the_wall(env):  # noqa: F811 - env is the fixture imported above
    script = Script(run_changes_nothing=True, run_blocked={"kind": "refused", **REFUSED}, verdicts=[ALREADY])

    task = await _failed_task(env, script)

    assert (task["status"], task["reason_kind"]) == ("failed", "sandbox_blocked")
    assert task["reason_facts"] == {"run": 1, **REFUSED, "block": "refused"}
    read = failures.of(task)
    assert (read.cause, read.permission, read.known) == ("sandbox_blocked", "sandbox", True)


async def test_a_run_whose_sandbox_broke_records_sandbox_broke_which_muxxy_retries(env):  # noqa: F811 - env is the fixture imported above
    script = Script(run_changes_nothing=True, run_blocked={"kind": "broken", **BROKEN}, verdicts=[ALREADY])

    task = await _failed_task(env, script)

    assert (task["status"], task["reason_kind"]) == ("failed", "sandbox_broke")
    assert task["reason_facts"] == {"run": 1, **BROKEN}
    assert "ended blocked" not in task["status_reason"] and BROKEN["what"] in task["status_reason"]
    read = failures.of(task)
    assert (read.cause, read.kind, read.lift, read.permission) == (
        "sandbox_broke",
        failures.TRANSIENT,
        failures.RUN,
        None,
    )
    assert failures.from_words(task["status_reason"]).kind == failures.TRANSIENT, "its words read the same"
    # One run, and no check of the base branch: the wall decides.
    assert len(script.runs) == 1 and script.prompts == []


async def test_a_run_from_a_harness_that_names_no_wall_is_read_by_the_model(env):  # noqa: F811 - env is the fixture imported above
    """An older harness image's blocked tool says no kind: the record keeps none, and is unread until the model that
    reads failures says which wall it was (failures.UNSETTLED)."""
    script = Script(run_changes_nothing=True, run_blocked=REFUSED, verdicts=[ALREADY])

    task = await _failed_task(env, script)

    assert (task["reason_kind"], task["reason_facts"]) == ("sandbox_blocked", {"run": 1, **REFUSED})
    assert not failures.of(task).known


async def test_only_the_coding_run_is_offered_needs_work(env):  # noqa: F811 - env is the fixture imported above
    script = Script(verdicts=[CLEAN])

    await _run(env, script)

    assert [run.needs_work for run in script.runs] == [True, False], "the review run is never offered it"
