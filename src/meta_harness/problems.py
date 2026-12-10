"""A service's errors reach the sysadmin, instead of sitting in the logs until someone reads them.

Every service logged its errors and warnings and did nothing more: the Logs page showed pages of them, and
nobody was told. This sends each one on as a `service_problem` event, which the planner lists in what needs
the sysadmin (planner/needs.py), with a button that opens the logs at it. The inbox counts it and a browser
notification says so, as for anything else that needs a person.

What is sent:

- Every ERROR and above. A final failure is logged as an error (AGENTS.md), and each error's message says
  what to do next, so the message is the remedy.
- A WARNING that is not a retry. Each retry is logged as a warning by rule, and a retry that works needs
  nobody: those stay in the logs. A warning that is not a retry says something is set up wrong (a missing
  billing export, a GitHub App permission), and it goes on saying so every pass until someone acts.

The same problem is sent once an hour at most, with how many times it happened since it was last sent, so a
problem that repeats every few seconds is one item and not a flood. A problem is the same when the same line
of code logged it: its logger, its message before the values were filled in, and the file the call is in. Two
files that log the same words under the same logger are two problems. The hold lives in the service's memory, so
a restart, a deploy included, sends each problem again at its next record.

Version 2 of the event also says where the problem was logged (its logger, file and line), the kind its log
call marked it with, if any (`extra={"problem": "setup"}`), and the task and goal ids its message named. System
health (meta_harness/health) keeps each problem for a week from these, and works out its kind and priority.
Version 4 adds `fix_at`, where a setup problem is fixed (`extra={"problem": "setup", "fix_at":
"config:system_health"}`), which the Health card draws as a button. Version 3's signature includes the file, and `template_signature` is the version 2 signature (the logger and the
message template alone), which an issue System health filed before version 3 names. Version 6 adds `frames`,
where the exception the record carried was raised, which a filed issue names a cause from: the log line itself
only reports the failure.

A service calls `install` once at startup. Nothing here raises: a problem that cannot be reported is dropped,
since reporting it is not worth a service.
"""

import hashlib
import logging
import re
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from meta_harness import errors

EVENT = "service_problem"
# How long the same problem is held back after it is sent.
HOLD_SECONDS = 3600.0
# How much of a message is sent: enough to read what happened and what to do.
MESSAGE_CHARS = 600
# A warning that is one try of several: the retry rule logs these, and a later try usually works.
RETRY = re.compile(r"trying again in|try \d+ of \d+|; retrying|will retry|is tried again", re.IGNORECASE)
# Loggers whose records are never sent: the event client's own (it would report its own failure to report), and
# libraries that log at warning for what is not this deployment's to fix.
SKIPPED = ("meta_harness.events", "meta_harness.problems", "httpx", "httpcore", "asyncio", "uvicorn.access")
# Single records never sent, as (logger, start of message template): a library's line that Muxxy's own code logs again
# with its cause. The Temporal SDK logs each failed activity attempt with no activity, task or cause, and the run
# service's errors_interceptor.py logs the same failure naming all three. The SDK's logger adds its details after the
# template, so the template is matched at the start.
SAID_AGAIN = (("temporalio.activity", "Completing activity as failed"),)
# What a warning or an error means, as the code that logs it says with `extra={"problem": mark}`, or as the error it
# carries says (errors.py). defect: Muxxy's own code is wrong. outside: another system, a sibling service included,
# failed or did not answer. setup: a setting or permission a sysadmin fixes. work: one task's or goal's own failure.
# person: Muxxy refused a person's request and told them why, which is never sent. The meaning decides what System
# health does with it (health/rules.py), so every warning and error says one (tests/health/test_marks.py).
DEFECT, OUTSIDE, SETUP, WORK, PERSON = "defect", "outside", "setup", "work", "person"
MARKS = (SETUP, WORK, DEFECT, OUTSIDE, PERSON)
# A task's or a goal's id in a message: what the problem is about.
NAMED = re.compile(r"\b[tg]-[0-9a-f]{12}\b")
# Where a setup problem is fixed, as `extra={"problem": "setup", "fix_at": ...}`: a console settings page
# (`config:<kind>`), the console's Users page, the GitHub App's permissions page, a setting of the deployment's
# environment (`environment:<NAME>`, which has no page to open), or a page outside Muxxy (an https address).
# The App's place may name the permissions a call asked for (`github_app:actions=write`), so every line that met
# the same missing permission names the same place, which System health shows as one card (health/causes.py).
# A settings page's place may name the setting (`config:system_health.assignee`), for one the settings check
# holds until it is fixed, so System health knows when it is (health/checks.py).
# Every log call marked setup names one (tests/health/test_marks.py): a line with no place a sysadmin can go is
# no setup problem.
_GRANT = r"[a-z_]+=(?:read|write)"
FIX_AT = re.compile(
    rf"^(config:[a-z][a-z_]*(?:\.[a-z][a-z_.]*)?|users|github_app(?::{_GRANT}(?:,{_GRANT})*)?|environment:[A-Z][A-Z0-9_]*|https://\S+)$"
)
# The event's version whose mark may say outside, beside where a setup problem is fixed (`fix_at`).
VERSION = 6
# How many frames of a carried exception a report holds, the innermost last, and how long each may be.
FRAMES, FRAME_CHARS = 8, 200


