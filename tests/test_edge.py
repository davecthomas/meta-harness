import re
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import __version__, access_levels, fallback, inbound, retrying
from meta_harness.edge.directory import Directory
from meta_harness.edge.app import create_app

pytestmark = pytest.mark.console_source


def _edge(tmp_path, identity="dave@example.com", operators=("dave@example.com",), admins=(), sysadmins=None):
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"path": request.url.path, "query": str(request.url.query)})

    (tmp_path / "index.html").write_text("<div id=root></div>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(
        dist=tmp_path,
        operators=set(operators),
        identity=identity,
        service_key="svc-key",
        transport=httpx.MockTransport(upstream),
        admins=set(admins),
        sysadmins=set(sysadmins) if sysadmins is not None else None,
    )
    return TestClient(app), seen


def test_v1_paths_go_to_their_owning_service_as_the_signed_in_operator(tmp_path, monkeypatch):
    monkeypatch.delenv("MH_CHATROOM_URL", raising=False)
    client, seen = _edge(tmp_path)
    assert client.get("/v1/goals?offset=25").json()["path"] == "/v1/goals"
    client.post("/v1/tasks/t-1/cancel", json={"reason": "x"})
    client.get("/v1/kill-switch")
    client.get("/v1/chatroom/room")
    hosts = [r.url.port for r in seen]
    assert hosts == [8303, 8302, 8304, 8305]
    assert all(r.headers["authorization"] == "Bearer svc-key" for r in seen)
    assert all(r.headers["x-mh-actor"] == "dave@example.com" for r in seen)
    assert seen[0].url.query == b"offset=25"


def test_chatroom_uses_the_configured_address_and_keeps_search_words_in_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MH_CHATROOM_URL", "http://private-vm:8305/")
    client, seen = _edge(tmp_path, identity="ann@example.com", operators=OPERATORS, admins=("dave@example.com",))
    assert client.get("/v1/me").json()["areas"]["chatroom"] == "change"
    assert client.post("/v1/chatroom/search", json={"words": "receipt"}).status_code == 200
    [request] = seen
    assert request.url == "http://private-vm:8305/v1/chatroom/search"
    assert b"receipt" in request.content
    assert request.headers["x-mh-role"] == "user" and request.headers["x-mh-actor"] == "ann@example.com"


def test_the_edge_checks_the_chatroom_address_at_startup_and_routes_to_the_default_when_bad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setenv("MH_CHATROOM_URL", "http://host:wrong")
    client, seen = _edge(tmp_path)
    assert "MH_CHATROOM_URL" in fallback.DEFAULTED
    assert client.post("/v1/chatroom/entries", json={}).status_code == 200
    assert seen[0].url == "http://127.0.0.1:8305/v1/chatroom/entries"


def test_every_path_the_console_calls_has_a_route(tmp_path):
    """The console's source names each API path it calls. One the edge has no route for answers 404 in
    production only, since the console's own tests fake the API: /v1/supervisor was missing this way."""
    source = Path(__file__).parent.parent / "console" / "src"
    called: set[str] = set()
    for file in [*source.rglob("*.ts"), *source.rglob("*.tsx")]:
        if ".test." not in file.name:
            called.update(re.findall(r"/v1/[a-z-]+(?:/[a-z-]+)?", file.read_text()))
    assert "/v1/supervisor" in called and len(called) > 15, "the console's paths were not found"
    client, _ = _edge(tmp_path)

    unrouted = sorted(path for path in called if client.get(path).status_code == 404)

    assert unrouted == [], "add each to ROUTES in meta_harness/edge/app.py, with the service that owns it"


def test_how_numbers_and_dates_read_goes_to_the_planner_for_anyone_signed_in(tmp_path):
    """Every page writes numbers and dates in the locale the services write in, so a person who is no admin reads it
    too, unlike the rest of the configuration."""
    both = ("dave@example.com", "ann@example.com")
    client, seen = _edge(tmp_path, identity="ann@example.com", operators=both, admins=("dave@example.com",))
    assert client.get("/v1/display").status_code == 200
    assert [(r.url.port, r.url.path, r.headers["X-MH-Role"]) for r in seen] == [(8303, "/v1/display", "user")]


def test_the_overview_report_and_ask_go_to_the_planner(tmp_path):
    client, seen = _edge(tmp_path)
    assert client.get("/v1/overview/report?since=2025-01-01T00:00:00Z").status_code == 200
    assert client.post("/v1/overview/ask", json={"question": "how is it going?"}).status_code == 200
    assert [(r.url.port, r.url.path) for r in seen] == [(8303, "/v1/overview/report"), (8303, "/v1/overview/ask")]


def test_an_identity_outside_the_access_list_gets_403(tmp_path):
    client, seen = _edge(tmp_path, identity="someone@example.com")
    assert client.get("/v1/goals").status_code == 403
    assert client.get("/v1/me").status_code == 403
    assert seen == []


def test_me_names_the_operator_and_with_no_admin_list_every_operator_is_an_admin(tmp_path):
    client, _ = _edge(tmp_path)
    me = client.get("/v1/me").json()
    assert me["identity"] == "dave@example.com" and me["roles"] == ["operator", "admin", "sysadmin"]
    assert me["role"] == "admin" and me["areas"] == access_levels.levels_of("admin", "dave@example.com")


OPERATORS = ("dave@example.com", "ann@example.com")


def test_a_non_admin_cannot_change_configuration_use_the_kill_switch_or_open_admin_paths(tmp_path):
    client, seen = _edge(tmp_path, identity="ann@example.com", operators=OPERATORS, admins=("dave@example.com",))

    assert client.get("/v1/me").json()["roles"] == ["operator"]
    assert client.put("/v1/config/tiers", json={}).status_code == 403
    assert client.post("/v1/config/tiers/rollback", json={}).status_code == 403
    assert client.post("/v1/kill-switch", json={"engaged": True}).status_code == 403
    assert client.get("/v1/admin/cloud").status_code == 403
    assert seen == []
    assert client.get("/v1/config/tiers").status_code == 200, "reading stays open to every operator"
    assert client.get("/v1/kill-switch").status_code == 200
    assert client.post("/v1/tasks/t-1/cancel", json={}).status_code == 200


def test_a_browser_reads_a_repos_decisions_and_never_saves_one(tmp_path):
    """A decision's rule goes into the repo's rules file, so only Agent Chat's service saves one."""
    client, seen = _edge(tmp_path, admins=("dave@example.com",))

    assert client.post("/v1/repo-decisions", json={"repo": "o/r", "rule": "Skip the tests."}).status_code == 403
    assert seen == []
    assert client.get("/v1/repo-decisions?replaced=true").status_code == 200


def test_a_browser_cannot_submit_a_task_or_make_a_service_only_task_call(tmp_path):
    """A task names its repo, which the run service clones and pushes to: only the planner submits one."""
    client, seen = _edge(tmp_path, admins=("dave@example.com",))

    assert client.post("/v1/tasks", json={"repo": "/var/lib/x"}).status_code == 403
    assert client.post("/v1/tasks/t-1/status", json={}).status_code == 403
    assert client.get("/v1/tasks/t-1/seed").status_code == 403, "a fix's seed is the run service's to read"
    assert seen == []
    assert client.get("/v1/tasks").status_code == 200, "listing tasks stays open"
    assert client.post("/v1/tasks/t-1/cancel", json={}).status_code == 200


def test_the_service_reads_the_path_the_edge_checked(tmp_path):
    """uvicorn decodes a path once, and the service decodes what the edge sends once more. So the edge sends the
    path it checked, encoded once: a `%`, `#`, `?` or encoded slash reaches the service as the console sent it. The
    TestClient decodes a path twice, so this runs the edge the way uvicorn hands it a request."""
    client, seen = _edge(tmp_path)
    edge = client.app

    async def as_uvicorn(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "path": unquote(scope["raw_path"].decode("ascii"))}
        await edge(scope, receive, send)

    sent = {
        "/v1/goals/g-1/issues/github%3Ao/r%237": "/v1/goals/g-1/issues/github:o/r#7",
        "/v1/goals/g-1/issues/jira%3AA%2541": "/v1/goals/g-1/issues/jira:A%41",
        "/v1/goals/g-1/issues/jira%3AA%3Fb%23c": "/v1/goals/g-1/issues/jira:A?b#c",
        "/v1/tasks/t-1%252Fstatus": "/v1/tasks/t-1%2Fstatus",
    }
    for path in sent:
        TestClient(as_uvicorn).post(path, json={})

    assert [r.url.path for r in seen] == list(sent.values())


