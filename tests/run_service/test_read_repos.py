"""The repos a task's runs read besides their own: cloned on the host, mounted read-only at /repos
(docs/technical-design.md, "Picking repos")."""

from pathlib import Path

from temporalio import activity
from temporalio.activity import _Definition
from temporalio.testing import ActivityEnvironment
from temporalio.worker import Worker

from meta_harness import code_hosts
from meta_harness.run_service import sandbox, task_activities
from meta_harness.run_service.shared import RunTaskInput, TaskSpec
from meta_harness.run_service.workflows import RunTask

from .test_replay import _task_activities
from .test_review_loop import QUEUE, Script, env  # noqa: F401 - env is a fixture


def _volumes(args: list[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a == "--volume"]


def _args(tmp_path: Path) -> list[str]:
    return sandbox.run_args(
        name="mh-sandbox-x",
        network="mh-run-x",
        run_id="task:run-1",
        ref="task",
        workspace=tmp_path / "workspace",
        git_dir=tmp_path / "none",
        image="harness-pi:dev",
    )


def test_the_repos_a_run_reads_are_mounted_read_only(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    reads, reads_git = sandbox.reads_dir_for("task", "task:run-1"), sandbox.reads_git_dir_for("task", "task:run-1")
    (reads / "o" / "api").mkdir(parents=True)
    (reads_git / "o" / "api").mkdir(parents=True)

    volumes = _volumes(_args(tmp_path))

    assert f"{reads}:/repos:ro" in volumes and f"{reads_git}:{reads_git}:ro" in volumes
    assert reads.parent == sandbox.workspace_for("task", "task:run-1").parent


def test_a_run_that_reads_nothing_mounts_no_repos(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)

    assert _volumes(_args(tmp_path)) == [f"{tmp_path / 'workspace'}:/workspace"]


def test_a_read_repo_is_under_its_owner_and_name_and_never_outside_the_folder():
    assert code_hosts.checkout_name("o/api") == "o/api"
    assert code_hosts.checkout_name("/srv/runs/e2e/reads.git") == "local/reads"
    for bad in ("", "..", "../..", "o/..", "./api", "o/api/sub", "/", "/srv/..", "o api/x"):
        assert code_hosts.checkout_name(bad) is None, bad


async def test_the_worker_reads_a_tasks_reads_from_the_task_api(monkeypatch):
    class Tasks:
        def get(self, task_id):
            return {
                "id": task_id,
                "status": "queued",
                "repo": "o/web",
                "title": "Plan: exports",
                "description": "Plan it.",
                "acceptance_checks": [],
                "pin": None,
                "external_ref": "plan:g-1:1:0",
                "max_tier": None,
                "complexity": None,
                "max_usd": None,
                "reads": ["o/api", "o/docs"],
            }

    monkeypatch.setattr(task_activities, "_tasks", lambda: Tasks())

    spec = await ActivityEnvironment().run(task_activities.load_task, "t-1")

    assert spec.reads == ["o/api", "o/docs"]


async def test_every_run_of_a_task_that_reads_repos_is_given_them(env):  # noqa: F811
    script = Script()

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        return TaskSpec(
            task_id=task_id,
            status="queued",
            repo="o/web",
            title="Plan: exports",
            description="Plan it.",
            checks=[],
            pin="",
            floor="",
            ceiling="",
            spend_limit_usd="10.00",
            closes="",
            goal_id="g-1",
            task_type="plan",
            reads=["o/api", "o/docs"],
        )

    base = [*script.activities(), *_task_activities(True, "g-1", "plan")]
    kept = [a for a in base if _Definition.from_callable(a).name != "load_task"]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*kept, load_task]):
        await env.client.execute_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-reads"), id="run-task-t-reads", task_queue=QUEUE
        )

    assert script.runs and all(run.reads == ["o/api", "o/docs"] for run in script.runs)
