"""The scheduler as it is served, with its passes woken by what it records: a test's events go to the passes at once, in
the place of the event service and its stream (events/following.py)."""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import pytest

from meta_harness import passes
from meta_harness.events import following
from meta_harness.scheduler.admission import Admission
from meta_harness.scheduler.service import create_app

from .test_admission import Events

# The scheduler's two passes.
ADMISSION, LOOK = "admission", "server look"


class Heard(Events):
    """The events a test's scheduler records, each heard by its passes as it is recorded."""

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> None:
        super().emit(event_type, payload, **fields)
        hear(event_type, payload, **fields)


def hear(event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> None:
    """Hands the scheduler's passes an event another service recorded."""
    passes.hear({"event_id": uuid.uuid4().hex, "event_type": event_type, "payload": payload or {}, **fields})


class Waiting:
    """What each pass waits for once it has no more to do: the seconds to a time in its records, None for an event
    alone."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._waits: dict[str, float | None] = {}
        self._changed = asyncio.Event()
        stirred = passes._Wakes.stirred

        async def waits(wakes: passes._Wakes, seconds: float | None) -> None:
            self._waits[wakes.name] = seconds
            self._changed.set()
            try:
                await stirred(wakes, seconds)
            finally:
                self._waits.pop(wakes.name, None)

        monkeypatch.setattr(passes._Wakes, "stirred", waits)

    async def on(self, name: str) -> float | None:
        """Waits until the pass waits, and says for how long."""
        while name not in self._waits:
            self._changed.clear()
            await asyncio.wait_for(self._changed.wait(), 10)
        return self._waits[name]


def follows(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Has a service follow no event service, and hear only what the test hands it (hear). Returns the services that
    started to follow."""
    services: list[str] = []

    async def turn() -> None:
        return None

    def start(service: str, *_: Any) -> list[asyncio.Task[Any]]:
        services.append(service)
        return [passes.every(passes.FOLLOWING, 3600, turn, everywhere=True, why="A test's own.")]

    monkeypatch.setattr(following, "start", start)
    return services


@contextlib.asynccontextmanager
async def serving(admission: Admission, monkeypatch: pytest.MonkeyPatch, **said: Any) -> AsyncGenerator[Waiting]:
    """Serves the scheduler while the block runs, and gives what its passes wait for."""
    follows(monkeypatch)
    waiting = Waiting(monkeypatch)
    app = create_app(admission, operator_keys={}, service_keys={"svc": "service"}, follow=True, **said)
    async with app.router.lifespan_context(app):
        yield waiting
