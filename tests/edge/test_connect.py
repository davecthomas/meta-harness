"""An AI app signs in to Muxxy as a person (edge/connect_oauth.py, edge/connect_tokens.py,
docs/specs/connect-apps.md): it registers itself, the person presses Allow in the console, and the app trades the
code for tokens. A stand-in keeps the planner's connections (connecting.py)."""

import logging
import re

import jwt
import pytest

from meta_harness.edge import app as edge
from meta_harness.edge import connect_oauth, connect_tokens, talk

from .connecting import (
    CLAUDE,
    DAVE,
    FROM_CONSOLE,
    KEY,
    LOCAL,
    ORIGIN,
    Planner,
    allowed,
    authorized,
    client_id,
    connected,
    edge_over,
    pkce,
    query,
    refreshed,
    registered,
    sealed,
    signed_in,
    traded,
)

RESOURCE_METADATA = "/.well-known/oauth-protected-resource/mcp"
SERVER_METADATA = "/.well-known/oauth-authorization-server"


def test_an_app_signs_in_from_the_first_401_to_a_refresh(tmp_path):
    planner = Planner()
    client = edge_over(tmp_path, planner)

    # The app reads where to sign in, then registers itself. Muxxy keeps nothing of that.
    resource = client.get(RESOURCE_METADATA)
    assert resource.status_code == 200 and resource.json()["resource"] == f"{ORIGIN}/mcp"
    server = client.get(resource.json()["authorization_servers"][0].removeprefix(ORIGIN) + SERVER_METADATA).json()
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["token_endpoint_auth_methods_supported"] == ["none"]
    assert server["authorization_response_iss_parameter_supported"] is True
    assert (server["authorization_endpoint"], server["token_endpoint"], server["registration_endpoint"]) == (
        f"{ORIGIN}/authorize",
        f"{ORIGIN}/token",
        f"{ORIGIN}/register",
    )
    made = registered(client, name="Claude")
    assert made.status_code == 201 and made.headers["cache-control"] == "no-store"
    assert "client_secret" not in made.json() and made.json()["token_endpoint_auth_method"] == "none"
    app_id = made.json()["client_id"]
    assert planner.seen == []

    # The app opens the browser at the authorize route, which sends the person to the console's page.
    verifier, challenge = pkce()
    request = sealed(client, app_id, challenge, state="state-7")

    # The page shows what is asked, to a signed-in person only.
    assert client.post("/auth/connect/details", json={"request": request}, headers=FROM_CONSOLE).status_code == 401
    signed_in(client)
    details = client.post("/auth/connect/details", json={"request": request}, headers=FROM_CONSOLE)
    assert details.status_code == 200 and details.headers["cache-control"] == "no-store"
    assert details.json() == {"app": "Claude", "host": "claude.ai", "this_computer": False, "who": DAVE}
    assert planner.connections == {}, "looking makes no connection"

    # Allow makes the connection and sends the app its code.
    pressed = client.post("/auth/connect/allow", json={"request": request}, headers=FROM_CONSOLE)
    assert pressed.status_code == 200 and pressed.headers["cache-control"] == "no-store"
    assert pressed.json()["redirect"].startswith(f"{CLAUDE}?")
    back = query(pressed.json()["redirect"])
    assert set(back) == {"code", "state", "iss"} and (back["state"], back["iss"]) == ("state-7", ORIGIN)
    ((connection, kept),) = planner.connections.items()
    assert (kept.owner, kept.app, kept.redeemed) == (DAVE, "Claude", False)

    # The app trades the code with no session of its own.
    client.cookies.clear()
    tokens = traded(client, app_id, back["code"], verifier)
    assert tokens.status_code == 200, tokens.text
    assert tokens.headers["cache-control"] == "no-store"
    got = tokens.json()
    assert (got["token_type"], got["expires_in"]) == ("Bearer", 3600)
    assert kept.redeemed and kept.refresh_hash == connect_tokens.hashed(got["refresh_token"])
    assert got["refresh_token"].startswith(f"{connection}.")
    # The access token names the person and the connection, for an hour.
    held = connect_tokens.Signer(KEY).read("access", got["access_token"])
    assert held is not None and (held["sub"], held["cid"]) == (DAVE, connection)
    assert held["exp"] - held["iat"] == 3600

    # A refresh replaces both tokens.
    again = refreshed(client, app_id, got["refresh_token"])
    assert again.status_code == 200, again.text
    assert again.json()["refresh_token"] != got["refresh_token"]
    assert kept.refresh_hash == connect_tokens.hashed(again.json()["refresh_token"])
    renewed = connect_tokens.Signer(KEY).read("access", again.json()["access_token"])
    assert renewed is not None and (renewed["sub"], renewed["cid"]) == (DAVE, connection)


