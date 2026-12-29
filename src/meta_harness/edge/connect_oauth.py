"""Sign-in for an AI app that a person connects to Muxxy (docs/specs/connect-apps.md).

The app uses OAuth 2.1 as MCP describes it. It registers itself, opens the browser at the authorize route, and
trades the code it is sent back for tokens. The person presses Allow on a console page, `/connect`, since only a
page of the console holds their session.

The edge keeps nothing in memory, as it runs as several copies. An app's client id, the request the Allow page
is opened with and the code are values the edge signs (connect_tokens.py), and the planner keeps each connection.
The `mcp` library serves the authorize and token routes. The register route and the metadata are the edge's own:
the library makes a random client id and expects it to be stored, takes clients with a secret, and writes the
issuer with a slash added, which an app that compares issuers refuses.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import AUTHORIZATION_PATH, TOKEN_PATH, create_auth_routes
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl, AnyUrl, ValidationError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from meta_harness import errors, inbound, remote, spoken
from meta_harness.edge import connect_tokens
from meta_harness.edge.connect_tokens import ACCESS, CLIENT, CODE, REQUEST, Signer

log = logging.getLogger("meta_harness.edge")

# How long the person has to press Allow once the app opened the browser.
REQUEST_SECONDS = 600
# How long the app has to trade its code. The planner refuses a later one too (planner/connections.py).
CODE_SECONDS = 60
# How long an access token opens `/mcp`.
ACCESS_SECONDS = 3600
# When an app is told to ask again, after the planner did not answer.
RETRY_SECONDS = 5

# Where an app in a browser may be sent back to, each an exact address. Another app is one more entry.
WEB_REDIRECTS = frozenset({"https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"})
# Where an app on the person's own computer may be sent back to. Its port is ignored, since such an app picks a
# new one each time. No name and password, no query and no fragment: only a host, a port and a plain path.
_LOOPBACK = re.compile(
    r"http://(?P<host>localhost|127\.0\.0\.1)(?::(?P<port>[0-9]{1,5}))?(?P<path>(?:/[A-Za-z0-9._~-]*)*)"
)
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
GRANTS = ["authorization_code", "refresh_token"]
# The most an app may send when it registers, and the most a console page sends with a request.
BODY_MOST = 16_384
REDIRECTS_MOST, ADDRESS_MOST, NAME_MOST, STATE_MOST = 5, 255, 80, 1024
NO_STORE = {"Cache-Control": "no-store"}

ONLY_AN_APP = "Only an app that is connecting calls it, before anyone has signed in to it."
ONLY_THE_CONNECT_PAGE = "Only the console's Connect page calls it."

NOT_SEALED = (
    "This request to connect an app has ended or was changed.",
    "Go back to the app and start connecting again.",
)
PLANNER_AWAY = (
    "Muxxy could not check this connection, as happens for a few seconds when Muxxy updates.",
    "Try again in a few seconds.",
)
# What an app's developer reads when the app is refused.
OFF_THE_LIST = (
    "Muxxy sends an app back only to https://claude.ai/api/mcp/auth_callback, "
    "https://claude.com/api/mcp/auth_callback, or an http address on localhost or 127.0.0.1"
)
NOT_REGISTERED = "This address is not one the app registered"
NEEDS_NO_SECRET = 'Muxxy connects only apps that hold no secret: register with "token_endpoint_auth_method": "none"'
FORM_TOO_LARGE = "Send the token request as a form of at most 16 KB"
NOT_AN_OBJECT = "Send the app's details as one JSON object of at most 16 KB"
BAD_GRANTS = 'Muxxy gives an app a code to trade: "grant_types" may hold "authorization_code" and "refresh_token" only'
BAD_CHALLENGE = "Send a PKCE code_challenge made with S256"
LONG_STATE = "Send a state of at most 1024 characters"
CODE_REFUSED = "This code was used before, came too late, or its connection has ended"
REFRESH_REFUSED = "This refresh token was replaced or its connection has ended: connect the app again"


class NotSealed(errors.YoursToFix):
    """The Allow page sent a request the edge did not seal, or one that has ended."""

    def answer_headers(self) -> dict[str, str]:
        return dict(NO_STORE)


class PlannerAway(inbound.NotReady):
    """The planner did not answer about a connection. The app asks again and keeps its tokens: told the grant
    was invalid, it would throw them away and make the person connect again."""

    def answer_headers(self) -> dict[str, str]:
        return {"Retry-After": str(RETRY_SECONDS), **NO_STORE}


@dataclass(frozen=True)
class Addresses:
    """The public addresses an app is told: who issues its tokens, and what they open."""

    issuer: str
    resource: str

    @property
    def resource_metadata(self) -> str:
        """Where an app that was refused for lack of a token reads who issues one (RFC 9728)."""
        return f"{self.issuer}/.well-known/oauth-protected-resource/mcp"


def addresses(console_origins: list[str] | tuple[str, ...]) -> Addresses:
    """Where an app finds Muxxy: the first address the console is served at. This is the one place it is decided,
    so serving it from the edge's own address is a change here alone."""
    issuer = console_origins[0].rstrip("/")
    return Addresses(issuer=issuer, resource=f"{issuer}/mcp")


