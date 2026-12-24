"""How one Muxxy service calls another (AGENTS.md).

A service calls the planner, the task service, the event service, Chatroom or the scheduler through the client this module
gives it, signed with the service key. No caller reads the key, builds the client or says what a missing key means.

    goal = clients.planner().get(goal_id)
    task = clients.tasks().get(task_id)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from meta_harness import environment, errors

if TYPE_CHECKING:
    from meta_harness.chatroom.client import ChatroomClient
    from meta_harness.events.client import EventClient
    from meta_harness.planner.client import GoalsClient
    from meta_harness.scheduler.client import SchedulerClient
    from meta_harness.tasks.client import TaskClient


class NoServiceKey(errors.SettingError):
    """This service has no key to call another with. Activities have always failed with this type for it."""

    activity_type = "HarnessConfigError"
    fix_at = "environment:MH_SERVICE_KEY"

    def __init__(self) -> None:
        super().__init__(
            "MH_SERVICE_KEY is not set, so this service cannot call Muxxy's other services.",
            "Set MH_SERVICE_KEY in this service's environment to one of the keys in MH_SERVICE_KEYS, then restart it.",
        )


def key() -> str:
    """The key this service signs its calls to the others with.

    Raises:
        NoServiceKey: None is set.
    """
    found = environment.MH_SERVICE_KEY().strip()
    if not found:
        raise NoServiceKey
    return found


def has_key() -> bool:
    """Whether this service can call the others: for work that goes without them when it cannot."""
    return bool(environment.MH_SERVICE_KEY().strip())


def planner(strict: bool = False) -> GoalsClient:
    """The planner, called as this service. strict: refuse now when no key is set (NoServiceKey), for work that
    cannot go on without the planner. Otherwise a local stack that uses no service keys calls without one."""
    from meta_harness.planner.client import GoalsClient

    return GoalsClient(api_key=key() if strict else environment.MH_SERVICE_KEY())


def tasks(strict: bool = False) -> TaskClient:
    """The task service, called as this service. strict: as for `planner`."""
    from meta_harness.tasks.client import TaskClient

    return TaskClient(api_key=key() if strict else environment.MH_SERVICE_KEY())


def scheduler() -> SchedulerClient:
    """The scheduler, called as this service."""
    from meta_harness.scheduler.client import SchedulerClient

    return SchedulerClient(api_key=environment.MH_SERVICE_KEY())


def chatroom() -> ChatroomClient:
    """The worker's two service-only calls. Chatroom never accepts an unsigned handoff."""
    from meta_harness.chatroom.client import ChatroomClient

    return ChatroomClient(api_key=key())


def events(source: str = "unknown") -> EventClient:
    """The event service, recording as `source`. It signs with the service key when there is one."""
    from meta_harness.events.client import EventClient

    return EventClient(source=source)


def operator_planner() -> GoalsClient:
    """The planner, called as the person at the command line, with their operator key."""
    from meta_harness.planner.client import GoalsClient

    return GoalsClient()


def operator_tasks() -> TaskClient:
    """The task service, called as the person at the command line, with their task API key."""
    from meta_harness.tasks.client import TaskClient

    return TaskClient()