@pytest.mark.parametrize("origins", [ORIGIN, f"{ORIGIN}/", f"{ORIGIN}, https://old-console.example.test"])
def test_every_address_an_app_reads_names_one_issuer(tmp_path, origins):
    """The issuer is one exact string everywhere: an app compares them, and a slash added to one fails it."""
    client = edge_over(tmp_path, Planner(), console_origin=origins)
    verifier, challenge = pkce()

    server = client.get(SERVER_METADATA)
    resource = client.get(RESOURCE_METADATA)
    back = allowed(signed_in(client), sealed(client, client_id(client), challenge))

    assert server.headers["cache-control"] == resource.headers["cache-control"] == "no-store"
    assert '"issuer":"https://console.example.test"' in server.text.replace(" ", "")
    assert server.json()["issuer"] == ORIGIN
    assert resource.json()["authorization_servers"] == [ORIGIN]
    assert back["iss"] == ORIGIN
    assert client.get("/auth/config").json()["mcp_address"] == f"{ORIGIN}/mcp", "what Settings shows"
    assert connect_oauth.addresses([ORIGIN]) == connect_oauth.Addresses(issuer=ORIGIN, resource=f"{ORIGIN}/mcp")


@pytest.mark.parametrize(
    "redirect",
    [
        "https://evil.example",
        "http://localhost.evil.example",
        "https://claude.ai.evil.example/api/mcp/auth_callback",
        "http://user@evil.example",
        "javascript:alert(1)",
        "https://claude.ai/api/mcp/auth_callback/../../evil",
        "https://claude.ai/api/mcp/auth_callback?next=https://evil.example",
        "http://claude.ai/api/mcp/auth_callback",
        "https://localhost/callback",
        "http://localhost@evil.example/callback",
        "http://evil.example#@localhost/callback",
        "http://localhost:53124\\@evil.example/callback",
        "http://127.0.0.1.evil.example/callback",
        "http://[::1]:3000/callback",
        "http://0.0.0.0:3000/callback",
        "http://user:pass@localhost:3000/callback",
        "http://localhost:3000/callback#fragment",
        "//localhost/callback",
        "",
    ],
)
def test_a_redirect_off_the_list_is_refused(tmp_path, redirect):
    planner = Planner()
    client = edge_over(tmp_path, planner)

    refused = registered(client, redirect)
    assert refused.status_code == 400, refused.text
    assert refused.json()["error"] in ("invalid_redirect_uri", "invalid_client_metadata")
    mixed = client.post(
        "/register",
        json={"client_name": "x", "redirect_uris": [CLAUDE, redirect], "token_endpoint_auth_method": "none"},
    )
    assert mixed.status_code == 400, "one address off the list refuses the app"

    # An app that registered one address cannot have the code sent to another.
    _, challenge = pkce()
    sent = authorized(signed_in(client), client_id(client), challenge, redirect=redirect)
    assert sent.status_code == 400, sent.text
    assert "location" not in sent.headers and planner.connections == {}


def test_a_client_id_the_edge_did_not_sign_is_no_client(tmp_path):
    client = edge_over(tmp_path, Planner())
    _, challenge = pkce()
    forged = jwt.encode(
        {"name": "Claude", "redirects": ["https://evil.example"], "scope": "connect:client"}, KEY, "HS256"
    )
    for app_id in ("not-a-client", forged, edge.new_session(DAVE, KEY)):
        sent = authorized(signed_in(client), app_id, challenge, redirect="https://evil.example")
        assert sent.status_code == 400 and "location" not in sent.headers


