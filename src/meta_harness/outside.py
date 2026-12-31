"""The systems outside Muxxy that its work waits on: the one registry of them, the one classifier of a failure
to one of them, and the one reading of which are down.

A task stops for one of three kinds of reason. Its own work failed, which Muxxy fixes or retries. A person's
decision or permission is missing, which that person is asked for. Or a system Muxxy works through is down:
GitHub Actions starts no checks, a model provider answers nothing, the tracker times out. Nothing used to say
the third. An outage read as Muxxy's failure (retried, on a stronger model, spending money) or as the
person's job ("read its last runs and the logs"), and neither could end it.

So this module names every such system (`SYSTEMS`), reads a recorded failure or an exception to the system it
names (`classify`), knows which are down now (`health`, `down`), and has the one sentence a person reads about
each (`says`). The Task Manager gives a task stopped by a down system the owner `outside` (supervisor/rules.py),
the scheduler starts no run that needs one (scheduler/admission.py), the planner asks nobody about one
(planner/needs.py), and every page reads `GET /v1/outside` (planner/outside_api.py).

How a system is known to be down:

- GitHub's parts come from GitHub's status page (github_status.py), read once a minute. Only a major outage there
  puts a part down. Anything less, such as degraded performance or a partial outage, is trouble (`State.trouble`):
  some of what uses the part is slow or fails, and the rest works. So work goes on, and only what is itself stuck
  waits, such as a task whose check never started (supervisor/rules.py). On Dec 30, 2026 slow starts on GitHub's
  larger runners read as an outage, and every page said all checks and merges were waiting while they ran.
- Every other system is observed. Each HTTP call that gives up after its retries (retrying.py), and each
  failure of Temporal or the sandbox the code reports here (`gave_up`), counts against its system. A system is
  down once GIVE_UPS of them fall within WINDOW_SECONDS with no success since, and it is up again at the first
  success (`worked`). When nothing has tried it for a whole window it reads as up once more, so one piece of
  work tries it: a failure puts it straight back down, a success records the recovery. Every system whose
  give-ups are counted has a success that is counted too. One that only the worker sees, a sandbox that started
  or a run whose model answered, is recorded with `answered`, which first reads what the other services saw.

A service that calls `install` shares what it observes as `outside_observed` events, so the Task Manager, the
planner and the scheduler agree, and the time a system recovered outlives a restart. Anything unknown or
unreadable reads as up: nothing waits on a guess.

Every page reads which systems are down from the planner, and hears of a change from the stream of changes. So
the planner's `watch` pass reads them on a pace, which records each change GitHub's status page makes, and
tells each change of its own reading with an `outside_observed` event of the source READING. Some changes have
no event of their own: a system that reads as up because nothing tried it for a whole window, a give-up the
share interval kept back, or another service's event that reached a page before the planner read it. A READING
event observes nothing, so `fold` passes over it.

Some systems are Muxxy's own (`ours`): Temporal, the database, the event service. A person is told to sit
tight about them just the same, and the sysadmin's Health page still lists the problem as a defect
(planner/actions.py, waits_out).
"""

import asyncio
import logging
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from meta_harness import fallback
from meta_harness import environment

log = logging.getLogger("meta_harness.outside")

EVENT = "outside_observed"
STATUS_PAGE = "status_page"
# The source of an observation that a part's status page reports trouble short of a full outage, or no longer does.
TROUBLE = "status_trouble"
OBSERVED = "observed"
# The source of an event that tells every page the planner's reading changed (`watch`). It observes nothing.
READING = "reading"
# How often the planner's watch reads which systems are down.
WATCH_SECONDS = 30.0
# How many give-ups within the window, with no success since, put an observed system down, and the window.
# Read at startup: a bad value falls back to the default and says so (fallback.py).
GIVE_UPS = fallback.count("MH_OUTSIDE_GIVE_UPS", 3)
WINDOW_SECONDS = fallback.seconds("MH_OUTSIDE_WINDOW_SECONDS", 300.0) or 300.0
# How long one reading of the shared observations stands.
FRESH_SECONDS = 15.0
# How long a success that settles an outage waits for the shared observations before it is recorded on what this
# process knows by itself (`answered`).
ANSWERED_SECONDS = 10.0
# How many of the newest shared observations are read: a day of outages is far fewer.
READ = 500
# The least time between two give-ups of one system this process shares: a system that is down fails every call.
SHARE_EVERY_SECONDS = 20.0
GITHUB_STATUS_URL = "https://www.githubstatus.com"


