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

The first record starts an hour in which repeats are batched, so a problem that repeats every few seconds is
one item and not a flood. A problem is the same when the same line
of code logged it: its logger, its message before the values were filled in, and the file the call is in. Two
files that log the same words under the same logger are two problems. The hour outlives a restart, a deploy's
included: a starting Reporter reads back what its service sent in the last hour, and a stopping one sends what
it held. So restarts add no sightings of a problem and lose none of its count, and System health's priority,
which reads a day's count, moves only when the problem does.

Version 2 of the event also says where the problem was logged (its logger, file and line), the kind its log
call marked it with, if any (`extra={"problem": "setup"}`), and the task and goal ids its message named. System
health (meta_harness/health) keeps each problem for a week from these, and works out its kind and priority.
Version 4 adds `fix_at`, where a setup problem is fixed (`extra={"problem": "setup", "fix_at":
"config:system_health"}`), which the Health card draws as a button. Version 3's signature includes the file, and `template_signature` is the version 2 signature (the logger and the
message template alone), which an issue System health filed before version 3 names. Version 6 adds `frames`,
where the exception the record carried was raised, which a filed issue names a cause from: the log line itself
only reports the failure. Version 7 identifies the batch and its source, and says when the first and last
records happened. A shutdown sends what is held without adding a record.

A service calls `install` once at startup. Nothing here raises: a problem that cannot be reported is dropped,
since reporting it is not worth a service.
"""

import hashlib
import logging
import re
import threading
import time
import traceback
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from meta_harness import errors, fallback, outside
from meta_harness.edge import slow
from meta_harness.events import problem

log = logging.getLogger("meta_harness.problems")

EVENT, VERSION = problem.EVENT, problem.VERSION
# How long the same problem is held back after it is sent.
HOLD_SECONDS = 3600.0
# Bound both a busy batch and how long a quiet one waits on continuously running services.
BATCH_RECORDS = problem.BATCH_RECORDS
REPORT_SECONDS = 60.0
# How many of this service's problem events a starting Reporter reads back.
RESUME_READ = 2000
# How long a stopping Reporter waits for the event client to send what it held.
CLOSE_FLUSH_SECONDS = 5.0
# How much of a message is sent: enough to read what happened and what to do.
MESSAGE_CHARS = 600
# A warning that is one try of several: the retry rule logs these, and a later try usually works.
RETRY = re.compile(r"trying again in|try \d+ of \d+|; retrying|will retry|is tried again", re.IGNORECASE)
# Loggers whose records are never sent: the event client's own (it would report its own failure to report; what it lost
# it says under another name once it sends again, events/client.py), and libraries that log at warning for what is not
# this deployment's to fix.
SKIPPED = ("meta_harness.events.client", "meta_harness.problems", "httpx", "httpcore", "asyncio", "uvicorn.access")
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


# Where a message may link to: the code host's own pages.
CODE_HOST = ("https://github.com/",)
QUOTED = re.compile(r"'[^'\n]{1,300}'|\"[^\"\n]{1,300}\"|\u201c[^\u201d\n]{1,300}\u201d")
# A word holding a digit: an id, a count, a time, an address.
DIGITS = re.compile(r"\S*\d\S*")
# A route (/v1/overview) or a file's path, with its line or none (src/meta_harness/edge/slow.py:57): it names code
# and holds nothing private, so a masked message keeps it, digits and all.
KEPT_WORD = re.compile(
    r"(?:/[\w.{}-]+)+/?|[\w.-]+(?:/[\w.-]+)*\.(?:py|ts|tsx|js|json|sql|txt|md|toml|yaml|yml)(?::\d+)?"
)


def _kept(word: str) -> bool:
    """Whether a word holding a digit stays in a masked message: an address on the code host, a route or a file's
    path, before the punctuation that ends a clause."""
    return word.startswith(CODE_HOST) or KEPT_WORD.fullmatch(word.rstrip(".,;:)")) is not None


def masked(text: str) -> str:
    """A message with its values replaced: quoted text and every word holding a digit masked, but a route or a
    file's path. A log call that puts its values in the message itself (an f-string, as Temporal's does) gives a
    different text each time. This is the text a filed issue shows and the text a problem's signature is made
    from, so the two always match."""
    text = QUOTED.sub("'\u2026'", text)
    text = DIGITS.sub(lambda m: m.group(0) if _kept(m.group(0)) else "#", text)
    return " ".join(text.split())


def hashed(logger: str, template: str) -> str:
    """The 16 hex digits that name a logger's message template."""
    return hashlib.sha256(f"{logger}\x1f{template}".encode()).hexdigest()[:16]