def test_a_loopback_redirect_may_change_its_port(tmp_path):
    client = edge_over(tmp_path, Planner())
    app_id = client_id(client, "http://localhost:53124/callback", "Claude Code")
    verifier, challenge = pkce()
    there = "http://localhost:61999/callback"

    request = sealed(signed_in(client), app_id, challenge, redirect=there)
    details = client.post("/auth/connect/details", json={"request": request}, headers=FROM_CONSOLE).json()
    assert details == {"app": "Claude Code", "host": "localhost", "this_computer": True, "who": DAVE}
    pressed = client.post("/auth/connect/allow", json={"request": request}, headers=FROM_CONSOLE)
    assert pressed.json()["redirect"].startswith(f"{there}?code=")
    assert traded(client, app_id, query(pressed.json()["redirect"])["code"], verifier, there).status_code == 200

    # The port alone may change: another path, host or scheme is another address.
    for other in (
        "http://localhost:61999/other",
        "http://127.0.0.1:61999/callback",
        "https://localhost:61999/callback",
    ):
        assert authorized(client, app_id, challenge, redirect=other).status_code == 400, other
    numbered = client_id(client, "http://127.0.0.1:1/cb", "Claude Code")
    assert authorized(client, numbered, challenge, redirect="http://127.0.0.1:65000/cb").status_code == 302


@pytest.mark.parametrize("method", ["client_secret_post", "client_secret_basic", "private_key_jwt", None])
def test_a_client_with_a_secret_is_refused(tmp_path, method):
    client = edge_over(tmp_path, Planner())
    body = {"client_name": "Claude", "redirect_uris": [CLAUDE]}
    refused = client.post("/register", json={**body, **({"token_endpoint_auth_method": method} if method else {})})
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_client_metadata"
    assert "client_id" not in refused.json() and "client_secret" not in refused.json()


def test_what_an_app_registers_is_checked_and_its_name_is_cut(tmp_path):
    client = edge_over(tmp_path, Planner())
    named = registered(client, name="N" * 300)
    assert named.status_code == 201 and named.json()["client_name"] == "N" * 80
    assert registered(client, name="  Claude\n\tCode\x00 ").json()["client_name"] == "Claude Code"
    for bad in (b"not json", b"[]", b'{"redirect_uris": []}', b'{"redirect_uris": "' + CLAUDE.encode() + b'"}'):
        refused = client.post("/register", content=bad, headers={"content-type": "application/json"})
        assert refused.status_code == 400 and refused.json()["error"] == "invalid_client_metadata", bad
    crowd = {"redirect_uris": [f"http://localhost:{port}/cb" for port in range(3000, 3040)]}
    assert client.post("/register", json={**crowd, "token_endpoint_auth_method": "none"}).status_code == 400
    huge = client.post("/register", content=b"{" + b" " * 200_000 + b"}", headers={"content-type": "application/json"})
    assert huge.status_code in (400, 413)
    implicit = registered(client, grant_types=["implicit"])
    assert implicit.status_code == 400 and implicit.json()["error"] == "invalid_client_metadata"


def test_a_wrong_verifier_a_second_use_and_a_late_code_are_refused(tmp_path, monkeypatch):
    planner = Planner()
    client = edge_over(tmp_path, planner)
    app_id = client_id(client)

    def code_for(challenge: str) -> str:
        return allowed(signed_in(client), sealed(client, app_id, challenge))["code"]

    def refused(answer) -> bool:
        return (
            answer.status_code == 400
            and answer.json()["error"] == "invalid_grant"
            and "access_token" not in answer.text
        )

    # A wrong verifier.
    verifier, challenge = pkce()
    code = code_for(challenge)
    assert refused(traded(client, app_id, code, pkce()[0]))
    # Another client's id, and another address to return to.
    other = client_id(client, name="Another app")
    assert refused(traded(client, other, code, verifier))
    assert traded(client, app_id, code, verifier, redirect=LOCAL).status_code == 400
    assert not any(kept.redeemed for kept in planner.connections.values())

    # A second use: the first works, the second is refused and ends the connection the first made.
    first = traded(client, app_id, code, verifier)
    assert first.status_code == 200
    assert refused(traded(client, app_id, code, verifier))
    (kept,) = planner.connections.values()
    assert kept.ended
    assert refused(refreshed(client, app_id, first.json()["refresh_token"]))

    # A late code: it is good for a minute.
    verifier, challenge = pkce()
    monkeypatch.setattr(connect_oauth, "CODE_SECONDS", -1)
    assert refused(traded(client, app_id, code_for(challenge), verifier))