@dataclass(frozen=True)
class System:
    """One system outside Muxxy's control that its work waits on."""

    id: str
    # What a person calls it, as a title.
    name: str
    # The same at the start of a sentence.
    called: str
    # What waits while it is down, as a clause: "checks and merges are waiting".
    holds: str
    # Its public status page, when it has one.
    url: str = ""
    # Muxxy's own system: not a person's to fix, and the sysadmin still gets its problems.
    ours: bool = False
    # Its name on GitHub's status page, for a part of GitHub.
    component: str = ""
    # What may be slow while its status page reports trouble, as a clause. Only a part with a status page has one.
    slows: str = ""


SYSTEMS: tuple[System, ...] = (
    System(
        "github_actions",
        "GitHub Actions",
        "GitHub Actions",
        "checks and merges are waiting",
        GITHUB_STATUS_URL,
        component="Actions",
        slows="some checks may be late",
    ),
    System(
        "github_api",
        "GitHub",
        "GitHub",
        "work that reads or changes a repository is waiting",
        GITHUB_STATUS_URL,
        component="API Requests",
        slows="work that reads or changes a repository may be slow",
    ),
    System(
        "github_pulls",
        "GitHub pull requests",
        "GitHub's pull requests service",
        "pull requests and merges are waiting",
        GITHUB_STATUS_URL,
        component="Pull Requests",
        slows="pull requests and merges may be slow",
    ),
    System(
        "github_git",
        "GitHub Git operations",
        "GitHub's Git service",
        "task runs and pushes are waiting",
        GITHUB_STATUS_URL,
        component="Git Operations",
        slows="task runs and pushes may be slow",
    ),
    System(
        "tracker_github_issues",
        "GitHub Issues",
        "GitHub Issues",
        "issue updates are waiting",
        GITHUB_STATUS_URL,
        component="Issues",
        slows="issue updates may be slow",
    ),
    System("tracker_jira", "Jira", "Jira", "issue updates are waiting", "https://status.atlassian.com"),
    System("model_provider", "Model provider", "The model provider", "task runs and reviews are waiting"),
    System("model_gateway", "Model gateway", "The gateway to the models", "task runs and reviews are waiting"),
    System(
        "sandbox_host",
        "The main server's task sandbox host",
        "The part of the main server that runs tasks",
        "task runs are waiting",
    ),
    System("temporal", "Muxxy's task runner", "Muxxy's task runner", "tasks are waiting", ours=True),
    System("database", "Muxxy's database", "Muxxy's database", "tasks and pages are waiting", ours=True),
    System("event_service", "Muxxy's event record", "Muxxy's event record", "updates arrive late", ours=True),
)
BY_ID: dict[str, System] = {system.id: system for system in SYSTEMS}
IDS: tuple[str, ...] = tuple(BY_ID)
# What a task's run cannot do without: the scheduler starts no run while one is down (scheduler/admission.py),
# and the Task Manager sends no task back into one.
RUN_NEEDS: tuple[str, ...] = (
    "temporal",
    "database",
    "github_git",
    "github_api",
    "github_pulls",
    "model_gateway",
    "model_provider",
    "sandbox_host",
)


def get(system: "str | System | None") -> System | None:
    """The system by its id; None for a name the registry lacks."""
    if isinstance(system, System):
        return system
    return BY_ID.get(str(system or ""))


def notice(system: "str | System", *, trouble: bool = False) -> str:
    """What a page's notice says of the system: what waits, or in trouble short of an outage what may be slow, and
    what Muxxy does about it. It does not say that nothing is needed from the reader, since the page may show other
    work that does need them (planner/conditions.py)."""
    found = get(system)
    if found is None:
        raise ValueError(f"no outside system is named {system!r}: the registry lists {', '.join(IDS)}")
    if trouble:
        if not found.slows:
            raise ValueError(f"{system!r} has no status page that reports trouble")
        return f"{found.called} is having trouble, so {found.slows}. Muxxy keeps working."
    if found.ours:
        return f"{found.called} is not answering, so {found.holds}. Muxxy picks up when it is back."
    return f"{found.called} is having an outage, so {found.holds}. Muxxy picks up when it recovers."


def says(system: "str | System") -> str:
    """The one sentence about work the system holds while it is down: what waits, that Muxxy picks it up, and that
    nothing is the reader's to do."""
    return f"{notice(system)} Nothing is needed from you."


def says_trouble(system: "str | System") -> str:
    """The one sentence about the system while it has trouble short of an outage: what may be slow, that Muxxy goes
    on, and that nothing is the reader's to do."""
    return f"{notice(system, trouble=True)} Nothing is needed from you."


def waits(system: "str | System") -> str:
    """The one sentence about a thing that waits on the system, such as a task. A part of GitHub holds a thing in an
    outage and, when the thing itself is stuck, in trouble too, so its sentence is true of both."""
    found = get(system)
    if found is None or not found.slows:
        return says(system)
    return (
        f"{found.called} is having trouble, so this waits. Muxxy picks up when it recovers. Nothing is needed from you."
    )