def template_signature(record: logging.LogRecord) -> str:
    """The record's logger and message template, whatever its values: a problem's signature before version 3, which
    gave two files logging the same words under the same logger one signature."""
    return hashed(record.name, str(record.msg))


def message_template(record: logging.LogRecord) -> str:
    """The text a problem's signature is made from. A call with values (`log.error("x %s", v)`) has its template
    in `msg` already. A call with none has put its values in the message, so they are masked."""
    return str(record.msg) if record.args else masked(str(record.msg))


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
    return with_path(hashed(record.name, message_template(record)), where(record))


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


def _batch_key(name: str, about: dict[str, Any]) -> tuple[str, str | None, str | None]:
    """Never assign one dependency's failures or one setting's checks to another."""
    if about.get("mark") == OUTSIDE and (system := outside.classify(about.get("message"))):
        return name, OUTSIDE, system.id
    return name, about.get("mark"), about.get("fix_at")


@dataclass
class _Hour:
    """One problem's hour: when it was last sent, on the Reporter's clock, and what has happened since. A held
    record's ids and time are kept, so the next send says what the hour held and when, not only what its own
    record said."""

    sent: float
    # Preserve the last record separately: the batch's combined IDs do not all belong to it.
    held: int = 0
    first: float = 0.0
    last: float = 0.0
    earlier_named: frozenset[str] = frozenset()
    last_named: frozenset[str] = frozenset()
    about: dict[str, Any] | None = None
    operations: list[tuple[float, str | None]] = field(default_factory=list)

    def tags(self) -> dict[str, Any]:
        """Keep each request's own time so the planner can exclude restarts and deduplicate retries."""
        if not any(identity for _, identity in self.operations):
            return {}
        if self.held == 1:
            return {"health_operation": self.operations[0][1]}
        return {"health_operations": [[_iso(at), identity] for at, identity in self.operations]}


