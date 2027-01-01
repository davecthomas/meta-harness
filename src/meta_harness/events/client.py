"""The event service client library, used by every producer and consumer.

Producers call `emit`, which queues the event in an in-process outbox and
returns at once. A background thread sends the outbox in batches and retries
while the event service is down, so an event service outage never blocks a run.
A rejected event (422) is a producer bug: the outbox logs it and drops it,
never retrying. The outbox lives in memory, so events still queued when a
process dies are lost; `close` flushes it first and waits for the sender to stop.
A client that dropped or was refused events says so in one error once it sends
again, under a logger System health hears (`LOST`).

Consumers call `read` for history and `tail` for a live stream that reconnects
from its last position after any disconnect. A service hears what happens as it
happens through its follower (events/following.py), which reads `live`.
"""

import contextlib
import json
import logging
import math
import queue
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Collection, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from meta_harness import display, kept, owners, passes, remote, retrying, spoken_calls
from meta_harness.work import Work, from_app
from meta_harness import environment

log = logging.getLogger("meta_harness.events.client")
# Says what a client lost, once it sends again. System health leaves out the client's own lines, since a client that
# cannot send cannot report that it cannot (problems.SKIPPED), and hears this one.
lost_log = logging.getLogger("meta_harness.events.lost")

DEFAULT_URL = "http://127.0.0.1:8301"
BATCH_SIZE = 100
BATCH_WAIT_SECONDS = 0.2
OUTBOX_LIMIT = 10_000
MAX_BACKOFF_SECONDS = 30.0


def events_url() -> str:
    return environment.MH_EVENTS_URL() or DEFAULT_URL


# Fixed, so the same parts give the same event id in every process.
STABLE_ID_NAMESPACE = uuid.UUID("5b1f3a52-7d0c-4c3e-9a3b-6f1e2d4c8a90")


def stable_event_id(*parts: object, since: object = None) -> str:
    """An event id made from what the event records, so recording the same fact twice appends one event.

    since: for a fact that can happen again, what tells this time from the last one: the position of the last
    event that reset it, or when the state it records began. A retry of the same occurrence has the same since and
    stays one event. A new occurrence gets a new id, so the event service keeps it: without one, a narrative
    written again for facts it had before lost its event and its cost. Empty: the id the fact always had."""
    found = (*parts, since) if since else parts
    return str(uuid.uuid5(STABLE_ID_NAMESPACE, "/".join(str(p) for p in found)))


def new_event(event_type: str, source: str, payload: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    """An event ready to append: a fresh event_id and the current time, plus any envelope fields. What a person did
    through a connected app carries the app's name as its `app` tag, so the history tells the two apart."""
    if app := from_app(fields.get("actor")):
        fields["tags"] = {**(fields.get("tags") or {}), "app": app}
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "schema_version": fields.pop("schema_version", 1),
        "time_utc": datetime.now(UTC).isoformat(),
        "source": source,
        "payload": payload or {},
        **fields,
    }


SERVICE_KEY_SETTING = "MH_SERVICE_KEY"
# The keys the services accept. Set, they refuse a call that carries none.
SERVICE_KEYS_SETTING = "MH_SERVICE_KEYS"
# Answers that say try again: a timeout, and too many requests.
RETRIED_STATUSES = (408, 429)


def may_pass(refused: remote.Refused) -> bool:
    """Whether the service's refusal is one that sending again may get past: a failure of its own, or RETRIED_STATUSES."""
    return refused.status >= 500 or refused.status in RETRIED_STATUSES


def check_service_key() -> None:
    """Raises RuntimeError when the services take keys and this one has none to send. A service that records
    events calls it at startup: without the key every event is refused, and that is a bad setting to stop on,
    by name. A local stack that sets no service keys at all takes calls without one, and is left alone."""
    if (
        environment.by_name(SERVICE_KEYS_SETTING, "").strip()
        and not environment.by_name(SERVICE_KEY_SETTING, "").strip()
    ):
        raise RuntimeError(
            f"{SERVICE_KEY_SETTING} is not set while {SERVICE_KEYS_SETTING} is, so the event service would refuse "
            f"every event this service records. Set {SERVICE_KEY_SETTING} to one of the keys in "
            f"{SERVICE_KEYS_SETTING} and start the service again"
        )


