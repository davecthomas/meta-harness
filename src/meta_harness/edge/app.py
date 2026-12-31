"""The edge: the console web app and the REST API on one origin.

- It serves the built console web app (console/dist) at /, falling back to
  index.html so the app's own routes load.
- It forwards each /v1 request to the owning service, adding the service key
  and naming the signed-in operator in X-MH-Actor, and streams responses
  through, so /v1/events/tail stays live.
- An identity outside the access list, MH_CONSOLE_OPERATORS, gets 403 on
  every /v1 path.

In the cloud the edge runs on Cloud Run, and the console's address is
a Firebase Hosting site, https://<console_site>.web.app (deploy/environment.json), which forwards every request
here. The edge signs operators in itself, with Google:

- The console shows Google's sign-in button (Google Identity Services). Its ID
  token goes to POST /auth/google, which verifies it (Google's signature, the
  console's OAuth client as audience, a verified email) and checks the access
  list. It then sets a session: a token signed with MH_SESSION_KEY, in the
  cookie `__session`, the only cookie Firebase Hosting passes to Cloud Run.
- Every /v1 request needs a valid session. Without one it gets 401, at any
  address, so the Cloud Run URL offers nothing without signing in, and only
  the console's origin can sign in (the OAuth client lists only it).
- The cookie is HttpOnly, Secure and SameSite=Strict, and a request that
  changes something must come from one of the console's origins, MH_CONSOLE_ORIGIN: a comma-separated list,
  the address people are given first. The console is served at more than one address while it moves to a new
  one, and a change from any of them is the console's.

- The live event stream does not go through Firebase Hosting, which ends a
  request at 60 seconds. POST /auth/stream-ticket gives a signed-in console a
  ticket: read-only, for /v1/events/tail only, good for five minutes. The
  console opens the stream on the edge's own Cloud Run address,
  MH_STREAM_ORIGIN, with the ticket in the query, and Cloud Run keeps it open
  for up to an hour. That address answers the console's origin for the stream
  only (CORS), and the ticket never reaches the event service.

- A conversation with Muxxy is a WebSocket, which Firebase Hosting does not pass, so the console opens it on
  MH_STREAM_ORIGIN too. POST /auth/talk-ticket gives a signed-in console a ticket for WS /v1/me/talk only, good
  for five minutes, which the console sends in the socket's first frame. The edge takes the socket from the
  console's origins only and passes it on to the planner as that person (meta_harness.edge.talk).

With MH_GOOGLE_CLIENT_ID unset (locally), MH_CONSOLE_DEV_IDENTITY names the
operator and there is no sign-in.

GET /v1/me answers who is signed in, their role, and their level for each area of the access table
(access_levels.py), which the console reads and never works out from a role; `roles` stays beside them for consoles
from before. GET /auth/config, the OAuth client id.

Who may use the console, and who is an admin, are the planner's users, which
an admin changes on the console's Users page (meta_harness.edge.directory).
MH_CONSOLE_OPERATORS and MH_CONSOLE_ADMINS are the first access list: they
decide until the planner has users, and seed them. Each request is held to the access table (access_levels.py): a
person reads an area their role reads and changes one it changes, and gets 403 with who can for any other
(auth.table_refusal). So a regular user reads most configuration and changes none of it, and reads no other
person's statistics. Every service's routes hold the same rule. The edge serves three areas itself:
GET /v1/admin/deploys says what is deployed, GET /v1/admin/cloud where it runs, and GET /v1/admin/logs reads the
VM's services' and the edge's logs from Cloud Logging (meta_harness.edge.logs).
"""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import jwt
from fastapi import Body, FastAPI, Query, Request, WebSocket
from starlette.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from meta_harness import access_levels, auth, console_links, fallback, said, spoken
from meta_harness import __version__, remote, retrying
from meta_harness.edge import added_servers, log_coverage, measurements
from meta_harness.edge.directory import Directory
from meta_harness.edge.slow import SlowReads
from meta_harness.edge.logs import (
    EDGE,
    MAX_MINUTES,
    MODEL_CALLS,
    UNITS,
    BadFilter,
    BadRange,
    LogsError,
    read_logs,
    time_range,
)
from meta_harness.run_service.paths import REPO_ROOT, deployed_commit
from meta_harness import errors
from meta_harness import environment
from meta_harness import inbound
from meta_harness import user_keys
from meta_harness.edge import talk
from meta_harness.edge import connect_goals, connect_mcp, connect_merge, connect_oauth, connect_plans, connect_progress
from meta_harness.edge import connect_tokens, connect_tools

log = logging.getLogger("meta_harness.edge")