def says_trouble(system: "str | System") -> str:
    """The one sentence a person reads while the system has trouble short of an outage: what may be slow, and that
    Muxxy goes on."""
    found = get(system)
    if found is None or not found.slows:
        raise ValueError(f"{system!r} has no status page that reports trouble")
    return f"{found.called} is having trouble, so {found.slows}. Muxxy keeps working. Nothing is needed from you."


def waits(system: "str | System") -> str:
    """The one sentence about a thing that waits on the system, such as a task. A part of GitHub holds a thing in an
    outage and, when the thing itself is stuck, in trouble too, so its sentence is true of both."""
    found = get(system)
    if found is None or not found.slows:
        return says(system)
    return (
        f"{found.called} is having trouble, so this waits. Muxxy picks up when it recovers. Nothing is needed from you."
    )


# --- which system a failure names ---

# A recorded reason carries its system as "(outside_system <id>)" when the code that recorded it knew the
# exception's type. said.py takes a parenthesis of that shape out of what a person reads.
_MARK = re.compile(r"\(outside_system ([a-z_]+)\)")


def mark(error: str, system: "str | System | None") -> str:
    """An error's message with its outside system named in it, for `classify` to read back from the failure an
    activity raises with it. Unchanged when no system is given."""
    found = get(system)
    return f"{error} (outside_system {found.id})" if found is not None else error


_DOWN_WORDS = (
    r"(?:answered (?:5\d\d|429)|\b50[0234]\b|did not answer|timed out|timeout|is unreachable|unreachable"
    r"|Connection (?:refused|reset)|rate limit|no reply|ConnectError|ReadTimeout|ConnectTimeout)"
)
# The words of each system's failures, first match wins. A permanent refusal (a 4xx, a setting) names none.
_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (system, re.compile(pattern, re.IGNORECASE | re.DOTALL))
    for system, pattern in (
        (
            "github_actions",
            r"GitHub Actions is having (?:an outage|trouble)|checks did not finish in \d+ minutes"
            r"|with no output a fix run could act on",
        ),
        ("temporal", r"keep ending without finishing|RPCError|Temporal (?:is|was|did)|temporal\S* " + _DOWN_WORDS),
        (
            "database",
            r"psycopg\.OperationalError|OperationalError|could not connect to server|connection to server at"
            r"|the database (?:is|was) (?:not reachable|unreachable)|server closed the connection",
        ),
        ("event_service", r"event service .{0,80}?" + _DOWN_WORDS),
        (
            "sandbox_host",
            r"SandboxUnavailable|SandboxError|HarnessUnavailable|ServiceLost|\((?:harness_error|server_shutdown)\)"
            r"|container runtime|docker daemon",
        ),
        ("model_gateway", r"GatewayUnavailable|HTTP Gateway unavailable|(?:HTTP )?Gateway .{0,80}?" + _DOWN_WORDS),
        (
            "model_provider",
            r"\(model_error\)|every candidate failed|none of the \d+ attempts finished"
            r"|(?:got|gave) no verdict|provider .{0,80}?" + _DOWN_WORDS + r"|overloaded",
        ),
        ("tracker_jira", r"\bJira\b.{0,200}?" + _DOWN_WORDS + r"|atlassian\.net.{0,200}?" + _DOWN_WORDS),
        (
            "github_git",
            r"git (?:clone|fetch|push|ls-remote)\b.{0,300}?(?:" + _DOWN_WORDS + r"|RPC failed|early EOF"
            r"|Could not resolve host|remote end hung up|returned error: 5\d\d)",
        ),
        ("github_pulls", r"GitHub \w+ /repos/\S+/pulls\S* " + _DOWN_WORDS),
        ("tracker_github_issues", r"GitHub \w+ /repos/\S+/issues\S* " + _DOWN_WORDS),
        (
            "github_api",
            r"GitHub \w+ /\S+ "
            + _DOWN_WORDS
            + r"|(?:GitHub|code host)\b.{0,200}?"
            + _DOWN_WORDS
            + r"|\(CodeHostError\).{0,300}?"
            + _DOWN_WORDS,
        ),
    )
)
# Statuses with which a service says no for good: asking again gets the same answer, so nothing is down.
_REFUSED = frozenset({400, 401, 403, 404, 405, 409, 410, 422})
# A model call's answer as a run records it (images/harness-pi/extension/model-client.ts) and as ai.py raises it:
# its status, then the gateway's own error code when its answer held one.
_MODEL_CALL = re.compile(r"HTTP Gateway answered (\d{3})\b(?: \(([a-z_]+)\))?")
# The start of the gateway's code for a provider's failure after its fallback chain ran. `provider_not_configured`
# is the gateway's own setting, so it is the gateway's.
_PROVIDER_CODE = "provider_"
_GATEWAY_SETTING = "provider_not_configured"
_CODE_HOST = frozenset({"CodeHostError", "GitHubAppError", "GitHubUserError", "ActingError", "RepairError"})
_BY_TYPE = {
    "GatewayUnavailable": "model_gateway",
    "SandboxUnavailable": "sandbox_host",
    "SandboxError": "sandbox_host",
    "HarnessUnavailable": "sandbox_host",
    "ServiceLost": "sandbox_host",
    "RPCError": "temporal",
}
_DATABASE = frozenset({"OperationalError", "InterfaceError"})