@dataclass(frozen=True)
class Redirect:
    """An address an app may be sent back to."""

    # The host the person is shown.
    host: str
    # Whether it is on the person's own computer.
    this_computer: bool
    # What two addresses are the same by: the whole address, or for this computer the address with no port.
    same: str


def redirect_of(address: str) -> Redirect | None:
    """The address as one an app may be sent back to, or None for any other. It is read as written, never
    worked out: an address that needs working out to land on the list is not on it."""
    if address in WEB_REDIRECTS:
        return Redirect(host=address.split("/")[2], this_computer=False, same=address)
    shaped = _LOOPBACK.fullmatch(address) if len(address) <= ADDRESS_MOST else None
    if shaped is None:
        return None
    path = shaped.group("path") or "/"
    if {".", ".."} & set(path.split("/")) or int(shaped.group("port") or 80) > 65535:
        return None
    return Redirect(host=shaped.group("host"), this_computer=True, same=f"http://{shaped.group('host')}{path}")


class Client(OAuthClientInformationFull):
    """An app as its client id describes it. It holds no secret and asks for no scope."""

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        """The address to send the app back to: one on Muxxy's list that the app registered, compared with the
        port ignored on the person's own computer."""
        registered = self.redirect_uris or []
        if redirect_uri is None:
            if len(registered) != 1:
                raise InvalidRedirectUriError("Send a redirect_uri: the app registered more than one")
            redirect_uri = registered[0]
        asked = redirect_of(str(redirect_uri))
        if asked is None:
            raise InvalidRedirectUriError(OFF_THE_LIST)
        known = [redirect_of(str(each)) for each in registered]
        if not any(each is not None and each.same == asked.same for each in known):
            raise InvalidRedirectUriError(NOT_REGISTERED)
        return redirect_uri

    def validate_scope(self, requested_scope: str | None) -> list[str] | None:
        """No scope: a connection opens the same tools whatever an app asks for, so a scope it sends is ignored."""
        return None


class Code(AuthorizationCode):
    """A code, with the connection it is for."""

    connection: str


class Refresh(RefreshToken):
    """A refresh token, with the connection it names."""

    connection: str


