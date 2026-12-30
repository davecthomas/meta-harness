"""An event the client lost is told once it sends again (events/client.py): until then, nothing it says arrives."""

import json
import logging
from collections.abc import Iterator

import httpx
import pytest

from meta_harness import problems, remote
from meta_harness.events.client import EventClient

LOST = "meta_harness.events.lost"


class Service:
    """The event service's answer to each batch: refused whole (`status`), or with one bad event in it (`bad`)."""

    def __init__(self) -> None:
        self.status = 200
        self.bad: set[str] = set()
        self.stored: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        batch = [event["event_type"] for event in json.loads(request.content)["events"]]
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "no"})
        if self.bad & set(batch):
            return httpx.Response(422, json={"detail": "bad"})
        self.stored += batch
        return httpx.Response(200, json={"positions": [1] * len(batch)})


@pytest.fixture
def service() -> Service:
    return Service()


@pytest.fixture
def client(service) -> Iterator[EventClient]:
    made = EventClient("http://events.test", source="test")
    made.http = remote.connect_sync("events", "http://events.test", transport=httpx.MockTransport(service))
    yield made
    made.close()


def _told(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOST]


def test_events_refused_are_told_in_one_error_after_the_next_batch_that_is_sent(client, service, caplog):
    with caplog.at_level(logging.ERROR):
        service.status = 401
        for event_type in ("issue_closed", "goal_met", "issue_closed"):
            client.emit(event_type, {})
            assert client.flush(5)
        assert client.rejected == 3 and not _told(caplog), "a client that cannot send cannot say so"
        service.status = 200
        for _ in range(2):
            client.emit("goal_titled", {})
            assert client.flush(5)
    [line] = _told(caplog)
    said = line.getMessage()
    assert "were lost: 3, from " in said and "(goal_met, issue_closed)" in said
    assert problems.mark(line) == "outside"
    assert problems.reportable(line), "System health lists it"
    assert not any(problems.reportable(r) for r in caplog.records if r.name == "meta_harness.events.client")


def test_events_dropped_by_a_full_outbox_are_told_and_the_count_starts_again(client, service, caplog, monkeypatch):
    import queue

    def full(event: dict) -> None:
        raise queue.Full

    with caplog.at_level(logging.ERROR):
        for lost in (2, 1):
            with monkeypatch.context() as outbox:
                outbox.setattr(client._outbox, "put_nowait", full)
                for _ in range(lost):
                    client.emit("issue_closed", {})
            client.emit("goal_titled", {})
            assert client.flush(5)
    assert client.dropped == 3
    assert [r.getMessage().split(",")[0] for r in _told(caplog)] == [
        "events this service recorded were lost: 2",
        "events this service recorded were lost: 1",
    ]


def test_a_batch_with_bad_events_in_it_sends_the_rest_and_tells_the_bad_ones_together(client, service, caplog):
    service.bad = {"goal_met"}
    batch = [{"event_type": event_type} for event_type in ("goal_met", "issue_closed", "goal_met", "goal_titled")]
    with caplog.at_level(logging.ERROR):
        client._send(batch)
        client._tell_lost()
    assert service.stored == ["issue_closed", "goal_titled"]
    [line] = _told(caplog)
    assert "were lost: 2, from " in line.getMessage() and "(goal_met)" in line.getMessage()


def test_a_batch_cut_short_part_way_goes_on_from_there(client, service, caplog):
    """The event service went away between two events of a batch it was sent one by one: the one it refused is lost
    once, not once for each try."""
    service.bad = {"goal_met"}
    batch = [{"event_type": event_type} for event_type in ("goal_met", "a", "b")]
    post, tries = client.http.post, []

    def cut(path: str, **kwargs: object) -> object:
        sent = [event["event_type"] for event in kwargs["json"]["events"]]  # type: ignore[index]
        tries.append(sent)
        if sent == ["a"] and tries.count(["a"]) == 1:
            raise remote.Unreachable("events", "POST /v1/events")
        return post(path, **kwargs)

    client.http.post = cut  # type: ignore[method-assign]
    with pytest.raises(remote.Unreachable):
        client._send(batch)
    client._send(batch)
    assert service.stored == ["a", "b"] and client.rejected == 1