def classify(failure: "str | BaseException | None") -> System | None:
    """Which outside system a recorded failure reason or an exception names; None when it names none, so the
    failure is the work's own or a person's.

    An exception is read by its type and its facts first: a code-host or tracker error that says repeating it
    would fail the same way (`retryable` False, or a status that refuses for good) names no system, a gateway,
    sandbox, Temporal or database error names its own. Only then are its words read, as a recorded reason's
    are: the mark `mark` left first, then the gateway's own code in a model call's answer, then each system's
    known words."""
    if failure is None:
        return None
    if isinstance(failure, BaseException):
        return _of_exception(failure)
    text = str(failure)
    if not text:
        return None
    marked = _MARK.search(text)
    if marked:
        return BY_ID.get(marked.group(1))
    if _model_call_refused(text):
        return None
    coded = _model_call_code(text)
    if coded is not None:
        return coded
    for system, pattern in _WORDS:
        if pattern.search(text):
            return BY_ID[system]
    return None


def _for_good(status: str) -> bool:
    """Whether the gateway's status refuses a model call for good: a 4xx other than a timeout or a rate limit."""
    return 400 <= int(status) < 500 and int(status) not in (408, 429)


def _model_call_refused(text: str) -> bool:
    """Whether every model call the record names was refused for good. The request was the task's own, such as a
    prompt too long for the model, so asking again fails the same way and no system is down, though the run ended
    `model_error`."""
    statuses = [status for status, _ in _MODEL_CALL.findall(text)]
    return bool(statuses) and all(_for_good(status) for status in statuses)


def _model_call_code(text: str) -> System | None:
    """The system the gateway's own error code names in the model calls the text records; None when no call that
    may pass on a later try carries one. Read before the words, which name the gateway for every answer it gave,
    a provider's failure included. A provider's code names the provider. Any other code names the gateway, such
    as a store of its own that is down, and wins over a provider's, as the gateway's words do."""
    codes = [code for status, code in _MODEL_CALL.findall(text) if code and not _for_good(status)]
    if not codes:
        return None
    if all(code.startswith(_PROVIDER_CODE) and code != _GATEWAY_SETTING for code in codes):
        return BY_ID["model_provider"]
    return BY_ID["model_gateway"]


def _of_exception(err: BaseException) -> System | None:
    names = {cls.__name__ for cls in type(err).__mro__}
    # A Temporal ApplicationError carries the type the activity gave it.
    kind = str(getattr(err, "type", "") or "")
    text = str(err)
    for name in (kind, *names):
        if name in _BY_TYPE:
            return BY_ID[_BY_TYPE[name]]
    if names & _DATABASE and type(err).__module__.startswith("psycopg"):
        return BY_ID["database"]
    status = getattr(err, "status", None)
    refused = getattr(err, "retryable", True) is False or (isinstance(status, int) and status in _REFUSED)
    if names & _CODE_HOST or kind in _CODE_HOST:
        if refused:
            return None
        found = classify(text)
        if found is not None and found.id.startswith("github"):
            return found
        return BY_ID["github_git"] if re.search(r"\bgit\b", text) else BY_ID["github_api"]
    if "TrackerError" in names:
        if refused:
            return None
        if re.search(r"jira|atlassian", text, re.IGNORECASE):
            return BY_ID["tracker_jira"]
        if re.search(r"github", text, re.IGNORECASE):
            return BY_ID["tracker_github_issues"]
        return classify(text)
    request = getattr(err, "request", None) if "HTTPError" in names else None
    if request is not None:
        try:
            found = get(of_url(str(request.url)))
        except RuntimeError:
            found = None
        if found is not None:
            return found
    # A failed model call's own text carries the gateway's code (ai.py), which its cause, the gateway's answer, lacks.
    if (coded := _model_call_code(text)) is not None:
        return coded
    cause = err.__cause__
    if cause is not None and cause is not err:
        found = _of_exception(cause)
        if found is not None:
            return found
    return classify(text)


