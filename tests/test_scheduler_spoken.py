# Created by Muxxy in run t-b7fe339b1c44:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The scheduler answers GET /v1/spoken with its own spoken entries."""

from fastapi.testclient import TestClient

from meta_harness.scheduler.service import create_app


def test_spoken_answers_a_hash_and_no_entries() -> None:
    app = create_app(None, interval=0, operator_keys={"op-key": "op@example.com"}, service_keys={})  # type: ignore[arg-type]
    with TestClient(app) as client:
        answer = client.get("/v1/spoken")
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"hash", "entries"} and body["entries"] == []
