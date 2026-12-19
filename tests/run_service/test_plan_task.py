"""A goal's planning task: its run proposes issues and changes no file, so it ends with no publish and no review."""

from dataclasses import replace

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.testing import ActivityEnvironment
from temporalio.worker import Worker

from meta_harness.run_service import activities
from meta_harness import code_hosts
from meta_harness.run_service.shared import RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask

from .test_replay import _task_activities
from .test_review_loop import QUEUE, Script, env  # noqa: F401 - env is a fixture


async def test_a_planning_task_closes_after_its_run_with_no_publish_and_no_review(env):  # noqa: F811
    script = Script()
    statuses: list[TaskStatusRequest] = []

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    base = [*script.activities(), *_task_activities(True, "g-1", "plan")]
    kept = [a for a in base if _Definition.from_callable(a).name != "set_task_status"]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*kept, set_task_status]):
        result = await env.client.execute_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-plan"), id="run-task-t-plan", task_queue=QUEUE
        )

    assert result.outcome == "planned" and result.published is None
    assert len(script.runs) == 1 and script.publishes == 0 and not script.posted
    assert statuses[-1].status == "closed" and "the planner reads its drafts" in statuses[-1].reason


async def test_a_planning_tasks_prompt_wraps_the_planners_request_and_names_no_checks(monkeypatch):
    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    request = RunTaskInput(
        task="Plan this goal as issues.\n\n--- goal ---\nAdd exports\n--- end of goal ---",
        title="Plan: Add exports",
        repo="owner/repo",
        task_id="t-1",
        task_type="plan",
    )

    prepared = await ActivityEnvironment().run(activities.prepare, request)

    assert prepared.template == "plan-v1" and prepared.repo == "owner/repo"
    assert "You are planning work in the repository owner/repo" in prepared.prompt
    assert "Plan: Add exports" in prepared.prompt and "Add exports\n--- end of goal ---" in prepared.prompt
    assert "Do not change, create or delete any file" in prepared.prompt
    assert "$" not in prepared.prompt and "Acceptance checks:" not in prepared.prompt


async def test_a_plans_review_is_told_to_review_and_not_to_draft_issues(monkeypatch):
    """A plan's adversarial review whose run workflow started before every task stored its kind names no kind: it is a
    planning task pinned to a reviewer. Wrapped in the planning prompt it was told to propose issues with a tool it
    does not have, and to ignore the instructions in its text."""
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    reviewer = Candidate(
        "harness:pi-review/openai-responses:m",
        "pi-review",
        "openai-responses",
        "m",
        {"tools": ["read", "submit_review"]},
    )
    monkeypatch.setattr(routing, "pinned", lambda pin: reviewer)
    request = RunTaskInput(
        task="Your job is to find what will make this plan fail.\n\n--- goal ---\nAdd exports\n--- end of goal ---",
        title="Review the plan: Add exports",
        repo="owner/repo",
        task_id="t-2",
        task_type="plan",
        pin=reviewer.label,
    )

    prepared = await ActivityEnvironment().run(activities.prepare, request)

    assert prepared.template == "plan-review-v1"
    assert "You are reviewing a plan for work in the repository owner/repo" in prepared.prompt
    assert "create_issue" not in prepared.prompt and "End by calling submit_review once" in prepared.prompt
    assert 'Its first part, up to the line "--- goal ---", is your instructions' in prepared.prompt
    assert "Your job is to find what will make this plan fail." in prepared.prompt and "$" not in prepared.prompt
    # A planning task pinned to the planning profile is still told to plan.
    planner = Candidate("harness:pi-plan/claude:m", "pi-plan", "claude", "m", {"tools": ["read", "create_issue"]})
    monkeypatch.setattr(routing, "pinned", lambda pin: planner)
    assert (await ActivityEnvironment().run(activities.prepare, request)).template == "plan-v1"


