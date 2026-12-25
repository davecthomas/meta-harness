# Created by Muxxy in run t-43338d34541f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

from fastapi.testclient import TestClient

from meta_harness.tasks.service import create_app

KEY = "caller-key"


class _NoEvents:
    def emit(self, event_type: str, payload: dict | None = None, **fields: object) -> str:
        return "e"


def test_task_service_serves_spoken_with_no_entries() -> None:
    app = create_app(_NoEvents(), caller_keys={KEY: "ops"}, service_keys={})
    with TestClient(app) as client:
        answer = client.get("/v1/spoken", headers={"Authorization": f"Bearer {KEY}"})
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"hash", "entries"}
    assert body["entries"] == []
