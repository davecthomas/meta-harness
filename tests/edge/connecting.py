"""What the tests of a connected app share (docs/specs/connect-apps.md): a stand-in for the planner that keeps
connections in memory as planner/connections.py keeps them in its table, an edge built over it, and the steps an
app takes to sign in."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

from meta_harness import retrying
from meta_harness.edge import app as edge

ORIGIN = "https://console.example.test"
KEY = "a-session-key-long-enough-for-hs256-signing"
SERVICE_KEY = "svc-key"
DAVE = "dave@example.com"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
LOCAL = "http://localhost:53124/callback"
FROM_CONSOLE = {"origin": ORIGIN}


@dataclass
class Kept:
    """One connection, as the planner's table holds it."""

    owner: str
    app: str
    redeemed: bool = False
    ended: bool = False
    client_hash: str = ""
    refresh_hash: str = ""
    previous_hash: str = ""
    # Whether the token before the newest was replaced less than a minute ago.
    just_rotated: bool = False
    # The places its goals hold among the day's ten.
    places: list[str] = field(default_factory=list)

    @property
    def goals(self) -> int:
        return len(self.places)


@dataclass
class Planner:
    """The planner's side: its connection routes, and whatever else a test says it answers (`answers`)."""

    connections: dict[str, Kept] = field(default_factory=dict)
    seen: list[httpx.Request] = field(default_factory=list)
    # False: the planner is restarting, and answers nothing.
    up: bool = True
    # What it answers for any other call, by "METHOD path": a body, or a function from the request to a response.
    answers: dict[str, Any] = field(default_factory=dict)

    def network(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("the planner is restarting", request=request)
        self.seen.append(request)
        assert request.headers["authorization"] == f"Bearer {SERVICE_KEY}"
        path = request.url.path
        if path == "/v1/connections" or path.startswith("/v1/connections/"):
            # The edge asks these for itself: a request that named a person would be refused.
            assert "x-mh-actor" not in request.headers and "x-mh-role" not in request.headers
            return httpx.Response(200, json=self._connection(request))
        answer = self.answers.get(f"{request.method} {path}")
        if answer is None:
            return httpx.Response(404, json={"detail": f"the test's planner has no answer for {request.method} {path}"})
        return answer(request) if callable(answer) else httpx.Response(200, json=answer)

    def _connection(self, request: httpx.Request) -> dict[str, Any]:
        body = json.loads(request.content or b"{}")
        parts = request.url.path.split("/")[3:]
        if not parts:
            made = secrets.token_hex(16)
            self.connections[made] = Kept(body["owner"], body["app"])
            return {"id": made}
        kept = self.connections.get(parts[0])
        if parts[1] == "redeem":
            if kept is None or kept.ended or kept.redeemed:
                if kept is not None:
                    kept.ended = True
                return {"redeemed": False}
            kept.redeemed, kept.client_hash, kept.refresh_hash = True, body["client_hash"], body["refresh_hash"]
            return {"redeemed": True}
        standing = kept is not None and kept.redeemed and not kept.ended
        if parts[1] == "stands":
            return (
                {"owner": kept.owner, "app": kept.app}
                if kept is not None and standing
                else {"owner": None, "app": None}
            )
        if parts[1] == "rotate":
            if kept is None or not standing or body["client_hash"] != kept.client_hash:
                return {"owner": None}
            if body["old_hash"] == kept.refresh_hash:
                kept.previous_hash, kept.refresh_hash, kept.just_rotated = kept.refresh_hash, body["new_hash"], True
                return {"owner": kept.owner}
            if body["old_hash"] == kept.previous_hash:
                if kept.just_rotated:
                    return {"owner": kept.owner if body["new_hash"] == kept.refresh_hash else None}
                kept.ended = True
            return {"owner": None}
        assert parts[1] == "goal", request.url.path
        if kept is None:
            return {"place": None}
        if request.method == "DELETE":
            kept.places = [each for each in kept.places if each != request.url.params["place"]]
            return {"given_back": True}
        made = sum(each.goals for each in self.connections.values() if each.owner == kept.owner)
        if not standing or made >= 10:
            return {"place": None}
        kept.places.append(secrets.token_hex(8))
        return {"place": kept.places[-1]}

    def calls(self, method: str, path: str) -> list[httpx.Request]:
        """The requests the planner got for one call."""
        return [each for each in self.seen if (each.method, each.url.path) == (method, path)]


def edge_over(tmp_path: Any, planner: Planner, sign_in: bool = True, **more: Any) -> TestClient:
    """An edge whose planner is the stand-in. sign_in False: a local stack, with no Google sign-in."""
    (tmp_path / "index.html").write_text("<div id=root></div>")
    cloud = {
        "google_client_id": "client-1",
        "session_key": KEY,
        "console_origin": ORIGIN,
        "verify_google": lambda token: token,
        "stream_origin": "https://edge-123.us-central1.run.app",
        "identity": "",
    }
    local = {"identity": DAVE, "google_client_id": "", "session_key": "", "console_origin": "", "stream_origin": ""}
    settings = {"operators": {DAVE}, **(cloud if sign_in else local), **more}
    app = edge.create_app(
        dist=tmp_path, service_key=SERVICE_KEY, transport=httpx.MockTransport(planner.network), **settings
    )
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def signed_in(client: TestClient, who: str = DAVE) -> TestClient:
    """The client, holding the console session of a person who signed in with Google."""
    answered = client.post("/auth/google", json={"credential": who}, headers=FROM_CONSOLE)
    assert answered.status_code == 200, answered.text
    return client


def pkce() -> tuple[str, str]:
    """A verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def registered(client: TestClient, redirect: str = CLAUDE, name: str = "Claude", **more: Any) -> httpx.Response:
    """What the edge answers an app that registers itself."""
    body = {"client_name": name, "redirect_uris": [redirect], "token_endpoint_auth_method": "none", **more}
    return client.post("/register", json=body)


def client_id(client: TestClient, redirect: str = CLAUDE, name: str = "Claude") -> str:
    answered = registered(client, redirect, name)
    assert answered.status_code == 201, answered.text
    return answered.json()["client_id"]


def authorized(client: TestClient, app_id: str, challenge: str, redirect: str = CLAUDE, state: str = "s-1") -> Any:
    """What the edge answers the browser the app opened at the authorize route."""
    asked = {
        "response_type": "code",
        "client_id": app_id,
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return client.get("/authorize", params=asked)


def sealed(client: TestClient, app_id: str, challenge: str, redirect: str = CLAUDE, state: str = "s-1") -> str:
    """The sealed request the console's Allow page is opened with."""
    sent = authorized(client, app_id, challenge, redirect, state)
    assert sent.status_code == 302, sent.text
    where = urlsplit(sent.headers["location"])
    assert f"{where.scheme}://{where.netloc}{where.path}" == f"{ORIGIN}/connect"
    return parse_qs(where.query)["request"][0]


def query(address: str) -> dict[str, str]:
    """The query of an address, each name with its one value."""
    return {name: values[0] for name, values in parse_qs(urlsplit(address).query).items()}


def allowed(client: TestClient, request: str) -> dict[str, str]:
    """What the app gets back once the signed-in person presses Allow: the query of the address it returns to."""
    pressed = client.post("/auth/connect/allow", json={"request": request}, headers=FROM_CONSOLE)
    assert pressed.status_code == 200, pressed.text
    return query(pressed.json()["redirect"])


def traded(client: TestClient, app_id: str, code: str, verifier: str, redirect: str = CLAUDE) -> httpx.Response:
    """What the edge answers an app that trades its code."""
    form = {
        "grant_type": "authorization_code",
        "client_id": app_id,
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect,
    }
    return client.post("/token", data=form)


def cut_short(request: httpx.Request) -> httpx.Response:
    """The planner's answer to a request it had begun when a deploy stopped it (inbound.answered_at_stop)."""
    return httpx.Response(503, json={"detail": "Restarting."}, headers={"retry-after": "0", retrying.RESTARTING: "1"})


def refreshed(client: TestClient, app_id: str, refresh_token: str, **more: str) -> httpx.Response:
    """What the edge answers an app that refreshes its tokens."""
    form = {"grant_type": "refresh_token", "client_id": app_id, "refresh_token": refresh_token, **more}
    return client.post("/token", data=form)


def connected(client: TestClient, who: str = DAVE, redirect: str = CLAUDE) -> dict[str, str]:
    """An app the person connected, start to end: its client id and its tokens."""
    verifier, challenge = pkce()
    app_id = client_id(client, redirect)
    back = allowed(signed_in(client, who), sealed(client, app_id, challenge, redirect))
    # The app is another program: it holds no console session.
    client.cookies.clear()
    tokens = traded(client, app_id, back["code"], verifier, redirect)
    assert tokens.status_code == 200, tokens.text
    return {"client_id": app_id, **tokens.json()}


# What an app sends with every request to `/mcp`.
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
# One protocol revision of each kind the library serves: with a handshake, and with none.
OLDER, NEWER = "2025-06-18", "2026-07-28"


def asked(
    client: TestClient, token: str | None, method: str, params: dict[str, Any] | None = None, revision: str = OLDER
) -> httpx.Response:
    """What `/mcp` answers one request of an app that holds this access token (None: no token)."""
    headers = {**MCP_HEADERS, "mcp-protocol-version": revision}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    sent = dict(params or {})
    if revision == NEWER:
        # The newer revision has no handshake: each request says what it speaks, and its headers repeat the body.
        sent["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": NEWER,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        headers["mcp-method"] = method
        if "name" in sent:
            headers["mcp-name"] = sent["name"]
    body = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": sent} if sent else {})}
    return client.post("/mcp", json=body, headers=headers)


def tool(
    client: TestClient, token: str | None, name: str, arguments: dict[str, Any] | None = None, revision: str = OLDER
) -> dict[str, Any]:
    """What a tool answers: its text (`text`), its facts (`facts`) and whether it refused (`refused`)."""
    answered = asked(client, token, "tools/call", {"name": name, "arguments": arguments or {}}, revision)
    assert answered.status_code == 200, answered.text
    result = answered.json()["result"]
    return {
        "text": "\n".join(part["text"] for part in result["content"] if part["type"] == "text"),
        "facts": result.get("structuredContent"),
        "refused": bool(result.get("isError")),
    }