class Events(Protocol):
    """What a service needs of the event service: record an event, and read events back. `EventClient` is one,
    and a test passes its own. The one such interface: no module declares another."""

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str: ...

    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict[str, Any]: ...


def newest_from_each(
    events: Events, event_type: str, most: int, sender: Callable[[dict[str, Any]], str | None]
) -> dict[str, list[dict[str, Any]]]:
    """The newest events of a type by who sent them, each sender's newest first. It is for an event whose newest stands
    until its sender sends another, such as a service's settings (`settings_checked`).

    most: how many of the type's newest events are read, from every sender together. A sender with none among them is
    left out. sender: who sent an event, or None to leave it out. A caller with rules of its own, such as whose clock
    dates an event, goes down a sender's list to the first that meets them."""
    page = events.read(0, most, before_position=2**62, event_type=event_type)["events"]
    found: dict[str, list[dict[str, Any]]] = {}
    for event in sorted(page, key=lambda event: int(event["position"])):
        if (who := sender(event)) is not None:
            found.setdefault(who, []).append(event)
    return {who: sent[::-1] for who, sent in found.items()}


@dataclass
class _Lost:
    """The events a client lost since it last said so: how many, of which types, and when it lost the first and the
    last of them."""

    count: int = 0
    types: set[str] = field(default_factory=set)
    first: datetime = datetime.max.replace(tzinfo=UTC)
    last: datetime = datetime.min.replace(tzinfo=UTC)
    # Whether the client has sent an event since the last of them.
    sends_again: bool = False