class Reporter(logging.Handler):
    """Sends each reportable record on as a `service_problem` event, batching repeats.

    read: the event client's read. Given, a starting Reporter starts each problem's hour from when its service last
    sent it. flush: the event client's flush. Given, a stopping Reporter waits for what it held to be sent."""

    def __init__(
        self,
        service: str,
        emit: Callable[..., Any],
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] | None = None,
        read: Callable[..., dict[str, Any]] | None = None,
        flush: Callable[[float], Any] | None = None,
    ) -> None:
        super().__init__(level=logging.WARNING)
        self.service = service
        self._emit = emit
        self._flush = flush
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str | None, str | None], _Hour] = {}
        self._sending = threading.local()
        self._process = str(uuid.uuid4())
        self._since = (wall or time.time)()
        self._receipts: set[str] = set()
        self._incomplete = False
        self._reporting = False
        if read is not None:
            self._resume(read)

    def _resume(self, read: Callable[..., dict[str, Any]]) -> None:
        """Starts each problem's hour from when this service last sent it, read back from the event log in one
        read. The hour lived in memory, so every restart sent each problem again at its next record. A log that
        does not answer starts every hour afresh, as a new service's."""
        try:
            wall, now = (self._wall or time.time)(), self._clock()
            page = read(
                0,
                RESUME_READ,
                before_position=2**62,
                event_type=EVENT,
                source=problem.source_id(self.service),
                since=_iso(wall - HOLD_SECONDS),
            )
            for event in page.get("events") or []:
                payload = event.get("payload") or {}
                name = payload.get("signature")
                if payload.get("service") != self.service or not isinstance(name, str):
                    continue
                # A delayed shutdown delivery must not start a new hour.
                times = _observed(event)
                if times is None:
                    continue
                sent = times[1].timestamp()
                if wall - sent >= HOLD_SECONDS:
                    continue
                # The send on this process's clock, which started again with the process.
                at = now - max(0.0, wall - sent)
                key = _batch_key(name, payload)
                found = self._seen.get(key)
                if found is None or found.sent < at:
                    self._seen[key] = _Hour(at)
        except Exception as err:  # noqa: BLE001 - a log that cannot be read leaves every hour to start afresh
            log.info("the problems this service sent in the last hour could not be read back: %s", err)

    def emit(self, record: logging.LogRecord) -> None:
        # Sending an event may itself log: never report from inside a report.
        if getattr(self._sending, "now", False):
            return
        try:
            if not reportable(record):
                return
            name = signature(record)
            message = record.getMessage()
            named = frozenset(NAMED.findall(message))
            # Threads can reach the handler out of creation order. Tests can supply a wall clock for both
            # record creation and the restart read.
            at = self._wall() if self._wall else record.created
            about = self._about(record, name, message)
            failure = getattr(record, "health_failure", None)
            operation = problem.current.get()
            if failure:
                about["failure"] = failure
            if (
                operation
                and self.service == "console"
                and record.levelno >= logging.ERROR
                and about.get("mark") in (None, DEFECT)
            ):
                operation.edge_errors.add(name)
            # Task status links to the individual final failure, not a batch.
            if failure:
                self._send(
                    _Hour(self._clock(), held=1, first=at, last=at, last_named=named, about=about), drained=False
                )
                return
            key = _batch_key(name, about)
            with self._lock:
                now = self._clock()
                hour = self._seen.get(key)
                # The edge has no timer. Flush request errors on the next matching request, but
                # keep slow-read summaries on their original hourly schedule across restarts.
                hold = REPORT_SECONDS if self.service == "console" and not slow.hourly(record.name) else HOLD_SECONDS
                send = hour is None or now - hour.sent >= hold
                batch = hour or _Hour(now)
                batch.first = min(batch.first, at) if batch.held else at
                if not batch.held or at >= batch.last:
                    batch.earlier_named |= batch.last_named
                    batch.last, batch.last_named, batch.about = at, named, about
                else:
                    batch.earlier_named |= named
                batch.operations.append((at, str(operation.id) if operation else None))
                batch.held += 1
                if not send and batch.held < BATCH_RECORDS:
                    return
                self._seen[key] = _Hour(now if send else batch.sent)
            self._send(batch, drained=not send)
        except Exception:  # noqa: BLE001 - reporting a problem never becomes one
            self._incomplete = True
            return

    def _drain(self) -> None:
        """Queue pending records once, without counting the drain or moving the hourly deadline."""
        held = []
        with self._lock:
            for name, hour in self._seen.items():
                if hour.held:
                    held.append(hour)
                    self._seen[name] = _Hour(hour.sent)
        for hour in held:
            self._send(hour, drained=True)

    async def report(self) -> None:
        """List the batches the planner must see, even when this process has been quiet."""
        self._finish(stopped=False)

    def _finish(self, *, stopped: bool) -> None:
        """Serialize a timer or shutdown with log delivery. Only a running reporter sends a stop."""
        self.acquire()
        try:
            if stopped and not self._reporting:
                self._drain()
                return
            self._reporting = not stopped
            self._interval(stopped=stopped)
        finally:
            self.release()

    def _interval(self, *, stopped: bool) -> None:
        """Finish the interval under the handler lock, so no log record can land between batches and receipts."""
        through = (self._wall or time.time)()
        self._drain()
        self._sending.now = True
        try:
            self._emit(
                problem.INTERVAL,
                {
                    "source_id": problem.source_id(self.service),
                    "process_id": self._process,
                    "since": _iso(min(self._since, through)),
                    "through": _iso(through),
                    "observations": sorted(self._receipts),
                    "incomplete": self._incomplete or through < self._since,
                    "stopped": stopped,
                },
                actor=self.service,
            )
            self._since = through
            self._receipts.clear()
            self._incomplete = False
        finally:
            self._sending.now = False

    def report_settings(self) -> None:
        """Send which settings this service runs on a default for, and send them again whenever that changes."""
        fallback.report(self.service, self._emit)

    def close(self) -> None:
        """Queue held records and give the outbox a bounded wait, even if the timer just emptied the batches."""
        try:
            self._finish(stopped=True)
            # A timer may just have handed the last batch to the outbox.
            flush, self._flush = self._flush, None
            if flush is not None:
                flush(CLOSE_FLUSH_SECONDS)
        except Exception:  # noqa: BLE001 - reporting a problem never becomes one
            pass
        finally:
            super().close()

    def _about(self, record: logging.LogRecord, name: str, message: str) -> dict[str, Any]:
        """What an event says of the record it is sent for, without the count of records it covers. A record logged
        while this reads the record is never reported."""
        self._sending.now = True
        try:
            marked, fixed_at, raised = mark(record), fix_at(record), frames(record)
        finally:
            self._sending.now = False
        return {
            "service": self.service,
            "level": record.levelname,
            "signature": name,
            "template_signature": template_signature(record),
            "message": message[:MESSAGE_CHARS],
            "logger": record.name,
            "path": where(record),
            "line": record.lineno,
            **({"mark": marked} if marked else {}),
            **({"fix_at": fixed_at} if fixed_at else {}),
            **({"frames": raised} if raised else {}),
        }

    def _send(self, batch: _Hour, drained: bool) -> None:
        """Give one batch one ID before the event client queues it, so every retry carries the same ID."""
        assert batch.about is not None
        failure = batch.about.get("failure")
        observation_id = failure["failure_id"] if failure else str(uuid.uuid4())
        if len(self._receipts) < problem.MAX_RECEIPTS:
            self._receipts.add(observation_id)
        else:
            self._incomplete = True
        self._sending.now = True
        try:
            self._emit(
                EVENT,
                {
                    **batch.about,
                    "source_id": problem.source_id(self.service),
                    "observation_id": observation_id,
                    "first_at": _iso(batch.first),
                    "last_at": _iso(batch.last),
                    "count": batch.held,
                    "named": sorted(batch.earlier_named | batch.last_named),
                    "earlier_named": sorted(batch.earlier_named),
                    "last_named": sorted(batch.last_named),
                    **({"held_since": _iso(batch.first)} if drained or batch.held > 1 else {}),
                },
                actor=self.service,
                schema_version=VERSION,
                event_id=observation_id,
                **({"tags": tags} if (tags := batch.tags()) else {}),
            )
        finally:
            self._sending.now = False


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


