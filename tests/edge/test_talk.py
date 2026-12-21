"""The edge's side of a conversation with Muxxy: the ticket that opens it, who may open it, and the frames it
passes between the console and the planner. A staged wire stands in for the planner's socket."""

import asyncio
import contextlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from meta_harness import remote
from meta_harness.edge import app as edge
from meta_harness.edge import talk
from talk_people import Person

ORIGIN = "https://console.example.test"
STREAM = "https://edge-123.us-central1.run.app"
KEY = "a-session-key-long-enough-for-hs256-signing"
DAVE = "dave@example.com"
ENDED = json.dumps({"type": "ended", "reason": "you", "says": "You ended the conversation.", "usd": "0.02"})


class Planner:
    """The planner's side: it answers a handshake with an open wire, echoes each text frame and each sound
    frame, and ends the conversation when the console says `end`."""

    def __init__(self, refuses: int = 0) -> None:
        self.wire = remote.Staged(self.react)
        self.handshakes: list[httpx.Request] = []
        self.refuses = refuses

    def react(self, frame: str | bytes) -> list[str | bytes] | None:
        if isinstance(frame, bytes):
            return [frame[::-1]]
        if json.loads(frame).get("type") == "end":
            self.wire.say(ENDED).end()
            return None
        return [frame.upper()]

    def network(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("upgrade", "").lower() != "websocket":
            return httpx.Response(200, json={"ok": True})
        self.handshakes.append(request)
        if self.refuses:
            return httpx.Response(self.refuses, json={"detail": "The planner is restarting. Try again."})
        return httpx.Response(101, extensions={remote.WIRE: self.wire})


def _edge(tmp_path, planner: Planner, sign_in: bool = True, **more) -> TestClient:
    (tmp_path / "index.html").write_text("<div id=root></div>")
    cloud = {
        "google_client_id": "client-1",
        "session_key": KEY,
        "console_origin": ORIGIN,
        "verify_google": lambda token: DAVE,
        "stream_origin": STREAM,
        "identity": "",
    }
    local = {"identity": DAVE, "google_client_id": "", "session_key": "", "console_origin": "", "stream_origin": ""}
    app = edge.create_app(
        dist=tmp_path,
        operators={DAVE},
        service_key="svc-key",
        transport=httpx.MockTransport(planner.network),
        **(cloud if sign_in else local),
        **more,
    )
    return TestClient(app, base_url="https://testserver")


def _ticket(who: str = DAVE, **how) -> str:
    return edge.new_ticket(who, KEY, scope=talk.SCOPE, **how)


@contextlib.contextmanager
def _open(client: TestClient, ticket: str | None, origin: str | None = ORIGIN):
    """The console's side: the socket, opened from a page at `origin`, with the ticket as its first frame."""
    with client.websocket_connect(talk.PATH, headers={"origin": origin} if origin else {}) as opened:
        opened.send_json({"type": "ticket", "ticket": ticket})
        yield opened


def _refused(client: TestClient, ticket: str | None) -> dict:
    """The one frame a console gets when its socket is not passed on, after which the socket closes."""
    with _open(client, ticket) as opened:
        told = opened.receive_json()
        assert opened.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    return told


def test_a_signed_in_console_gets_the_address_and_a_ticket_for_a_conversation(tmp_path):
    client = _edge(tmp_path, Planner())
    assert client.post("/auth/talk-ticket", headers={"origin": ORIGIN}).status_code == 401, "nobody is signed in"
    client.post("/auth/google", json={"credential": "t"}, headers={"origin": ORIGIN})
    issued = client.post("/auth/talk-ticket", headers={"origin": ORIGIN})
    assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store"
    assert issued.json()["base"] == STREAM
    # The ticket names the person, and is for a conversation only.
    assert edge.session_identity(issued.json()["ticket"], KEY, scope=talk.SCOPE) == DAVE
    assert edge.session_identity(issued.json()["ticket"], KEY, scope=edge.STREAM) == ""
    assert edge.session_identity(issued.json()["ticket"], KEY) == "", "a ticket is no session"
    assert client.post("/auth/talk-ticket", headers={"origin": "https://evil.example"}).status_code == 403


def test_a_conversation_passes_both_ways_as_the_person_its_ticket_names(tmp_path):
    planner = Planner()
    client = _edge(tmp_path, planner)
    with _open(client, _ticket()) as opened:
        opened.send_text('{"type": "text", "text": "what needs me?"}')
        assert opened.receive_text() == '{"TYPE": "TEXT", "TEXT": "WHAT NEEDS ME?"}'
        opened.send_bytes(b"\x01\x02\x03")
        assert opened.receive_bytes() == b"\x03\x02\x01"
        opened.send_json({"type": "end"})
        # The planner's own ending is passed as it is, and its close closes the console's socket.
        assert opened.receive_text() == ENDED
        assert opened.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    (handshake,) = planner.handshakes
    assert handshake.url == "http://127.0.0.1:8303/v1/me/talk"
    assert handshake.headers["authorization"] == "Bearer svc-key"
    assert (handshake.headers["x-mh-actor"], handshake.headers["x-mh-role"]) == (DAVE, "admin")
    # The ticket is the edge's: the planner never sees it.
    assert not any("ticket" in str(frame) for frame in planner.wire.sent)
    assert planner.wire.closed == (remote.DONE, "")


@pytest.mark.parametrize("role", ["user", "muxxy_dev"])
def test_a_sysadmin_viewing_the_console_as_another_role_talks_as_that_role(tmp_path, role):
    planner = Planner()
    client = _edge(tmp_path, planner)
    with _open(client, _ticket(view=role)) as opened:
        opened.send_json({"type": "end"})
        assert opened.receive_text() == ENDED
    assert planner.handshakes[0].headers["x-mh-role"] == role


@pytest.mark.parametrize(
    "ticket",
    [
        None,
        "not a ticket",
        edge.new_ticket(DAVE, KEY),  # the event stream's
        edge.new_session(DAVE, KEY),  # a session
        edge.new_ticket(DAVE, KEY, now=0, scope=talk.SCOPE),  # expired
        edge.new_ticket(DAVE, "another-key-long-enough-for-hs256-signing", scope=talk.SCOPE),  # forged
    ],
)
def test_nothing_but_a_fresh_talk_ticket_opens_a_conversation(tmp_path, ticket):
    planner = Planner()
    told = _refused(_edge(tmp_path, planner), ticket)
    assert told == {"type": "ended", "reason": "off", "says": " ".join(talk.NO_TICKET), "usd": "0"}
    assert planner.handshakes == [], "the planner was never asked"


def test_a_first_frame_that_is_no_ticket_opens_nothing(tmp_path):
    planner = Planner()
    client = _edge(tmp_path, planner)
    with client.websocket_connect(talk.PATH, headers={"origin": ORIGIN}) as opened:
        opened.send_json({"type": "text", "text": "hello"})
        assert opened.receive_json()["says"] == " ".join(talk.NO_TICKET)
    assert planner.handshakes == []


def test_a_console_that_sends_no_ticket_is_told_and_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(talk, "TICKET_WITHIN", 0.05)
    client = _edge(tmp_path, Planner())
    with client.websocket_connect(talk.PATH, headers={"origin": ORIGIN}) as opened:
        assert opened.receive_json() == {"type": "ended", "reason": "off", "says": " ".join(talk.NO_TICKET), "usd": "0"}


@pytest.mark.parametrize("origin", ["https://evil.example", None])
def test_a_page_that_is_not_the_consoles_cannot_open_the_socket(tmp_path, origin):
    planner = Planner()
    client = _edge(tmp_path, planner)
    with pytest.raises(WebSocketDenialResponse) as refused:
        client.websocket_connect(talk.PATH, headers={"origin": origin} if origin else {}).__enter__()
    assert refused.value.status_code == 403 and ORIGIN in refused.value.json()["detail"]
    assert planner.handshakes == []


def test_a_person_off_the_access_list_is_told_so(tmp_path):
    planner = Planner()
    told = _refused(_edge(tmp_path, planner), _ticket("eve@example.com"))
    assert (told["reason"], told["usd"]) == ("off", "0")
    assert told["says"].startswith("eve@example.com is not on the console's access list.")
    assert planner.handshakes == []


def test_a_planner_that_refuses_the_socket_is_said_in_words(tmp_path):
    planner = Planner(refuses=503)
    told = _refused(_edge(tmp_path, planner), _ticket())
    assert told["reason"] == "off" and "restarting" in told["says"]
    assert len(planner.handshakes) > 1, "a handshake is retried as any call is"


async def test_a_planner_lost_midway_is_said_as_a_failure_and_a_person_who_leaves_closes_its_socket(tmp_path):
    lost = Planner()
    lost.wire.lose()
    person = Person(json.dumps({"type": "ticket", "ticket": ""}), path=talk.PATH)
    held = remote.connect("planner", "http://planner.test", transport=httpx.MockTransport(lost.network))
    # A person who says nothing more is still there: the planner's side is what ends first.
    person.receive = _then_wait(person.receive)
    await talk.carry(person, lambda ticket: {"X-MH-Actor": DAVE}, held)
    told = json.loads(person.got[-1])
    # No code and no system's own words: what happened, and what to do.
    assert told == {"type": "ended", "reason": "failed", "says": talk.CUT_OFF, "usd": "0"}
    assert person.closed

    there = Planner()
    gone = Person(json.dumps({"type": "ticket", "ticket": ""}), '{"type": "text", "text": "hi"}', path=talk.PATH)
    held = remote.connect("planner", "http://planner.test", transport=httpx.MockTransport(there.network))
    await talk.carry(gone, lambda ticket: {"X-MH-Actor": DAVE}, held)
    # The page closed with no word: the planner's socket is closed, so the planner ends the model's side.
    assert there.wire.sent == ['{"type": "text", "text": "hi"}'] and there.wire.closed == (remote.DONE, "")
    assert gone.closed and not any('"ended"' in str(frame) for frame in gone.got)


def _then_wait(receive):
    """A person's `receive` that gives what they sent, then waits as an open socket does."""

    async def waiting():
        frame = await receive()
        if frame is None:
            await asyncio.Event().wait()
        return frame

    return waiting


def test_locally_there_is_no_ticket_and_the_operator_is_the_dev_identity(tmp_path):
    planner = Planner()
    client = _edge(tmp_path, planner, sign_in=False)
    issued = client.post("/auth/talk-ticket").json()
    assert issued == {"base": "", "ticket": None}
    with _open(client, issued["ticket"], origin=None) as opened:
        opened.send_json({"type": "end"})
        assert opened.receive_text() == ENDED
    assert planner.handshakes[0].headers["x-mh-actor"] == DAVE


def test_the_consoles_page_may_open_a_socket_to_the_edges_own_address(tmp_path):
    policy = _edge(tmp_path, Planner()).get("/").headers["content-security-policy"]
    rules = dict(rule.split(" ", 1) for rule in policy.split("; "))
    assert {STREAM, "wss://edge-123.us-central1.run.app"} <= set(rules["connect-src"].split())
    assert "ws" not in edge.content_policy("").split("connect-src")[1].split(";")[0], "no address, no socket rule"
