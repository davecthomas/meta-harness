"""A fresh worker process that writes its first values inside a workflow (test_babel_sandbox.py runs it).

It imports what the run service's worker imports, so display.py loads at import what it loads in production
(`_load_defaults`). It writes nothing before the workflow does. The workflow writes each kind of value workflow code
writes, by the same paths. They are an amount, a budget hold's reason (budget_request.py), a check stopped at its
time limit (said.py CHECK_WORDS), and times. The Temporal sandbox refuses a file
opened inside a workflow, so a value whose data did not load at import fails the workflow. This
module prints what the workflow wrote, and what Babel and zoneinfo had loaded before and after it, as one JSON line.
Not a test file: pytest does not collect it. A test imports it in its own process and runs main, since the sandbox
imports a workflow's module again by its name, which a script run as __main__ does not have.
"""

import datetime as dt
import json
import uuid
from decimal import Decimal
from typing import Any

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    import babel.core
    import babel.localedata
    from temporalio.client import WorkflowFailureError
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    from meta_harness import budget_request, display, said
    from meta_harness.run_service.worker import workflow_runner
    from meta_harness.supervisor import failures

QUEUE = "test-display-cold-start"
# A fixed moment, so the times written are known: 3:04 PM in Chicago in winter.
MOMENT = dt.datetime(2026, 12, 18, 21, 4, tzinfo=dt.timezone.utc)
# Printed before the JSON line when the time-skipping test server cannot start here.
SKIP = "SKIP:"


@workflow.defn(sandboxed=True)
class WritesWhatWorkflowsWrite:
    """Writes each kind of value workflow code writes, in the defaults a workflow uses."""

    @workflow.run
    async def run(self) -> list[str]:
        stopped = {"check": ["build"], "limit_seconds": "600", "usual_seconds": "500"}
        return [
            display.money(Decimal("1234.5")),
            display.money_small(Decimal("0.0123")),
            display.money_whole(Decimal("1234.5")),
            display.duration(4000),
            display.duration(600, words=True),
            display.duration(600, before_noun=True),
            display.utc_time(MOMENT),
            display.time(MOMENT, zone_name=True),
            display.date_time(MOMENT, zone_name=True),
            budget_request.hold_reason("a run", "2", budget_request.task_why("1", "10")),
            said.happened(failures.CHECK_LIMIT_LOW, stopped),
        ]


def _loaded() -> dict[str, Any]:
    """What Babel and zoneinfo have read from their files so far: the locales and time zones display.py made, the
    locale data Babel holds, and whether Babel holds its global data."""
    return {
        "locales": display._babel.cache_info().misses,
        "zones": display._tz.cache_info().misses,
        "locale_data": sorted(babel.localedata._cache),
        "global_data": babel.core._global_data is not None,
    }


async def main() -> None:
    """Runs the workflow once in a time-skipping test server and prints the JSON line. A fault inside the workflow
    fails it at once (workflow_failure_exception_types), where a worker would retry its task for good."""
    try:
        env = await WorkflowEnvironment.start_time_skipping()
    except Exception as err:  # noqa: BLE001 - the test server is a download; without it the test cannot run
        print(f"{SKIP} Temporal's time-skipping test server is not available: {err}")
        return
    before = _loaded()
    async with env:
        async with Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[WritesWhatWorkflowsWrite],
            workflow_runner=workflow_runner(),
            workflow_failure_exception_types=[Exception],
        ):
            try:
                written: list[str] | str = await env.client.execute_workflow(
                    WritesWhatWorkflowsWrite.run,
                    id=f"display-cold-start-{uuid.uuid4().hex[:8]}",
                    task_queue=QUEUE,
                    execution_timeout=dt.timedelta(seconds=30),
                )
            except WorkflowFailureError as err:
                written = f"the workflow failed: {err.cause}"
    print(json.dumps({"written": written, "before": before, "after": _loaded()}))