class Connections:
    """The planner's record of connected apps (planner/connections_api.py), asked as the edge itself: a request
    that named a person would be refused."""

    def __init__(self, planner: remote.Remote, service_key: str) -> None:
        self._planner = planner
        self._as_the_edge = remote.bearer(service_key)

    async def _ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, params: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """The planner's answer.

        Raises:
            PlannerAway: It gave none, or refused, as its older code does while a deploy runs both.
        """
        try:
            sent = {} if body is None else {"json": body}
            return await self._planner.call(method, path, headers=self._as_the_edge, params=params, **sent)
        except remote.Unreachable:
            # The retries logged each try. The error is not chained: what a log holds of it could hold a hash.
            raise PlannerAway(*PLANNER_AWAY) from None
        except remote.Refused:
            # A sibling service's refusal: its older code while a deploy runs both, or a key the two do not share.
            log.error(
                "The planner refused the edge's %s %s for a connected app", method, path, extra={"problem": "outside"}
            )
            raise PlannerAway(*PLANNER_AWAY) from None

    async def make(self, owner: str, app: str) -> str:
        """A new connection for this person's app: its id."""
        return str((await self._ask("POST", "/v1/connections", {"owner": owner, "app": app}))["id"])

    async def redeem(self, connection: str, client_hash: str, refresh_hash: str) -> bool:
        """Whether the connection's code was traded now, for the first time and in time. Its refresh tokens then
        work for this client alone."""
        sent = {"client_hash": client_hash, "refresh_hash": refresh_hash}
        answered = await self._ask("POST", f"/v1/connections/{connection}/redeem", sent)
        return answered.get("redeemed") is True

    async def stands(self, connection: str) -> tuple[str, str] | None:
        """The owner of a connection that still stands and the name its app gave itself, or None once it ended or
        went a month unused."""
        found = await self._ask("POST", f"/v1/connections/{connection}/stands")
        return (str(found["owner"]), str(found["app"])) if found.get("owner") else None

    async def take_goal(self, connection: str) -> str | None:
        """The place this call took among the goals the connection's owner may make from their apps in a day, or
        None when none was left."""
        place = (await self._ask("POST", f"/v1/connections/{connection}/goal")).get("place")
        return str(place) if place else None

    async def give_back_goal(self, connection: str, place: str) -> None:
        """Gives back one place, for a goal the planner refused to make. Sent twice, it gives back only that one."""
        await self._ask("DELETE", f"/v1/connections/{connection}/goal", params={"place": place})

    async def rotate(self, connection: str, client_hash: str, old_hash: str, new_hash: str) -> str | None:
        """The owner of the connection whose refresh token was replaced, or None when the old one is refused, or
        another client sent it."""
        sent = {"client_hash": client_hash, "old_hash": old_hash, "new_hash": new_hash}
        owner = (await self._ask("POST", f"/v1/connections/{connection}/rotate", sent)).get("owner")
        return str(owner) if owner else None


def _named(client_id: str) -> str:
    """What a sealed request, a code and a connection hold of the client they are for."""
    return hashlib.sha256(client_id.encode()).hexdigest()