def _own(path: str) -> str | None:
    """A file of Muxxy's own, from the package down, as GitHub shows it under src/; None for any other file."""
    found = path.rfind("/meta_harness/")
    return f"src{path[found:]}" if found >= 0 else None


def where(record: logging.LogRecord) -> str:
    """The file that logged the record, from the package down, as GitHub shows it under src/."""
    path = str(record.pathname or "").replace("\\", "/")
    return _own(path) or path.rsplit("/", 1)[-1]


# Exceptions that say another system, Muxxy's database included, did not answer: whatever block caught one.
def _no_answer() -> tuple[type[BaseException], ...]:
    found: list[type[BaseException]] = [TimeoutError, ConnectionError]
    try:
        import httpx

        found.append(httpx.TransportError)
    except ImportError:  # a process without the client has none of its errors
        pass
    try:
        import psycopg
        import psycopg_pool

        found += [psycopg.OperationalError, psycopg_pool.PoolTimeout]
    except ImportError:
        pass
    return tuple(found)


# Exceptions only a mistake in Muxxy's own code raises, whatever block caught one.
def _code_mistake() -> tuple[type[BaseException], ...]:
    found: list[type[BaseException]] = [
        KeyError, TypeError, AttributeError, IndexError, NameError, AssertionError, ZeroDivisionError, RecursionError,
    ]  # fmt: skip
    try:
        import psycopg

        found.append(psycopg.ProgrammingError)
    except ImportError:
        pass
    return tuple(found)


NO_ANSWER = _no_answer()
CODE_MISTAKE = _code_mistake()


def _file(path: str) -> str:
    """A file as a frame names it: Muxxy's own as `where` names it, a library's from its package's folder."""
    path = path.replace("\\", "/")
    if own := _own(path):
        return own
    found = path.rfind("/site-packages/")
    return path[found + len("/site-packages/") :] if found >= 0 else path.rsplit("/", 1)[-1]


def frames(record: logging.LogRecord) -> list[str]:
    """Where the exception a record carries was raised, as `file:line in function`, the innermost frame last and
    at most FRAMES of them. Empty for a record that carries none. The line that logs a failure only reports it:
    these say where it began, which a filed issue names a cause from (health/filing.py). An exception raised
    from another is followed to that one, so the last frame is where the first of them was raised."""
    found, walked, met = _carried(record), [], set()
    while found is not None and id(found) not in met:
        met.add(id(found))
        walked += traceback.extract_tb(found.__traceback__)
        found = found.__cause__ or (None if found.__suppress_context__ else found.__context__)
    return [f"{_file(frame.filename)}:{frame.lineno} in {frame.name}"[:FRAME_CHARS] for frame in walked[-FRAMES:]]


def own_frame(raised: list[str]) -> tuple[str, int] | None:
    """The innermost frame in Muxxy's own code among those `frames` gave, as its file and line: where a fault in
    Muxxy most likely is. None when no frame is in Muxxy's code."""
    for frame in reversed(raised):
        place = frame.rsplit(" in ", 1)[0]
        path, _, line = place.rpartition(":")
        if path.startswith("src/") and line.isdigit():
            return path, int(line)
    return None