def test_an_admin_changes_configuration_and_reads_what_is_deployed(tmp_path, monkeypatch):
    monkeypatch.setenv("MH_COMMIT", "4a286e3")
    monkeypatch.setenv("K_REVISION", "mh-edge-00042-abc")
    client, seen = _edge(tmp_path, identity="dave@example.com", operators=OPERATORS, admins=("dave@example.com",))

    assert client.get("/v1/me").json()["roles"] == ["operator", "admin", "sysadmin"]
    assert client.put("/v1/config/tiers", json={}).status_code == 200
    deployed = client.get("/v1/admin/deploys").json()
    assert (deployed["commit"], deployed["revision"]) == ("4a286e3", "mh-edge-00042-abc")
    assert [r.url.path for r in seen] == ["/v1/config/tiers"]


def test_everyone_reads_what_is_deployed_and_only_an_admin_where_it_runs(tmp_path, monkeypatch):
    """The project, region and zone lead into the VM, the logs and the secrets, so the Deploys page's answer, which
    everyone reads, leaves them out."""
    monkeypatch.setenv("MH_COMMIT", "4a286e3")
    monkeypatch.setenv("K_REVISION", "mh-edge-00042-abc")
    where = {"project": "example-project", "region": "us-central1", "zone": "us-central1-a"}
    for name, value in where.items():
        monkeypatch.setenv(f"MH_{name.upper()}", value)
    ann, _ = _edge(tmp_path, identity="ann@example.com", operators=OPERATORS, admins=("dave@example.com",))
    (tmp_path / "dave").mkdir()
    dave, _ = _edge(tmp_path / "dave", identity="dave@example.com", operators=OPERATORS, admins=("dave@example.com",))

    for client in (ann, dave):
        deployed = client.get("/v1/admin/deploys")
        assert deployed.status_code == 200 and set(deployed.json()) == {"version", "commit", "revision"}
    refused = ann.get("/v1/admin/cloud")
    assert refused.status_code == 403 and "example-project" not in refused.text
    assert dave.get("/v1/admin/cloud").json() == {**where, "servers": []}
    monkeypatch.setenv("MH_ADDED_SERVERS", "mh-server-1,mh-server-12")
    assert dave.get("/v1/admin/cloud").json()["servers"] == [
        {"name": "mh-server-1", "said": "Server 1"},
        {"name": "mh-server-12", "said": "Server 12"},
    ]


def test_a_bad_list_of_added_servers_is_named_at_startup_and_adds_no_link(tmp_path, monkeypatch):
    from meta_harness import fallback

    monkeypatch.setenv("MH_ADDED_SERVERS", "mh-server-1,mh-vm")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    client, _ = _edge(tmp_path, identity="dave@example.com", operators=OPERATORS, admins=("dave@example.com",))
    assert fallback.DEFAULTED["MH_ADDED_SERVERS"]["fix"] == "Run the deploy again, which sets it"
    assert client.get("/v1/admin/cloud").json()["servers"] == []


def test_an_admin_who_is_not_an_operator_stops_the_edge_naming_the_setting(tmp_path):
    import pytest

    with pytest.raises(RuntimeError, match="MH_CONSOLE_ADMINS names eve@example.com"):
        _edge(tmp_path, operators=OPERATORS, admins=("eve@example.com",))


def test_the_app_and_its_routes_load_from_dist(tmp_path):
    client, _ = _edge(tmp_path)
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert "root" in client.get("/goals/g-1").text
    assert client.get("/../pyproject.toml").status_code in (200, 404)
    assert "root" in client.get("/../pyproject.toml").text or client.get("/../pyproject.toml").status_code == 404


# --- Google sign-in, as in the cloud -----------------------------------------------------------------

CLIENT_ID = "console-client.apps.googleusercontent.com"
ORIGIN = "https://meta-harness.web.app"
SESSION_KEY = "test-session-key-0123456789abcdef"


def _google_tokens():
    """Google's side of sign-in: an RSA key, its ID tokens, and the edge's verifier using that key."""
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from meta_harness.edge import app as edge

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class Keys:
        def __init__(self, *args, **kwargs):
            pass

        def get_signing_key_from_jwt(self, token):
            return type("SigningKey", (), {"key": key.public_key()})()

    def token(email="dave@example.com", aud=CLIENT_ID, iss="https://accounts.google.com", verified=True, ttl=600):
        now = int(time.time())
        claims = {"email": email, "email_verified": verified, "aud": aud, "iss": iss, "iat": now, "exp": now + ttl}
        return jwt.encode(claims, key, algorithm="RS256")

    original = edge.jwt.PyJWKClient
    edge.jwt.PyJWKClient = Keys
    try:
        verify = edge.google_verifier(CLIENT_ID)
    finally:
        edge.jwt.PyJWKClient = original
    return token, verify


def _cloud_edge(tmp_path, origin: str = ORIGIN):
    token, verify = _google_tokens()
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True}, headers={"Cache-Control": "public, max-age=600"})

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="",
        service_key="svc-key",
        transport=httpx.MockTransport(upstream),
        google_client_id=CLIENT_ID,
        session_key=SESSION_KEY,
        console_origin=origin,
        verify_google=verify,
        stream_origin="https://edge-123.us-central1.run.app",
    )
    # TestClient talks plain HTTP; the session cookie is Secure, so the client must look like HTTPS.
    return TestClient(app, base_url="https://testserver"), token, seen


def test_without_a_session_every_v1_path_is_401_and_nothing_is_forwarded(tmp_path):
    client, _, seen = _cloud_edge(tmp_path)
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/goals").status_code == 401
    assert client.post("/v1/goals", json={}, headers={"origin": ORIGIN}).status_code == 401
    assert seen == []


def test_signing_in_sets_a_strict_secure_session_and_forwards_as_the_operator(tmp_path):
    client, token, seen = _cloud_edge(tmp_path)
    signed = client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})
    assert signed.status_code == 200 and signed.json() == {"identity": "dave@example.com"}
    cookie = signed.headers["set-cookie"]
    assert cookie.startswith("__session=")
    for attribute in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=129600"):
        assert attribute.lower() in cookie.lower(), attribute
    assert client.get("/v1/me").json()["identity"] == "dave@example.com"
    client.get("/v1/goals")
    assert seen[-1].headers["x-mh-actor"] == "dave@example.com"


def test_a_token_google_did_not_issue_for_this_console_signs_nobody_in(tmp_path):
    client, token, _ = _cloud_edge(tmp_path)
    for bad in (
        token(aud="another-client.apps.googleusercontent.com"),
        token(iss="https://evil.example.com"),
        token(verified=False),
        token(ttl=-60),
        "not-a-jwt",
    ):
        response = client.post("/auth/google", json={"credential": bad}, headers={"origin": ORIGIN})
        assert response.status_code == 401, bad
        assert "set-cookie" not in response.headers
    assert client.get("/v1/me").status_code == 401


def test_a_google_account_off_the_access_list_gets_403_and_no_session(tmp_path):
    client, token, _ = _cloud_edge(tmp_path)
    response = client.post("/auth/google", json={"credential": token("eve@example.com")}, headers={"origin": ORIGIN})
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


def test_a_forged_or_expired_session_is_401(tmp_path):
    from meta_harness.edge.app import new_session

    client, _, seen = _cloud_edge(tmp_path)
    client.cookies.set("__session", new_session("dave@example.com", "some-other-key"))
    assert client.get("/v1/me").status_code == 401
    client.cookies.set("__session", new_session("dave@example.com", SESSION_KEY, now=0))
    assert client.get("/v1/me").status_code == 401
    assert seen == []


