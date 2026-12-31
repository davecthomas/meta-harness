"""How one Muxxy service calls another (AGENTS.md).

A service calls the planner, the task service, the event service or the scheduler through the client this module
gives it, signed with the service key. No caller reads the key, builds the client or says what a missing key means.

    goal = clients.planner().get(goal_id)
    task = clients.tasks().get(task_id)
"""

from __future__ import annotations

import hashlib
import hmac
from typing import TYPE_CHECKING

from meta_harness import environment, errors

if TYPE_CHECKING:
    from meta_harness import remote
    from meta_harness.events.client import EventClient
    from meta_harness.planner.client import GoalsClient
    from meta_harness.retrying import Policy
    from meta_harness.run_service.sandbox import Server
    from meta_harness.run_service.sandbox_agent_client import SandboxAgentClient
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


# The shortest secret MH_SERVERS_KEY may be. Every server's key is made from it, and whoever has one server's key could
# try to guess a short secret from it, and with that every other server's key.
SERVERS_KEY_LENGTH = 32


class ServersKeyError(errors.SettingError):
    """The main server cannot work out a server's key: the secret every one of them is made from is missing or short."""

    activity_type = "HarnessConfigError"
    fix_at = "environment:MH_SERVERS_KEY"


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


def edge_probe(receipt: remote.EachTry) -> remote.Remote | None:
    """Ask the public edge to check its log coverage without granting the planner access to project logs."""
    from meta_harness import console_links, remote
    from meta_harness.edge import log_coverage

    origin = console_links.address()
    if not origin or not has_key():
        return None
    return remote.connect("google cloud", origin, log_coverage.headers(key()), each_try=receipt, timeout=10)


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


def has_servers_key() -> bool:
    """Whether this deployment can have servers that hold only task sandboxes. Without the key it has the main server
    alone."""
    return bool(environment.MH_SERVERS_KEY().strip())


def server_key(name: str) -> str:
    """The key of one added server, which its sandbox agent knows and no other server's does.

    Raises:
        ServersKeyError: MH_SERVERS_KEY is not set, as on a laptop, or is too short.
    """
    secret = environment.MH_SERVERS_KEY().strip()
    if not secret:
        raise ServersKeyError(
            "MH_SERVERS_KEY is not set, so Muxxy cannot use a server that holds only task sandboxes.",
            f"Set it on the main server to a random secret of {SERVERS_KEY_LENGTH} characters or more, then restart "
            "Muxxy.",
        )
    check_servers_key()
    return hmac.new(secret.encode(), name.encode(), hashlib.sha256).hexdigest()


def check_servers_key() -> None:
    """Checks MH_SERVERS_KEY as a service that uses it starts. Leaving it out is no error: there are no other servers.

    Raises:
        ServersKeyError: It is set and too short.
    """
    if 0 < len(environment.MH_SERVERS_KEY().strip()) < SERVERS_KEY_LENGTH:
        raise ServersKeyError(
            f"MH_SERVERS_KEY has fewer than {SERVERS_KEY_LENGTH} characters, so someone could guess it.",
            f"Set it to a random secret of {SERVERS_KEY_LENGTH} characters or more, then restart Muxxy.",
        )


def sandbox_agent(server: Server, policy: Policy | None = None) -> SandboxAgentClient:
    """The sandbox agent of a server that holds only task sandboxes, called with that server's own key. policy: how hard
    a call is tried, when that is not as for every other."""
    from meta_harness.run_service.sandbox_agent_client import SandboxAgentClient

    return SandboxAgentClient(server.address, server_key(server.name), policy=policy)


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