def _carried(record: logging.LogRecord) -> BaseException | None:
    """The exception a record carries: its exc_info, else the first exception among its values."""
    if isinstance(record.exc_info, tuple) and isinstance(record.exc_info[1], BaseException):
        return record.exc_info[1]
    args = record.args if isinstance(record.args, tuple) else ()
    return next((a for a in args if isinstance(a, BaseException)), None)


def cause(found: BaseException | None) -> str | None:
    """What an exception says of its cause by its type alone: outside for one that says another system did not
    answer, defect for one only a mistake in Muxxy's code raises, None when its type does not say."""
    if isinstance(found, NO_ANSWER):
        return OUTSIDE
    if isinstance(found, CODE_MISTAKE):
        return DEFECT
    return None


def mark(record: logging.LogRecord) -> str | None:
    """What the record means, from what knows its cause best. The error it carries says first: one of the family
    (meta_harness.errors) by its class, any other by its type when that says (`cause`), so a catch-all block marks a
    database that did not answer and a KeyError each for its own. Then the mark its log call gave it. Then defect for
    an exception no code caught, which a library logs (an API route's exception, logged by the server). None when it
    says nothing: health/rules.py then waits for it to go on."""
    given = getattr(record, "problem", None)
    found = errors.problem_of(record)
    if found == PERSON and given:
        # A refusal a background pass met asked no person anything: the call says what it means there. A person's
        # refused request is the API edge's line, which gives no mark of its own.
        found = None
    found = found or cause(_carried(record)) or given
    if found is None and isinstance(record.exc_info, tuple) and isinstance(record.exc_info[1], Exception):
        found = DEFECT
    return found if found in MARKS else None


def fix_at(record: logging.LogRecord) -> str | None:
    """Where a setup problem is fixed: what the setting error the record carries says (errors.SettingError.fix_at),
    else what its log call said. None when neither names a place, the problem is not a setup one, or the place is
    not one of FIX_AT's."""
    found = getattr(errors.carried(record), "fix_at", None) or getattr(record, "fix_at", None)
    if mark(record) != "setup" or not isinstance(found, str):
        return None
    return found if FIX_AT.match(found) else None


def template_signature(record: logging.LogRecord) -> str:
    """The record's logger and message template, whatever its values: a problem's signature before version 3, which
    gave two files logging the same words under the same logger one signature."""
    return hashlib.sha256(f"{record.name}\x1f{record.msg}".encode()).hexdigest()[:16]


# A signature before version 3: 16 hex digits. Version 3's has 24, so a row keyed by one is never mistaken for a row
# keyed by the other, and none is worked out twice.
TEMPLATE_ONLY = re.compile(r"^[0-9a-f]{16}$")


def with_path(template: str, path: str) -> str:
    """The signature of the problem a template signature names in one file. System health works it out for a row
    or a version 2 event from its template signature and path, so it matches what version 3 sends."""
    return hashlib.sha256(f"{template}\x1f{path}".encode()).hexdigest()[:24]


def signature(record: logging.LogRecord) -> str:
    """A problem's name: the same for every record the same line of code logs, whatever its values, and different
    for each file that logs the same words under the same logger."""
    return with_path(template_signature(record), where(record))


def reportable(record: logging.LogRecord) -> bool:
    """Whether a record is a problem the sysadmin is told of (the module's rule)."""
    if record.name.startswith(SKIPPED):
        return False
    template = record.msg if isinstance(record.msg, str) else ""
    if any(record.name == name and template.startswith(start) for name, start in SAID_AGAIN):
        return False
    if mark(record) == PERSON:
        # Muxxy refused a person's request and told them why: theirs to change, never the sysadmin's.
        return False
    if record.levelno >= logging.ERROR:
        return True
    if record.levelno < logging.WARNING:
        return False
    try:
        text = record.getMessage()
    except Exception:  # noqa: BLE001 - a record that cannot be formatted is not worth a report
        return False
    return not RETRY.search(text)