class Provider(OAuthAuthorizationServerProvider[Code, Refresh, AccessToken]):
    """What the library's authorize and token routes ask: who a client is, where the person goes to allow it,
    and what a code or a refresh token is traded for."""

    def __init__(self, signer: Signer, connections: Connections, at: Addresses, console: str) -> None:
        self.signer = signer
        self.connections = connections
        self.at = at
        # The console's address, which serves the Allow page.
        self.console = console

    async def get_client(self, client_id: str) -> Client | None:
        """The app a client id describes, or None for one the edge did not sign."""
        held = self.signer.read(CLIENT, client_id)
        if held is None:
            return None
        try:
            return Client(
                client_id=client_id,
                client_name=str(held["name"]),
                redirect_uris=held["redirects"],
                token_endpoint_auth_method="none",
                grant_types=list(GRANTS),
            )
        except (KeyError, ValidationError):
            return None

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """The console page the person allows the app on, with the checked request sealed into its address. The
        page sends back only that value, so a link someone else wrote cannot send the code to them."""
        if not _CHALLENGE.fullmatch(params.code_challenge):
            raise AuthorizeError("invalid_request", BAD_CHALLENGE)
        if len(params.state or "") > STATE_MOST:
            raise AuthorizeError("invalid_request", LONG_STATE)
        sealed = self.signer.sign(
            REQUEST,
            {
                "app": client.client_name or "",
                "client": _named(client.client_id),
                "redirect": str(params.redirect_uri),
                "explicit": params.redirect_uri_provided_explicitly,
                "challenge": params.code_challenge,
                "state": params.state,
            },
            REQUEST_SECONDS,
        )
        return f"{self.console}/connect?{urlencode({'request': sealed})}"

    def opened(self, sealed: str) -> dict[str, Any]:
        """What a sealed request holds.

        Raises:
            NotSealed: The edge did not seal it, it was changed, or its ten minutes have passed.
        """
        held = self.signer.read(REQUEST, sealed)
        if held is None or redirect_of(str(held.get("redirect"))) is None:
            raise NotSealed(*NOT_SEALED)
        return held

    def code_for(self, held: dict[str, Any], who: str, connection: str) -> str:
        """The code for a request the person allowed. It is signed and holds what the trade is checked against:
        the challenge, the address, the client and the connection."""
        kept = {name: held[name] for name in ("client", "redirect", "explicit", "challenge")}
        return self.signer.sign(CODE, {**kept, "sub": who, "cid": connection}, CODE_SECONDS)

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> Code | None:
        """The code as the library checks it, or None when the edge did not sign it for this client or its
        minute has passed. Loading it uses nothing up: the library checks the verifier before the trade."""
        held = self.signer.read(CODE, authorization_code)
        if held is None or held.get("client") != _named(client.client_id):
            return None
        return Code(
            code=authorization_code,
            scopes=[],
            expires_at=float(held["exp"]),
            client_id=client.client_id,
            code_challenge=str(held["challenge"]),
            redirect_uri=AnyUrl(str(held["redirect"])),
            redirect_uri_provided_explicitly=bool(held["explicit"]),
            subject=str(held["sub"]),
            connection=str(held["cid"]),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: Code
    ) -> OAuthToken:
        """The first tokens of a connection. The planner takes a code once: a second trade ends the connection,
        since two holders of one code means it leaked."""
        refresh = connect_tokens.new_refresh(authorization_code.connection)
        redeemed = await self.connections.redeem(
            authorization_code.connection, _named(client.client_id), connect_tokens.hashed(refresh)
        )
        if not redeemed:
            log.info("The code for connection %s was refused", authorization_code.connection)
            raise TokenError("invalid_grant", CODE_REFUSED)
        log.info("%s's app traded its code (connection %s)", authorization_code.subject, authorization_code.connection)
        return self._tokens(str(authorization_code.subject), authorization_code.connection, refresh)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> Refresh | None:
        """The refresh token as the library checks it, or None for text that is not one of Muxxy's. Whether it
        still works is the planner's to say, at the trade."""
        connection = connect_tokens.connection_of(refresh_token)
        if connection is None:
            return None
        return Refresh(token=refresh_token, client_id=client.client_id, scopes=[], connection=connection)

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: Refresh, scopes: list[str]
    ) -> OAuthToken:
        """New tokens for a refresh token, which is replaced. The one before the newest gives the same next one
        for a minute, and the planner ends the connection when it is used later than that."""
        replaced_by = connect_tokens.next_refresh(self.signer, refresh_token.token)
        owner = await self.connections.rotate(
            refresh_token.connection,
            _named(client.client_id),
            connect_tokens.hashed(refresh_token.token),
            connect_tokens.hashed(replaced_by),
        )
        if owner is None:
            log.info("A refresh token for connection %s was refused", refresh_token.connection)
            raise TokenError("invalid_grant", REFRESH_REFUSED)
        return self._tokens(owner, refresh_token.connection, replaced_by)

    def _tokens(self, who: str, connection: str, refresh: str) -> OAuthToken:
        """An access token that names the person and the connection, with the refresh token that renews it."""
        access = self.signer.sign(ACCESS, {"sub": who, "cid": connection}, ACCESS_SECONDS)
        return OAuthToken(access_token=access, expires_in=ACCESS_SECONDS, refresh_token=refresh)


def _private(response: Response) -> Response:
    """The response, which nothing may keep a copy of."""
    response.headers["Cache-Control"] = "no-store"
    return response


async def _body(request: Request) -> bytes | None:
    """What a request holds, or None when it is larger than a sign-in request may be."""
    held = b""
    async for piece in request.stream():
        held += piece
        if len(held) > BODY_MOST:
            return None
    return held


async def _sent(request: Request) -> Any:
    """The JSON a request holds, or None when it is not JSON or is larger than a sign-in request may be."""
    held = await _body(request)
    try:
        return None if held is None else json.loads(held)
    except ValueError:
        return None