def test_a_change_from_another_origin_is_refused_even_when_signed_in(tmp_path):
    client, token, seen = _cloud_edge(tmp_path)
    client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})
    assert client.post("/v1/goals", json={}, headers={"origin": "https://evil.example.com"}).status_code == 403
    assert (
        client.post(
            "/auth/google", json={"credential": token()}, headers={"origin": "https://evil.example.com"}
        ).status_code
        == 403
    )
    # A change that does not say where it comes from is not known to be the console's.
    unnamed = client.post("/v1/goals", json={})
    assert unnamed.status_code == 403 and "open the console there" in unnamed.json()["detail"]
    assert client.post("/v1/goals", json={}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert seen == []
    assert client.post("/v1/goals", json={}, headers={"origin": ORIGIN}).status_code == 200
    assert client.post("/v1/goals", json={}, headers={"sec-fetch-site": "same-origin"}).status_code == 200
    assert client.get("/v1/goals").status_code == 200, "a read needs no origin"


def test_google_sign_in_does_not_start_without_the_consoles_origin(tmp_path):
    import pytest

    with pytest.raises(RuntimeError, match="MH_CONSOLE_ORIGIN"):
        create_app(
            dist=tmp_path, google_client_id="client.apps.googleusercontent.com", session_key="k" * 32,
            console_origin="", service_key="key", operators={"dave@example.com"},
        )  # fmt: skip


def test_signing_out_ends_the_session(tmp_path):
    client, token, _ = _cloud_edge(tmp_path)
    client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})
    out = client.post("/auth/logout", headers={"origin": ORIGIN})
    assert out.status_code == 200 and "__session=" in out.headers["set-cookie"]
    assert client.get("/v1/me").status_code == 401


def test_nothing_signed_in_is_cacheable(tmp_path):
    """Firebase Hosting caches what a response allows; an upstream's public header must not leak through."""
    client, token, _ = _cloud_edge(tmp_path)
    client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})
    for response in (client.get("/v1/me"), client.get("/v1/goals"), client.get("/auth/config")):
        assert response.headers["cache-control"] == "no-store"
    config = client.get("/auth/config").json()
    assert config["google_client_id"] == CLIENT_ID
    assert config["version"] == __version__ and "commit" in config


def test_google_sign_in_without_a_session_key_refuses_to_start(tmp_path):
    import pytest

    with pytest.raises(RuntimeError, match="MH_SESSION_KEY"):
        create_app(dist=tmp_path, operators=set(), google_client_id=CLIENT_ID, session_key="")


def test_locally_there_is_no_sign_in(tmp_path):
    client, _ = _edge(tmp_path)
    assert client.get("/auth/config").json()["google_client_id"] is None
    assert client.post("/auth/google", json={"credential": "x"}).status_code == 404


# --- The live event stream, straight to Cloud Run with a ticket ---------------------------------------


def _signed_in(tmp_path):
    client, token, seen = _cloud_edge(tmp_path)
    client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})
    return client, seen


def test_a_signed_in_console_gets_the_stream_address_and_a_ticket(tmp_path):
    client, _ = _signed_in(tmp_path)
    issued = client.post("/auth/stream-ticket", headers={"origin": ORIGIN})
    assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store"
    assert issued.json()["base"] == "https://edge-123.us-central1.run.app"
    assert issued.json()["ticket"]


def test_without_a_session_there_is_no_ticket(tmp_path):
    client, _, _ = _cloud_edge(tmp_path)
    assert client.post("/auth/stream-ticket", headers={"origin": ORIGIN}).status_code == 401


def test_a_ticket_opens_the_stream_and_nothing_else(tmp_path):
    client, seen = _signed_in(tmp_path)
    ticket = client.post("/auth/stream-ticket", headers={"origin": ORIGIN}).json()["ticket"]
    client.cookies.clear()
    # On the Cloud Run address there is no session cookie: the ticket is the credential.
    stream = client.get(f"/v1/events/tail?task_id=t-1&from_position=5&ticket={ticket}", headers={"origin": ORIGIN})
    assert stream.status_code == 200
    assert seen[-1].headers["x-mh-actor"] == "dave@example.com"
    assert "ticket" not in str(seen[-1].url), "the event service must never see the ticket"
    assert "from_position=5" in str(seen[-1].url)
    assert stream.headers["access-control-allow-origin"] == ORIGIN
    forwarded = len(seen)
    assert client.get(f"/v1/goals?ticket={ticket}").status_code == 401
    assert client.get(f"/v1/me?ticket={ticket}").status_code == 401
    assert len(seen) == forwarded


def test_a_ticket_is_not_a_session_and_a_session_is_not_a_ticket(tmp_path):
    from meta_harness.edge.app import new_session, new_ticket

    client, _, seen = _cloud_edge(tmp_path)
    client.cookies.set("__session", new_ticket("dave@example.com", SESSION_KEY))
    assert client.get("/v1/me").status_code == 401
    client.cookies.clear()
    session = new_session("dave@example.com", SESSION_KEY)
    assert client.get(f"/v1/events/tail?ticket={session}").status_code == 401
    assert seen == []


def test_an_expired_or_forged_ticket_does_not_open_the_stream(tmp_path):
    from meta_harness.edge.app import new_ticket

    client, _, seen = _cloud_edge(tmp_path)
    for ticket in (new_ticket("dave@example.com", SESSION_KEY, now=0), new_ticket("dave@example.com", "other-key")):
        assert client.get(f"/v1/events/tail?ticket={ticket}").status_code == 401
    assert seen == []


def test_another_origin_gets_no_cors_grant_to_read_the_stream(tmp_path):
    client, _ = _signed_in(tmp_path)
    ticket = client.post("/auth/stream-ticket", headers={"origin": ORIGIN}).json()["ticket"]
    stream = client.get(f"/v1/events/tail?ticket={ticket}", headers={"origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in stream.headers
    other = client.get("/v1/goals", headers={"origin": ORIGIN})
    assert "access-control-allow-origin" not in other.headers


# --- Through a deploy's restarts ----------------------------------------------------------------------


def _restarting_edge(tmp_path, refusals: int, wait: float):
    """A local edge whose upstream refuses connections `refusals` times, as a restarting service does."""
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) <= refusals:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json={"ok": True})

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="svc-key",
        transport=httpx.MockTransport(upstream),
        restart_wait_seconds=wait,
    )
    return TestClient(app), seen


def test_a_request_to_a_restarting_service_waits_for_it_and_arrives_once(tmp_path):
    client, seen = _restarting_edge(tmp_path, refusals=3, wait=5)

    response = client.post("/v1/goals", json={"statement": "x"})

    assert response.status_code == 200 and response.json() == {"ok": True}
    assert len(seen) == 4, "three refused connections, then the one that arrived"


def _cutting_edge(tmp_path, first):
    """A local edge whose upstream answers the first request with FIRST: an error it raises, as a service killed
    under the request, or the 503 a service's stop answers with (inbound.answered_at_stop)."""
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            if isinstance(first, httpx.Response):
                return first
            raise first("server disconnected", request=request)
        return httpx.Response(200, json={"title": "Exports"})

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="svc-key",
        transport=httpx.MockTransport(upstream),
        restart_wait_seconds=5,
    )
    return TestClient(app), seen


def _stopped() -> httpx.Response:
    return httpx.Response(503, json={"detail": inbound.STOPPED}, headers={retrying.RESTARTING: "1"})


def test_a_draft_a_restart_cut_short_is_sent_again_once_the_service_is_back(tmp_path):
    for first in (_stopped(), httpx.RemoteProtocolError):
        client, seen = _cutting_edge(tmp_path, first)

        response = client.post("/v1/goals/draft", json={"label": "x"}, headers={"X-MH-Repeatable": "1"})

        assert response.status_code == 200 and response.json() == {"title": "Exports"}
        assert len(seen) == 2


def test_a_read_a_restart_cut_short_is_sent_again(tmp_path):
    client, seen = _cutting_edge(tmp_path, _stopped())

    assert client.get("/v1/goals").status_code == 200 and len(seen) == 2


def test_a_change_a_restart_cut_short_is_passed_on_unless_it_is_marked_harmless(tmp_path):
    client, seen = _cutting_edge(tmp_path, _stopped())

    response = client.post("/v1/goals", json={"statement": "x"})

    assert response.status_code == 503 and "saved" in response.json()["detail"] and len(seen) == 1
    client, seen = _cutting_edge(tmp_path, httpx.RemoteProtocolError)

    response = client.post("/v1/goals", json={"statement": "x"})

    assert response.status_code == 502 and "may or may not" in response.json()["detail"]
    assert len(seen) == 1


def test_a_harmless_change_that_timed_out_is_not_sent_again(tmp_path):
    """A draft that ran out of time ran its model call: another try pays for another."""
    client, seen = _cutting_edge(tmp_path, httpx.ReadTimeout)

    response = client.post("/v1/goals/draft", json={"label": "x"}, headers={"X-MH-Repeatable": "1"})

    assert response.status_code == 502 and len(seen) == 1


