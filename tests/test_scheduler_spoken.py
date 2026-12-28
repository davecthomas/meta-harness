# Created by Muxxy in run t-b7fe339b1c44:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The scheduler answers GET /v1/spoken with its own spoken entries."""

import asyncio

from fastapi.testclient import TestClient

from meta_harness import spoken
from meta_harness import work as works
from meta_harness.planner import talk_actions, talk_catalog, talk_commands, talk_tools
from meta_harness.scheduler.service import create_app


def test_spoken_answers_a_hash_and_the_kill_switch_entries() -> None:
    app = create_app(None, interval=0, operator_keys={"op-key": "op@example.com"}, service_keys={})  # type: ignore[arg-type]
    with TestClient(app) as client:
        answer = client.get("/v1/spoken")
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"hash", "entries"}
    assert [one["id"] for one in body["entries"]] == ["GET /v1/kill-switch", "POST /v1/kill-switch"]


def _entries() -> dict[str, spoken.Spoken | spoken.Unspoken | None]:
    app = create_app(None, interval=0, operator_keys={"op-key": "op@example.com"}, service_keys={})  # type: ignore[arg-type]
    found = {}
    for one in spoken.api_routes(app):
        for method in one.methods or ():
            found[f"{method} {one.path}"] = (one.openapi_extra or {}).get(spoken.KEY)
    return found


def test_the_kill_switch_post_is_a_sysadmins_and_not_at_once() -> None:
    entry = _entries()["POST /v1/kill-switch"]
    assert isinstance(entry, spoken.Spoken)
    assert entry.admin and not entry.at_once
    assert "Turn on the kill switch" in entry.phrases
    assert spoken.problems({"says": entry.says, "phrases": list(entry.phrases)}) == []


def test_the_kill_switch_read_is_a_sysadmins() -> None:
    entry = _entries()["GET /v1/kill-switch"]
    assert isinstance(entry, spoken.Spoken) and entry.admin


def test_turning_on_the_kill_switch_asks_first() -> None:
    app = create_app(None, interval=0, operator_keys={"op-key": "op@example.com"}, service_keys={})  # type: ignore[arg-type]
    found = next(one for one in spoken.entries(app, "scheduler") if one["id"] == "POST /v1/kill-switch")
    service = _Scheduler()
    catalog = talk_catalog.Catalog({"scheduler": lambda: {"hash": "h", "entries": [found]}})
    catalog.refresh()
    session = talk_tools.Session(None, catalog=catalog, services={"scheduler": service})
    session.found = {found["id"]}
    sent: list[tuple[str, dict]] = []

    async def send(kind: str, **fields: object) -> None:
        sent.append((kind, fields))

    console = talk_commands.Console(send)
    console.speaks("Turn on the kill switch")
    result, failed = asyncio.run(
        talk_actions.do(
            session,
            console,
            works.Work.as_user("op@example.com", role="admin"),
            {"id": found["id"], "mode": "stop"},
            talk_tools.Took(),
        )
    )
    assert not failed and "ask" in result and service.calls == []
    assert [kind for kind, _ in sent] == ["ask"]


def test_the_slot_routes_are_unspoken() -> None:
    entries = _entries()
    for line in ("POST /v1/slots", "POST /v1/slots/{run_id}/release", "POST /v1/slots/{run_id}/start-failed"):
        entry = entries[line]
        assert isinstance(entry, spoken.Unspoken) and entry.why


class _Scheduler:
    """A scheduler client that keeps each call."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def call(self, work, method, path, query=None, body=None):  # type: ignore[no-untyped-def]
        self.calls.append((method, path, body))
        return {}