class NoScope:
    """The library's token route, handed each form with its `scope` left out. A connection opens the same tools
    whatever an app asks for (Client.validate_scope), and the library refuses a refresh that names a scope the
    first tokens did not have, which would sign the app out."""

    def __init__(self, serve: ASGIApp) -> None:
        self.serve = serve

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
            await self.serve(scope, receive, send)
            return
        held = await _body(request)
        if held is None:
            too_large = {"error": "invalid_request", "error_description": FORM_TOO_LARGE}
            await JSONResponse(too_large, status_code=400, headers=NO_STORE)(scope, receive, send)
            return
        fields = [each for each in parse_qsl(held, keep_blank_values=True) if each[0] != b"scope"]
        form = urlencode(fields).encode()
        headers = [each for each in scope["headers"] if each[0] != b"content-length"]
        unread = [{"type": "http.request", "body": form, "more_body": False}]

        async def receiving() -> Message:
            return unread.pop() if unread else await receive()

        await self.serve(
            {**scope, "headers": [*headers, (b"content-length", str(len(form)).encode())]}, receiving, send
        )


def _app_name(sent: Any, redirects: list[str]) -> str:
    """The name the app gives itself, as the person will read it: one line of at most 80 characters with nothing
    unprintable. An app that gives none is named by where it returns to."""
    text = sent if isinstance(sent, str) else ""
    name = " ".join("".join(each if each.isprintable() else " " for each in text).split())[:NAME_MOST].strip()
    found = redirect_of(redirects[0])
    return name or (found.host if found else "")


def _not_registered(error: str, why: str) -> Response:
    """The answer to an app Muxxy does not register, as RFC 7591 writes it."""
    return JSONResponse({"error": error, "error_description": why}, status_code=400, headers=NO_STORE)


