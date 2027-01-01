"""Tell sysadmins to read the counts again without sharing another user's events."""

import asyncio

from meta_harness import passes
from meta_harness.events.client import Events


async def notify(events: Events, wake: passes.Woken) -> None:
    """Send one notice for a batch of changes. A look at everything sends one only for the changes that waited for it."""
    if wake.types or wake.several:
        events.emit("user_activity_changed", {})


def start(events: Events) -> asyncio.Task:
    """Follow changes across accounts. A notice without a goal, task or owner reaches only admins."""
    return passes.on(
        "user activity",
        lambda wake: notify(events, wake),
        on=(
            "goal_created",
            "goal_changed",
            "goal_met",
            "goal_watch_set",
            "document_review_finished",
            "task_created",
            "task_routed",
            "task_restarted",
            "task_status_changed",
            "pull_request_checks_restarted",
            "pull_request_created",
            "pull_request_opened",
            "pull_request_closed",
            "pull_request_merged",
            "attempt_finished",
            "run_finished",
            "writing_checked",
            "user_invited",
            "user_deprovisioned",
            "user_role_changed",
        ),
    )
