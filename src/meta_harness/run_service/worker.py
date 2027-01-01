"""Runs the RunTask workflow and its activities on the run-task task queue.

Checks every tier candidate in config/models.json against
config/harness_profiles.json before it polls, and stops on the first bad one.

Stops on SIGINT or SIGTERM. Shutdown cancels a running run_harness attempt,
which leaves pi running in its per-run sandbox for the next attempt to find.

Log lines from workflow code start with [workflow], from activity code with
[activity]. The SDK's own warnings, such as an activity attempt that failed,
start with their logger name.
"""

import asyncio
import logging
import signal
import sys
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

from meta_harness import charter, clients, environment, errors, fallback, local_repos, prompts
from meta_harness.config import advanced
from meta_harness.config import skills as shipped_skills
from meta_harness.outbound import findings
from meta_harness.outbound import rules as writing_rules
from meta_harness import passes, problems, watchdog
from meta_harness.run_service import events, provenance_headers, routing, run_folders
from meta_harness import logs
from meta_harness.logs import JournalFormatter
from meta_harness.run_service.activities import (
    base_health,
    repair_base,
    asks_nobody,
    security_prompt,
    keep_security_review,
    post_comment,
    deliver_message,
    cleanup_run,
    goal_auto_merge,
    goal_merge_opens,
    loop_prompt,
    merge_pr,
    post_review,
    review_follow_ups,
    prepare,
    publish,
    review_policy,
    route,
    run_harness,
    wait_checks,
    wait_merge_checks,
)
from meta_harness.run_service.acting_interceptor import ActingInterceptor
from meta_harness.run_service.errors_interceptor import ErrorsInterceptor
from meta_harness.run_service.change_gate import approval_due
from meta_harness.run_service.base_activities import bring_base
from meta_harness.run_service.base_checks import known_base_checks, run_base_checks
from meta_harness.run_service.budget_activities import budget_hold, goal_budget, goal_parallel_budget
from meta_harness.run_service.prompt_activities import REVIEW_SKILL, record_prompt
from meta_harness.run_service.resume_activities import resume_state
from meta_harness.run_service.restart_activities import close_for_restart
from meta_harness.run_service.shared import TASK_QUEUE, TEMPORAL_ADDRESS, TEMPORAL_NAMESPACE
from meta_harness.run_service.slot_activities import ask_run_slot, give_up_run_slot
from meta_harness.run_service.task_activities import (
    load_task,
    record_attempt,
    record_published,
    record_route,
    set_task_status,
)
from meta_harness.run_service.workflows import RunTask
from meta_harness.run_service.pause_activities import keep_paused_work, step_up_work

LOG_TAGS = {"temporalio.workflow": "[workflow]", "temporalio.activity": "[activity]"}


class _TagFormatter(JournalFormatter):
    def format(self, record: logging.LogRecord) -> str:
        tag = LOG_TAGS.get(record.name, f"[{record.name}]")
        return f"{tag} {super().format(record)}"


def _configure_logging() -> None:
    """Sends the SDK's workflow and activity loggers to stdout, which make run writes to worker.log.

    The SDK appends the full workflow or activity info to every message by
    default. The sample's messages name the ids they need, so that is turned off.
    """
    logs.configure(formatter=_TagFormatter("%(message)s"))
    # The worker's errors reach the sysadmin too (problems.py).
    client = clients.events("worker")
    problems.install("run service", client.emit, client.read, client.flush)
    # What the worker sees of the systems outside Muxxy is shared with the other services (outside.py).
    from meta_harness import outside

    outside.install(client.emit, client.read)
    workflow.logger.workflow_info_on_message = False
    activity.logger.activity_info_on_message = False


# How long a stopping worker lets its running activities finish (mh-worker.service's TimeoutStopSec is longer).
GRACEFUL_STOP = timedelta(seconds=60)

# How many activities the worker runs at once. It follows every run on every server, and each wait for a pull request's
# checks takes a place too. The SDK's own limit of 100 would leave runs waiting with task sandboxes free.
ACTIVITIES_AT_ONCE = 500


# The Advanced settings the worker reads (config/advanced.py), which it checks as it starts.
WORKER_READS = (
    "default_task_usd",
    "disk_per_run_gb",
    "sandbox_services",
    "closed_run_days",
    "failed_run_days",
    "egress_check_run_days",
    "merge_wait_minutes",
    "file_headers",
    "file_header_text",
    "writing_pass_day_usd",
    "model_calls_day_usd",
)


def workflow_runner() -> SandboxedWorkflowRunner:
    """The sandbox RunTask runs in: the SDK's default, with babel passed through.

    A workflow writes money and dates with display.py, which uses babel. Babel imports its own modules inside its
    functions, as localedata.load does with babel.core. In the sandbox that import loads a second copy of babel,
    which stops on its module-level threading.RLock and fails every workflow task the same way. Passed through,
    babel is the worker's one copy, whose data display.py loads as it is imported, before any workflow runs.
    """
    return SandboxedWorkflowRunner(restrictions=SandboxRestrictions.default.with_passthrough_modules("babel"))


