"""Open Talk WebSockets end cleanly when a user is deprovisioned or loses role access."""

import json
import threading
import uuid

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, remote
from meta_harness.planner import talk, talk_actions, talk_api
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker

pytestmark = pytest.mark.db

SERVICE_KEY = "edge-svc-key"


def _headers(email: str, role: str = "user") -> dict[str, str]:
    return {"Authorization": f"Bearer {SERVICE_KEY}", "X-MH-Actor": email, "X-MH-Role": role}


class LiveGateway:
    """One scripted gateway session that stays open until the planner closes it, answering typed turns."""

    def __init__(self, tool_on_text: str | None = None) -> None:
        self.wire = remote.Staged(self.react)
        self.tool_on_text = tool_on_text
        self.texts: list[str] = []
        self.tool_results: list[dict] = []
        self.ended = threading.Event()

    def react(self, frame: str | bytes) -> list[str] | None:
        if isinstance(frame, bytes):
            return None
        sent = json.loads(frame)
        kind = sent["type"]
        if kind == "session.start":
            return [json.dumps({"type": "session.started", "session_id": f"s-{uuid.uuid4().hex[:6]}"})]
        if kind == "text":
            self.texts.append(sent["text"])
            if self.tool_on_text and len(self.texts) > 1:
                return [
                    json.dumps(
                        {
                            "type": "tool_call",
                            "tool_call_id": f"c-{len(self.texts)}",
                            "name": self.tool_on_text,
                            "input": {},
                        }
                    )
                ]
            return [json.dumps({"type": "turn_end"})]
        if kind == "tool_result":
            self.tool_results.append(sent)
            return [json.dumps({"type": "turn_end"})]
        if kind == "session.end":
            self.ended.set()
            self.wire.say(
                json.dumps({"type": "session.ended", "reason": "client", "usage": {"usd_cost": "0.01"}})
            ).end()
        return None


