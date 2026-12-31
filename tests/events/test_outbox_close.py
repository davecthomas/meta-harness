"""Closing an event client stops its outbox's sender before it returns.

A test's event client sent through a test app from its sender thread. The test never closed the client, so a
send was still running when the app shut down, and the app's exit waited on it until the test timed out. Once
`close` returns, the client sends nothing more. Whatever it sends through can then shut down.
"""

import threading
import time
from collections.abc import Callable

import httpx
import pytest

from meta_harness import remote
from meta_harness.events.client import EventClient


def _client(answer: Callable[[httpx.Request], httpx.Response]) -> EventClient:
    """An event client whose sends this function answers."""
    made = EventClient("http://events.test", source="test")
    made.http = remote.connect_sync("events", "http://events.test", transport=httpx.MockTransport(answer))
    return made


def test_close_sends_what_the_outbox_holds_and_returns_once_its_sender_has_stopped():
    sent: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(1)
        return httpx.Response(200, json={"positions": [len(sent)]})

    made = _client(answer)
    made.emit("debug_ping", {"n": 1})

    made.close()

    assert sent == [1]
    assert not made._sender.is_alive(), "close returned while the sender still ran"


def test_a_previous_empty_read_cannot_finish_a_flush_while_the_next_post_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    empty, queued = threading.Event(), threading.Event()
    posting, finish = threading.Event(), threading.Event()

    def empty_read() -> list[dict]:
        empty.set()
        assert queued.wait(5)
        return []

    def answer(request: httpx.Request) -> httpx.Response:
        posting.set()
        assert finish.wait(5)
        return httpx.Response(200, json={"positions": [1]})

    made = _client(answer)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(made, "_next_batch", empty_read)
            made._start_sender()
            assert empty.wait(5)
            made.emit("debug_ping", {"n": 1})
        queued.set()
        assert posting.wait(5)
        assert not made.flush(timeout=0)
        finish.set()
        assert made.flush(timeout=5)
    finally:
        queued.set()
        finish.set()
        made.close()


def test_close_wakes_a_sender_that_waits_to_try_again():
    """The event service is down: the sender waits before it tries again, and close does not wait that out."""
    tried = threading.Event()

    def answer(request: httpx.Request) -> httpx.Response:
        tried.set()
        return httpx.Response(503, json={"detail": "down"})

    made = _client(answer)
    made.emit("debug_ping", {"n": 1})
    assert tried.wait(5)
    time.sleep(0.05)  # the sender has logged the failure and waits out its first backoff, half a second

    made.close(timeout=0.05)

    assert not made._sender.is_alive(), "close returned while the sender still waited to try again"
