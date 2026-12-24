"""A read of the event service for a caller with little time left (events/client.py reading_within)."""

import socket
import time
from collections.abc import Iterator

import httpx
import pytest

from meta_harness import remote
from meta_harness.events.client import EventClient
from meta_harness.work import Work


@pytest.fixture
def silent() -> Iterator[str]:
    """The address of a service that takes each connection and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as listening:
        yield f"http://127.0.0.1:{listening.getsockname()[1]}"


def test_a_read_of_a_service_that_never_answers_ends_in_the_time_it_was_given(silent):
    client = EventClient(silent, source="test")
    began = time.monotonic()

    with client.reading_within(0.6) as read, pytest.raises(remote.Unreachable):
        read(run_id="run-1")

    # The client's own read waits 10 seconds for each of its tries.
    assert time.monotonic() - began < 5


def test_it_asks_what_the_clients_own_read_asks_for_the_same_user(monkeypatch):
    asked: list[httpx.Request] = []

    def service(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"events": [], "latest_position": 0})

    connect = remote.connect_sync
    monkeypatch.setattr(
        remote, "connect_sync", lambda *to, **how: connect(*to, transport=httpx.MockTransport(service), **how)
    )
    client = EventClient("http://events.test", source="test")

    with Work.as_user("ana@example.com").run():
        client.read(5, 50, run_id="run-1")
        with client.reading_within(3) as read:
            assert read(5, 50, run_id="run-1") == {"events": [], "latest_position": 0}

    own, bounded = asked
    assert bounded.url == own.url and "run_id=run-1" in str(own.url)
    assert dict(bounded.headers) == dict(own.headers)