def of_url(url: str) -> str | None:
    """The system a URL belongs to, by its host; None for a host the registry does not watch."""
    parts = urlsplit(url if "//" in url else f"//{url}")
    host = (parts.hostname or "").lower()
    if not host:
        return None
    if host == "api.github.com" or host.endswith(".api.github.com"):
        return "github_api"
    if host == "github.com" or host.endswith(".github.com"):
        return "github_git"
    if host.endswith(".atlassian.net") or host.endswith(".atlassian.com") or host.endswith(".jira.com"):
        return "tracker_jira"
    where = f"{host}:{parts.port}" if parts.port else host
    for setting, system in (("MH_EVENTS_URL", "event_service"), ("GATEWAY_URL", "model_gateway")):
        mine = urlsplit(environment.by_name(setting, ""))
        if mine.hostname and where == (f"{mine.hostname}:{mine.port}" if mine.port else mine.hostname):
            return system
    return None


# --- which systems are down ---


@dataclass(frozen=True)
class Seen:
    """One observation of a system: a call to it gave up (ok False) or worked (ok True)."""

    system: str
    at: float
    ok: bool
    source: str = OBSERVED
    id: str = ""


@dataclass(frozen=True)
class State:
    """Where one system stands. down: its work waits. trouble: its status page reports less than a full outage, so
    work goes on and only what is stuck waits. partial: that trouble is a partial outage, or what an outage eased to,
    so what failed there may be the system's own failure (Health.fails). since: when it went down, or when its trouble
    began. unsettled: it was down, nothing has tried it for a whole window and nothing has worked since, so one piece
    of work may try it. recovered_at: when it last came back, from an outage or from trouble."""

    system: str
    down: bool = False
    trouble: bool = False
    partial: bool = False
    since: float | None = None
    source: str = OBSERVED
    unsettled: bool = False
    recovered_at: float | None = None


@dataclass(frozen=True)
class Down:
    """A system that is down now, or has trouble, since when, and how that is known: its status page, or observed
    give-ups."""

    system: System
    since: datetime
    source: str


class Health(dict[str, State]):
    """Every system's state at one reading, by id. A system that was never observed is up."""

    def of(self, system: "str | System | None") -> State:
        found = get(system)
        key = found.id if found else str(system or "")
        return self.get(key) or State(key)

    def is_down(self, system: "str | System | None") -> bool:
        return self.of(system).down

    def has_trouble(self, system: "str | System | None") -> bool:
        """Whether its status page reports trouble short of an outage. False while it is down, which says more."""
        state = self.of(system)
        return state.trouble and not state.down

    def fails(self, system: "str | System | None") -> bool:
        """Whether what failed there may be the system's own failure: it is down, or it has a partial outage or one that
        is easing. A check that failed then says nothing about the work, so nobody pays to fix it."""
        state = self.of(system)
        return state.down or state.partial

    def down(self) -> list[Down]:
        """The systems that are down, longest first."""
        return self._listed(self.is_down)

    def troubled(self) -> list[Down]:
        """The systems that have trouble and are not down, longest first."""
        return self._listed(self.has_trouble)

    def _listed(self, holds: Callable[[str], bool]) -> list[Down]:
        found = [
            Down(BY_ID[state.system], datetime.fromtimestamp(state.since or time.time(), UTC), state.source)
            for state in self.values()
            if state.system in BY_ID and holds(state.system)
        ]
        return sorted(found, key=lambda d: d.since)

    def first_down(self, systems: "tuple[str, ...] | list[str]") -> System | None:
        """The first of these systems that is down, in the order given."""
        for system in systems:
            if self.is_down(system):
                return BY_ID.get(system)
        return None

    def recovered_after(self, system: "str | System | None", when: datetime | None) -> datetime | None:
        """When the system came back, if it has since `when`: a clock that ran through its outage starts there."""
        state = self.of(system)
        if state.recovered_at is None or state.down:
            return None
        back = datetime.fromtimestamp(state.recovered_at, UTC)
        return back if when is None or back > when else None


