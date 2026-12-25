# Created by Muxxy in run t-b7fe339b1c44:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The event service answers GET /v1/spoken with its own spoken entries."""

from fastapi.testclient import TestClient

from meta_harness.events.service import create_app

from .test_event_service import KEYS


def test_spoken_answers_a_hash_and_no_entries() -> None:
    with TestClient(create_app(service_keys=KEYS)) as client:
        answer = client.get("/v1/spoken")
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"hash", "entries"} and body["entries"] == []