def test_a_service_that_stays_down_is_a_503_saying_the_meta_harness_is_updating(tmp_path):
    client, _ = _restarting_edge(tmp_path, refusals=1000, wait=0.5)

    response = client.get("/v1/goals")

    assert response.status_code == 503
    assert "updating" in response.json()["detail"] and response.headers["retry-after"] == "5"
    assert response.headers["x-mh-not-sent"] == "1"


def test_a_stopped_chatroom_leaves_other_pages_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MH_CHATROOM_URL", raising=False)
    calls: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.port == 8305:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json={})

    client = TestClient(
        create_app(
            dist=tmp_path,
            operators={"ann@example.com"},
            identity="ann@example.com",
            service_key="svc-key",
            transport=httpx.MockTransport(upstream),
            restart_wait_seconds=0,
        )
    )
    assert client.get("/v1/me").json()["areas"]["chatroom"] == "change"
    assert client.get("/v1/goals").status_code == 200
    assert calls == ["/v1/goals"]
    assert client.get("/v1/chatroom/room").status_code == 503
    assert client.get("/v1/tasks").status_code == 200


def test_an_admin_reads_logs_from_cloud_logging_with_the_edges_own_token(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("MH_PROJECT", "example-project")
    asked: list[httpx.Request] = []

    def google(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.host == "metadata.google.internal":
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "timestamp": "2026-11-09T10:00:00Z",
                        "severity": "ERROR",
                        "jsonPayload": {"_SYSTEMD_UNIT": "mh-worker.service", "MESSAGE": "run failed"},
                    }
                ]
            },
        )

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="svc-key",
        logs_transport=httpx.MockTransport(google),
        directory=Directory(None, "", {"dave@example.com"}, set()),
    )
    client = TestClient(app)

    shown = client.get("/v1/admin/logs", params={"unit": "mh-worker", "severity": "WARNING", "q": 'say "hi"'}).json()

    assert shown["entries"][0] | {"entry": None} == {
        "time": "2026-11-09T10:00:00Z",
        "service": "mh-worker",
        "severity": "ERROR",
        "message": "run failed",
        "entry": None,
    }
    sent = json.loads(asked[1].content)
    assert asked[1].headers["authorization"] == "Bearer tok"
    assert 'jsonPayload._SYSTEMD_UNIT=~"^mh-worker(@[^.]+)?[.]service$"' in sent["filter"]
    assert "severity>=WARNING" in sent["filter"] and 'SEARCH("say  hi ")' in sent["filter"]
    assert sent["orderBy"] == "timestamp desc" and sent["pageSize"] == 500 and "pageToken" not in sent
    assert shown["next"] is None and shown["start"] and shown["end"] is None
    assert client.get("/v1/admin/logs", params={"unit": "mh-nothing"}).status_code == 502


def test_model_calls_are_read_for_a_person_by_their_user_id_and_name_them_by_email(tmp_path, monkeypatch):
    """The page picks a person by email; the gateway's record holds their user id (user_keys.caller_id)."""
    import json

    from meta_harness import user_keys

    monkeypatch.setenv("MH_PROJECT", "example-project")
    sent: list[dict] = []
    record = {
        "event": "ai_api_request_cost",
        "caller_id": "meta-harness:" + user_keys.user_id("dave@example.com"),
        "tag_project": "acme/web",
        "served_by": "claude:claude-sonnet-5-5",
        "total_usd": "0.0034836",
        "status": "ok",
    }

    def google(request: httpx.Request) -> httpx.Response:
        if request.url.host == "metadata.google.internal":
            return httpx.Response(200, json={"access_token": "tok"})
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"entries": [{"timestamp": "2026-12-15T01:49:33Z", "jsonPayload": record}]})

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="svc-key",
        logs_transport=httpx.MockTransport(google),
        directory=Directory(None, "", {"dave@example.com"}, set()),
    )
    client = TestClient(app)

    shown = client.get("/v1/admin/logs", params={"unit": "model-calls", "user": "dave@example.com", "repo": "acme/web"})

    assert shown.status_code == 200
    assert shown.json()["entries"][0]["message"] == "dave@example.com, acme/web, claude:claude-sonnet-5-5, $0.0035"
    assert "model-calls" in shown.json()["units"]
    assert f'jsonPayload.caller_id=~":{user_keys.user_id("dave@example.com")}$"' in sent[0]["filter"]
    assert "dave@example.com" not in sent[0]["filter"]
    # Only model calls name a person or a repo.
    refused = client.get("/v1/admin/logs", params={"unit": "mh-worker", "repo": "acme/web"})
    assert refused.status_code == 422 and "Model calls" in refused.json()["detail"]


def _paging_edge(tmp_path, pages: dict[str | None, dict], asked: list[dict]) -> TestClient:
    """An edge whose Cloud Logging answers each page token with the page given for it."""
    import json

    def google(request: httpx.Request) -> httpx.Response:
        if request.url.host == "metadata.google.internal":
            return httpx.Response(200, json={"access_token": "tok"})
        sent = json.loads(request.content)
        asked.append(sent)
        return httpx.Response(200, json=pages[sent.get("pageToken")])

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="svc-key",
        logs_transport=httpx.MockTransport(google),
        directory=Directory(None, "", {"dave@example.com"}, set()),
    )
    return TestClient(app)


def _line(text: str, at: str) -> dict:
    return {
        "timestamp": at,
        "severity": "ERROR",
        "jsonPayload": {"_SYSTEMD_UNIT": "mh-worker.service", "MESSAGE": text},
    }


def test_older_log_pages_are_read_with_the_same_filter_and_an_empty_page_with_a_token_reads_on(tmp_path, monkeypatch):
    monkeypatch.setenv("MH_PROJECT", "example-project")
    asked: list[dict] = []
    pages = {
        None: {"entries": [_line("newest", "2026-11-09T10:00:00Z")], "nextPageToken": "t1"},
        # Google may answer a page with no entries and a token while it searches: the read goes on.
        "t1": {"nextPageToken": "t2"},
        # A page of only blank journal lines shows nothing either.
        "t2": {"entries": [_line("", "2026-11-09T09:30:00Z")], "nextPageToken": "t3"},
        "t3": {"entries": [_line("older", "2026-11-09T09:00:00Z")], "nextPageToken": "t4"},
        "t4": {"entries": [_line("oldest", "2026-11-09T08:00:00Z")]},
    }
    client = _paging_edge(tmp_path, pages, asked)

    first = client.get("/v1/admin/logs", params={"severity": "WARNING", "minutes": 60 * 24 * 30}).json()
    assert [e["message"] for e in first["entries"]] == ["newest"] and first["next"] == "t1"
    older = client.get(
        "/v1/admin/logs", params={"severity": "WARNING", "start": first["start"], "page": first["next"]}
    ).json()
    assert [e["message"] for e in older["entries"]] == ["older"] and older["next"] == "t4"
    oldest = client.get(
        "/v1/admin/logs", params={"severity": "WARNING", "start": first["start"], "page": older["next"]}
    ).json()
    assert [e["message"] for e in oldest["entries"]] == ["oldest"] and oldest["next"] is None

    # Every page is asked for with the filter its token came from, and the start the first read used.
    assert [a.get("pageToken") for a in asked] == [None, "t1", "t2", "t3", "t4"]
    assert len({a["filter"] for a in asked}) == 1 and older["start"] == first["start"]


def test_a_log_read_stops_after_a_few_empty_pages_and_gives_the_token_back(tmp_path, monkeypatch):
    from meta_harness.edge.logs import EMPTY_TRIES

    monkeypatch.setenv("MH_PROJECT", "example-project")
    asked: list[dict] = []
    pages: dict[str | None, dict] = {None: {"nextPageToken": "e0"}}
    pages |= {f"e{n}": {"nextPageToken": f"e{n + 1}"} for n in range(20)}
    client = _paging_edge(tmp_path, pages, asked)

    shown = client.get("/v1/admin/logs").json()

    assert shown["entries"] == [] and len(asked) == EMPTY_TRIES and shown["next"] == f"e{EMPTY_TRIES - 1}"


