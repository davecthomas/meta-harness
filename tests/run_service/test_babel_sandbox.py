# Created by Muxxy in run t-6182c9484188:run-1 on harness:pi-lean/claude:claude-opus-5-5.

"""RunTask writes money with babel (display.py) inside the Temporal workflow sandbox the run service's worker uses.

Babel reads its locale data from files and imports its own modules inside its functions. Inside a running workflow
the sandbox refuses both, and the workflow task failed the same way on every retry. The worker passes babel
through its sandbox and display.py loads the default locale's data as it is imported, so a workflow writes money
from what is already loaded.
"""

import json
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from temporalio import workflow
from temporalio.api.enums.v1 import EventType
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

with workflow.unsafe.imports_passed_through():
    from meta_harness import display
    from meta_harness.run_service.shared import RunTaskInput
    from meta_harness.run_service.worker import workflow_runner
    from meta_harness.run_service.workflows import RunTask

    from .test_workflow import TIERS, Script

QUEUE = "test-babel-sandbox"


@workflow.defn(sandboxed=True)
class WritesEveryKind:
    """A workflow that writes each kind of value display.py writes, in the defaults a workflow uses."""

    @workflow.run
    async def run(self) -> list[str]:
        now = workflow.now()
        return [
            display.money(Decimal("1234.5")),
            display.money_small(Decimal("0.0123")),
            display.money_whole(Decimal("1234.5")),
            display.number(Decimal("1234.567")),
            display.number(Decimal("2"), 1),
            display.percent(42),
            display.date_time(now),
            display.day(now, now=now),
            display.duration(4000),
        ]


@pytest.fixture
async def env():
    try:
        environment = await WorkflowEnvironment.start_time_skipping()
    except Exception as err:  # noqa: BLE001 - the test server is a download; without it these tests cannot run
        pytest.skip(f"Temporal's time-skipping test server is not available: {err}")
    async with environment:
        yield environment


async def _task_failures(env: WorkflowEnvironment, workflow_id: str) -> list[str]:
    history = await env.client.get_workflow_handle(workflow_id).fetch_history()
    return [
        event.workflow_task_failed_event_attributes.failure.message
        for event in history.events
        if event.event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_FAILED
    ]


async def test_runnable_task_formats_with_babel(env):
    """A smoke task's finished run writes what it spent with display.money, which formats with babel, and the task
    ends."""
    script = Script(ends={TIERS["standard"][0].label: ("FINISHED", "completed")})
    workflow_id = f"run-task-babel-{uuid.uuid4().hex[:8]}"

    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[RunTask],
        activities=script.activities(),
        workflow_runner=workflow_runner(),
    ):
        result = await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="Show that a task still runs.", spend_limit_usd="10.00", task_type="smoke"),
            id=workflow_id,
            task_queue=QUEUE,
        )

    assert result.outcome_reason == f"the smoke run finished in 3 turns for {display.money(Decimal('1.00'))}"
    assert "$1.00" in result.outcome_reason
    assert await _task_failures(env, workflow_id) == []


async def test_every_kind_of_value_writes_inside_the_sandbox(env):
    workflow_id = f"display-babel-{uuid.uuid4().hex[:8]}"

    async with Worker(env.client, task_queue=QUEUE, workflows=[WritesEveryKind], workflow_runner=workflow_runner()):
        written = await env.client.execute_workflow(WritesEveryKind.run, id=workflow_id, task_queue=QUEUE)

    assert written[:6] == ["$1,234.50", "$0.0123", "$1,235", "1,234.57", "2.0", "42%"]
    assert written[7:] == ["Today", "1 h 6 min"]
    assert await _task_failures(env, workflow_id) == []


def test_a_fresh_worker_writes_every_value_a_workflow_writes_from_what_display_loaded_at_import():
    """A fresh process, as a worker starts, writes its first values inside a workflow: every kind workflow code
    writes, by its own paths (run_service/display_cold_start.py). Each comes from what display.py loaded at import,
    and the workflow loads no locale, time zone or Babel data of its own. Other tests have loaded that data in this
    process already, so only a process of its own shows a value whose data loads too late."""
    from .display_cold_start import SKIP

    done = subprocess.run(
        [sys.executable, "-c", "import asyncio, run_service.display_cold_start as m; asyncio.run(m.main())"],
        # The folder run_service.display_cold_start is imported from. Found here, not as the module loads: the
        # sandbox loads this module again for its workflow, and refuses a path resolved there.
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if done.stdout.startswith(SKIP):
        pytest.skip(done.stdout.strip())
    assert done.returncode == 0, done.stdout + done.stderr
    shown = json.loads(done.stdout.strip().splitlines()[-1])

    assert shown["written"] == [
        "$1,234.50",
        "$0.0123",
        "$1,235",
        "1 h 6 min",
        "10 minutes",
        "10-minute",
        "21:04 UTC",
        "3:04 PM CST",
        "Dec 18, 2026, 3:04 PM CST",
        "a run needs about $2.00, and the task has $1.00 left of its $10.00 spend limit. Raise the task's spend "
        "limit, or end the task",
        "Build stopped at its 10-minute time limit, and it usually takes 8 minutes, so the limit is too low.",
    ], done.stderr
    assert shown["after"] == shown["before"], "the workflow loaded data display.py did not load at import"