# Path prefix to the env var holding the owning service's URL, and its local default.
ROUTES: list[tuple[str, str, str]] = [
    ("/v1/goals", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/repos", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/labels", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/trackers", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/activity", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/pulls", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/search", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/limits", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The Overview's report on all goals, and the box to ask about the work.
    ("/v1/overview", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # What needs the operator, across every goal and task: the one list every page reads (planner/needs.py).
    ("/v1/needs", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # Which systems outside Muxxy are down, and what of the caller's work each holds (planner/outside_api.py).
    ("/v1/outside", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # What is true now and what of the caller's work it affects, which every page's notices are drawn from
    # (planner/conditions.py).
    ("/v1/conditions", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The HTTP Gateway's version, which only the server can read (planner/gateway_version_api.py). The edge answers
    # /v1/version itself.
    ("/v1/version/gateway", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # What the supervisor last found, for the Overview's "Needs you" list.
    ("/v1/supervisor", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The edge answers /v1/me itself; the planner keeps each user's settings under it.
    ("/v1/me", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/config", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # How numbers, money, dates and times read, for every signed-in person (config/api.py).
    ("/v1/display", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # An operator's own GitHub connection: connect, see it, disconnect (planner/github_api.py).
    ("/v1/github", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/costs", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The console's users, for admins: every /v1/admin path is an admin's.
    ("/v1/admin/users", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The sysadmin console: user statistics, for the person who runs the deployment.
    ("/v1/sysadmin", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The email domains an admin may invite a user from.
    ("/v1/admin/invite-domains", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The words of the invite email, which the sysadmin writes on the Users page (planner/invite_email.py).
    ("/v1/admin/invite-email", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    # The privacy policy and the terms of service, which the sysadmin writes (planner/public_pages.py).
    ("/v1/admin/pages", "MH_PLANNER_URL", "http://127.0.0.1:8303"),
    ("/v1/tasks", "MH_TASKS_URL", "http://127.0.0.1:8302"),
    # What the work costs, per task, pull request and goal, for the Performance page.
    ("/v1/performance", "MH_TASKS_URL", "http://127.0.0.1:8302"),
    # How each reviewer's findings turned out, for the Admin menu's Reviewers page.
    ("/v1/reviewers", "MH_TASKS_URL", "http://127.0.0.1:8302"),
    ("/v1/events", "MH_EVENTS_URL", "http://127.0.0.1:8301"),
    ("/v1/kill-switch", environment.MH_SCHEDULER_URL.name, environment.MH_SCHEDULER_URL.default),
]
# A deploy restarts each service for a few seconds. A request that cannot connect is tried again for this
# long: a refused connection means the service never saw it, so even a change is safe to send again.
RESTART_WAIT_SECONDS = 20.0
# Request headers the edge passes on; it sets Authorization and X-MH-Actor itself.
PASSED_HEADERS = {"content-type", "accept", "last-event-id"}
# cache-control: the edge sets its own (no-store), so an upstream's cannot let Firebase Hosting cache.
DROPPED_RESPONSE_HEADERS = {"content-length", "transfer-encoding", "connection", "content-encoding", "cache-control"}
# Marks a change the console knows is harmless to send twice (retrying.REPEATABLE): one a service's restart cut
# short is sent again once the service is back. One that timed out is not: each try can cost a model call.
REPEATABLE = retrying.REPEATABLE


USERS_PATH = "/v1/admin/users"

# What a refusal means to whoever reads the log. A signed-out browser gets 401 as a matter of course, so it
# is not a warning. A 403 is a signed-in person who may not do this, and an admin can fix it.
REFUSALS: dict[int, tuple[int, str]] = {
    401: (logging.INFO, "the request had no valid session, as from a signed-out browser. No action is needed."),
    403: (
        logging.WARNING,
        "the person is signed in but may not do this. If they should, add them or raise their role on the Users page.",
    ),
}


def operators_from_env() -> set[str]:
    return {o.strip().lower() for o in environment.MH_CONSOLE_OPERATORS().split(",") if o.strip()}


def admins_from_env() -> set[str]:
    return {a.strip().lower() for a in environment.MH_CONSOLE_ADMINS().split(",") if a.strip()}


def sysadmins_from_env() -> set[str]:
    """MH_SYSADMINS: the only accounts that may be an admin, whatever role a user's record holds. The
    deployment sets it, so nobody becomes a sysadmin from inside the console. Empty: the users' roles decide."""
    return {a.strip().lower() for a in environment.MH_SYSADMINS().split(",") if a.strip()}


# Calls only a control-plane service makes. The edge forwards with its service key, so it refuses these from a
# browser: appending events (which would forge the audit record and a goal's counted spend), setting a task's
# status, recovery, drive or text, and reading a document fix's seed, the whole document its run service commits.
SERVICE_ONLY_TASK_CALLS = ("status", "recover", "drive", "name", "seed", "text")
# How soon a console is told to ask again while the edge has not yet read who may use it.
NOT_READY_RETRY_SECONDS = 2


def canonical(path: str) -> bool:
    """Whether a path has no empty, `.` or `..` segment and no backslash. The role checks read the path as
    sent, and the HTTP client collapses dot segments when it forwards, so `/v1/goals/../admin/users` would pass
    as a goals path and arrive as an admin one."""
    segments = path.split("/")[1:]
    return "\\" not in path and all(s not in ("", ".", "..") for s in segments)


# What a forwarded path keeps as it is: the characters a path part may hold unencoded. `%` is not one of them.
PATH_SAFE = "/:@!$&'()*+,;="


def forwarded_path(request: Request) -> str:
    """The path the edge checked, encoded once for the service. uvicorn has decoded the path once already, and the
    service decodes what the edge sends once more, so the service routes on the path the checks read. The path as
    Starlette shows it leaves a `%` as it is, and the service would decode that a second time."""
    return quote(request.scope["path"], safe=PATH_SAFE)


def service_only(method: str, path: str) -> bool:
    """Whether a request is one only a control-plane service may make, never a browser."""
    if path == "/v1/events" or path.startswith("/v1/events/"):
        return method in WRITE_METHODS
    # Submitting a task names its repo, which the run service clones and pushes to. Only the planner does it.
    if path == "/v1/tasks":
        return method in WRITE_METHODS
    # The planner reads tasks that need names and checks which tasks a fault blocks.
    if path in ("/v1/tasks/unnamed", "/v1/tasks/health-impact"):
        return True
    parts = path.split("/")
    return len(parts) == 5 and parts[1:3] == ["v1", "tasks"] and parts[4] in SERVICE_ONLY_TASK_CALLS


# A task's calls the planner answers, not the Task API: each writes to the code host, whose access the planner
# holds (planner/restart_checks_api.py).
PLANNER_TASK_CALLS = ("restart-checks",)


def target_for(path: str) -> str | None:
    parts = path.split("?")[0].split("/")
    if len(parts) == 5 and parts[1:3] == ["v1", "tasks"] and parts[4] in PLANNER_TASK_CALLS:
        return (environment.MH_PLANNER_URL() or "http://127.0.0.1:8303").rstrip("/")
    for prefix, env, default in ROUTES:
        if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
            return environment.by_name(env, default).rstrip("/")
    return None


GOOGLE_KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
SESSION_COOKIE = "__session"
# 36 hours: a sign-in in the morning lasts through the next day's work. Length costs little, since every request
# checks the access list again, so an operator taken off it is refused at once, signed in or not.
SESSION_SECONDS = 36 * 3600
# A ticket opens one thing on the edge's own address, which no session cookie reaches: the event stream or a
# conversation. Long enough to cover a reconnect after a dropped connection.
TICKET_SECONDS = 300
STREAM_PATH = "/v1/events/tail"
STREAM = "stream"
# What a person off the access list is told, and one who asks before the edge has read the list.
NOT_LISTED = "{who} is not on the console's access list. Ask an admin to add you"
NOT_READY = (
    "Muxxy has not read the list of the console's users yet, so it lets nobody in for now. "
    "Try again in a few seconds. If this goes on, the planner is down: see Admin, Logs"
)
# Changes, which must come from the console's origin.
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class SignInError(errors.YoursToFix, ValueError):
    pass


def google_verifier(client_id: str) -> Callable[[str], str]:
    """A function from a Google ID token to its verified email.

    The token is the RS256 JWT that Google Identity Services hands the console after sign-in. Its
    audience is the console's OAuth client, and its email must be one Google verified.
    """
    keys = jwt.PyJWKClient(GOOGLE_KEYS_URL, cache_keys=True)

    def verify(token: str) -> str:
        if not token:
            raise SignInError("no Google ID token")
        try:
            claims = jwt.decode(
                token,
                keys.get_signing_key_from_jwt(token).key,
                algorithms=["RS256"],
                audience=client_id,
                issuer=GOOGLE_ISSUERS,
            )
        except jwt.PyJWTError as err:
            raise SignInError(str(err)) from err
        if not claims.get("email_verified"):
            raise SignInError("Google has not verified this account's email")
        return str(claims.get("email", "")).lower()

    return verify


def first_name(credential: str) -> str | None:
    """The first name in a Google ID token that has already been verified, or None. The invite email signs off
    with the inviter's; reading it again here keeps the verifier returning the email alone."""
    try:
        name = jwt.decode(credential, options={"verify_signature": False}).get("given_name")
    except jwt.PyJWTError:
        return None
    return str(name).strip()[:80] or None if name else None


# The roles a sysadmin may view the console as, each as the log names it. No other view is a session's.
VIEWS = {access_levels.USER: "a regular user", access_levels.MUXXY_DEV: "a Muxxy dev"}


def new_session(who: str, key: str, now: float | None = None, view: str = "", expires: int | None = None) -> str:
    """A signed session for this operator. view: the role of VIEWS a sysadmin's session is held to, until they
    switch back. expires: when it ends, for a session that replaces another and must not outlast it."""
    issued = int(now if now is not None else time.time())
    claims: dict[str, Any] = {"sub": who, "iat": issued, "exp": expires or issued + SESSION_SECONDS}
    if view:
        claims["view"] = view
    return jwt.encode(claims, key, algorithm="HS256")


def session_claims(token: str, key: str, scope: str = "session") -> dict[str, Any]:
    """What a valid session holds (or, with another scope, a ticket of that scope), or {} when it is missing,
    forged, expired or of another scope: a ticket is no session, and a ticket for one thing opens no other."""
    if not token:
        return {}
    try:
        claims = jwt.decode(token, key, algorithms=["HS256"], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        return {}
    return claims if claims.get("scope", "session") == scope else {}


def session_identity(token: str, key: str, scope: str = "session") -> str:
    """The operator a session (or, with another scope, a ticket of that scope) names, or "" when it is missing,
    forged, expired, or of another scope."""
    return str(session_claims(token, key, scope).get("sub") or "")


def content_policy(stream_base: str) -> str:
    """What the console's page may load and connect to: itself, Google's sign-in button, the Inter font, and
    the event stream's address. Mantine writes styles inline, so inline styles stay allowed; scripts do not."""
    google = "https://accounts.google.com/gsi/"
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src 'self' {google}client",
            f"style-src 'self' 'unsafe-inline' https://fonts.googleapis.com {google}style",
            "font-src 'self' data: https://fonts.gstatic.com",
            "img-src 'self' data: blob:",
            # The event stream's address, and the same address as a WebSocket's for a conversation.
            f"connect-src 'self' {google}"
            + (f" {stream_base} {stream_base.replace('http', 'ws', 1)}" if stream_base else ""),
            f"frame-src {google}",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "object-src 'none'",
        ]
    )


def page_headers(stream_base: str) -> dict[str, str]:
    """The headers the console's page is served with. No other site may frame it, the browser keeps to the
    declared content types, and another site is told the console's address only, never the page's path. Google's
    sign-in button reads that address, so the referrer is cut to the origin and not removed."""
    return {
        # A browser asks whether its copy of the page is current before it uses it. With no rule it can go on
        # using an old copy, with that copy's policy, after a deploy.
        "Cache-Control": "no-cache",
        "Content-Security-Policy": content_policy(stream_base),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
    }


def new_ticket(who: str, key: str, now: float | None = None, scope: str = STREAM, view: str = "") -> str:
    """A ticket for one thing (`scope`). view: the role a sysadmin is viewing the console as, as their session
    says."""
    issued = int(now if now is not None else time.time())
    claims = {"sub": who, "scope": scope, "iat": issued, "exp": issued + TICKET_SECONDS}
    if view:
        claims["view"] = view
    return jwt.encode(claims, key, algorithm="HS256")


NEEDS_SIGN_IN = "A conversation needs a signed-in person."
KEEPS_ITS_VIEW = "The conversation runs under the view it opened with (voice-pages.md)."
ONLY_CONSOLE = "Only the console and the probes call it."
PASSES_ON = "It passes a request to another service or serves the console. The words belong on the routes it reaches."
NO_EDGE_CLIENT = "The planner has no client for the edge, so a spoken request cannot reach it."
NO_EDGE_CLIENT_PAGES = (
    "The planner has no client for the edge. A person reaches it by opening its page, which the page catalog holds."
)


def _unspoken(why: str) -> dict[str, Any]:
    """The `openapi_extra` of an edge route that has no words, with the reason."""
    return spoken.route(spoken.Unspoken(why))


def create_app(
    dist: Path | None = None,
    operators: set[str] | None = None,
    identity: str | None = None,
    service_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    restart_wait_seconds: float = RESTART_WAIT_SECONDS,
    google_client_id: str | None = None,
    session_key: str | None = None,
    console_origin: str | None = None,
    verify_google: Callable[[str], str] | None = None,
    stream_origin: str | None = None,
    admins: set[str] | None = None,
    logs_transport: httpx.AsyncBaseTransport | None = None,
    directory: Directory | None = None,
    sysadmins: set[str] | None = None,
) -> FastAPI:
    # A bad list of the servers that hold only task sandboxes falls back to none and is logged (fallback.py).
    added_servers.there()
    app_dir = dist or REPO_ROOT / "console" / "dist"
    allowed = operators if operators is not None else operators_from_env()
    admin_list = admins if admins is not None else admins_from_env()
    strangers = sorted(admin_list - allowed) if allowed else []
    if strangers:
        raise RuntimeError(
            f"MH_CONSOLE_ADMINS names {', '.join(strangers)}, who MH_CONSOLE_OPERATORS does not. Add them to "
            "MH_CONSOLE_OPERATORS, then deploy"
        )

    local_identity = (identity if identity is not None else environment.MH_CONSOLE_DEV_IDENTITY()).lower()
    key = service_key if service_key is not None else environment.MH_SERVICE_KEY()
    client_id = google_client_id if google_client_id is not None else environment.MH_GOOGLE_CLIENT_ID()
    signing_key = session_key if session_key is not None else environment.MH_SESSION_KEY()
    origins = console_links.origins(console_origin)
    bad = [o for o in origins if not console_links.usable(o)]
    if bad:
        raise RuntimeError(
            f"MH_CONSOLE_ORIGIN holds {', '.join(bad)}, which is not an https address. Set it to the console's "
            "addresses, comma-separated, such as https://<console_site>.web.app"
        )
    # The address people are given: named in a refusal, so the operator knows where to go.
    origin = origins[0] if origins else ""
    stream_base = (stream_origin if stream_origin is not None else environment.MH_STREAM_ORIGIN()).rstrip("/")
    if client_id and not signing_key:
        raise RuntimeError(
            "MH_GOOGLE_CLIENT_ID is set without MH_SESSION_KEY, so the console could not sign anyone in. Set "
            "MH_SESSION_KEY, then deploy"
        )
    if client_id and not origin:
        raise RuntimeError(
            "MH_GOOGLE_CLIENT_ID is set without MH_CONSOLE_ORIGIN: the console could not tell its own changes from another "
            "site's. Set MH_CONSOLE_ORIGIN to the console's address, such as https://<console_site>.web.app"
        )
    verify = verify_google or (google_verifier(client_id) if client_id else None)
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None), transport=transport)
    # For the edge's own reads of the planner (the privacy and terms pages): a GET, retried before it fails.
    reader = remote.connect("planner", transport=transport, timeout=10.0, policy=retrying.QUICK)
    # The planner's users decide who may sign in and who is an admin. With a stand-in transport (a test) and no
    # directory given, there is no planner to ask and the first access list decides.
    users = directory or Directory(
        None if transport is not None else (environment.MH_PLANNER_URL() or "http://127.0.0.1:8303"),
        key,
        allowed,
        admin_list,
    )
    only = sysadmins if sysadmins is not None else sysadmins_from_env()

    def is_admin(who: str) -> bool:
        """Whether this user is the deployment's sysadmin: an admin by their record, and one of MH_SYSADMINS
        when the deployment names any. What else their role reads and changes is the access table's
        (access_levels.py)."""
        return users.is_admin(who) and (not only or who in only)

    def view_of(request: Request) -> str:
        """The role this sysadmin's session views the console as, or "" for their own. The session itself says so,
        signed, since the console's host passes the edge no other cookie."""
        if verify is None:
            return ""
        return str(session_claims(request.cookies.get(SESSION_COOKIE, ""), signing_key).get("view") or "")

    def refused_by_table(request: Request, who: str, role: str | None = None) -> Response | None:
        """The 403 or 404 for a request about an area of the access table the person's role does not hold at the level
        it needs, or None (auth.table_refusal). Every check of a request uses this with the role it sends (role_of), so a
        sysadmin's view as another role is held here and in the services, not only on the page. It reads the path
        the edge forwards, so a service's own check of the same table answers the same."""
        resolved = role_of(who, view_of(request)) if role is None else role
        refused = auth.table_refusal(who, resolved, request.method, request.scope["path"])
        return (
            None if refused is None else private(JSONResponse({"detail": str(refused)}, status_code=refused.answers()))
        )

    def role_of(who: str, view: str) -> str:
        """The role a service is told the user has (X-MH-Role): admin for the sysadmin, muxxy_dev for a Muxxy dev,
        and user for anyone else. A sysadmin viewing the console as another role has that role, and a view changes
        nobody else's. A service reads what else the role lets the user read and change (access_levels.py)."""
        if is_admin(who):
            return (view if view in VIEWS else access_levels.USER) if view else access_levels.ADMIN
        return access_levels.MUXXY_DEV if users.role(who) == access_levels.MUXXY_DEV else access_levels.USER

    app = FastAPI(title="meta-harness edge", docs_url=None, redoc_url=None)
    said.install_scrubber(app)
    # A bad value falls back to 0.5 seconds and is logged (fallback.py).
    slow_reads = SlowReads(
        fallback.seconds(
            environment.MH_EDGE_SLOW_READ_SECONDS.name, float(environment.MH_EDGE_SLOW_READ_SECONDS.default)
        )
    )

    @app.middleware("http")
    async def log_refusals(request: Request, call_next: Callable[[Request], Any]) -> Response:
        response = await measurements.measure(request, call_next, slow_reads)
        if response.status_code in REFUSALS:
            level, meaning = REFUSALS[response.status_code]
            log.log(
                level,
                "The edge refused %s %s with %s: %s",
                request.method,
                request.url.path,
                response.status_code,
                meaning,
                extra={"problem": "setup", "fix_at": "users"},
            )
        return response

    # Added last, so it is outermost: it compresses a JSON answer for a browser that takes it, and leaves a stream.
    app.add_middleware(GZipMiddleware, exclude_content_types=("text/event-stream",))

    def signed_in(request: Request) -> tuple[str, Response | None]:
        """Who is asking, and the refusal to send when they may not. With Google sign-in on, only a
        valid session counts; locally, MH_CONSOLE_DEV_IDENTITY names the operator."""
        if verify is not None:
            who = session_identity(request.cookies.get(SESSION_COOKIE, ""), signing_key)
            if not who and request.url.path == STREAM_PATH:
                who = session_identity(request.query_params.get("ticket", ""), signing_key, scope=STREAM)
            if not who:
                return "", private(JSONResponse({"detail": "not signed in"}, status_code=401))
        else:
            who = local_identity
            if not who:
                return "", JSONResponse({"detail": "nobody is signed in: set MH_CONSOLE_DEV_IDENTITY"}, status_code=401)
        return who, on_the_list(who)

    def on_the_list(who: str) -> Response | None:
        """The refusal for a person the user list does not let in, or None for one it does. Asked on every
        request, so a person taken off the list is refused at once, whatever they still hold."""
        if not users.ready():
            return not_ready()
        if not users.allowed(who):
            return private(JSONResponse({"detail": NOT_LISTED.format(who=who)}, 403))
        return None

    def access(request: Request) -> tuple[str, str, Response | None]:
        """Check access and role together off the event loop. Either can wait for the planner."""
        who, denied = signed_in(request)
        return who, role_of(who, view_of(request)) if denied is None else "", denied

    def not_ready() -> Response:
        """The edge has not read the console's users yet, as on a fresh instance while the planner restarts.
        It lets nobody in on a guess: the answer says to try again, and the console does."""
        return private(
            JSONResponse(
                {"detail": NOT_READY},
                status_code=503,
                headers={"Retry-After": str(NOT_READY_RETRY_SECONDS), retrying.NOT_SENT_HEADER: "1"},
            )
        )

    def private(response: Response) -> Response:
        # Firebase Hosting caches what a response lets it; nothing signed-in may be cached.
        response.headers["Cache-Control"] = "no-store"
        return response

    def foreign(request: Request) -> JSONResponse | None:
        """A change from a page that is not the console's: refused, whatever cookie it carries."""
        if not origin or request.method not in WRITE_METHODS:
            return None
        sent = request.headers.get("origin", "").rstrip("/")
        # A browser names the page a change comes from, in Origin or, for a same-origin request some send
        # without it, in Sec-Fetch-Site. A change that names neither is not known to be the console's.
        same = sent in origins or (not sent and request.headers.get("sec-fetch-site") == "same-origin")
        if not same:
            detail = f"changes come only from {origin}: open the console there and make the change in it"
            return private(JSONResponse({"detail": detail}, status_code=403))
        return None

    @app.get("/auth/config", openapi_extra=_unspoken(ONLY_CONSOLE))
    def auth_config() -> Response:
        # The version and commit are public: the sign-in footer shows them, and /v1/version needs a session.
        body = {"google_client_id": client_id or None, "version": __version__, "commit": deployed_commit()}
        # Where an AI app connects, for Settings to show: null where it is the address the console was opened at.
        body["mcp_address"] = connect_oauth.addresses(origins).resource if origins else None
        return private(JSONResponse(body))

    @app.post("/auth/google", openapi_extra=_unspoken(NEEDS_SIGN_IN))
    def sign_in(request: Request, credential: str = Body(embed=True)) -> Response:
        refused = foreign(request)
        if refused:
            return refused
        if verify is None:
            return private(JSONResponse({"detail": "Google sign-in is off here"}, status_code=404))
        try:
            who = verify(credential)
        except SignInError as err:
            return private(
                JSONResponse({"detail": f"Google sign-in failed: {err}. Try signing in again"}, status_code=401)
            )
        if not users.ready():
            return not_ready()
        if not users.allowed(who):
            return private(JSONResponse({"detail": NOT_LISTED.format(who=who)}, status_code=403))
        users.signed_in(who, first_name(credential))
        response = private(JSONResponse({"identity": who}))
        response.set_cookie(
            SESSION_COOKIE,
            new_session(who, signing_key),
            max_age=SESSION_SECONDS,
            httponly=True,
            secure=True,
            samesite="strict",
            path="/",
        )
        return response

    def ticket_for(scope: str) -> Callable[[Request], Response]:
        """The route that gives a signed-in console the edge's own address and a ticket for one thing there."""

        def issue(request: Request) -> Response:
            who, denied = signed_in(request)
            if denied:
                return denied
            refused = foreign(request)
            if refused:
                return refused
            ticket = new_ticket(who, signing_key, scope=scope, view=view_of(request)) if verify is not None else None
            return private(JSONResponse({"base": stream_base, "ticket": ticket}))

        return issue

    # Where to open the live event stream, or a conversation with Muxxy, and the ticket that opens it.
    app.post("/auth/stream-ticket", openapi_extra=_unspoken(ONLY_CONSOLE))(ticket_for(STREAM))
    app.post("/auth/talk-ticket", openapi_extra=_unspoken(ONLY_CONSOLE))(ticket_for(talk.SCOPE))

    def admit(ticket: str) -> dict[str, str]:
        """The headers the planner is sent for the person a talk ticket names: who they are and their role, as on
        every request the edge forwards. With no sign-in (locally) the operator is MH_CONSOLE_DEV_IDENTITY.

        Raises:
            UnknownKey: The ticket is missing, forged, expired or for something else.
            NotReady: The edge has not read the console's users yet.
            NotAllowed: The person is not on the access list.
        """
        claims = (
            session_claims(ticket, signing_key, scope=talk.SCOPE) if verify is not None else {"sub": local_identity}
        )
        who = str(claims.get("sub") or "")
        if not who:
            raise inbound.UnknownKey(*talk.NO_TICKET)
        if not users.ready():
            raise inbound.NotReady(NOT_READY)
        if not users.allowed(who):
            raise inbound.NotAllowed(NOT_LISTED.format(who=who))
        role = role_of(who, str(claims.get("view") or ""))
        return {"Authorization": f"Bearer {key}", "X-MH-Actor": who, "X-MH-Role": role}

    # The service that owns the conversation's path, as the route table says, for its socket. A handshake is
    # retried as any call to it is, long enough to outlast its restart in a deploy.
    planner = remote.connect("planner", target_for(talk.PATH) or "", transport=transport)

    tasks = remote.connect("tasks", target_for("/v1/tasks") or "", transport=transport)

    @app.websocket(talk.PATH)
    async def talk_socket(websocket: WebSocket) -> None:
        """A conversation with Muxxy, passed on to the planner as the person the console's ticket names."""
        if origin and websocket.headers.get("origin", "").rstrip("/") not in origins:
            raise inbound.NotAllowed(
                f"A conversation opens only from {origin}.", "Open the console there and press Talk with Muxxy."
            )
        await talk.carry(await inbound.accept(websocket), admit, planner)

    if verify is not None and signing_key and origins:
        # An AI app signs in as a person (docs/specs/connect-apps.md). With no Google sign-in there is no session
        # to allow an app from and no key to sign its tokens with, so there are no such routes.
        signer, connections = connect_tokens.Signer(signing_key), connect_oauth.Connections(planner, key)
        connect_oauth.register(app, signer, connections, origins, signed_in, foreign)
        app_signs_in = (signer, connections, connect_oauth.addresses(origins))
        tools = connect_mcp.register(app, origins, on_the_list, lambda who: role_of(who, ""), app_signs_in)
        as_person = connect_tools.AsThePerson(planner, key)
        connect_goals.add(tools, as_person, connections, origin)
        connect_plans.add(tools, as_person, origin)
        connect_progress.add(tools, as_person, origin)
        connect_merge.add(tools, as_person, connect_tools.AsThePerson(tasks, key), origin)
    elif verify is None:
        # A local stack: the tools answer as the console does, as MH_CONSOLE_DEV_IDENTITY, and count no goals.
        tools = connect_mcp.register(app, origins, on_the_list, lambda who: role_of(who, ""), None, local_identity)
        as_person = connect_tools.AsThePerson(planner, key)
        connect_goals.add(tools, as_person, None, origin)
        connect_plans.add(tools, as_person, origin)
        connect_progress.add(tools, as_person, origin)
        connect_merge.add(tools, as_person, connect_tools.AsThePerson(tasks, key), origin)

    @app.post("/auth/logout", openapi_extra=_unspoken(NEEDS_SIGN_IN))
    def sign_out() -> Response:
        response = private(JSONResponse({"signed_out": True}))
        response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return response

    @app.get(
        "/health", openapi_extra=spoken.route(spoken.Unspoken("Only probes call it, to see that the edge answers."))
    )
    async def health(request: Request) -> dict:
        complete = await log_coverage.check(request.headers.get(log_coverage.HEADER, ""), key, logs_transport)
        return {"status": "ok"} if complete is None else {"status": "ok", "logs_complete": complete}

    @app.get("/v1/me", openapi_extra=_unspoken(NO_EDGE_CLIENT))
    def me(request: Request) -> Response:
        who, denied = signed_in(request)
        if denied:
            return denied
        # The role and each area's level for it: for a sysadmin viewing as another role, that role's. `roles` is what
        # consoles from before them read.
        role = role_of(who, view_of(request))
        roles = ["operator", "admin", "sysadmin"] if role == access_levels.ADMIN else ["operator"]
        found: dict[str, Any] = {
            "identity": who,
            "roles": roles,
            "role": role,
            "areas": access_levels.levels_of(role, who, trusted=users.is_trusted(who)),
        }
        if is_admin(who) and verify is not None:
            # A sysadmin may view the console as another role, and is told which.
            found["view"] = "sysadmin" if role == access_levels.ADMIN else role
        return private(JSONResponse(found))

    @app.post("/auth/view", openapi_extra=_unspoken(KEEPS_ITS_VIEW))
    def view(request: Request, to: str = Body(embed=True, alias="as")) -> Response:
        """A sysadmin switches between the console as a regular user ("user") or a Muxxy dev ("muxxy_dev") sees it and
        their own ("sysadmin"). The session is replaced by one that says which, and ends when the old one would
        have."""
        who, denied = signed_in(request)
        if denied:
            return denied
        refused = foreign(request)
        if refused:
            return refused
        if verify is None:
            return private(
                JSONResponse(
                    {"detail": "this console has no sign-in, so there is no view to switch: use it as it is"},
                    status_code=404,
                )
            )
        if to not in (*VIEWS, "sysadmin"):
            return private(
                JSONResponse(
                    {"detail": 'send `{"as": "user"}`, `{"as": "muxxy_dev"}` or `{"as": "sysadmin"}`'}, status_code=422
                )
            )
        if not is_admin(who):
            return private(
                JSONResponse(
                    {"detail": f"{who} is not a sysadmin, and only a sysadmin has another view to switch to"},
                    status_code=403,
                )
            )
        ends = int(session_claims(request.cookies.get(SESSION_COOKIE, ""), signing_key)["exp"])
        log.info("%s now views the console as %s", who, VIEWS.get(to, "the sysadmin"))
        response = private(JSONResponse({"identity": who, "view": to}))
        response.set_cookie(
            SESSION_COOKIE,
            new_session(who, signing_key, view=to if to in VIEWS else "", expires=ends),
            max_age=max(1, ends - int(time.time())),
            httponly=True,
            secure=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.get("/v1/version", openapi_extra=_unspoken(NO_EDGE_CLIENT))
    def version(request: Request) -> Response:
        """What runs: the version every shipping pull request bumps, and the commit, which tells apart deployments
        of one version. MH_COMMIT is the deployed commit; locally, the checkout's."""
        who, denied = signed_in(request)
        if denied:
            return denied
        if refused := refused_by_table(request, who):
            return refused
        return private(JSONResponse({"version": __version__, "commit": deployed_commit()}))

    @app.get("/v1/admin/logs", openapi_extra=_unspoken(NO_EDGE_CLIENT_PAGES))
    async def admin_logs(
        request: Request,
        unit: str | None = None,
        severity: str | None = None,
        minutes: int = Query(60, ge=1, le=MAX_MINUTES),
        q: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        page: str | None = None,
        user: str | None = None,
        repo: str | None = None,
    ) -> Response:
        """A page of log entries of one VM unit, or the edge, or all of them, or the model calls, for the Logs
        page: the newest, or with `page` the next older ones. The answer's `start` is the start it read from: an
        older page is read with it and the same filters, and `next` is the token for that page (null when none
        is left). user (an email) and repo: only the model calls made for that user and in that repo."""
        who, role, denied = await asyncio.to_thread(access, request)
        if denied:
            return denied
        if refused := refused_by_table(request, who, role):
            return refused
        try:
            since, until = time_range(minutes, start, end)
            people = user_keys.emails_by_id(await asyncio.to_thread(users.emails))
            read = await read_logs(
                unit,
                severity,
                since,
                q,
                until=until,
                page=page,
                transport=logs_transport,
                user_id=user_keys.user_id(user) if user else None,
                repo=repo,
                people=people,
            )
        except (LogsError, BadRange, BadFilter) as err:
            return private(JSONResponse({"detail": str(err)}, status_code=err.answers()))
        return private(
            JSONResponse(
                {
                    "entries": read["entries"],
                    "next": read["next"],
                    "start": since.isoformat(),
                    "end": until.isoformat() if until else None,
                    "units": [*UNITS, EDGE, MODEL_CALLS],
                }
            )
        )

    @app.get("/v1/admin/deploys", openapi_extra=_unspoken(NO_EDGE_CLIENT_PAGES))
    def deploys(request: Request) -> Response:
        """What is deployed: the commit the release stack deployed to the VM and the edge, and the edge's revision.
        Where it runs is /v1/admin/cloud's, which fewer people read."""
        who, denied = signed_in(request)
        if denied:
            return denied
        if refused := refused_by_table(request, who):
            return refused
        return private(
            JSONResponse(
                {
                    "version": __version__,
                    "commit": deployed_commit(),
                    "revision": environment.K_REVISION() or None,
                }
            )
        )

    @app.get("/v1/admin/cloud", openapi_extra=_unspoken(ONLY_CONSOLE))
    def cloud(request: Request) -> Response:
        """Where the deployment runs: its Google Cloud project, region and zone, and its servers that hold only task
        sandboxes, for the Google Cloud page's links."""
        who, denied = signed_in(request)
        if denied:
            return denied
        if refused := refused_by_table(request, who):
            return refused
        return private(
            JSONResponse(
                {
                    "project": environment.MH_PROJECT() or None,
                    "region": environment.MH_REGION() or None,
                    "zone": environment.MH_ZONE() or None,
                    "servers": added_servers.there(),
                }
            )
        )

    @app.api_route(
        "/v1/{rest:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        openapi_extra=_unspoken(PASSES_ON),
    )
    async def forward(request: Request, rest: str) -> Response:
        who, role, denied = await asyncio.to_thread(access, request)
        if denied:
            return denied
        refused = foreign(request)
        if refused:
            return refused
        if not canonical(request.url.path):
            return private(
                JSONResponse(
                    {"detail": "the path has an empty, '.' or '..' part; send the path of the page or call itself"},
                    status_code=400,
                )
            )
        if service_only(request.method, request.url.path):
            return private(
                JSONResponse(
                    {
                        "detail": "only Muxxy's own services may make this call. Do this from the console's pages instead"
                    },
                    status_code=403,
                )
            )
        if refused := refused_by_table(request, who, role):
            return refused
        user_path = request.url.path == USERS_PATH or request.url.path.startswith(USERS_PATH + "/")
        # The seed and the sign-in report are the edge's own calls, never a browser's.
        if user_path and request.url.path.endswith(("/seed", "/signed-in")):
            return private(JSONResponse({"detail": "not a console path"}, status_code=404))
        base = target_for(request.url.path)
        if base is None:
            return JSONResponse({"detail": f"no service owns {request.url.path}"}, status_code=404)
        headers = {k: v for k, v in request.headers.items() if k.lower() in PASSED_HEADERS}
        # The ticket is the edge's; the event service never sees it.
        params = httpx.QueryParams([(k, v) for k, v in request.query_params.multi_items() if k != "ticket"])
        headers["Authorization"] = f"Bearer {key}"
        headers["X-MH-Actor"] = who
        # The role too, which decides what the user reads and changes beyond their own work (access_levels.py).
        headers["X-MH-Role"] = role
        content = await request.body()
        waited, pause = 0.0, 0.25
        while True:
            upstream = client.build_request(
                request.method, f"{base}{forwarded_path(request)}", params=params, headers=headers, content=content
            )
            try:
                try:
                    response = await client.send(upstream, stream=True)
                finally:
                    # The planner may have saved the change even if its reply was lost.
                    if user_path and request.method in WRITE_METHODS:
                        users.changed()
                # A request the service's stop cut short (inbound.answered_at_stop): one safe to repeat goes again
                # once the service is back. Any other is passed on, and the console says it may have been saved.
                harmless = request.method in retrying.SAFE_METHODS or request.headers.get(REPEATABLE) == "1"
                if response.headers.get(retrying.RESTARTING) == "1" and harmless and waited < restart_wait_seconds:
                    await response.aclose()
                    log.warning(
                        "%s %s: the service stopped while answering; sending it again",
                        request.method,
                        request.url.path,
                        extra={"problem": "outside"},
                    )
                    await asyncio.sleep(pause)
                    waited += pause
                    pause = min(pause * 2, 2.0)
                    continue
                break
            except httpx.TransportError as err:
                # A request that never arrived can always go again; one that may have, only if that is harmless.
                never_arrived = isinstance(err, retrying.NOT_SENT)
                cut_short = request.headers.get(REPEATABLE) == "1" and not isinstance(err, httpx.TimeoutException)
                unsafe = not never_arrived and not cut_short and request.method not in retrying.SAFE_METHODS
                exhausted = waited >= restart_wait_seconds
                if unsafe or exhausted:
                    request.state.upstream_timeout = isinstance(err, httpx.TimeoutException)
                if unsafe:
                    log.error(
                        "%s %s failed and is not safe to repeat: %s: %s",
                        request.method,
                        request.url.path,
                        type(err).__name__,
                        err,
                        extra={"problem": "outside"},
                    )
                    return JSONResponse(
                        {
                            "detail": "Muxxy did not finish answering, so the change may or may not "
                            "have been saved. Reload the page and check before you try again"
                        },
                        status_code=502,
                    )
                if exhausted:
                    log.error(
                        "%s %s gave up after %.1fs: %s: %s",
                        request.method,
                        request.url.path,
                        waited,
                        type(err).__name__,
                        err,
                        extra={"problem": "outside"},
                    )
                    return private(
                        JSONResponse(
                            {"detail": "Muxxy is updating and is not back yet. Try again in a minute"},
                            status_code=503,
                            headers={"Retry-After": "5", retrying.NOT_SENT_HEADER: "1"},
                        )
                    )
                log.warning(
                    "%s %s: %s: %s; trying again in %.2fs",
                    request.method,
                    request.url.path,
                    type(err).__name__,
                    err,
                    pause,
                    extra={"problem": "outside"},
                )
                await asyncio.sleep(pause)
                waited += pause
                pause = min(pause * 2, 2.0)
            except httpx.HTTPError as err:
                return JSONResponse({"detail": f"{base} is unreachable: {err}. Try again in a minute"}, status_code=502)
        passed = {k: v for k, v in response.headers.items() if k.lower() not in DROPPED_RESPONSE_HEADERS}
        passed["Cache-Control"] = "no-store"
        # The console opens the stream on this address from its own origin: let it read the stream, only.
        asking = request.headers.get("origin", "").rstrip("/")
        if origins and request.url.path == STREAM_PATH and asking in origins:
            passed["Access-Control-Allow-Origin"] = asking
            passed["Vary"] = "Origin"

        async def body():
            # A response already read (an in-process transport) is sent whole; a live one streams.
            if response.is_stream_consumed:
                yield response.content
                return
            try:
                async for chunk in response.aiter_raw():
                    yield chunk
            except httpx.HTTPError as err:
                # The service behind an open event stream restarted, as each does in a deploy. The stream ends
                # here and the console opens it again by itself (it asks from the last event it had). Left
                # unhandled, every open stream wrote a traceback as an ERROR on each deploy, with nothing wrong.
                if request.url.path != STREAM_PATH:
                    raise
                log.info("the event stream to a console ended as its service restarted (%s)", type(err).__name__)

        return StreamingResponse(
            body(),
            status_code=response.status_code,
            headers=passed,
            background=BackgroundTask(response.aclose),
        )

    @app.get("/privacy", openapi_extra=_unspoken(NEEDS_SIGN_IN))
    @app.get("/terms", openapi_extra=_unspoken(NEEDS_SIGN_IN))
    async def public_page(request: Request) -> Response:
        """The privacy policy or the terms of service, for anyone: Google's sign-in screen links to them, and a
        person reads them before they have an account. The planner holds the text and draws the page."""
        name = request.url.path.strip("/")
        base = target_for("/v1/admin/pages")
        try:
            found = await reader.get(
                f"{base}/v1/pages/{name}", headers={"Authorization": f"Bearer {key}", "X-MH-Actor": "edge"}
            )
            page = str(found["html"])
        except (errors.OutsideError, TypeError, KeyError) as err:
            log.error("the %s page could not be read from the planner: %s", name, err, extra={"problem": "outside"})
            return HTMLResponse(
                "<!doctype html><title>Muxxy</title><p>Muxxy is updating and this page is not back yet. "
                "Reload it in a minute.</p>",
                status_code=503,
                headers={"Retry-After": "30", "Cache-Control": "no-store"},
            )
        return HTMLResponse(page, headers={"Cache-Control": "public, max-age=300"})

    @app.get("/{path:path}", openapi_extra=_unspoken(PASSES_ON))
    def console(path: str) -> Response:
        asset = (app_dir / path).resolve()
        if path and asset.is_file() and app_dir.resolve() in asset.parents:
            return FileResponse(asset, headers={"X-Content-Type-Options": "nosniff"})
        index = app_dir / "index.html"
        if not index.is_file():
            return JSONResponse({"detail": f"the console is not built: run make console ({index} is missing)"}, 503)
        return FileResponse(index, headers=page_headers(stream_base))

    return app