def fold(seen: list[Seen], now: float, give_ups: int | None = None, window: float | None = None) -> Health:
    """Each system's state from its observations, oldest first (the module's rule for down and recovery)."""
    give_ups = GIVE_UPS if give_ups is None else give_ups
    window = WINDOW_SECONDS if window is None else window
    since: dict[str, float] = {}
    source: dict[str, str] = {}
    fails: dict[str, list[float]] = {}
    last_fail: dict[str, float] = {}
    recovered: dict[str, float] = {}
    trouble: dict[str, float] = {}
    known: set[str] = set()
    for item in sorted({(s.id or f"{s.system}:{s.at}:{s.ok}"): s for s in seen}.values(), key=lambda s: s.at):
        if item.system not in BY_ID or item.source == READING:
            continue
        if item.source == TROUBLE:
            # Trouble that turned into an outage has not ended well: only the outage's own end is a recovery.
            if not item.ok:
                trouble.setdefault(item.system, item.at)
            elif trouble.pop(item.system, None) is not None and item.system not in since:
                recovered[item.system] = item.at
            continue
        if item.ok:
            if item.system in since:
                recovered[item.system] = item.at
            since.pop(item.system, None)
            fails.pop(item.system, None)
            continue
        last_fail[item.system] = item.at
        if item.source == STATUS_PAGE:
            since.setdefault(item.system, item.at)
            source[item.system] = STATUS_PAGE
            continue
        recent = [at for at in fails.get(item.system, []) if item.at - at <= window] + [item.at]
        fails[item.system] = recent
        if item.system not in since and len(recent) >= give_ups:
            since[item.system] = recent[0]
            source[item.system] = OBSERVED
    known = set(since) | set(recovered) | set(trouble)
    health = Health()
    for system in known:
        began = since.get(system)
        if began is None:
            health[system] = State(
                system,
                trouble=system in trouble,
                since=trouble.get(system),
                source=STATUS_PAGE if system in trouble else OBSERVED,
                recovered_at=recovered.get(system),
            )
            continue
        # A status page's word is read live (health): what is kept of it here is only since when.
        quiet = source.get(system) == OBSERVED and now - last_fail.get(system, began) > window
        health[system] = State(
            system,
            down=not quiet,
            trouble=system in trouble,
            since=began,
            source=source.get(system, OBSERVED),
            unsettled=quiet,
            recovered_at=recovered.get(system),
        )
    return health


_lock = threading.Lock()
# This process's own observations, newest last.
_local: deque[Seen] = deque(maxlen=READ)
# The systems a success is worth recording for: one of them gave up lately, here or in another service.
_suspect: set[str] = set()
_shared_at: dict[tuple[str, str], float] = {}
# The event client's emit and read, once a service installs them.
_emit: Callable[..., Any] | None = None
_read_events: Callable[..., dict[str, Any]] | None = None
_remote: tuple[float, list[Seen]] | None = None
_shared_unread = False
# The parts of GitHub its status page last said are down, and those it said have trouble.
_page_down: set[str] = set()
_page_trouble: set[str] = set()
# Those of the second whose trouble is a partial outage.
_page_partial: set[str] = set()
# The systems down, and those with trouble, at the watch's last reading, each with whether it was down; None before
# its first.
_watched: frozenset[tuple[str, bool]] | None = None


def install(emit: Callable[..., Any], read: Callable[..., dict[str, Any]] | None = None) -> None:
    """Share this service's observations as `outside_observed` events, and read the other services'. emit and
    read: the event client's. A service that never calls this still judges by what it sees itself."""
    global _emit, _read_events
    _emit, _read_events = emit, read


def forget() -> None:
    """Drop everything observed and installed: a test starts from every system up."""
    global _emit, _read_events, _remote, _shared_unread, _watched
    with _lock:
        _local.clear()
        _suspect.clear()
        _shared_at.clear()
        _page_down.clear()
        _page_trouble.clear()
        _page_partial.clear()
    _emit = _read_events = _remote = _watched = None
    _shared_unread = False


def gave_up(system: "str | System | None", why: str = "", source: str = OBSERVED) -> None:
    """Record that a call to the system gave up after its retries. Never raises."""
    _observe(system, False, why, source)


def worked(system: "str | System | None", source: str = OBSERVED) -> None:
    """Record that the system answered: its outage, if it had one, is over. Costs a set lookup when no give-up
    of the system is on record, which is nearly always. Never raises."""
    found = get(system)
    if found is None or found.id not in _suspect:
        return
    _observe(found, True, "", source)


async def answered(*systems: "str | System") -> None:
    """Record that each of these systems answered, for a success that is rare and settles an outage: a sandbox
    that started, a run whose model answered.

    `worked` records a success only for a system this process knows gave up, and a process knows what it saw
    itself and what it last read. A service that restarted during the outage knows of none, and neither does one
    that never saw the give-ups another service recorded. On Dec 22, 2026 the worker restarted with the deploy
    that ended an outage of the task machine. No sandbox it started after that counted, the machine stayed
    unsettled, and the Task Manager let the waiting tasks back one every WINDOW_SECONDS. So this reads the shared
    record first, off the event loop and for at most ANSWERED_SECONDS, and then records. Never raises."""
    try:
        await asyncio.wait_for(asyncio.to_thread(observed), timeout=ANSWERED_SECONDS)
    except Exception as err:  # noqa: BLE001 - what this process knows by itself still counts
        log.debug("the shared record of outside systems was not read before an answer was recorded: %s", err)
    for system in systems:
        worked(system)