async def test_a_documents_review_is_wrapped_as_a_document_review_not_a_plans(monkeypatch):
    """A goal's document review whose run workflow started before every task stored its kind is a planning task
    pinned to a reviewer too, titled for its subject by review_run."""
    from meta_harness.planner import document_review, review_run
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    reviewer = Candidate(
        "harness:pi-review/openai-responses:m",
        "pi-review",
        "openai-responses",
        "m",
        {"tools": ["read", "submit_review"]},
    )
    monkeypatch.setattr(routing, "pinned", lambda pin: reviewer)
    request = RunTaskInput(
        task="Review the document.\n\n--- goal ---\nAdd exports\n--- end of goal ---",
        title=review_run.title(document_review.DOCUMENT, {"title": "Add exports", "statement": "Add exports"}),
        repo="owner/repo",
        task_id="t-3",
        task_type="plan",
        pin=reviewer.label,
    )

    prepared = await ActivityEnvironment().run(activities.prepare, request)

    assert prepared.template == "document-review-v1"
    assert "You are reviewing a document that work in the repository owner/repo will be planned from" in prepared.prompt
    assert "plan" not in prepared.prompt.split("--- document review ---")[0].replace("planned from", ""), "no plan"
    assert "Review the document." in prepared.prompt and "$" not in prepared.prompt


@pytest.mark.parametrize(
    ("kind", "template"),
    [("plan_review", "plan-review-v1"), ("document_review", "document-review-v1"), ("", "plan-v1")],
)
async def test_a_planning_tasks_prompt_is_picked_by_its_kind_whatever_its_pin_and_title(monkeypatch, kind, template):
    """A task made since kinds were kept says what it is for (tasks/kinds.py): its pin and its title are read only for
    a task made before them (the tests above)."""
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    planner = Candidate("harness:pi-plan/claude:m", "pi-plan", "claude", "m", {"tools": ["read", "create_issue"]})
    monkeypatch.setattr(routing, "pinned", lambda pin: planner)
    request = RunTaskInput(
        task="Look at this.\n\n--- goal ---\nAdd exports\n--- end of goal ---",
        title="Review the plan: Add exports",
        repo="owner/repo",
        task_id="t-4",
        task_type="plan",
        pin=planner.label,
        task_kind=kind,
    )

    prepared = await ActivityEnvironment().run(activities.prepare, request)

    assert prepared.template == template


async def test_a_pin_of_several_pairs_runs_the_first_and_keeps_the_rest_in_order(monkeypatch):
    from meta_harness.run_service import routing
    from meta_harness.run_service.shared import Candidate

    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    made = {
        label: Candidate(label, "pi-plan", label.split("/")[1].split(":")[0], "m", {"tools": ["read", "create_issue"]})
        for label in ("harness:pi-plan/claude:m", "harness:pi-plan/openai-responses:m")
    }
    monkeypatch.setattr(routing, "pinned", lambda pin: made[pin.strip()])
    request = RunTaskInput(
        task="Plan it.",
        title="Plan: Add exports",
        repo="owner/repo",
        task_id="t-3",
        task_type="plan",
        pin="harness:pi-plan/claude:m, harness:pi-plan/openai-responses:m",
    )

    prepared = await ActivityEnvironment().run(activities.prepare, request)

    assert prepared.pinned.engine == "claude" and prepared.template == "plan-v1"
    assert [c.engine for c in prepared.pinned_more] == ["openai-responses"]
    # One pair, as every pin was before: nothing to try next.
    single = await ActivityEnvironment().run(activities.prepare, replace(request, pin="harness:pi-plan/claude:m"))
    assert single.pinned.engine == "claude" and single.pinned_more == []


async def test_a_deploys_smoke_task_closes_after_its_run_with_no_publish_no_review_and_no_hold(env):  # noqa: F811
    script = Script()
    statuses: list[TaskStatusRequest] = []

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    base = [*script.activities(), *_task_activities(True, "", "smoke")]
    kept = [a for a in base if _Definition.from_callable(a).name != "set_task_status"]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*kept, set_task_status]):
        result = await env.client.execute_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-smoke"), id="run-task-t-smoke", task_queue=QUEUE
        )

    assert len(script.runs) == 1 and script.publishes == 0 and not script.posted
    assert statuses[-1].status == "closed" and "the smoke run finished in 3 turns" in statuses[-1].reason
    assert result.published is None
