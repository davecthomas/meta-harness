"""The event service: `append`, `read` and `tail` over HTTP.

    POST /v1/events               append a batch; 422 names a rejected event, which the producer must not retry
    GET  /v1/events               read events after from_position, filtered, paged
    GET  /v1/events/tail          the same filter as a live stream of server-sent events, resumable
                                  from any position with from_position or Last-Event-ID. With shown=true,
                                  only what changed something a page shows, each with the kinds it changed.
                                  With goals=true, each event with the goal it is about
    GET  /health

After an append commits, Postgres NOTIFY wakes every tail handler of every copy of
this service, which fetches the new rows: an open stream with nothing new reads
nothing. A tail handler also re-reads a window behind its cursor, because
concurrent transactions can commit out of position order, and drops repeats by
event_id. While the connection that hears the notifications is down, events are
still stored, so each handler reads again once it is back (CommitSignal). A
stream with nothing to send says so every KEEPALIVE_SECONDS, so its reader knows
that it is open.
"""

import asyncio
import contextlib
import functools
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import psycopg
from fastapi import Depends, FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from meta_harness import access, auth, db, inbound, passes, said, spoken, work
from meta_harness.events import store

log = logging.getLogger(__name__)

# How long a stream is silent at most: its reader counts a longer silence as a lost stream (events/following.py).
KEEPALIVE_SECONDS = 5.0
# How far behind its cursor a tail handler re-reads, in positions.
REREAD_WINDOW = 1000
TAIL_BATCH = 500


class EventIn(BaseModel):
    event_id: uuid.UUID
    event_type: str
    schema_version: int = 1
    time_utc: datetime
    source: str
    actor: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    seq: int | None = None
    trace_id: str | None = None
    config_id: str | None = None
    config_version: str | None = None
    tags: dict[str, Any] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)


class AppendRequest(BaseModel):
    events: list[EventIn]