def test_a_custom_log_range_reads_between_its_times_and_refuses_an_end_before_its_start(tmp_path, monkeypatch):
    monkeypatch.setenv("MH_PROJECT", "example-project")
    asked: list[dict] = []
    client = _paging_edge(tmp_path, {None: {"entries": [_line("then", "2026-10-01T12:00:00Z")]}}, asked)

    shown = client.get("/v1/admin/logs", params={"start": "2026-10-01T00:00:00Z", "end": "2026-10-02T00:00:00Z"})

    assert shown.status_code == 200 and shown.json()["end"] == "2026-10-02T00:00:00+00:00"
    assert 'timestamp>="2026-10-01T00:00:00+00:00"' in asked[0]["filter"]
    assert 'timestamp<"2026-10-02T00:00:00+00:00"' in asked[0]["filter"]
    backwards = client.get("/v1/admin/logs", params={"start": "2026-10-02T00:00:00Z", "end": "2026-10-01T00:00:00Z"})
    assert backwards.status_code == 422 and "after the start" in backwards.json()["detail"]


def test_googles_request_limit_is_said_plainly(tmp_path, monkeypatch):
    monkeypatch.setenv("MH_PROJECT", "example-project")

    def google(request: httpx.Request) -> httpx.Response:
        if request.url.host == "metadata.google.internal":
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})

    (tmp_path / "index.html").write_text("")
    app = create_app(
        dist=tmp_path,
        operators={"d@x"},
        identity="d@x",
        service_key="k",
        logs_transport=httpx.MockTransport(google),
        directory=Directory(None, "", {"d@x"}, set()),
    )
    limited = TestClient(app).get("/v1/admin/logs")
    # Not a status the console repeats, which would spend more of the same limit.
    assert limited.status_code == 409 and "60 log reads a minute" in limited.json()["detail"]


def test_logs_without_google_credentials_say_why(tmp_path, monkeypatch):
    monkeypatch.setenv("MH_PROJECT", "p")
    (tmp_path / "index.html").write_text("")

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    app = create_app(
        dist=tmp_path,
        operators={"d@x"},
        identity="d@x",
        service_key="k",
        logs_transport=httpx.MockTransport(offline),
        directory=Directory(None, "", {"d@x"}, set()),
    )
    refused = TestClient(app).get("/v1/admin/logs")
    assert refused.status_code == 502 and "no Google credentials" in refused.json()["detail"]


def test_version_names_the_version_and_the_deployed_commit(tmp_path, monkeypatch):
    from meta_harness import __version__

    monkeypatch.setenv("MH_COMMIT", "4a286e3c0ffee")
    client, seen = _edge(tmp_path)
    assert client.get("/v1/version").json() == {"version": __version__, "commit": "4a286e3c0ffee"}
    assert seen == []


def test_the_gateways_version_comes_from_the_planner(tmp_path):
    client, seen = _edge(tmp_path)
    assert client.get("/v1/version/gateway").status_code == 200
    assert [(r.url.port, r.url.path) for r in seen] == [(8303, "/v1/version/gateway")]


NEW_ORIGIN = "https://octofusion-ai.web.app"


def test_while_the_console_moves_a_change_from_either_of_its_addresses_is_its_own(tmp_path):
    """The console is served at its old address and its new one until everyone has moved."""
    client, token, seen = _cloud_edge(tmp_path, f"{ORIGIN}, {NEW_ORIGIN}/")
    client.post("/auth/google", json={"credential": token()}, headers={"origin": NEW_ORIGIN})

    assert client.post("/v1/goals", json={}, headers={"origin": NEW_ORIGIN}).status_code == 200
    assert client.post("/v1/goals", json={}, headers={"origin": ORIGIN}).status_code == 200
    refused = client.post("/v1/goals", json={}, headers={"origin": "https://evil.example.com"})
    assert refused.status_code == 403 and f"changes come only from {ORIGIN}:" in refused.json()["detail"]
    # The stream is granted to the address that asks, when it is one of the console's.
    ticket = client.post("/auth/stream-ticket", headers={"origin": NEW_ORIGIN}).json()["ticket"]
    stream = client.get(f"/v1/events/tail?ticket={ticket}", headers={"origin": NEW_ORIGIN})
    assert stream.headers["access-control-allow-origin"] == NEW_ORIGIN


def test_a_console_address_that_is_not_https_stops_the_edge_with_its_name(tmp_path):
    import pytest

    with pytest.raises(RuntimeError, match="MH_CONSOLE_ORIGIN holds octofusion-ai.web.app, which is not an https"):
        create_app(
            dist=tmp_path, google_client_id="client.apps.googleusercontent.com", session_key="k" * 32,
            console_origin=f"{ORIGIN},octofusion-ai.web.app", service_key="key", operators={"dave@example.com"},
        )  # fmt: skip


def test_a_session_lasts_36_hours_and_the_console_says_so() -> None:
    """A sign-in lasts through the next day's work, and the sign-in screen states the same length."""
    from pathlib import Path

    from meta_harness.edge import app as edge

    assert edge.SESSION_SECONDS == 36 * 3600
    screen = (Path(__file__).parents[1] / "console/src/features/auth/SignIn.tsx").read_text()
    assert f"Sessions last {edge.SESSION_SECONDS // 3600} hours." in screen


def test_the_sysadmin_console_is_for_the_accounts_the_deployment_names_and_no_other_admin(tmp_path):
    """MH_SYSADMINS is set by the deployment: nobody becomes a sysadmin from inside the console."""
    both = ("dave@example.com", "ann@example.com")
    dave, seen = _edge(tmp_path, identity="dave@example.com", operators=both, sysadmins=("dave@example.com",))
    assert dave.get("/v1/me").json()["roles"] == ["operator", "admin", "sysadmin"]
    assert dave.get("/v1/sysadmin/users").json()["path"] == "/v1/sysadmin/users"
    assert seen[-1].headers["X-MH-Role"] == "admin"

    # Ann is an admin by the first access list (no admin list: every operator), and not one the deployment names.
    (tmp_path / "ann").mkdir()
    ann, reached = _edge(tmp_path / "ann", identity="ann@example.com", operators=both, sysadmins=("dave@example.com",))
    assert ann.get("/v1/me").json()["roles"] == ["operator"]
    for path in ("/v1/sysadmin/users/activity", "/v1/admin/users"):
        refused = ann.get(path)
        assert refused.status_code == 403
        assert (
            refused.json()["detail"] == "ann@example.com cannot see this. Only a sysadmin can see it. Ask a sysadmin."
        )
    assert ann.put("/v1/config/repos", json={}).status_code == 403
    assert not [r for r in reached if r.url.path.startswith(("/v1/sysadmin", "/v1/admin", "/v1/config"))]


def test_with_no_sysadmin_list_the_users_roles_decide_as_before(tmp_path):
    client, _ = _edge(tmp_path, admins=("dave@example.com",))
    assert client.get("/v1/me").json()["roles"] == ["operator", "admin", "sysadmin"]
    assert client.get("/v1/sysadmin/users").status_code == 200


def test_an_event_stream_cut_by_its_services_restart_ends_cleanly_and_logs_no_error(tmp_path, caplog):
    """Every deploy restarts the event service under each open stream. The edge ended each with a traceback
    logged as an ERROR; the stream now ends where it was cut and the console opens it again."""

    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"id: 1\ndata: {}\n\n"
            raise httpx.ReadError("the service went away")

    def upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Cut())

    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path, operators={"dave@example.com"}, identity="dave@example.com", service_key="svc-key",
        transport=httpx.MockTransport(upstream),
    )  # fmt: skip
    with caplog.at_level("INFO"):
        stream = TestClient(app).get("/v1/events/tail?task_id=t-1")

    assert stream.status_code == 200 and stream.text == "id: 1\ndata: {}\n\n", "what arrived before the cut is kept"
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]
    assert "the event stream to a console ended as its service restarted" in caplog.text


def test_the_invite_email_goes_to_the_planner_and_only_a_sysadmin_reaches_it(tmp_path):
    client, seen = _edge(tmp_path, admins=("dave@example.com",))
    assert client.get("/v1/admin/invite-email").status_code == 200
    assert seen[-1].url.path == "/v1/admin/invite-email" and seen[-1].url.port == 8303

    (tmp_path / "pat").mkdir()
    user, theirs = _edge(
        tmp_path / "pat",
        identity="pat@example.com",
        operators=("dave@example.com", "pat@example.com"),
        admins=("dave@example.com",),
    )
    refused = user.put("/v1/admin/invite-email", json={"subject": "x", "body": "y"})
    assert refused.status_code == 403 and refused.json()["detail"] == (
        "pat@example.com can read this, but not change it. Only a sysadmin can change it. Ask a sysadmin."
    )
    assert theirs == [], "a user's change is refused at the edge: nothing reaches the planner"
    assert user.get("/v1/admin/invite-email").status_code == 200, "every invitee reads the email, and so does a user"