def _observed(event: dict[str, Any]) -> tuple[datetime, datetime] | None:
    """When the logged records occurred, which can be well before the event reached the log."""
    at = str(event.get("time_utc") or event.get("created_at") or "")
    try:
        return problem.observed(event, datetime.fromisoformat(at).astimezone(UTC))
    except ValueError:
        return None


def install(
    service: str,
    emit: Callable[..., Any],
    read: Callable[..., dict[str, Any]] | None = None,
    flush: Callable[[float], Any] | None = None,
) -> Reporter:
    """Starts sending this service's problems on. emit, read and flush: the event client's (Reporter says what read
    and flush are for). Installing twice replaces the first, which sends what it held, so a service that starts
    its logging again reports each problem once and loses none of its count."""
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, Reporter)]:
        root.removeHandler(handler)
        handler.close()
    reporter = Reporter(service, emit, read=read, flush=flush)
    root.addHandler(reporter)
    return reporter


@asynccontextmanager
async def reporting() -> AsyncIterator[None]:
    """Report until this service finishes shutting down. Uvicorn re-raises SIGTERM after lifespan shutdown,
    so logging.shutdown may never run. The request-driven edge has no timer and its last send is best effort.
    Each other service also sends the settings it runs on a default for here, once as it starts: it has read those it
    checks at startup by now, and the event service takes its reports under its own name."""
    from meta_harness import passes

    root = logging.getLogger()
    reporter = next((h for h in root.handlers if isinstance(h, Reporter)), None)
    if reporter is None:
        yield
        return
    timer = None
    if reporter.service != "console":
        await reporter.report()
        reporter.report_settings()
        timer = passes.every(
            "problem reports",
            REPORT_SECONDS,
            reporter.report,
            everywhere=True,
            why="Only this process knows which log records it holds.",
        )
    try:
        yield
    finally:
        await passes.ended(timer)
        root.removeHandler(reporter)
        # The planner and scheduler already shut down the default executor in passes.resign.
        # Delivery uses the event client's own thread and has a bounded wait.
        reporter.close()


# How far back a problem still needs the sysadmin: one that has not happened for a day is over.
RECENT_SECONDS = 24 * 3600
# How many of the newest problem events are read to work that out.
READ = 300


def recent(events: Any, now: float | None = None) -> list[dict[str, Any]]:
    """Each problem a service reported in the last day, newest first: its service, level and message, how many
    times it happened in all, and when it last did. One entry for a problem, however often it was sent."""
    page = events.read(0, READ, before_position=2**62, event_type=EVENT)["events"]
    cutoff = (now if now is not None else time.time()) - RECENT_SECONDS
    found: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for event in sorted(page, key=lambda e: e["position"]):
        payload = event.get("payload") or {}
        times = _observed(event)
        if times is None or times[1].timestamp() < cutoff:
            continue
        if event.get("schema_version") == VERSION:
            if payload["observation_id"] in seen:
                continue
            seen.add(payload["observation_id"])
        name = str(payload.get("signature") or "")
        if not name:
            continue
        at = times[1].astimezone(UTC).isoformat()
        count = 1 if times[0].timestamp() < cutoff else int(payload.get("count") or 1)
        before = found.get(name)
        if before and before["last_at"] > at:
            before["count"] += count
            continue
        found[name] = {
            "signature": name,
            "service": str(payload.get("service") or "a service"),
            "level": str(payload.get("level") or "ERROR"),
            "message": str(payload.get("message") or ""),
            "count": (before["count"] if before else 0) + count,
            "last_at": at,
        }
    return sorted(found.values(), key=lambda p: p["last_at"], reverse=True)