def observe_url(url: str, ok: bool, why: str = "") -> None:
    """Record a give-up or a success of the system a URL belongs to (retrying.py calls this). Never raises."""
    try:
        system = of_url(url)
    except Exception:  # noqa: BLE001 - observing a call never fails the call
        return
    if system is None:
        return
    if ok:
        worked(system)
    else:
        gave_up(system, why)


def _observe(system: "str | System | None", ok: bool, why: str, source: str) -> None:
    try:
        found = get(system)
        if found is None:
            return
        now = time.time()
        item = Seen(found.id, now, ok, source, uuid.uuid4().hex)
        with _lock:
            _local.append(item)
            if ok:
                _suspect.discard(found.id)
            elif source != TROUBLE:
                # Calls work through trouble, so a success there ends nothing and is not worth recording.
                _suspect.add(found.id)
            key = (found.id, source)
            share = _emit is not None and (ok or now - _shared_at.get(key, 0.0) >= SHARE_EVERY_SECONDS)
            if share:
                _shared_at[key] = now
        if share and _emit is not None:
            _emit(
                EVENT,
                {"system": found.id, "ok": ok, "source": source, "why": _whole(why), "id": item.id},
                actor="outside",
            )
    except Exception as err:  # noqa: BLE001 - observing a system never becomes a failure of the work
        log.debug("could not record an observation of %s: %s", system, err)


def seen_in(events: Iterable[dict[str, Any]]) -> list[Seen]:
    """The observations these `outside_observed` events say. One with no time it can read is left out."""
    found = []
    for event in events:
        payload = event.get("payload") or {}
        at = str(event.get("time_utc") or event.get("created_at") or "")
        try:
            when = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(UTC).timestamp()
        except ValueError:
            continue
        found.append(
            Seen(
                str(payload.get("system") or ""),
                when,
                bool(payload.get("ok")),
                str(payload.get("source") or OBSERVED),
                str(payload.get("id") or ""),
            )
        )
    return found


def _shared(now: float) -> list[Seen]:
    """The other services' observations, read at most once every FRESH_SECONDS. Unreadable reads as none."""
    global _remote, _shared_unread
    if _read_events is None:
        return []
    if _remote is not None and now - _remote[0] < FRESH_SECONDS:
        return _remote[1]
    found: list[Seen] = []
    try:
        page = _read_events(0, READ, before_position=2**62, event_type=EVENT).get("events") or []
        found = seen_in(page)
    except Exception as err:  # noqa: BLE001 - unreadable is the same as none: this service's own still count
        log.warning(
            "the shared record of outside systems could not be read; it is read again shortly: %s",
            err,
            extra={"problem": "outside"},
        )
        found = _remote[1] if _remote is not None else []
        _shared_unread = True
    else:
        _shared_unread = False
    _remote = (now, found)
    return found


def unread() -> bool:
    """Whether the last reading of what the other services observed failed, so a system that reads as up may be down."""
    return _shared_unread


def observed(now: float | None = None) -> Health:
    """Every system's state from what was observed, here and in the other services, without the status page."""
    now = time.time() if now is None else now
    with _lock:
        mine = list(_local)
    health = fold(mine + _shared(now), now)
    with _lock:
        _suspect.update(s for s, state in health.items() if state.since is not None and (state.down or state.unsettled))
    return health


async def _status_page() -> dict[str, str]:
    """The parts of GitHub its status page says are not operational, by their name there."""
    from meta_harness import github_status

    return await github_status.components()