def test_two_refreshes_with_one_token_give_the_same_next_one(tmp_path):
    planner = Planner()
    client = edge_over(tmp_path, planner)
    app = connected(client)
    (kept,) = planner.connections.values()

    first = refreshed(client, app["client_id"], app["refresh_token"])
    second = refreshed(client, app["client_id"], app["refresh_token"])

    assert first.status_code == second.status_code == 200
    assert first.json()["refresh_token"] == second.json()["refresh_token"] != app["refresh_token"]
    assert kept.refresh_hash == connect_tokens.hashed(first.json()["refresh_token"])

    # Used later than a minute after it was replaced, the old one ends the connection.
    kept.just_rotated = False
    late = refreshed(client, app["client_id"], app["refresh_token"])
    assert late.status_code == 400 and late.json()["error"] == "invalid_grant"
    assert kept.ended
    newest = refreshed(client, app["client_id"], first.json()["refresh_token"])
    assert newest.status_code == 400 and newest.json()["error"] == "invalid_grant"


def test_a_refresh_that_names_a_scope_works_and_one_from_another_client_does_not(tmp_path):
    planner = Planner()
    client = edge_over(tmp_path, planner)
    app = connected(client)
    (kept,) = planner.connections.values()

    other = refreshed(client, client_id(client, name="Another app"), app["refresh_token"])
    assert other.status_code == 400 and other.json()["error"] == "invalid_grant" and not kept.ended

    scoped = refreshed(client, app["client_id"], app["refresh_token"], scope="openid mcp:tools")
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["refresh_token"] != app["refresh_token"]


def test_a_token_request_too_large_to_be_one_is_refused(tmp_path):
    refused = refreshed(edge_over(tmp_path, Planner()), "x" * 20_000, "y")
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_request"


@pytest.mark.parametrize("token", ["", "nothing", "a.b", "0" * 32 + "." + "A" * 43, "x" * 5000])
def test_a_refresh_token_muxxy_never_gave_is_refused(tmp_path, token):
    planner = Planner()
    client = edge_over(tmp_path, planner)
    app = connected(client)
    refused = refreshed(client, app["client_id"], token)
    assert refused.status_code in (400, 422) and "access_token" not in refused.text
    (kept,) = planner.connections.values()
    assert not kept.ended


def test_while_the_planner_restarts_an_app_is_told_to_try_again_and_keeps_its_tokens(tmp_path, monkeypatch):
    """`invalid_grant` makes an app throw its tokens away and sign in again: a planner that cannot answer is 503."""
    from meta_harness import retrying

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(retrying, "_async_sleep", no_wait)
    planner = Planner()
    client = edge_over(tmp_path, planner)
    app = connected(client)
    verifier, challenge = pkce()
    request = sealed(signed_in(client), app["client_id"], challenge)
    code = allowed(client, sealed(client, app["client_id"], challenge))["code"]

    planner.up = False
    for answer in (
        refreshed(client, app["client_id"], app["refresh_token"]),
        traded(client, app["client_id"], code, verifier),
        client.post("/auth/connect/allow", json={"request": request}, headers=FROM_CONSOLE),
    ):
        assert answer.status_code == 503, answer.text
        assert answer.headers["retry-after"] and answer.headers["cache-control"] == "no-store"
        assert "invalid_grant" not in answer.text

    planner.up = True
    assert refreshed(client, app["client_id"], app["refresh_token"]).status_code == 200


def test_allow_takes_only_a_request_the_edge_sealed(tmp_path, monkeypatch):
    planner = Planner()
    client = signed_in(edge_over(tmp_path, planner))
    app_id = client_id(client)
    _, challenge = pkce()
    good = sealed(client, app_id, challenge)
    head, body, signature = good.split(".")
    signer = connect_tokens.Signer(KEY)
    claims = signer.read("request", good)
    assert claims is not None
    monkeypatch.setattr(connect_oauth, "REQUEST_SECONDS", -1)
    expired = sealed(client, app_id, challenge)
    monkeypatch.undo()
    # A code the edge gave for this very request, which holds the same address and challenge.
    a_code = allowed(client, good)["code"]
    planner.connections.clear()
    not_sealed = [
        a_code,
        "",
        "not a request",
        f"{head}.{body[:-2]}AA.{signature}",  # edited
        f"{head}.{body}.{signature[:-2]}AA",
        expired,
        app_id,  # a client id sent in its place
        # The same words signed with the session's key, or as another kind of the edge's own values.
        jwt.encode(claims, KEY, "HS256"),
        signer.sign("code", {**claims, "redirect": "https://evil.example"}, 60),
        signer.sign("access", {**claims, "redirect": "https://evil.example"}, 60),
        edge.new_session(DAVE, KEY),
    ]
    for request in not_sealed:
        for step in ("details", "allow", "cancel"):
            refused = client.post(f"/auth/connect/{step}", json={"request": request}, headers=FROM_CONSOLE)
            assert refused.status_code == 422, (step, request, refused.text)
            assert "redirect" not in refused.json() and refused.headers["cache-control"] == "no-store"
    assert planner.connections == {}, "nothing was connected"
    assert client.post("/auth/connect/allow", json={"request": good}, headers=FROM_CONSOLE).status_code == 200