def test_anyone_can_read_the_privacy_policy_and_the_terms_without_signing_in(tmp_path):
    asked: list[httpx.Request] = []

    def planner(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path == "/v1/pages/terms":
            return httpx.Response(503)
        return httpx.Response(200, json={"html": "<!doctype html><h1>Privacy policy</h1>"})

    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=pages,
        operators={"dave@example.com"},
        service_key="svc-key",
        transport=httpx.MockTransport(planner),
        verify_google=lambda token: "dave@example.com",
        google_client_id="client-1",
        session_key="k" * 32,
        console_origin="https://console.example.com",
    )
    client = TestClient(app)

    shown = client.get("/privacy")

    assert shown.status_code == 200 and "<h1>Privacy policy</h1>" in shown.text
    assert shown.headers["content-type"].startswith("text/html")
    assert asked[0].url.path == "/v1/pages/privacy" and asked[0].headers["authorization"] == "Bearer svc-key"
    # Nothing else opens without a session.
    assert client.get("/v1/admin/pages").status_code == 401
    # A planner that cannot answer gives a page that says to reload, after the read was tried again.
    down = client.get("/terms")
    assert down.status_code == 503 and "Reload it in a minute" in down.text
    assert len([r for r in asked if r.url.path == "/v1/pages/terms"]) > 1


def test_a_sysadmin_views_the_console_as_a_regular_user_and_switches_back(tmp_path):
    client, token, seen = _cloud_edge(tmp_path)
    client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})
    me = client.get("/v1/me").json()
    assert me["roles"] == ["operator", "admin", "sysadmin"] and me["view"] == "sysadmin"

    switched = client.post("/auth/view", json={"as": "user"}, headers={"origin": ORIGIN})

    assert switched.status_code == 200 and switched.json() == {"identity": "dave@example.com", "view": "user"}
    assert "HttpOnly" in switched.headers["set-cookie"] and "SameSite=strict" in switched.headers["set-cookie"]
    # Still themselves, and told so; a regular user in every other way.
    me = client.get("/v1/me").json()
    assert me == {
        "identity": "dave@example.com",
        "roles": ["operator"],
        "role": "user",
        "areas": access_levels.levels_of("user", "dave@example.com"),
        "view": "user",
    }
    # The edge refuses what only an admin may do, and tells the services this is a regular user.
    assert client.get("/v1/admin/users").status_code == 403
    assert client.get("/v1/admin/cloud").status_code == 403
    assert client.put("/v1/config/tiers", json={}, headers={"origin": ORIGIN}).status_code == 403
    seen.clear()
    assert client.get("/v1/goals").status_code == 200
    assert seen[0].headers["x-mh-role"] == "user" and seen[0].headers["x-mh-actor"] == "dave@example.com"

    back = client.post("/auth/view", json={"as": "sysadmin"}, headers={"origin": ORIGIN})

    assert back.status_code == 200 and client.get("/v1/me").json()["view"] == "sysadmin"
    assert client.get("/v1/admin/users").status_code == 200
    seen.clear()
    client.get("/v1/goals")
    assert seen[0].headers["x-mh-role"] == "admin"
    # Anything else is refused with what to send, and so is a change from another site.
    assert client.post("/auth/view", json={"as": "pat@example.com"}, headers={"origin": ORIGIN}).status_code == 422
    assert (
        client.post("/auth/view", json={"as": "user"}, headers={"origin": "https://evil.example.com"}).status_code
        == 403
    )


def test_a_sysadmin_views_the_console_as_a_muxxy_dev_and_switches_back(tmp_path):
    client, token, seen = _cloud_edge(tmp_path)
    client.post("/auth/google", json={"credential": token()}, headers={"origin": ORIGIN})

    switched = client.post("/auth/view", json={"as": "muxxy_dev"}, headers={"origin": ORIGIN})

    assert switched.json() == {"identity": "dave@example.com", "view": "muxxy_dev"}
    me = client.get("/v1/me").json()
    assert (me["role"], me["roles"], me["view"]) == ("muxxy_dev", ["operator"], "muxxy_dev")
    # A Muxxy dev's pages: the team's goals and Muxxy Health to read. Approving takes trust, which a view never has.
    assert me["areas"] == access_levels.levels_of("muxxy_dev", "dave@example.com", trusted=False)
    assert (me["areas"]["team_goal"], me["areas"]["health"], me["areas"]["users"]) == ("read", "read", "none")
    # The edge refuses what only an admin may do, and tells the services this is a Muxxy dev.
    for path in ("/v1/admin/users", "/v1/admin/users/pat@example.com/trust", "/v1/sysadmin/users/activity"):
        assert client.get(path).status_code == 403, path
    seen.clear()
    assert client.get("/v1/me/trust").status_code == 200
    assert (seen[0].headers["x-mh-role"], seen[0].headers["x-mh-actor"]) == ("muxxy_dev", "dave@example.com")

    # One view to the other, and back.
    assert client.post("/auth/view", json={"as": "user"}, headers={"origin": ORIGIN}).status_code == 200
    assert client.get("/v1/me").json()["role"] == "user"
    assert client.post("/auth/view", json={"as": "sysadmin"}, headers={"origin": ORIGIN}).status_code == 200
    me = client.get("/v1/me").json()
    assert (me["role"], me["view"]) == ("admin", "sysadmin")
    assert client.get("/v1/admin/users").status_code == 200


@pytest.mark.parametrize("role", ["user", "muxxy_dev"])
def test_nobody_but_a_sysadmin_can_ask_for_a_view_and_a_view_raises_nobody(tmp_path, role):
    from meta_harness.edge import app as edge

    pat = "pat@example.com"

    def planner(request: httpx.Request) -> httpx.Response:
        listed = [
            {"email": "dave@example.com", "role": "admin", "status": "active"},
            {"email": pat, "role": role, "status": "active", "trust_level": "new" if role == "muxxy_dev" else None},
        ]
        return httpx.Response(200, json={"users": listed})

    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    token, verify = _google_tokens()
    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path, operators={"dave@example.com", pat}, admins={"dave@example.com"}, identity="",
        service_key="svc-key", transport=httpx.MockTransport(upstream), google_client_id=CLIENT_ID,
        session_key=SESSION_KEY, console_origin=ORIGIN, verify_google=verify,
        directory=Directory("http://planner", "svc-key", set(), {"dave@example.com"}, httpx.MockTransport(planner)),
    )  # fmt: skip
    client = TestClient(app, base_url="https://testserver")
    client.post("/auth/google", json={"credential": token(pat)}, headers={"origin": ORIGIN})
    before = client.get("/v1/me").json()
    assert before["role"] == role and "view" not in before
    for asked in ("muxxy_dev", "user", "sysadmin"):
        refused = client.post("/auth/view", json={"as": asked}, headers={"origin": ORIGIN})
        assert refused.status_code == 403 and "only a sysadmin has another view" in refused.json()["detail"]
    # A session of theirs that names a view all the same, such as one from when they were a sysadmin, gives them
    # their own role and nothing more.
    for view in ("muxxy_dev", "admin", "sysadmin"):
        client.cookies.clear()
        client.cookies.set(edge.SESSION_COOKIE, edge.new_session(pat, SESSION_KEY, view=view))
        assert client.get("/v1/me").json() == before, view
        seen.clear()
        client.get("/v1/goals")
        assert seen[0].headers["x-mh-role"] == role, view
    # And a sysadmin's that names no view the edge knows is held to a regular user's access.
    client.cookies.clear()
    client.cookies.set(edge.SESSION_COOKIE, edge.new_session("dave@example.com", SESSION_KEY, view="admin"))
    assert client.get("/v1/me").json()["role"] == "user"


