"""A service tells systemd that its event loop still turns, and systemd restarts one that stopped saying so
(watchdog.py). Which units set the limit is checked in tests/test_deploy.py."""

import asyncio
import socket
import sys
import tempfile
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI

from meta_harness import cli, passes, problems, watchdog
from meta_harness.run_service import worker

ALIVE = b"WATCHDOG=1"


@pytest.fixture(autouse=True)
def dumps(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """What turns on Python's own report of a fatal signal, which pytest already uses for itself."""
    enable = Mock()
    monkeypatch.setattr(watchdog.faulthandler, "enable", enable)
    monkeypatch.setattr(passes, "_statuses", {})
    return enable


@pytest.fixture
def systemd(monkeypatch: pytest.MonkeyPatch) -> Iterator[socket.socket]:
    """A socket in the place of systemd's. Its folder is short, since macOS limits a socket's path to about 100
    characters, which pytest's own folders can pass."""
    with tempfile.TemporaryDirectory(dir="/tmp") as folder, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(f"{folder}/notify")
        sock.setblocking(False)
        monkeypatch.setenv("NOTIFY_SOCKET", f"{folder}/notify")
        yield sock


async def _told(systemd: socket.socket) -> bytes:
    """The next message systemd gets. It is waited for on the event loop, so the service runs meanwhile."""
    async with asyncio.timeout(10):
        return await asyncio.get_running_loop().sock_recv(systemd, 64)


async def test_each_turn_tells_systemd_that_the_event_loop_turns(
    systemd: socket.socket, dumps: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchdog, "TELL_SECONDS", 0)
    telling = watchdog.start()
    assert [await _told(systemd), await _told(systemd)] == [ALIVE, ALIVE]
    await passes.ended(telling)
    dumps.assert_called_once_with()


async def test_a_full_thread_pool_does_not_stop_the_message(systemd: socket.socket) -> None:
    loop, free = asyncio.get_running_loop(), threading.Event()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    stuck = loop.run_in_executor(None, free.wait)
    telling = watchdog.start()
    try:
        assert await _told(systemd) == ALIVE
    finally:
        free.set()
        await stuck
        await passes.ended(telling)


async def test_a_copy_that_does_not_lead_still_tells_systemd(
    systemd: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every copy of a service has an event loop of its own. A pass that waited for the lead would send nothing from
    the copy that does not lead, as when the database is down, and systemd would end that copy every five minutes."""
    monkeypatch.setattr(passes, "_lead", passes._Lead("a test", None))
    telling = watchdog.start()
    try:
        assert await _told(systemd) == ALIVE
    finally:
        await passes.ended(telling)


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux has abstract sockets")
async def test_a_socket_name_that_starts_with_an_at_sign_is_an_abstract_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    name = f"mh-watchdog-{uuid.uuid4().hex}"
    monkeypatch.setenv("NOTIFY_SOCKET", f"@{name}")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(f"\0{name}")
        sock.setblocking(False)
        await watchdog.tell()
        assert sock.recv(64) == ALIVE


async def test_with_no_socket_no_pass_starts(dumps: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    telling = watchdog.start()
    assert telling is None and not passes.statuses()
    dumps.assert_not_called()
    passes.stop(telling)


async def test_a_served_app_tells_systemd_before_anything_in_its_startup_can_wait(
    systemd: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[bytes] = []

    @asynccontextmanager
    async def reporting() -> AsyncIterator[None]:
        """The first part of a startup that can wait, before the app's own."""
        told.append(await _told(systemd))
        yield

    @asynccontextmanager
    async def startup(app: FastAPI) -> AsyncIterator[None]:
        assert told == [ALIVE]
        yield

    monkeypatch.setattr(problems, "reporting", reporting)
    app = FastAPI(lifespan=startup)
    cli._served(app)
    async with app.router.lifespan_context(app):
        [telling] = passes.running("systemd watchdog")
        assert not telling.cancelling(), "it goes on while the app serves"
    assert telling.cancelling(), "it stops with the app"


async def test_the_worker_tells_systemd_before_it_connects_to_anything(
    systemd: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Connects(Exception):
        """The worker reached Temporal."""

    async def connect(*args: Any, **fields: Any) -> None:
        assert await _told(systemd) == ALIVE
        raise Connects

    monkeypatch.setattr(worker, "_configure_logging", lambda: None)
    monkeypatch.setattr(worker.routing, "validate", lambda: [])
    monkeypatch.setattr(worker.events, "emit", lambda *args: None)
    monkeypatch.setattr(worker.fallback, "install_resend", lambda send: None)
    monkeypatch.setattr(worker.Client, "connect", connect)
    with pytest.raises(Connects):
        await worker.main()
    [telling] = passes.running("systemd watchdog")
    assert telling.cancelling(), "it stops with the worker"