class CommitSignal:
    """Wakes tail handlers when an append commits, through this copy of the service or any other. One LISTEN connection
    per event service process.

    `heard` counts the commits it heard of, and each time the connection was made, since nobody heard of a commit while
    it was down. A handler takes the count before it reads the log and waits for it to move on, so it also hears of a
    commit that came while it read."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.condition = asyncio.Condition()
        self.task: asyncio.Task | None = None
        self.heard = 0

    async def start(self) -> None:
        self.task = passes.once("event listener", self._listen(), everywhere=True)

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()

    async def wait(self, since: int, timeout: float) -> None:
        """Returns once `heard` is past `since`, or after `timeout` seconds."""
        async with self.condition:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.condition.wait_for(lambda: self.heard != since), timeout)

    async def _tell(self) -> None:
        async with self.condition:
            self.heard += 1
            self.condition.notify_all()

    async def _listen(self) -> None:
        down = False
        while True:
            try:
                conn = await psycopg.AsyncConnection.connect(self.url, autocommit=True)
                async with conn:
                    await conn.execute(f"LISTEN {store.NOTIFY_CHANNEL}")
                    down = False
                    await self._tell()
                    async for _ in conn.notifies():
                        await self._tell()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - connect again: every stream reads the log once it is back
                if not down:
                    log.warning(
                        "the event service lost the connection that hears of new events, and connects again: %s: %s",
                        type(err).__name__,
                        err,
                        extra={"problem": "outside"},
                    )
                down = True
                await asyncio.sleep(1)


def create_app(database_url: str | None = None, service_keys: dict[str, str] | None = None) -> FastAPI:
    """The event service. Every route but /health takes a control-plane service key (MH_SERVICE_KEYS): events
    hold run prompts and operator messages, and an appended event is taken as fact by the audit record and by
    a goal's counted spend, so neither is open to whatever can reach the port."""
    url = database_url or db.database_url()
    keys = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")
    if not keys:
        raise RuntimeError(
            "MH_SERVICE_KEYS is not set: the event service takes no request without a service key. "
            "Set it to label:key pairs, the same value the task service has."
        )

    identified = inbound.identify(keys, unknown="unknown API key: send a control-plane service key")

    async def service(who: inbound.Caller = Depends(identified)) -> str:
        """A control-plane service. The edge is one, and names the console user it reads for: that user is held
        to the events of their own goals from here on (meta_harness/inbound.py)."""
        return who.label

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = db.pool(url)
        with pool.connection() as conn:
            store.sync_registry(conn)
        signal = CommitSignal(url)
        await signal.start()
        app.state.pool = pool
        app.state.signal = signal
        try:
            yield
        finally:
            await signal.stop()
            pool.close()

    # Every route is held to the access table (auth.held_to_table).
    app = FastAPI(title="meta-harness event service", lifespan=lifespan, dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)

    def _filters(run_id, task_id, event_type, source, goal_id=None) -> dict[str, str]:
        given = {"run_id": run_id, "task_id": task_id, "event_type": event_type, "source": source, "goal_id": goal_id}
        return {k: v for k, v in given.items() if v is not None}

    @app.get(
        "/health",
        openapi_extra=spoken.route(
            spoken.Unspoken("Only probes call it, to see that the event service and its database answer.")
        ),
    )
    def health() -> dict[str, str]:
        with app.state.pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.post("/v1/events")
    def append(body: AppendRequest, who: str = Depends(service)) -> dict[str, list[int]]:
        events = [store.NewEvent(**e.model_dump()) for e in body.events]
        with app.state.pool.connection() as conn:
            return {"positions": store.append(conn, events)}

    @app.get("/v1/events")
    def read(
        run_id: str | None = None,
        task_id: str | None = None,
        event_type: str | None = None,
        source: str | None = None,
        goal_id: str | None = None,
        from_position: int = 0,
        before_position: int | None = None,
        limit: int = Query(500, ge=1, le=5000),
        since: datetime | None = None,
        who: str = Depends(service),
    ) -> dict[str, Any]:
        """A comma-separated filter value matches any of its parts. before_position returns the last
        `limit` events before it, for paging back. goal_id: a goal's own events and its tasks'. since: only
        events at or after that time."""
        filters = _filters(run_id, task_id, event_type, source, goal_id)
        if since is not None:
            filters["since"] = since.isoformat()
        with app.state.pool.connection() as conn:
            events = store.read(conn, filters, from_position, limit, before_position)
            latest = conn.execute("SELECT coalesce(max(position), 0) FROM events.event").fetchone()[0]
        next_position = events[-1]["position"] if events else from_position
        return {"events": events, "next_position": next_position, "latest_position": latest}

    @app.get("/v1/events/tail")
    async def tail(
        request: Request,
        run_id: str | None = None,
        task_id: str | None = None,
        event_type: str | None = None,
        source: str | None = None,
        goal_id: str | None = None,
        from_position: int = 0,
        shown: bool = False,
        goals: bool = False,
        who: str = Depends(service),
    ) -> StreamingResponse:
        """goal_id: only a goal's events, or several goals' with commas. from_position below 0 starts at the
        newest event, for a page that wants what happens from now on. shown: only the events that change
        something a page shows, each as its position, type, time, task and goal with `changes`, the kinds it
        changed, and `win`, whether it is a win (store.changed). goals: each event carries `goal_id`, the goal it is
        about, or null when it names none, and the stream says first where it starts, for a service's follower
        (events/following.py)."""
        last_event_id = request.headers.get("last-event-id")
        cursor = int(last_event_id) if last_event_id and last_event_id.isdigit() else from_position
        seen = work.current()
        guard = access.Guard(seen.for_user, seen.role)

        def prepare() -> tuple[access.Standing, int]:
            with app.state.pool.connection() as conn:
                initial = guard.open(conn)
                latest = (
                    int(conn.execute("SELECT coalesce(max(position), 0) FROM events.event").fetchone()[0])
                    if cursor < 0
                    else cursor
                )
                return initial, latest

        initial, resolved_cursor = await run_in_threadpool(prepare)
        if initial is access.Standing.DEPROVISIONED:
            raise inbound.NotAllowed(f"{guard.user} is not on the console's access list.", "Ask an admin to add you.")
        if initial is access.Standing.DEMOTED and guard.current_role is not None:
            # The edge caches roles for a few seconds; serve the current role until it refreshes.
            seen = seen.seen_by(seen.for_user, guard.current_role)
            guard = access.Guard(seen.for_user, seen.role, known_at_open=True)
        filters = _filters(run_id, task_id, event_type, source, goal_id)
        return StreamingResponse(
            # The stream outlives this handler: it is told who it reads for, and does not rely on the request's
            # own context still holding.
            _tail(app, request, filters, resolved_cursor, seen, shown, goals, guard),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    spoken.register(app, "events")

    return app


async def _tail(
    app: FastAPI,
    request: Request,
    filters: dict[str, str],
    cursor: int,
    seen: work.Work,
    shown: bool = False,
    goals: bool = False,
    guard: access.Guard | None = None,
):
    """Server-sent events: each event once, in position order, then new ones as they commit. seen: the request's
    work, which says whose events the stream reads: those of the goals a console user's role lets them read (and for
    a sysadmin who only reads, every goal's), or every event for a service's own. shown: what changed, in place of
    the events themselves. goals: each event with its goal, after the position the stream starts from, as an `id`
    with no event. A reader that loses the stream before its first event goes on from there. The log is read as the
    stream opens and then only when an append commits (CommitSignal)."""
    rows = store.changed if shown else functools.partial(store.read, goals=goals)

    def is_revoked(conn: Any) -> bool:
        return guard is not None and guard.revoked(conn) is not None

    def step(window_start: int, current_cursor: int) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]], bool]:
        with seen.run(), app.state.pool.connection() as conn:
            if is_revoked(conn):
                return True, [], [], False
            late = rows(conn, filters, window_start, REREAD_WINDOW) if current_cursor > window_start else []
            new = rows(conn, filters, current_cursor, TAIL_BATCH)
            # Re-check after reading so a revocation that committed concurrently drops every row in this step.
            if (late or new) and is_revoked(conn):
                return True, [], [], False
            return False, late, new, len(new) == TAIL_BATCH

    sent: dict[str, int] = {}
    floor = cursor
    yield ": tail open\n\n"
    if goals and not shown:
        yield f"id: {cursor}\n\n"
    last_sent = time.monotonic()
    signal: CommitSignal = app.state.signal
    # The signal's count as the last read began, and -1, which no count is, while there is more to read.
    read_at = -1
    while not await request.is_disconnected():
        if read_at != signal.heard:
            read_at = signal.heard
            # Rows that committed after rows with higher positions: inside the window, never sent.
            window_start = max(floor, cursor - REREAD_WINDOW)
            revoked, late, new, full_batch = await run_in_threadpool(step, window_start, cursor)
            if revoked:
                return
            late = [r for r in late if r["position"] <= cursor and r["event_id"] not in sent]
            for row in late + new:
                if row["event_id"] in sent:
                    continue
                sent[row["event_id"]] = row["position"]
                cursor = max(cursor, row["position"])
                yield f"id: {row['position']}\nevent: event\ndata: {json.dumps(row)}\n\n"
                last_sent = time.monotonic()
            # Forget event ids that have fallen out of the re-read window.
            if len(sent) > 2 * REREAD_WINDOW:
                horizon = cursor - REREAD_WINDOW
                sent = {k: v for k, v in sent.items() if v > horizon}
            if full_batch:
                read_at = -1
                continue
        if time.monotonic() - last_sent >= KEEPALIVE_SECONDS:
            yield ": keepalive\n\n"
            last_sent = time.monotonic()
        await signal.wait(read_at, last_sent + KEEPALIVE_SECONDS - time.monotonic())