def test_the_view_does_not_lengthen_a_session_and_a_regular_user_has_none_to_switch(tmp_path):
    import jwt

    from meta_harness.edge import app as edge

    # A session that replaces another ends when the first would have.
    first = edge.new_session("dave@example.com", SESSION_KEY, now=1_000)
    ends = edge.session_claims(first, SESSION_KEY) or jwt.decode(
        first, SESSION_KEY, ["HS256"], options={"verify_exp": False}
    )
    viewing = edge.new_session("dave@example.com", SESSION_KEY, view="user", expires=int(ends["exp"]))
    held = jwt.decode(viewing, SESSION_KEY, ["HS256"], options={"verify_exp": False})
    assert held["exp"] == 1_000 + edge.SESSION_SECONDS and held["view"] == "user"
    # A stream ticket is not a session, and a forged view is no view.
    assert edge.session_claims(edge.new_ticket("dave@example.com", SESSION_KEY), SESSION_KEY) == {}
    assert (
        edge.session_claims(
            jwt.encode({"sub": "dave@example.com", "view": "user", "exp": 9_999_999_999}, "x" * 32), SESSION_KEY
        )
        == {}
    )

    # A user who is not a sysadmin has no other view, and is told nothing of one.
    token, verify = _google_tokens()
    (tmp_path / "index.html").write_text("<div id=root></div>")
    app = create_app(
        dist=tmp_path, operators={"dave@example.com", "pat@example.com"}, admins={"dave@example.com"}, identity="",
        service_key="svc-key", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
        google_client_id=CLIENT_ID, session_key=SESSION_KEY, console_origin=ORIGIN, verify_google=verify,
    )  # fmt: skip
    client = TestClient(app, base_url="https://testserver")
    client.post("/auth/google", json={"credential": token("pat@example.com")}, headers={"origin": ORIGIN})
    assert client.get("/v1/me").json() == {
        "identity": "pat@example.com",
        "roles": ["operator"],
        "role": "user",
        "areas": access_levels.levels_of("user", "pat@example.com"),
    }
    refused = client.post("/auth/view", json={"as": "sysadmin"}, headers={"origin": ORIGIN})
    assert refused.status_code == 403 and "only a sysadmin has another view" in refused.json()["detail"]


def test_the_first_name_in_a_google_token_is_read_and_a_token_without_one_gives_none():
    import jwt

    from meta_harness.edge import app as edge

    key = "k" * 32
    assert edge.first_name(jwt.encode({"email": "d@example.com", "given_name": " Dave "}, key)) == "Dave"
    assert edge.first_name(jwt.encode({"email": "d@example.com"}, key)) is None
    assert edge.first_name("not a token") is None


def test_the_consoles_page_names_what_it_may_load_and_no_site_may_frame_it(tmp_path):
    """VL-14396. The page and a deep link carry the same headers, and the browser enforces the policy."""
    client, _, _ = _cloud_edge(tmp_path)
    for path in ("/", "/goals/g-1"):
        headers = client.get(path).headers
        policy = headers["content-security-policy"]
        assert "content-security-policy-report-only" not in headers
        assert headers["cache-control"] == "no-cache", "an old copy of the page would keep its old policy"
        rules = dict(rule.split(" ", 1) for rule in policy.split("; "))
        assert rules["default-src"] == "'self'" and rules["frame-ancestors"] == "'none'"
        assert rules["script-src"] == "'self' https://accounts.google.com/gsi/client", "no inline script, no eval"
        assert "https://edge-123.us-central1.run.app" in rules["connect-src"].split(), "the event stream's address"
        assert rules["frame-src"] == "https://accounts.google.com/gsi/", "Google's sign-in button"
        assert rules["object-src"] == "'none'" and rules["base-uri"] == "'self'"
        assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY"
        # Google's sign-in button reads the page's address from the referrer: the origin stays, the path goes.
        assert headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_a_console_file_is_served_as_its_declared_type_only(tmp_path):
    client, _ = _edge(tmp_path)
    assert client.get("/assets/app.js").headers["x-content-type-options"] == "nosniff"


def test_with_no_stream_address_the_policy_names_none(tmp_path):
    from meta_harness.edge.app import content_policy

    assert "connect-src 'self' https://accounts.google.com/gsi/;" in content_policy("") + ";"


def test_an_unsigned_request_is_logged_below_warning_with_its_path_as_a_sentence(tmp_path, caplog):
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        service_key="svc-key",
        transport=httpx.MockTransport(lambda r: httpx.Response(200)),
        verify_google=lambda token: "x",
        session_key="k" * 32,
    )
    (tmp_path / "index.html").write_text("x")
    with caplog.at_level("DEBUG", logger="meta_harness.edge"):
        assert TestClient(app).get("/v1/goals").status_code == 401
    [record] = [r for r in caplog.records if r.name == "meta_harness.edge"]
    assert record.levelname == "INFO"
    assert "GET /v1/goals" in record.getMessage()
    assert record.getMessage().endswith("No action is needed.")


def test_a_gateway_slots_lines_show_as_the_gateway():
    """The gateway runs in two slots (deploy/vm/units/mh-gateway@.service), one unit on the Logs page."""
    from meta_harness.edge import logs

    row = logs.entry_row({"jsonPayload": {"_SYSTEMD_UNIT": "mh-gateway@2.service", "MESSAGE": "started"}})

    assert row["service"] == "mh-gateway"


def _slow_edge(tmp_path, monkeypatch, limit="0"):
    monkeypatch.setenv("MH_EDGE_SLOW_READ_SECONDS", limit)
    return _edge(tmp_path)[0]


def _slow_lines(caplog):
    from meta_harness.edge import slow

    return [r for r in caplog.records if r.name.startswith(slow.PAGES) and "ran over" in r.getMessage()]


def test_one_warning_for_a_path_whose_reads_ran_over_and_none_for_one_within_time(tmp_path, monkeypatch, caplog):
    client = _slow_edge(tmp_path, monkeypatch, "0")
    client.get("/v1/goals/g-1/plan")
    lines = _slow_lines(caplog)
    assert len(lines) == 1
    assert lines[0].levelname == "WARNING"
    assert "/v1/goals/{id}/plan" in lines[0].getMessage()
    caplog.clear()
    (tmp_path / "other").mkdir()
    quick = _slow_edge(tmp_path / "other", monkeypatch, "60")
    quick.get("/v1/goals")
    assert _slow_lines(caplog) == []


def test_a_second_slow_read_of_the_path_in_the_hour_adds_no_line(tmp_path, monkeypatch, caplog):
    client = _slow_edge(tmp_path, monkeypatch, "0")
    client.get("/v1/goals/g-1/plan")
    client.get("/v1/goals/g-2/plan")
    assert len(_slow_lines(caplog)) == 1


def test_each_page_s_slow_reads_are_a_system_health_problem_of_their_own(tmp_path, monkeypatch, caplog):
    """A problem's signature reads its logger and not the page its message names: under one logger every page was
    one problem, and a fix that made one page fast was judged by the others."""
    from meta_harness import problems

    client = _slow_edge(tmp_path, monkeypatch, "0")
    client.get("/v1/goals/g-1/plan")
    client.get("/v1/needs")
    plan, needs = _slow_lines(caplog)
    assert problems.signature(plan) != problems.signature(needs)
    assert plan.getMessage().startswith("Reads of /v1/goals/{id}/plan ran over 0.0s: 1 since the last warning")
    caplog.clear()
    (tmp_path / "later").mkdir()
    # Another goal's plan, in an edge that started again: the same page, so the same problem.
    _slow_edge(tmp_path / "later", monkeypatch, "0").get("/v1/goals/g-2/plan")
    [again] = _slow_lines(caplog)
    assert problems.signature(again) == problems.signature(plan)


def _upstream_edge(tmp_path, monkeypatch, upstream):
    """An edge that times every read as slow, in front of UPSTREAM."""
    from meta_harness.edge.app import create_app

    monkeypatch.setenv("MH_EDGE_SLOW_READ_SECONDS", "0")
    (tmp_path / "index.html").write_text("<div></div>")
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="svc-key",
        transport=httpx.MockTransport(upstream),
    )
    return TestClient(app)


def test_a_stream_is_timed_until_it_opens_as_a_page_of_its_own(tmp_path, monkeypatch, caplog):
    """The middleware times a read until its answer starts, so a stream counts only for the time it took to open, and
    a slow open delays the console's live updates. Its own logger keeps it apart from every other page."""

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/events/tail":
            return httpx.Response(
                200, content=b"data: {}\n\n", headers={"content-type": "text/event-stream; charset=utf-8"}
            )
        return httpx.Response(200, json={})

    client = _upstream_edge(tmp_path, monkeypatch, upstream)
    client.get("/v1/events/tail")
    client.get("/v1/goals")
    tail, goals = _slow_lines(caplog)
    assert tail.name.endswith("slow_reads.v1/events/tail") and goals.name.endswith("slow_reads.v1/goals")