class Reporter(logging.Handler):
    """Sends each reportable record on as a `service_problem` event, the same one once an hour at most."""

    def __init__(
        self,
        service: str,
        emit: Callable[..., Any],
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(level=logging.WARNING)
        self.service = service
        self._emit = emit
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        # For each problem: when it was last sent, how many times it has happened since, when the first of those
        # happened (wall clock), and the task and goal ids they named. A held record's ids and time are kept, so
        # the next send says what the hour held and when, not only what its own record said.
        self._seen: dict[str, tuple[float, int, float | None, frozenset[str]]] = {}
        self._sending = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        # Sending an event may itself log: never report from inside a report.
        if getattr(self._sending, "now", False):
            return
        try:
            if not reportable(record):
                return
            name = signature(record)
            now = self._clock()
            message = record.getMessage()
            named = frozenset(NAMED.findall(message))
            with self._lock:
                last, waiting, held_since, held_named = self._seen.get(name, (None, 0, None, frozenset()))
                if last is not None and now - last < HOLD_SECONDS:
                    since = held_since if held_since is not None else self._wall()
                    self._seen[name] = (last, waiting + 1, since, held_named | named)
                    return
                self._seen[name] = (now, 0, None, frozenset())
            self._sending.now = True
            try:
                marked = mark(record)
                fixed_at = fix_at(record)
                raised = frames(record)
                self._emit(
                    EVENT,
                    {
                        "service": self.service,
                        "level": record.levelname,
                        "signature": name,
                        "template_signature": template_signature(record),
                        "message": message[:MESSAGE_CHARS],
                        "count": waiting + 1,
                        "logger": record.name,
                        "path": where(record),
                        "line": record.lineno,
                        **({"mark": marked} if marked else {}),
                        **({"fix_at": fixed_at} if fixed_at else {}),
                        **({"frames": raised} if raised else {}),
                        "named": sorted(named | held_named),
                        # When the first held record happened: the held part of `count` is counted then.
                        **({"held_since": _iso(held_since)} if waiting and held_since is not None else {}),
                    },
                    actor=self.service,
                    schema_version=VERSION,
                )
            finally:
                self._sending.now = False
        except Exception:  # noqa: BLE001 - reporting a problem never becomes one
            return


def _iso(at: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(at, UTC).isoformat()


def install(service: str, emit: Callable[..., Any]) -> Reporter:
    """Starts sending this service's problems on. emit: the event client's emit. Installing twice replaces the
    first, so a service that starts its logging again reports each problem once."""
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, Reporter)]:
        root.removeHandler(handler)
    reporter = Reporter(service, emit)
    root.addHandler(reporter)
    return reporter


# How far back a problem still needs the sysadmin: one that has not happened for a day is over.
RECENT_SECONDS = 24 * 3600
# How many of the newest problem events are read to work that out.
READ = 300


def recent(events: Any, now: float | None = None) -> list[dict[str, Any]]:
    """Each problem a service reported in the last day, newest first: its service, level and message, how many
    times it happened in all, and when it last did. One entry for a problem, however often it was sent."""
    from datetime import UTC, datetime

    page = events.read(0, READ, before_position=2**62, event_type=EVENT)["events"]
    cutoff = (now if now is not None else time.time()) - RECENT_SECONDS
    found: dict[str, dict[str, Any]] = {}
    for event in sorted(page, key=lambda e: e["position"]):
        payload = event.get("payload") or {}
        at = str(event.get("time_utc") or event.get("created_at") or "")
        try:
            when = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(UTC).timestamp() if at else 0.0
        except ValueError:
            when = 0.0
        if when and when < cutoff:
            continue
        name = str(payload.get("signature") or "")
        if not name:
            continue
        before = found.get(name, {}).get("count", 0)
        found[name] = {
            "signature": name,
            "service": str(payload.get("service") or "a service"),
            "level": str(payload.get("level") or "ERROR"),
            "message": str(payload.get("message") or ""),
            "count": before + int(payload.get("count") or 1),
            "last_at": at,
        }
    return sorted(found.values(), key=lambda p: p["last_at"], reverse=True)