def test_allow_from_another_origin_or_with_no_session_is_refused(tmp_path):
    planner = Planner()
    client = edge_over(tmp_path, planner, operators={DAVE, "eve@example.com"})
    _, challenge = pkce()
    request = sealed(client, client_id(client), challenge)

    for step in ("allow", "cancel", "details"):
        nobody = client.post(f"/auth/connect/{step}", json={"request": request}, headers=FROM_CONSOLE)
        assert nobody.status_code == 401, step
    signed_in(client)
    for step in ("allow", "cancel"):
        for origin in ({"origin": "https://evil.example"}, {"origin": "https://claude.ai"}, {}):
            foreign = client.post(f"/auth/connect/{step}", json={"request": request}, headers=origin)
            assert foreign.status_code == 403 and "redirect" not in foreign.text, (step, origin)
    # Neither a ticket nor a session in the wrong place stands in for the cookie.
    client.cookies.clear()
    for held in (edge.new_ticket(DAVE, KEY), edge.new_ticket(DAVE, KEY, scope=talk.SCOPE), edge.new_session(DAVE, KEY)):
        sent = client.post(
            f"/auth/connect/allow?ticket={held}",
            json={"request": request},
            headers={**FROM_CONSOLE, "authorization": f"Bearer {held}"},
        )
        assert sent.status_code == 401
    assert planner.connections == {}, "no connection was made"


def test_a_person_off_the_user_list_cannot_allow(tmp_path):
    planner = Planner()
    client = edge_over(tmp_path, planner)
    _, challenge = pkce()
    request = sealed(client, client_id(client), challenge)
    # A session signed for someone the list does not hold, as one whose access ended has.
    client.cookies.set(edge.SESSION_COOKIE, edge.new_session("eve@example.com", KEY))
    for step in ("details", "allow", "cancel"):
        refused = client.post(f"/auth/connect/{step}", json={"request": request}, headers=FROM_CONSOLE)
        assert refused.status_code == 403, step
    assert planner.connections == {}


def test_cancel_sends_the_app_back_with_no_code(tmp_path):
    planner = Planner()
    client = signed_in(edge_over(tmp_path, planner))
    _, challenge = pkce()
    request = sealed(client, client_id(client), challenge, state="state-9")
    canceled = client.post("/auth/connect/cancel", json={"request": request}, headers=FROM_CONSOLE)
    assert canceled.status_code == 200 and canceled.json()["redirect"].startswith(f"{CLAUDE}?")
    assert query(canceled.json()["redirect"]) == {"error": "access_denied", "state": "state-9", "iss": ORIGIN}
    assert planner.connections == {}


def test_nothing_handed_to_an_app_opens_the_console(tmp_path):
    planner = Planner(answers={"GET /v1/goals": {"goals": []}, "GET /v1/events/tail": {}})
    client = edge_over(tmp_path, planner)
    verifier, challenge = pkce()
    app_id = client_id(client)
    request = sealed(client, app_id, challenge)
    code = allowed(signed_in(client), request)["code"]
    assert client.get("/v1/goals").status_code == 200, "the session itself opens the console"
    client.cookies.clear()
    tokens = traded(client, app_id, code, verifier).json()
    again = allowed(signed_in(client), sealed(client, app_id, challenge))["code"]
    client.cookies.clear()
    before = len(planner.seen)

    handed = {
        "access token": tokens["access_token"],
        "refresh token": tokens["refresh_token"],
        "client id": app_id,
        "sealed request": request,
        "code": again,
    }
    for name, value in handed.items():
        for path in ("/v1/goals", "/v1/events/tail", "/v1/me"):
            as_bearer = client.get(path, headers={"authorization": f"Bearer {value}"})
            as_cookie = client.get(path, headers={"cookie": f"{edge.SESSION_COOKIE}={value}"})
            as_ticket = client.get(path, params={"ticket": value})
            for how, answer in (("bearer", as_bearer), ("cookie", as_cookie), ("ticket", as_ticket)):
                assert answer.status_code == 401, (name, how, path)
        assert edge.session_claims(value, KEY) == {}
        assert edge.session_claims(value, KEY, scope=edge.STREAM) == {}
        assert edge.session_claims(value, KEY, scope=talk.SCOPE) == {}
        changed = client.post(
            "/auth/stream-ticket", headers={**FROM_CONSOLE, "cookie": f"{edge.SESSION_COOKIE}={value}"}
        )
        assert changed.status_code == 401, name
    assert len(planner.seen) == before, "the planner was never asked"