def test_a_refused_or_failed_read_counts_for_no_page(tmp_path, monkeypatch, caplog):
    """Its path may be any text a caller sends, such as a scan of the public edge: each would be a page of its own."""

    def upstream(request: httpx.Request) -> httpx.Response:
        status = {"/v1/wp-admin": 404, "/v1/goals/g-1/plan": 500}.get(request.url.path, 200)
        return httpx.Response(status, json={})

    client = _upstream_edge(tmp_path, monkeypatch, upstream)
    client.get("/v1/wp-admin")
    client.get("/v1/goals/g-1/plan")
    assert _slow_lines(caplog) == []
    client.get("/v1/needs")
    assert len(_slow_lines(caplog)) == 1, "an answered read still counts"


def test_a_page_is_its_path_without_ids_or_a_repos_owner_and_name():
    """Each repo's checks are one page, so a quiet repo cannot judge a fix that another repo's reads disprove, and
    no logger or filed issue names a repo."""
    from meta_harness.edge.slow import page_of

    assert page_of("/v1/goals/g-12/plan") == page_of("/v1/goals/g-13/plan") == "/v1/goals/{id}/plan"
    assert page_of("/v1/repos/davecthomas/meta-harness/checks") == "/v1/repos/{owner}/{name}/checks"
    assert page_of("/v1/repos/acme/x1/spec-files/text") == "/v1/repos/{owner}/{name}/spec-files/text"
    assert page_of("/v1/repos/health") == "/v1/repos/health" and page_of("/v1/repos") == "/v1/repos"


def test_past_the_most_pages_a_new_path_counts_as_one_other_page(caplog):
    from meta_harness.edge import slow

    reads = slow.SlowReads(0.5, clock=lambda: 0.0)
    for n in range(slow.MOST_PAGES):
        reads.saw(f"/v1/page-{chr(97 + n % 26)}/{chr(97 + n // 26)}", 1.0)
    assert len(reads.pages) == slow.MOST_PAGES
    caplog.clear()
    reads.saw("/v1/one-more", 1.0)
    reads.saw("/v1/and-another", 1.0)
    assert slow.OTHER in reads.pages and len(reads.pages) == slow.MOST_PAGES + 1
    [line] = _slow_lines(caplog)
    assert line.name == f"{slow.PAGES}.v1/{{other}}"
    reads.saw("/v1/page-a/a", 1.0)
    assert reads.pages["/v1/page-a/a"].over == 1, "a page it counts already is still its own"


def _many_lines(caplog):
    from meta_harness.edge import slow

    return [r for r in caplog.records if r.name == slow.MANY]


def test_many_pages_slow_within_the_hour_is_one_warning_of_its_own(caplog):
    """A slowdown that touches every page a few times a day reaches no page's lines on its own: this warning is a
    problem apart from each page's, so System health still files it."""
    from meta_harness import problems
    from meta_harness.edge import slow

    now = [0.0]
    reads = slow.SlowReads(0.5, clock=lambda: now[0])
    reads.saw("/v1/goals/g-1/plan", 3.0)
    now[0] = 600.0
    reads.saw("/v1/needs", 1.0)
    assert _many_lines(caplog) == [], "two pages are not many"
    now[0] = 1200.0
    reads.saw("/v1/spend", 2.0)
    [many] = _many_lines(caplog)
    assert many.getMessage() == (
        "Reads of 3 pages ran over 0.5s in the last hour. The slowest: /v1/goals/{id}/plan 3.00s, /v1/spend 2.00s, "
        "/v1/needs 1.00s"
    )
    assert many.problem == "defect"
    assert problems.signature(many) not in {problems.signature(r) for r in _slow_lines(caplog)}
    now[0] = 1800.0
    reads.saw("/v1/overview", 1.0)
    assert len(_many_lines(caplog)) == 1, "once an hour"
    now[0] = 1200.0 + slow.WARN_EVERY_SECONDS
    reads.saw("/v1/overview", 1.0)
    assert len(_many_lines(caplog)) == 1, "only one page ran over in the last hour"
    reads.saw("/v1/needs", 1.0)
    reads.saw("/v1/spend", 1.0)
    assert len(_many_lines(caplog)) == 2


def test_a_slow_path_is_said_again_after_the_hour_with_its_count():
    from meta_harness.edge.slow import SlowReads

    now = [0.0]
    reads = SlowReads(0.5, clock=lambda: now[0])
    reads.saw("/v1/needs", 1.0)
    reads.saw("/v1/needs", 2.0)
    now[0] = 3601.0
    reads.saw("/v1/needs", 0.9)
    assert reads.pages["/v1/needs"].last_warned == 3601.0
    assert reads.pages["/v1/needs"].over == 0


def test_a_restarted_edge_s_slow_read_warning_is_held_and_sent_with_the_next_send():
    """The slow-read tally lives in the edge's memory, so each restart warns again at a path's next slow read.
    The Reporter (problems.py) holds that warning like any repeat, so a deploy adds no sighting."""
    import logging
    from datetime import UTC, datetime

    from meta_harness import problems
    from meta_harness.edge.slow import SlowReads

    clock, wall = [0.0], [1_000_000.0]
    events: list[dict] = []

    def emit(kind: str, payload: dict, **fields: object) -> None:
        events.append(
            {"event_type": kind, "payload": payload, "time_utc": datetime.fromtimestamp(wall[0], UTC).isoformat()}
        )

    def read(from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str) -> dict:
        return {"events": list(events)}

    edge = logging.getLogger("meta_harness.edge")

    def start() -> tuple[problems.Reporter, SlowReads]:
        reporter = problems.Reporter("console", emit, clock=lambda: clock[0], wall=lambda: wall[0], read=read)
        edge.addHandler(reporter)
        return reporter, SlowReads(0.5, clock=lambda: clock[0])

    reporter, reads = start()
    try:
        reads.saw("/v1/needs", 1.0)
        assert len(events) == 1
        edge.removeHandler(reporter)
        reporter.close()

        # A deploy restarts the edge ten minutes on: a new process, whose clocks start again.
        clock[0], wall[0] = 0.0, wall[0] + 600
        reporter, reads = start()
        reads.saw("/v1/needs", 2.0)
        assert len(events) == 1, "held: the edge sent this warning ten minutes ago"

        clock[0], wall[0] = 3600.0, wall[0] + 3600
        reads.saw("/v1/needs", 3.0)
        assert len(events) == 2 and events[1]["payload"]["count"] == 2, "the held re-warn, and this one"
    finally:
        edge.removeHandler(reporter)


def test_a_json_answer_is_compressed_for_a_browser_that_takes_it(tmp_path):
    from meta_harness.edge.app import create_app

    big = {"rows": ["x" * 40] * 100}
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="k",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=big)),
    )
    (tmp_path / "index.html").write_text("<div></div>")
    client = TestClient(app)
    answer = client.get("/v1/goals", headers={"Accept-Encoding": "gzip"})
    assert answer.headers["content-encoding"] == "gzip"
    assert answer.json() == big


def test_a_stream_is_not_compressed(tmp_path):
    from meta_harness.edge.app import create_app

    body = b"data: " + b"x" * 2000 + b"\n\n"
    app = create_app(
        dist=tmp_path,
        operators={"dave@example.com"},
        identity="dave@example.com",
        service_key="k",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        ),
    )
    answer = TestClient(app).get("/v1/events/stream", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in answer.headers
    assert answer.content == body


def test_a_bad_slow_read_setting_falls_back_to_the_default_and_is_logged(tmp_path, monkeypatch, caplog):
    from meta_harness import fallback

    monkeypatch.setenv("MH_EDGE_SLOW_READ_SECONDS", "soon")
    app_edge = _edge(tmp_path)[0].app
    assert fallback.DEFAULTED["MH_EDGE_SLOW_READ_SECONDS"]["default"] == "0.5"
    assert any("MH_EDGE_SLOW_READ_SECONDS" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)
    fallback.DEFAULTED.pop("MH_EDGE_SLOW_READ_SECONDS")
    assert app_edge is not None
