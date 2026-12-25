"""The two calls a worker can make, through the real retry transport over a fake service."""

import json

import httpx
import pytest

from meta_harness import clients, remote
from meta_harness.chatroom.client import Offer


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/offer"):
            return httpx.Response(200, json={"start_event_id": "start", "generation": 3})
        if len(seen) == 2:
            raise httpx.ReadTimeout("lost receipt", request=request)
        return httpx.Response(200, json={})

    monkeypatch.setenv("MH_SERVICE_KEY", "service")
    monkeypatch.setenv("MH_CHATROOM_URL", "http://room.test/")
    monkeypatch.setattr(remote, "_Upgrades", lambda proxy: httpx.MockTransport(answer))
    return seen


async def test_only_the_offer_and_note_go_to_chatroom_and_a_lost_receipt_repeats_the_same_note(
    requests: list[httpx.Request],
) -> None:
    offer = await clients.chatroom().offer("task", "run", "owner/repo")
    assert offer == Offer("task", "run", "start", 3)
    await clients.chatroom().note(offer, "One order printed twice.")

    assert [str(r.url) for r in requests] == [
        "http://room.test/v1/chatroom/offer",
        "http://room.test/v1/chatroom/notes",
        "http://room.test/v1/chatroom/notes",
    ]
    assert all(r.method == "POST" and r.headers["authorization"] == "Bearer service" for r in requests)
    assert json.loads(requests[0].content) == {"task_id": "task", "run_id": "run", "repo": "owner/repo"}
    assert requests[1].content == requests[2].content
    assert json.loads(requests[1].content) == {
        "task_id": "task",
        "run_id": "run",
        "start_event_id": "start",
        "generation": 3,
        "text": "One order printed twice.",
    }


@pytest.mark.parametrize(
    "answer",
    [
        {},
        [],
        {"start_event_id": "start"},
        {"start_event_id": "", "generation": 1},
        {"start_event_id": "x" * 301, "generation": 1},
        {"start_event_id": 4, "generation": 1},
        {"start_event_id": "start", "generation": True},
        {"start_event_id": "start", "generation": -1},
        {"start_event_id": "start", "generation": 2**63},
        {"start_event_id": "start", "generation": 1, "text": "unexpected"},
    ],
)
async def test_an_absent_or_malformed_offer_grants_nothing(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    monkeypatch.setenv("MH_SERVICE_KEY", "service")
    monkeypatch.setattr(
        remote, "_Upgrades", lambda proxy: httpx.MockTransport(lambda r: httpx.Response(200, json=answer))
    )
    assert await clients.chatroom().offer("task", "run", "owner/repo") is None