def test_each_signed_value_is_read_only_as_its_own_kind():
    signer = connect_tokens.Signer(KEY)
    kinds = ("client", "request", "code", "access")
    for kind in kinds:
        made = signer.sign(kind, {"sub": DAVE}, None if kind == "client" else 60)
        for other in kinds:
            read = signer.read(other, made)
            assert (read is not None) == (other == kind), (kind, other)
        assert connect_tokens.Signer("another-key-long-enough-for-hs256-signing").read(kind, made) is None
        # The session's key signs none of them, whatever kind the value names.
        wrong_key = jwt.encode({"sub": DAVE, "scope": f"connect:{kind}", "exp": 2**31}, KEY, "HS256")
        assert signer.read(kind, wrong_key) is None
        # Nor does a kind's own key make a value of that kind: the value names its kind too.
        for scope in ({}, {"scope": "session"}, {"scope": f"connect:{kinds[kinds.index(kind) - 1]}"}):
            unnamed = jwt.encode({"sub": DAVE, "exp": 2**31, **scope}, signer.key(kind), "HS256")
            assert signer.read(kind, unnamed) is None, (kind, scope)
    assert signer.read("access", signer.sign("access", {"sub": DAVE}, -1)) is None, "an hour, then it ends"
    assert signer.read("access", signer.sign("access", {"sub": DAVE}, None)) is None, "one that never ends is refused"
    unsigned = jwt.encode({"sub": DAVE, "scope": "connect:access", "exp": 2**31}, "", algorithm="none")
    assert signer.read("access", unsigned) is None
    with pytest.raises(ValueError):
        connect_tokens.Signer("")


def test_a_refresh_token_names_its_connection_and_its_one_successor():
    signer = connect_tokens.Signer(KEY)
    first = connect_tokens.new_refresh("0123abcd")
    assert first.startswith("0123abcd.") and connect_tokens.new_refresh("0123abcd") != first
    second = connect_tokens.next_refresh(signer, first)
    assert second.startswith("0123abcd.") and second != first
    assert connect_tokens.next_refresh(signer, first) == second, "a repeat gives the same one"
    assert connect_tokens.next_refresh(signer, second) != second
    other = connect_tokens.Signer("another-key-long-enough-for-hs256-signing")
    assert connect_tokens.next_refresh(other, first) != second, "nobody works it out without the server's key"
    assert re.fullmatch(r"[0-9a-f]{64}", connect_tokens.hashed(first))


def test_no_token_or_code_is_logged(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    planner = Planner()
    client = edge_over(tmp_path, planner)
    verifier, challenge = pkce()
    app_id = client_id(client)
    code = allowed(signed_in(client), sealed(client, app_id, challenge))["code"]
    client.cookies.clear()
    tokens = traded(client, app_id, code, verifier).json()
    again = refreshed(client, app_id, tokens["refresh_token"]).json()
    # Refusals are logged too: a wrong verifier, a used code and an unknown refresh token.
    traded(client, app_id, code, verifier)
    refreshed(client, app_id, tokens["refresh_token"] + "x")

    secret = [code, verifier, tokens["access_token"], tokens["refresh_token"], again["access_token"]]
    secret += [again["refresh_token"], *(connect_tokens.hashed(each) for each in secret)]
    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert logged, "the flow logs something to look in"
    for value in secret:
        assert value not in logged
        # Nor the part after the connection's id, which is the secret half of a refresh token.
        assert value.split(".")[-1] not in logged


def test_with_no_sign_in_there_is_nothing_to_sign_in_to(tmp_path):
    """A local stack has no Google sign-in and no key to sign with, so it hands out nothing."""
    client = edge_over(tmp_path, Planner(), sign_in=False)
    assert registered(client).status_code in (404, 405)
    assert client.post("/token", data={"grant_type": "refresh_token"}).status_code in (404, 405)
    assert client.post("/auth/connect/allow", json={"request": "x"}).status_code in (404, 405)
    assert client.get(SERVER_METADATA).headers["content-type"].startswith("text/html"), "the console's page"