def register(
    app: FastAPI,
    signer: Signer,
    connections: Connections,
    origins: tuple[str, ...],
    signed_in: Callable[[Request], tuple[str, Response | None]],
    foreign: Callable[[Request], Response | None],
) -> Provider:
    """Adds an app's sign-in to the edge: the metadata an app reads first, its registration, the library's
    authorize and token routes, and the three calls of the console's Connect page.

    signed_in, foreign: the edge's own checks of a console request, for the person's session and for the page a
    change comes from.
    """
    at = addresses(origins)
    provider = Provider(signer, connections, at, console=origins[0])
    for_an_app = spoken.route(spoken.Unspoken(ONLY_AN_APP))
    for_the_page = spoken.route(spoken.Unspoken(ONLY_THE_CONNECT_PAGE))

    @app.get("/.well-known/oauth-authorization-server", openapi_extra=for_an_app)
    def server_metadata() -> Response:
        """Where an app registers, sends the person and trades its code (RFC 8414)."""
        found = {
            "issuer": at.issuer,
            "authorization_endpoint": f"{at.issuer}{AUTHORIZATION_PATH}",
            "token_endpoint": f"{at.issuer}{TOKEN_PATH}",
            "registration_endpoint": f"{at.issuer}/register",
            "response_types_supported": ["code"],
            "grant_types_supported": list(GRANTS),
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        }
        return JSONResponse(found, headers=NO_STORE)

    def resource_metadata() -> Response:
        """Who issues the tokens that open `/mcp` (RFC 9728)."""
        found = {
            "resource": at.resource,
            "authorization_servers": [at.issuer],
            "bearer_methods_supported": ["header"],
            "resource_name": "Muxxy",
        }
        return JSONResponse(found, headers=NO_STORE)

    # An app looks under the resource's path first, then at the root.
    app.get("/.well-known/oauth-protected-resource/mcp", openapi_extra=for_an_app)(resource_metadata)
    app.get("/.well-known/oauth-protected-resource", openapi_extra=for_an_app)(resource_metadata)

    @app.post("/register", openapi_extra=for_an_app)
    async def register_app(request: Request) -> Response:
        """An app registers itself (RFC 7591). Muxxy keeps nothing: the client id it answers is a signed value
        holding the app's name and where it may be sent back to."""
        sent = await _sent(request)
        if not isinstance(sent, dict):
            return _not_registered("invalid_client_metadata", NOT_AN_OBJECT)
        if sent.get("token_endpoint_auth_method") != "none":
            return _not_registered("invalid_client_metadata", NEEDS_NO_SECRET)
        grants = sent.get("grant_types", GRANTS)
        if not isinstance(grants, list) or "authorization_code" not in grants or set(map(str, grants)) - set(GRANTS):
            return _not_registered("invalid_client_metadata", BAD_GRANTS)
        redirects = sent.get("redirect_uris")
        if not isinstance(redirects, list) or not 0 < len(redirects) <= REDIRECTS_MOST:
            return _not_registered("invalid_redirect_uri", OFF_THE_LIST)
        if not all(isinstance(each, str) and redirect_of(each) for each in redirects):
            return _not_registered("invalid_redirect_uri", OFF_THE_LIST)
        name = _app_name(sent.get("client_name"), redirects)
        made = {
            "client_id": signer.sign(CLIENT, {"name": name, "redirects": redirects}, None),
            "client_name": name,
            "redirect_uris": redirects,
            "token_endpoint_auth_method": "none",
            "grant_types": list(GRANTS),
            "response_types": ["code"],
        }
        return JSONResponse(made, status_code=201, headers=NO_STORE)

    # The library's own routes, which ask the provider. Its metadata and register routes are left out.
    for one in create_auth_routes(provider, AnyHttpUrl(at.issuer)):
        if one.path == TOKEN_PATH:
            one.app = NoScope(one.app)
        if one.path in (AUTHORIZATION_PATH, TOKEN_PATH):
            app.router.routes.append(one)

    async def asked(request: Request) -> tuple[str, dict[str, Any], Response | None]:
        """Who is on the Connect page and the sealed request it sent, or the refusal to answer with: nobody
        signed in, a person off the user list, or a page that is not the console's.

        Raises:
            NotSealed: The request is not one the edge sealed, or has ended.
        """
        # Off the event loop: the check may read the users from the planner.
        who, denied = await asyncio.to_thread(signed_in, request)
        refused = denied or foreign(request)
        if refused is not None:
            return who, {}, _private(refused)
        sent = await _sent(request)
        sealed = sent.get("request") if isinstance(sent, dict) else None
        return who, provider.opened(sealed if isinstance(sealed, str) else ""), None

    @app.post("/auth/connect/details", openapi_extra=for_the_page)
    async def details(request: Request) -> Response:
        """What the Connect page shows before the person chooses: the app, where it returns to, and who they are."""
        who, held, refused = await asked(request)
        if refused is not None:
            return refused
        back = redirect_of(held["redirect"])
        assert back is not None
        found = {"app": held["app"], "host": back.host, "this_computer": back.this_computer, "who": who}
        return JSONResponse(found, headers=NO_STORE)

    @app.post("/auth/connect/allow", openapi_extra=for_the_page)
    async def allow(request: Request) -> Response:
        """The person allows the app: the planner keeps a new connection, and the page is told where to send
        the browser, with the app's code."""
        who, held, refused = await asked(request)
        if refused is not None:
            return refused
        connection = await connections.make(who, held["app"])
        log.info("%s allowed the app %s to connect (connection %s)", who, held["app"], connection)
        code = provider.code_for(held, who, connection)
        there = construct_redirect_uri(held["redirect"], code=code, state=held.get("state"), iss=at.issuer)
        return JSONResponse({"redirect": there}, headers=NO_STORE)

    @app.post("/auth/connect/cancel", openapi_extra=for_the_page)
    async def cancel(request: Request) -> Response:
        """The person says no: the page is told where to send the browser, so the app hears it was refused."""
        _, held, refused = await asked(request)
        if refused is not None:
            return refused
        there = construct_redirect_uri(held["redirect"], error="access_denied", state=held.get("state"), iss=at.issuer)
        return JSONResponse({"redirect": there}, headers=NO_STORE)

    return provider