# Every activity the worker runs. Each runs inside one task's RunTask workflow, and the acting interceptor names
# whose GitHub access it uses from that task (run_service/acting_interceptor.py).
ACTIVITIES = (
    prepare,
    route,
    run_harness,
    cleanup_run,
    publish,
    wait_checks,
    wait_merge_checks,
    review_policy,
    loop_prompt,
    post_review,
    review_follow_ups,
    goal_auto_merge,
    goal_merge_opens,
    approval_due,
    merge_pr,
    load_task,
    set_task_status,
    record_route,
    record_attempt,
    record_published,
    record_prompt,
    goal_budget,
    goal_parallel_budget,
    budget_hold,
    ask_run_slot,
    give_up_run_slot,
    keep_paused_work,
    step_up_work,
    base_health,
    repair_base,
    asks_nobody,
    security_prompt,
    keep_security_review,
    bring_base,
    known_base_checks,
    run_base_checks,
    post_comment,
    resume_state,
    close_for_restart,
    deliver_message,
)


async def main() -> None:
    """Runs the worker until it is told to stop, and tells systemd meanwhile that its event loop turns (watchdog.py)."""
    telling = watchdog.start()
    try:
        await _work()
    finally:
        passes.stop(telling)


async def _work() -> None:
    """Checks the worker's settings, then takes work from the task queue until it is told to stop."""
    _configure_logging()
    try:
        for line in routing.validate():
            print(f"[worker] {line}", flush=True)
    except ValueError as err:
        print(f"[worker] the routing configuration is not usable: {err}", flush=True)
        sys.exit(1)
    try:
        writing_rules.check_settings()
        findings.check_settings()
    except RuntimeError as err:
        print(f"[worker] the writing pass's settings are not usable: {err}", flush=True)
        sys.exit(1)
    try:
        charter.check_settings()
    except RuntimeError as err:
        print(f"[worker] the charter is not usable: {err}", flush=True)
        sys.exit(1)
    try:
        prompts.check_settings()
    except RuntimeError as err:
        print(f"[worker] a prompt is not usable: {err}", flush=True)
        sys.exit(1)
    try:
        # Every review's prompt holds this skill's text, with the text of the skill it builds on.
        shipped_skills.check_locked([REVIEW_SKILL])
    except RuntimeError as err:
        print(f"[worker] the pull request review skill is not usable: {err}", flush=True)
        sys.exit(1)
    try:
        provenance_headers.check_settings()
    except RuntimeError as err:
        print(f"[worker] the provenance header settings are not usable: {err}", flush=True)
        sys.exit(1)
    try:
        clients.check_servers_key()
    except errors.SettingError as err:
        print(f"[worker] the key for added servers is not usable: {err}", flush=True)
        sys.exit(1)
    try:
        local_repos.check_settings()
    except RuntimeError as err:
        print(f"[worker] the local repo settings are not usable: {err}", flush=True)
        sys.exit(1)
    # The Advanced settings it reads: a stored value their check refuses falls back to its default, and the worker
    # still starts. Each is read again where it is used: a task it loads, a run's lease and its new files, a merge,
    # the run folder sweep, a model call and the writing pass.
    advanced.check_settings(WORKER_READS)
    # The scheduler's address, which each run records its sandbox's slot with (scheduler/client.py). Read now, so a bad
    # one is in the report below rather than found at the first run.
    fallback.address(environment.MH_SCHEDULER_URL)
    # Which settings fell back to their default (fallback.py), for what needs the operator. A report that cannot
    # be recorded is printed; the worker still starts. It is sent again when a setting read while the worker runs
    # falls back or is fixed, so a sysadmin's save clears it with no restart.
    try:
        fallback.report_if_due("worker", events.emit)
    except Exception as err:  # noqa: BLE001
        print(f"[worker] could not record its settings: {err}", flush=True)
    fallback.install_resend(lambda: events.emit("settings_checked", fallback.checked("worker")))
    client = await Client.connect(TEMPORAL_ADDRESS, namespace=TEMPORAL_NAMESPACE)
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[RunTask],
        workflow_runner=workflow_runner(),
        # The first is outermost: the errors interceptor reports a failure of the acting lookup like any activity's.
        interceptors=[ErrorsInterceptor(), ActingInterceptor()],
        activities=list(ACTIVITIES),
        max_concurrent_activities=ACTIVITIES_AT_ONCE,
        # A cancel reaches an activity only in the reply to a heartbeat. The SDK holds
        # heartbeats back to 0.8 x the heartbeat timeout by default (8 s here); this
        # sends them every second, so a cancel stops pi within about a second.
        max_heartbeat_throttle_interval=timedelta(seconds=1),
        # A deploy stops the worker on every merge. It stops taking work at once, and the activities it is running
        # get this long to finish before they are cut short: deploy/vm/units/mh-worker.service waits longer.
        graceful_shutdown_timeout=GRACEFUL_STOP,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    async with problems.reporting(), worker:
        print(f"[worker] polling task queue {TASK_QUEUE} on {TEMPORAL_ADDRESS}", flush=True)
        sweeping = passes.every(
            "run-folders",
            max(run_folders.SWEEP_SECONDS, 60.0),
            run_folders.sweep_async,
            why="It reads the disk, which sends no events.",
        )
        try:
            await stop.wait()
        finally:
            await passes.ended(sweeping)
        print("[worker] shutting down", flush=True)
    # Send the events still in the outbox before the process ends.
    events.close()
    print("[worker] stopped", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
