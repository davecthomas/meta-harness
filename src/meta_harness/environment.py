"""Every setting Muxxy reads from its environment, declared once (docs/technical-design.md).

A setting has one name and one default, here. Code reads it by calling its declaration, `environment.GATEWAY_URL()`,
at the moment it needs the value, so a test that changes the environment sees the change. No other module reads
the environment: `tests/test_environment.py` fails one that does. A number with a safe default is read through
`fallback.py`, which records a bad value and uses the default.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Setting:
    """One setting: its name in the environment and the value it has when it is left out. secret: it lets whoever reads
    it act as Muxxy, so a server that holds only task sandboxes may not hold it (run_service/sandbox_agent.py)."""

    name: str
    default: str = ""
    secret: bool = False

    def __call__(self) -> str:
        return os.environ.get(self.name, self.default)


def by_name(name: str, default: str = "") -> str:
    """A setting whose name comes from data: a tracker's credential, a key list a caller names."""
    return os.environ.get(name, default)


def for_child(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a child process is started with: this process's, with `extra` over it."""
    return {**os.environ, **(extra or {})}


def everything() -> dict[str, str]:
    """Every variable of this process's environment, for the one reader that scans them all for credentials."""
    return dict(os.environ)


def secrets() -> tuple[Setting, ...]:
    """Every setting declared here that is a secret."""
    return tuple(found for found in globals().values() if isinstance(found, Setting) and found.secret)


AI_MODELS_CONFIG = Setting("AI_MODELS_CONFIG")
ANTHROPIC_API_KEY = Setting("ANTHROPIC_API_KEY", secret=True)
EGRESS_PROXY_CONTAINER = Setting("EGRESS_PROXY_CONTAINER", "mh-egress-proxy")
FAKE_FIRST_REVIEW = Setting("FAKE_FIRST_REVIEW", "clean")
FAKE_GATEWAY_GRANTS = Setting("FAKE_GATEWAY_GRANTS")
FAKE_TURN_SECONDS = Setting("FAKE_TURN_SECONDS", "2")
GATEWAY_API_KEY = Setting("GATEWAY_API_KEY", secret=True)
# The HTTP Gateway's cost file, its HTTP_COST_LOG_PATH on the VM (deploy/vm/units/mh-gateway@.service): the Costs page
# counts Muxxy's calls from before their rows counted by it (costs/gateway_source.py, which says when this can go).
# Elsewhere there is no such file.
MH_GATEWAY_COST_LOG = Setting("MH_GATEWAY_COST_LOG", "/var/lib/meta-harness/gateway/cost-events.jsonl")
GATEWAY_URL = Setting("GATEWAY_URL")
GOOGLE_GEMINI_API_KEY = Setting("GOOGLE_GEMINI_API_KEY", secret=True)
HARNESS_DIR = Setting("HARNESS_DIR")
HARNESS_IMAGE = Setting("HARNESS_IMAGE", "harness-pi:dev")
HARNESS_PROFILES = Setting("HARNESS_PROFILES")
JOURNAL_STREAM = Setting("JOURNAL_STREAM")
K_REVISION = Setting("K_REVISION")
# The servers that hold only task sandboxes, which the release stack tells the edge while there are any
# (deploy/terraform/release/main.tf): the Google Cloud page links to each (edge/added_servers.py).
MH_ADDED_SERVERS = Setting("MH_ADDED_SERVERS")
# Where the cost service reads the Google Cloud bill: <project>.<dataset>, or a table or view in one. Unset, there is
# no cloud cost to read. A deployment sets it at boot (deploy/vm/boot.sh, deploy/README.md).
MH_BILLING_EXPORT_TABLE = Setting("MH_BILLING_EXPORT_TABLE")
MH_COMMIT = Setting("MH_COMMIT")
MH_CONSOLE_ADMINS = Setting("MH_CONSOLE_ADMINS")
MH_CONSOLE_DEV_IDENTITY = Setting("MH_CONSOLE_DEV_IDENTITY")
MH_CONSOLE_OPERATORS = Setting("MH_CONSOLE_OPERATORS")
MH_CONSOLE_ORIGIN = Setting("MH_CONSOLE_ORIGIN")
MH_DATABASE_URL = Setting("MH_DATABASE_URL", secret=True)
MH_DEPLOYED_COMMIT = Setting("MH_DEPLOYED_COMMIT")
MH_EVENTS_URL = Setting("MH_EVENTS_URL")
MH_GITHUB_APPS = Setting("MH_GITHUB_APPS")
MH_GOOGLE_CLIENT_ID = Setting("MH_GOOGLE_CLIENT_ID")
MH_GUARDED_PORTS = Setting("MH_GUARDED_PORTS")
MH_JIRA_ALLOWED_HOSTS = Setting("MH_JIRA_ALLOWED_HOSTS")
MH_JIRA_EMAIL = Setting("MH_JIRA_EMAIL")
MH_JIRA_TOKEN = Setting("MH_JIRA_TOKEN", secret=True)
# How often the label watch looks for new issues of the goals that watch a label (planner/label_watch.py).
MH_LABEL_WATCH_SECONDS = Setting("MH_LABEL_WATCH_SECONDS", "300")
# How long a read through the edge may take before it counts as slow (edge/slow.py).
MH_EDGE_SLOW_READ_SECONDS = Setting("MH_EDGE_SLOW_READ_SECONDS", "0.5")
MH_OPERATOR_KEY = Setting("MH_OPERATOR_KEY", secret=True)
MH_PLANNER_URL = Setting("MH_PLANNER_URL")
# The deployment's own Google Cloud project. The cost service keeps only its rows of the bill, and queries from it.
MH_PROJECT = Setting("MH_PROJECT")
MH_REGION = Setting("MH_REGION")
MH_REPOS_CONFIG = Setting("MH_REPOS_CONFIG")
MH_SANDBOX_DATABASE_ENV = Setting("MH_SANDBOX_DATABASE_ENV", "DATABASE_URL,MH_DATABASE_URL")
MH_SANDBOX_POSTGRES_IMAGE = Setting(
    "MH_SANDBOX_POSTGRES_IMAGE",
    "postgres:16-alpine@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d",
)
MH_SANDBOX_SERVICES = Setting("MH_SANDBOX_SERVICES")
# Where the scheduler answers. The run service records each sandbox's slot with it (scheduler/client.py), and the
# edge forwards the kill switch to it.
MH_SCHEDULER_URL = Setting("MH_SCHEDULER_URL", "http://127.0.0.1:8304")
# The secret each added server's own key is made from (clients.server_key). Only the main server holds it.
MH_SERVERS_KEY = Setting("MH_SERVERS_KEY", secret=True)
MH_SERVICE_KEY = Setting("MH_SERVICE_KEY", secret=True)
MH_SESSION_KEY = Setting("MH_SESSION_KEY", secret=True)
MH_SKILLS_DIR = Setting("MH_SKILLS_DIR")
MH_STREAM_ORIGIN = Setting("MH_STREAM_ORIGIN")
MH_SYSADMINS = Setting("MH_SYSADMINS")
MH_TASKS_URL = Setting("MH_TASKS_URL")
MH_TASK_API_KEY = Setting("MH_TASK_API_KEY", secret=True)
MH_VERSION = Setting("MH_VERSION")
MH_ZONE = Setting("MH_ZONE")
# The socket systemd reads a service's messages from (watchdog.py). systemd sets it for a unit with `WatchdogSec`, and
# nobody sets it by hand.
NOTIFY_SOCKET = Setting("NOTIFY_SOCKET")
OPENAI_API_KEY = Setting("OPENAI_API_KEY", secret=True)
RUNS_DIR = Setting("RUNS_DIR")
# The most disk, in GB, one run may use: its workspace and reads, and what its container writes (disk_watch.py).
RUN_DISK_LIMIT_GB = Setting("RUN_DISK_LIMIT_GB", "10")
SANDBOX_GATEWAY_URL = Setting("SANDBOX_GATEWAY_URL", "http://host.docker.internal:8080")
SANDBOX_HEARTBEAT_SECONDS = Setting("SANDBOX_HEARTBEAT_SECONDS", "2")
TEMPORAL_ADDRESS = Setting("TEMPORAL_ADDRESS", "localhost:7233")
TEMPORAL_NAMESPACE = Setting("TEMPORAL_NAMESPACE", "default")
TEMPORAL_UI_URL = Setting("TEMPORAL_UI_URL", "http://localhost:8233")
TYPESAFE_API_KEY = Setting("TYPESAFE_API_KEY", secret=True)