class EventClient:
    def __init__(self, base_url: str | None = None, source: str = "unknown", timeout: float = 10.0) -> None:
        self.base_url = (base_url or events_url()).rstrip("/")
        self.source = source
        # The event service takes a control-plane service key on every call.
        self.auth = {"Authorization": f"Bearer {key}"} if (key := environment.MH_SERVICE_KEY()) else {}
        # An event carries its own id, so one sent twice is stored once.
        self.http = remote.connect_sync("events", self.base_url, self.auth, repeat=retrying.always, timeout=timeout)
        self._outbox: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=OUTBOX_LIMIT)
        self._sender: threading.Thread | None = None
        self._stop = threading.Event()
        self._drained = threading.Condition()
        self._pending = 0
        self.dropped = 0
        self.rejected = 0
        self._lost = _Lost()
        # The thread that records an event may lose it, and so may the sender's.
        self._lost_lock = threading.Lock()

    # Producers

    def spoken(self) -> dict[str, Any]:
        """The service's spoken entries: `{hash, entries}`."""
        return spoken_calls.spoken(self.http)

    def call(self, work: Work, method: str, path: str, query: dict[str, Any] | None = None, body: Any = None) -> Any:
        """A route's answer, called as the person `work` is for (spoken_calls.call).

        Raises:
            spoken_calls.NamesNobody: The work names no person.
            remote.Unreachable, remote.Refused: As the service answers.
        """
        return spoken_calls.call(self.http, work, method, path, query, body)

    def append(self, events: list[dict[str, Any]]) -> list[int]:
        """Append now and return the positions. Raises on any failure; most producers use `emit`."""
        return self.http.post("/v1/events", json={"events": events})["positions"]

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        """Queue one event for sending and return its event_id. Never blocks and never raises. What this process
        keeps for the kinds of change the event names is dropped at once (kept.recorded), and a pass whose turn
        records it knows it when it comes back (passes.recorded)."""
        event = new_event(event_type, fields.pop("source", self.source), payload, **fields)
        kept.recorded(event_type)
        passes.recorded(event)
        try:
            with self._drained:
                self._start_sender()
                self._outbox.put_nowait(event)
                self._pending += 1
        except queue.Full:
            self.dropped += 1
            self._lose([event])
            log.error(
                "event outbox full (%d events); dropped %s", OUTBOX_LIMIT, event_type, extra={"problem": "outside"}
            )
        return event["event_id"]

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait for queued events and in-flight sends, including retries, to finish."""
        with self._drained:
            return self._drained.wait_for(lambda: self._pending == 0, timeout)

    def close(self, timeout: float = 10.0) -> None:
        """Sends what the outbox holds, then stops the sender and waits for it to end. Once this returns, the
        client sends nothing more, so whatever it sends through can shut down without a send still running."""
        self.flush(timeout)
        self._stop.set()
        if self._sender is not None:
            self._sender.join(timeout)
        self.http.close()

    def _start_sender(self) -> None:
        if self._sender is None:
            self._sender = threading.Thread(target=self._send_loop, name="event-outbox", daemon=True)
            self._sender.start()

    def _send_loop(self) -> None:
        backoff = 0.5
        while not self._stop.is_set():
            batch = self._next_batch()
            if not batch:
                continue
            # A partial rejection consumes the batch in place, including across retries.
            queued = len(batch)
            while not self._stop.is_set():
                try:
                    self._send(batch)
                    self._tell_lost()
                    with self._drained:
                        self._pending -= queued
                        if not self._pending:
                            self._drained.notify_all()
                    backoff = 0.5
                    break
                except (remote.Unreachable, remote.Refused) as err:
                    log.warning(
                        "event service unreachable (%s); retrying %d events in %.1fs",
                        err,
                        len(batch),
                        backoff,
                        extra={"problem": "outside"},
                    )
                    # A close ends this wait at once.
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)

    def _next_batch(self) -> list[dict[str, Any]]:
        try:
            batch = [self._outbox.get(timeout=BATCH_WAIT_SECONDS)]
        except queue.Empty:
            return []
        while len(batch) < BATCH_SIZE:
            try:
                batch.append(self._outbox.get_nowait())
            except queue.Empty:
                break
        return batch

    def _send(self, batch: list[dict[str, Any]]) -> None:
        """Sends a batch. Raises the service's error when sending again may work: no answer, a failure of its
        own, a timeout or too many requests. A refusal that sending again cannot change is logged and dropped."""
        try:
            self.http.post("/v1/events", json={"events": batch})
            with self._lost_lock:
                self._lost.sends_again = True
        except remote.Refused as refused:
            if may_pass(refused):
                raise
            if refused.status == 422:
                if len(batch) == 1:
                    self.rejected += 1
                    self._lose(batch)
                    log.error(
                        "event service rejected %s: %s",
                        batch[0]["event_type"],
                        refused.detail,
                        extra={"problem": "defect"},
                    )
                    return
                # The service refuses the whole batch for one bad event; send each, so only that one drops. Each is
                # done once it is sent or dropped: a batch tried again goes on from there.
                while batch:
                    self._send(batch[:1])
                    del batch[0]
                return
            # A refusal that sending again cannot change. Retried, this batch would hold every later event back
            # until the outbox filled and dropped them, with a log that says the service is unreachable.
            self.rejected += len(batch)
            self._lose(batch)
            unsigned = refused.status in (401, 403)
            remedy = (
                f"set {SERVICE_KEY_SETTING} in this service's environment to a key the event service accepts, then restart it"
                if unsigned
                else "read the event service's log for why it refuses them"
            )
            kinds = ", ".join(sorted({event["event_type"] for event in batch}))
            if unsigned:
                # A service key the event service does not accept: the sysadmin's to set.
                log.error(
                    "event service refused %d events with %d and they are dropped (%s): %s. To fix: %s",
                    len(batch), refused.status, kinds, refused.detail[:300], remedy, extra={"problem": "setup", "fix_at": f"environment:{SERVICE_KEY_SETTING}"},
                )  # fmt: skip
            else:
                # Any other refusal is a request Muxxy built that its own event service will not take.
                log.error(
                    "event service refused %d events it will not take, with %d, and they are dropped (%s): %s. "
                    "To fix: %s",
                    len(batch), refused.status, kinds, refused.detail[:300], remedy, extra={"problem": "defect"},
                )  # fmt: skip

    def _lose(self, events: list[dict[str, Any]]) -> None:
        """Counts events that will never be sent, for `_tell_lost`."""
        now = datetime.now(UTC)
        with self._lost_lock:
            lost = self._lost
            lost.count += len(events)
            lost.types |= {event["event_type"] for event in events}
            lost.first, lost.last = min(lost.first, now), max(lost.last, now)
            lost.sends_again = False

    def _tell_lost(self) -> None:
        """Says once what this client lost, now that it sends again, and starts counting again."""
        with self._lost_lock:
            lost = self._lost
            if not (lost.count and lost.sends_again):
                return
            self._lost = _Lost()
        lost_log.error(
            "events this service recorded were lost: %d, from %s to %s (%s). A page or a total may lack them. To fix: "
            "read this service's log, where the event client says why it lost each",
            lost.count,
            display.date_time(lost.first, zone_name=True),
            display.date_time(lost.last, zone_name=True),
            ", ".join(sorted(lost.types)),
            extra={"problem": "outside"},
        )

    # Consumers

    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict[str, Any]:
        """Events after from_position, or with before_position the last `limit` before it. A filter value
        may list several values separated by commas."""
        params: dict[str, Any] = {**filters, "from_position": from_position, "limit": limit}
        if before_position is not None:
            params["before_position"] = before_position
        # The console user this read is made for goes with it (owners.for_headers).
        return self.http.get("/v1/events", params=params, headers=owners.for_headers() or None)

    def tail(self, from_position: int = 0, reconnect: bool = True, **filters: str) -> Iterator[dict[str, Any]]:
        """Every event matching the filters after from_position, then new ones as they commit.

        Reconnects after a disconnect or an event service restart, from the last position it yielded.
        """
        position = from_position
        backoff = 0.5
        while True:
            try:
                headers = {**owners.for_headers(), **({"Last-Event-ID": str(position)} if position else {})}
                params = {**filters, "from_position": position}
                for line in self.http.lines("/v1/events/tail", quiet=math.inf, params=params, headers=headers):
                    backoff = 0.5
                    if line.startswith("data: "):
                        event = json.loads(line[len("data: ") :])
                        position = max(position, event["position"])
                        yield event
            except (remote.Unreachable, remote.Refused) as err:
                if not reconnect:
                    raise
                log.warning(
                    "tail disconnected (%s); reconnecting from position %d", err, position, extra={"problem": "outside"}
                )
            if not reconnect:
                return
            time.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)

    async def live(self, from_position: int, types: Collection[str], quiet: float) -> AsyncGenerator[str, None]:
        """One connection to the live stream, line by line: the events of these types after from_position (from the
        newest, below 0), each with the goal it is about, then new ones as they commit. It is made on the caller's
        event loop and closed with this. quiet: how many seconds may pass with nothing sent, the service's own
        keepalive included, before the connection counts as lost.

        Raises:
            remote.Refused: The event service answered with a failure.
            remote.Unreachable: No answer came, or the stream was lost or ended.
        """
        path = "/v1/events/tail"
        params = {"event_type": ",".join(sorted(types)), "from_position": from_position, "goals": "true"}
        async with remote.connect("events", self.base_url, self.auth) as events:
            async with contextlib.aclosing(events.lines(path, quiet=quiet, params=params)) as lines:
                async for line in lines:
                    yield line
        # The stream has no end of its own: the event service stopped.
        raise remote.Unreachable("events", f"GET {path}")