async def health(now: float | None = None) -> Health:
    """Every system's state now: GitHub's parts by its status page, the rest by what was observed. A part of GitHub
    the page says has a major outage is down whatever was observed. One it lists with less has trouble, and is down
    only when Muxxy's own calls to it gave up. One it stops listing has recovered."""
    from meta_harness import github_status

    now = time.time() if now is None else now
    try:
        page = await _status_page()
    except Exception as err:  # noqa: BLE001 - an unread status page reads as up
        log.warning(
            "GitHub's status page could not be read, so GitHub is taken as up; it is read again: %s",
            err,
            extra={"problem": "outside"},
        )
        page = {}
    listed = {system.id: page[system.component] for system in SYSTEMS if system.component in page}
    full = {system for system, status in listed.items() if status == github_status.MAJOR_OUTAGE}
    some = set(listed) - full
    partly = {system for system, status in listed.items() if status == github_status.PARTIAL_OUTAGE}
    with _lock:
        # An outage that eases to less trouble is not over: what failed in it may still be read, so it counts as a
        # partial one until the page lists the part no more.
        partly |= some & (_page_down | _page_partial)
        changes = (
            (STATUS_PAGE, "its status page reports a major outage", full - _page_down, _page_down - full),
            (TROUBLE, "its status page reports trouble", some - _page_trouble, _page_trouble - some),
        )
        for kept, reads in ((_page_down, full), (_page_trouble, some), (_page_partial, partly)):
            kept.clear()
            kept.update(reads)
    # What began is recorded before what ended, so trouble that became an outage does not read as a recovery.
    for source, why, began, _ in changes:
        for system in began:
            gave_up(system, why, source)
    for source, _, _, ended in changes:
        for system in ended:
            _ended(system, source)
    # Off the event loop: reading the shared record is an HTTP call, and a slow one must not hold a pass.
    found = await asyncio.to_thread(observed, now)
    for system in full:
        before = found.of(system)
        since = before.since if before.down and before.since is not None else now
        found[system] = State(system, down=True, since=since, source=STATUS_PAGE, recovered_at=before.recovered_at)
    for system in some:
        before = found.of(system)
        if before.source == OBSERVED and (before.down or before.unsettled):
            found[system] = replace(before, trouble=True, partial=system in partly)
            continue
        since = before.since if before.trouble and before.since is not None else now
        found[system] = State(
            system,
            trouble=True,
            partial=system in partly,
            since=since,
            source=STATUS_PAGE,
            recovered_at=before.recovered_at,
        )
    for system, state in list(found.items()):
        # The page's word is live: a part it no longer lists is up, whatever an old event says. Recorded once, so the
        # time it came back stays where it is at the next reading.
        if system in listed:
            continue
        if state.trouble:
            _ended(system, TROUBLE)
            state = found[system] = replace(state, trouble=False, partial=False)
        if state.source == STATUS_PAGE and state.since is not None:
            if state.down:
                _ended(system, STATUS_PAGE)
            found[system] = State(system, recovered_at=now)
    return found


def _ended(system: str, source: str) -> None:
    """Records that an outage or trouble the status page reported is over, whether or not this process saw it begin."""
    with _lock:
        _suspect.add(system)
    worked(system, source)


async def down() -> list[Down]:
    """The systems that are down now, longest first: each with since when and how that is known."""
    return (await health()).down()


async def watch(now: float | None = None) -> Health:
    """One turn of the planner's watch (`passes.every`): which systems are down now. Reading them records each
    change GitHub's status page makes. Each system that is down now and was not at the last reading, or the other
    way round, is told with a READING event, so every page hears of each outage's start and end and none reads
    them on a pace of its own."""
    global _watched
    found = await health(now)
    now_reads = frozenset(
        (state.system, state.down)
        for state in found.values()
        if (state.down or state.trouble) and state.system in BY_ID
    )
    with _lock:
        before, _watched = _watched or frozenset(), now_reads
    for system in sorted({system for system, _ in now_reads ^ before}):
        _tell(found.of(system))
    return found


def _tell(state: State) -> None:
    """Tells every page that the planner's reading of a system changed. Never raises."""
    if _emit is None:
        return
    if state.down:
        why = "it reads as down"
    elif state.trouble:
        why = "its status page reports trouble, short of an outage"
    elif state.unsettled:
        why = "nothing tried it for a whole window, so it reads as up until one piece of work tries it"
    else:
        why = "it reads as up"
    try:
        _emit(
            EVENT,
            {
                "system": state.system,
                "ok": not (state.down or state.trouble),
                "source": READING,
                "why": why,
                "id": uuid.uuid4().hex,
            },
            actor="outside",
        )
    except Exception as err:  # noqa: BLE001 - a page reads it at the next change; the work goes on
        log.debug("could not tell the pages that %s changed: %s", state.system, err)


def changed(event: dict[str, Any]) -> bool:
    """Whether an `outside_observed` event says a system went down or came back, as the planner's `watch` reads them.
    Every other one is a single try some service made, which most often changes no system's state. A pass whose own
    calls make such tries would wake itself with each."""
    return (event.get("payload") or {}).get("source") == READING


def health_now() -> Health:
    """`health` for code that runs in a thread with no event loop of its own (a sweep, a page's read)."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(health())
    # Inside a loop the status page cannot be awaited from here: what was observed and last read is the answer.
    found = observed()
    with _lock:
        full, some, partly = set(_page_down), set(_page_trouble), set(_page_partial)
    for system in full:
        before = found.of(system)
        found[system] = State(system, down=True, since=before.since or time.time(), source=STATUS_PAGE)
    for system in some - {state.system for state in found.values() if state.down}:
        before = found.of(system)
        since = before.since or time.time()
        found[system] = replace(before, trouble=True, partial=system in partly, since=since, source=STATUS_PAGE)
    return found


def _whole(why: str) -> str:
    """A probe's reason kept whole, under the one cap for a reason. said.py reads this module, so it is read here."""
    from meta_harness.said import capped

    return capped(why)
