"""A run is stopped when a service it was given stops under it, and the task's record says why."""

import httpx

from meta_harness.run_service import activities, sandbox


class _Events:
    def __init__(self) -> None:
        self.emitted: list[tuple] = []

    def emit(self, event_type, payload=None, **fields):
        self.emitted.append((event_type, payload, fields))

    @staticmethod
    def stable_id(*parts) -> str:
        return ":".join(str(p) for p in parts)


async def test_the_watch_stops_the_run_at_the_first_look_that_finds_a_service_gone(monkeypatch):
    looks = iter(["", "", "its database (mh-db-x) stopped"])
    posted: list[str] = []

    async def lost(run_id: str, services) -> str:
        return next(looks)

    monkeypatch.setattr(sandbox, "SERVICE_WATCH_SECONDS", 0)
    monkeypatch.setattr(sandbox, "lost_service", lost)

    def harness(request: httpx.Request) -> httpx.Response:
        posted.append(request.url.path)
        return httpx.Response(200, json={"status": "CANCELED"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(harness), base_url="http://harness") as client:
        why = await activities._watch_services(client, "[run]", "task:run-1", ("postgres",))

    assert why == "its database (mh-db-x) stopped"
    assert posted == ["/cancel"], "pi is stopped once, when the service is found gone"


def test_a_lost_service_is_on_the_tasks_record_once(monkeypatch):
    events = _Events()
    monkeypatch.setattr(activities, "events", events)

    activities._service_lost("t-1", "t-1:run-1", "its database stopped")
    activities._service_lost("", "adhoc:run-1", "its database stopped")

    [(kind, payload, fields)] = events.emitted
    assert kind == "run_service_lost" and payload == {"reason": "its database stopped"}
    assert fields["task_id"] == "t-1" and fields["run_id"] == "t-1:run-1" and fields["event_id"]