@pytest.fixture
def world(migrated, registry, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw-key")
    monkeypatch.setattr(talk_api, "_filed", lambda: {"engine": "openai-realtime", "model": "gpt-talk"})
    monkeypatch.setattr(talk, "COMMANDS_WITHIN", 0.05)
    monkeypatch.setattr(talk, "ACCESS_CHECK_SECONDS", 0.05, raising=False)

    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user")
        conn.execute("DELETE FROM planner.invite_domain")
        conn.execute("INSERT INTO planner.invite_domain (domain) VALUES ('example.com')")

    gateways: list[LiveGateway] = []
    tool_next: list[str | None] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        if request.headers.get("upgrade") == "websocket":
            tool = tool_next.pop(0) if tool_next else None
            gw = LiveGateway(tool_on_text=tool)
            gateways.append(gw)
            return httpx.Response(101, extensions={remote.WIRE: gw.wire})
        return httpx.Response(404, json={"detail": "not in this test"})

    app = create_app(
        Events(),
        WritingTracker(),
        FakeTasks(),
        operator_keys={"op-key": "root@example.com"},
        service_keys={SERVICE_KEY: "edge"},
        sweep_seconds=0,
        titler=_no_title,
        gateway_transport=httpx.MockTransport(gateway),
    )
    with TestClient(app) as client:
        yield client, gateways, tool_next


def _seed(client: TestClient, *users: tuple[str, str]) -> None:
    root = "root@example.com"
    client.post(
        "/v1/admin/users/seed", json={"users": [{"email": root, "role": "admin"}]}, headers=_headers(root, "admin")
    )
    for email, role in users:
        res = client.post("/v1/admin/users", json={"email": email, "role": role}, headers=_headers(root, "admin"))
        assert res.status_code == 201, res.text
        client.post(f"/v1/admin/users/{email}/signed-in", headers=_headers(root, "admin"))


def _until_turn_end(ws) -> list[dict]:
    frames: list[dict] = []
    while True:
        frame = ws.receive_json()
        frames.append(frame)
        if frame["type"] == "turn_end":
            return frames


def _open_talk(client: TestClient, email: str, role: str):
    ws = client.websocket_connect("/v1/me/talk", headers=_headers(email, role))
    conn = ws.__enter__()
    assert conn.receive_json()["type"] == "started"
    assert conn.receive_json()["type"] == "turn_end"
    return ws, conn


def test_deprovisioned_users_open_talk_socket_ends_cleanly_while_other_stays_open(world):
    client, gateways, _ = world
    root, ana, bo = "root@example.com", "ana@example.com", "bo@example.com"
    _seed(client, (ana, "user"), (bo, "user"))

    ana_cm, ana_ws = _open_talk(client, ana.upper(), "user")
    bo_cm, bo_ws = _open_talk(client, bo, "user")
    try:
        ana_gw = gateways[0]
        res = client.delete(f"/v1/admin/users/{ana}", headers=_headers(root, "admin"))
        assert res.status_code == 200

        ended = ana_ws.receive_json()
        assert ended["type"] == "ended"
        assert ended["reason"] == "off"
        assert "access" in ended["says"].lower()
        assert ana_ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
        assert ana_gw.wire.closed is not None, "gateway socket must close cleanly"

        # Bo's open Talk socket is unaffected and continues serving turns.
        bo_ws.send_json({"type": "text", "text": "status?"})
        assert _until_turn_end(bo_ws)[-1]["type"] == "turn_end"
        bo_ws.send_json({"type": "end"})
        assert bo_ws.receive_json()["reason"] == "you"
    finally:
        ana_cm.__exit__(None, None, None)
        bo_cm.__exit__(None, None, None)

    # A stale edge cache letting Ana reconnect still gets refused before any gateway session opens.
    opened_before = len(gateways)
    with client.websocket_connect("/v1/me/talk", headers=_headers(ana, "user")) as ws:
        refused = ws.receive_json()
        assert refused["type"] == "ended" and refused["reason"] == "off"
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert len(gateways) == opened_before, "deprovisioned user must not open a gateway session"


def test_demoted_admins_open_talk_socket_ends_cleanly_and_blocks_admin_tools(world, monkeypatch):
    client, gateways, _ = world
    root, ada = "root@example.com", "ada@example.com"
    _seed(client, (ada, "admin"))

    ada_cm, ada_ws = _open_talk(client, ada.upper(), "admin")
    try:
        ada_gw = gateways[0]
        res = client.patch(f"/v1/admin/users/{ada}", json={"role": "user"}, headers=_headers(root, "admin"))
        assert res.status_code == 200

        ended = ada_ws.receive_json()
        assert ended["type"] == "ended"
        assert ended["reason"] == "off"
        assert "role changed" in ended["says"].lower()
        assert ada_ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
        assert ada_gw.wire.closed is not None
    finally:
        ada_cm.__exit__(None, None, None)

    # Stale X-MH-Role: admin on a new socket is refused before opening a model session.
    opened_before = len(gateways)
    with client.websocket_connect("/v1/me/talk", headers=_headers(ada, "admin")) as ws:
        refused = ws.receive_json()
        assert refused["type"] == "ended" and refused["reason"] == "off"
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert len(gateways) == opened_before

    # Reconnecting with regular-user role works cleanly.
    user_cm, user_ws = _open_talk(client, ada, "user")
    try:
        user_ws.send_json({"type": "end"})
        assert user_ws.receive_json()["reason"] == "you"
    finally:
        user_cm.__exit__(None, None, None)


def test_tool_call_and_text_after_demotion_are_blocked_immediately_before_watcher_tick(world, monkeypatch):
    """Even if the periodic watcher has not ticked yet, a text frame or model tool_call after demotion
    must not reach the model or execute a tool."""
    client, gateways, tool_next = world
    root, ada, beth = "root@example.com", "ada@example.com", "beth@example.com"
    _seed(client, (ada, "admin"), (beth, "admin"))
    # Disable periodic ticks so only synchronous pre-action checks fire.
    monkeypatch.setattr(talk, "ACCESS_CHECK_SECONDS", 60.0, raising=False)

    # 1. Text sent by a demoted admin is blocked before reaching the model.
    ada_cm, ada_ws = _open_talk(client, ada, "admin")
    try:
        ada_gw = gateways[-1]
        assert len(ada_gw.texts) == 1
        assert (
            client.patch(f"/v1/admin/users/{ada}", json={"role": "user"}, headers=_headers(root, "admin")).status_code
            == 200
        )
        ada_ws.send_json({"type": "text", "text": "show sysadmin needs"})
        ended = ada_ws.receive_json()
        assert ended["type"] == "ended" and ended["reason"] == "off"
        assert len(ada_gw.texts) == 1, "post-demotion text must never be forwarded to the model"
    finally:
        ada_cm.__exit__(None, None, None)

    # 2. A model tool_call arriving right after demotion is blocked before the tool executes.
    tool_next.append("needs")
    beth_cm, beth_ws = _open_talk(client, beth, "admin")
    try:
        beth_gw = gateways[-1]
        # Demote Beth directly in DB, then trigger a model tool_call directly on the gateway wire.
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.console_user SET role = 'user' WHERE email = %s", (beth,))
        beth_gw.wire.say(json.dumps({"type": "tool_call", "tool_call_id": "c-admin", "name": "needs", "input": {}}))
        ended = beth_ws.receive_json()
        assert ended["type"] == "ended" and ended["reason"] == "off"
        assert beth_gw.tool_results == [], "demoted admin must not execute tools on an already-open socket"
    finally:
        beth_cm.__exit__(None, None, None)


def test_demoted_muxxy_devs_open_talk_socket_ends_cleanly_while_other_stays_open(world):
    client, gateways, _ = world
    root, dev1, dev2 = "root@example.com", "dev1@example.com", "dev2@example.com"
    _seed(client, (dev1, "muxxy_dev"), (dev2, "muxxy_dev"))

    dev1_cm, dev1_ws = _open_talk(client, dev1.upper(), "muxxy_dev")
    dev2_cm, dev2_ws = _open_talk(client, dev2, "muxxy_dev")
    try:
        dev1_gw = gateways[0]
        res = client.patch(f"/v1/admin/users/{dev1}", json={"role": "user"}, headers=_headers(root, "admin"))
        assert res.status_code == 200

        ended = dev1_ws.receive_json()
        assert ended["type"] == "ended"
        assert ended["reason"] == "off"
        assert "role changed" in ended["says"].lower()
        assert dev1_ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
        assert dev1_gw.wire.closed is not None

        # Another Muxxy dev's open Talk socket is unaffected.
        dev2_ws.send_json({"type": "text", "text": "status?"})
        assert _until_turn_end(dev2_ws)[-1]["type"] == "turn_end"
        dev2_ws.send_json({"type": "end"})
        assert dev2_ws.receive_json()["reason"] == "you"
    finally:
        dev1_cm.__exit__(None, None, None)
        dev2_cm.__exit__(None, None, None)

    # Stale X-MH-Role: muxxy_dev on a new socket is refused before opening a model session.
    opened_before = len(gateways)
    with client.websocket_connect("/v1/me/talk", headers=_headers(dev1, "muxxy_dev")) as ws:
        refused = ws.receive_json()
        assert refused["type"] == "ended" and refused["reason"] == "off"
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert len(gateways) == opened_before

    # Reconnecting with regular-user role works cleanly.
    user_cm, user_ws = _open_talk(client, dev1, "user")
    try:
        user_ws.send_json({"type": "end"})
        assert user_ws.receive_json()["reason"] == "you"
    finally:
        user_cm.__exit__(None, None, None)


def test_admin_demoted_to_muxxy_dev_ends_open_talk_socket(world):
    client, gateways, _ = world
    root, ada = "root@example.com", "ada@example.com"
    _seed(client, (ada, "admin"))

    ada_cm, ada_ws = _open_talk(client, ada, "admin")
    try:
        ada_gw = gateways[0]
        res = client.patch(f"/v1/admin/users/{ada}", json={"role": "muxxy_dev"}, headers=_headers(root, "admin"))
        assert res.status_code == 200

        ended = ada_ws.receive_json()
        assert ended["type"] == "ended" and ended["reason"] == "off"
        assert ada_ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
        assert ada_gw.wire.closed is not None
    finally:
        ada_cm.__exit__(None, None, None)

    # Stale X-MH-Role: admin is refused, while reconnecting as muxxy_dev succeeds.
    opened_before = len(gateways)
    with client.websocket_connect("/v1/me/talk", headers=_headers(ada, "admin")) as ws:
        refused = ws.receive_json()
        assert refused["type"] == "ended" and refused["reason"] == "off"
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert len(gateways) == opened_before

    dev_cm, dev_ws = _open_talk(client, ada, "muxxy_dev")
    try:
        dev_ws.send_json({"type": "end"})
        assert dev_ws.receive_json()["reason"] == "you"
    finally:
        dev_cm.__exit__(None, None, None)


def test_promoted_user_and_unrelated_user_talk_sockets_stay_open(world):
    client, _, _ = world
    root, pat, dev, sam = "root@example.com", "pat@example.com", "dev@example.com", "sam@example.com"
    _seed(client, (pat, "user"), (dev, "muxxy_dev"), (sam, "user"))

    pat_cm, pat_ws = _open_talk(client, pat, "user")
    dev_cm, dev_ws = _open_talk(client, dev, "muxxy_dev")
    try:
        assert (
            client.patch(
                f"/v1/admin/users/{pat}", json={"role": "muxxy_dev"}, headers=_headers(root, "admin")
            ).status_code
            == 200
        )
        assert (
            client.patch(f"/v1/admin/users/{dev}", json={"role": "admin"}, headers=_headers(root, "admin")).status_code
            == 200
        )
        assert client.delete(f"/v1/admin/users/{sam}", headers=_headers(root, "admin")).status_code == 200

        pat_ws.send_json({"type": "text", "text": "still here"})
        assert _until_turn_end(pat_ws)[-1]["type"] == "turn_end"
        pat_ws.send_json({"type": "end"})
        assert pat_ws.receive_json()["reason"] == "you"

        dev_ws.send_json({"type": "text", "text": "still here too"})
        assert _until_turn_end(dev_ws)[-1]["type"] == "turn_end"
        dev_ws.send_json({"type": "end"})
        assert dev_ws.receive_json()["reason"] == "you"
    finally:
        pat_cm.__exit__(None, None, None)
        dev_cm.__exit__(None, None, None)


def test_transient_db_blip_in_access_watcher_does_not_end_talk_until_consecutive_failures(world, monkeypatch):
    """A single database blip is retried on the next tick; consecutive failures fail closed."""
    client, _, _ = world
    pat = "pat@example.com"
    _seed(client, (pat, "user"))
    monkeypatch.setattr(talk, "ACCESS_CHECK_SECONDS", 0.02)

    real_check = talk._revoked_now
    remaining_blips = [1]

    def flaky_once(held):
        if remaining_blips[0] > 0:
            remaining_blips[0] -= 1
            raise psycopg.OperationalError("transient blip")
        return real_check(held)

    monkeypatch.setattr(talk, "_revoked_now", flaky_once)
    pat_cm, pat_ws = _open_talk(client, pat, "user")
    try:
        pat_ws.send_json({"type": "text", "text": "still alive"})
        assert _until_turn_end(pat_ws)[-1]["type"] == "turn_end"

        def always_down(held):
            raise psycopg.OperationalError("db down")

        monkeypatch.setattr(talk, "_revoked_now", always_down)
        ended = pat_ws.receive_json()
        assert ended["type"] == "ended" and ended["reason"] == "failed"
        assert "access" in ended["says"].lower()
    finally:
        pat_cm.__exit__(None, None, None)


def test_voice_confirmation_after_demotion_blocks_before_command_dispatches(world, monkeypatch):
    """A final user transcript arriving after demotion ends the socket instead of confirming a command."""
    client, gateways, _ = world
    ada = "ada@example.com"
    _seed(client, (ada, "admin"))
    monkeypatch.setattr(talk, "ACCESS_CHECK_SECONDS", 60.0)

    ada_cm, ada_ws = _open_talk(client, ada, "admin")
    try:
        ada_gw = gateways[-1]
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.console_user SET role = 'user' WHERE email = %s", (ada,))
        ada_gw.wire.say(json.dumps({"type": "transcript", "role": "user", "text": "Yes", "final": True}))
        ended = ada_ws.receive_json()
        assert ended["type"] == "ended" and ended["reason"] == "off"
        assert ada_ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    finally:
        ada_cm.__exit__(None, None, None)


def test_a_change_under_way_when_the_role_drops_reads_the_role_again_before_it_is_made(world, monkeypatch):
    """A change begins with the role held, then waits for its inputs or a yes. The role is read again at its end."""
    client, gateways, _ = world
    ada = "ada@example.com"
    _seed(client, (ada, "admin"))
    monkeypatch.setattr(talk, "ACCESS_CHECK_SECONDS", 1.0)
    allowed: list[bool] = []

    async def slow_change(session, console, work, given, took):
        allowed.append(await console.allowed())
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.console_user SET role = 'user' WHERE email = %s", (ada,))
        allowed.append(await console.allowed())
        return {}, False

    monkeypatch.setattr(talk_actions, "do", slow_change)
    ada_cm, ada_ws = _open_talk(client, ada, "admin")
    try:
        gw = gateways[-1]
        gw.wire.say(json.dumps({"type": "tool_call", "tool_call_id": "c-do", "name": talk_actions.DO, "input": {}}))
        ended = ada_ws.receive_json()
        assert ended["type"] == "ended" and ended["reason"] == "off"
        assert allowed == [True, False]
        assert gw.tool_results == []
    finally:
        ada_cm.__exit__(None, None, None)
