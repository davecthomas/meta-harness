"""The servers' services' and the edge's logs, read from Cloud Logging for the console's Logs page.

Each server's Ops Agent ships its systemd journal as the log `mh_journald`
(deploy/vm/ops-agent.yaml); the edge's own output is Cloud Run's. The edge
reads them with its own service account, which holds roles/logging.viewer,
through the metadata server's token, so it needs no key and no new library.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from meta_harness import retrying
from meta_harness.said import capped
from meta_harness import errors
from meta_harness import environment
from meta_harness import display
from meta_harness import remote
from meta_harness import user_keys
from meta_harness.edge import added_servers
from meta_harness.run_service.shared import server_said

METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
ENTRIES_LIST = "https://logging.googleapis.com/v2/entries:list"
# Entries asked for in one read: the newest page, or the next older one. Google allows 60 entries.list
# requests a minute for each project, so the page reads an older page only when someone scrolls to it.
PAGE_SIZE = 500
# Reads one request makes while Google answers with a token and no entries, as it may while it searches a long
# stretch: enough to cross a quiet stretch, few enough that one request cannot use up the project's minute.
EMPTY_TRIES = 5
# The longest time range a link may name. Google keeps nothing from before the project's log retention.
MAX_MINUTES = 366 * 24 * 60
# The units whose logs the page offers, and the edge.
UNITS = (
    "mh-events",
    "mh-tasks",
    "mh-planner",
    "mh-scheduler",
    "mh-chatroom",
    "mh-worker",
    "mh-gateway",
    "mh-egress",
    "mh-postgres",
    "mh-temporal",
    "mh-migrate",
    "mh-images",
    "mh-sandbox-agent",
)
EDGE = "edge"
# The HTTP Gateway's record of each model call: what it cost, the user it was for and its repo. The Ops Agent
# ships the gateway's cost file as the log mh_gateway_costs (deploy/vm/ops-agent.yaml). Only the request's
# record is read (user_keys.REQUEST_COST).
MODEL_CALLS = "model-calls"
SEVERITIES = ("DEFAULT", "DEBUG", "INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY")


class LogsError(errors.OutsideError, RuntimeError):
    pass


class BadFilter(errors.YoursToFix, ValueError):
    """A person or a repo asked of a service's logs: only model calls name them."""


class LogsLimited(LogsError):
    """Google's limit of entries.list requests a minute for the project is reached, after the edge's own retries.

    It answers 409, which the console does not repeat: the console repeats a 429 or a 502, and each repeat would
    spend more of the same minute's limit."""

    answers_with = 409


class BadRange(errors.YoursToFix, ValueError):
    """A custom time range that cannot be read: its end is not after its start."""


def log_filter(
    project: str,
    unit: str | None,
    severity: str | None,
    since: datetime,
    q: str | None,
    until: datetime | None = None,
    user_id: str | None = None,
    repo: str | None = None,
) -> str:
    """The Cloud Logging filter for one unit (or every one, and the edge), a lowest severity, a start, an end and
    text, and for model calls a user's id and a repo. A page token is good only with the filter it came from,
    so the same arguments give the same text."""
    vm = f'logName="projects/{project}/logs/mh_journald"'
    edge = 'resource.type="cloud_run_revision" AND resource.labels.service_name="mh-edge"'
    if unit == MODEL_CALLS:
        source = f'logName="projects/{project}/logs/mh_gateway_costs" AND jsonPayload.event="{user_keys.REQUEST_COST}"'
    elif unit == EDGE:
        source = edge
    elif unit:
        # A unit with instances, such as the gateway's two slots (mh-gateway@1), is one unit on the page.
        source = f'{vm} AND jsonPayload._SYSTEMD_UNIT=~"^{unit}(@[^.]+)?[.]service$"'
    else:
        source = f'(({vm} AND jsonPayload._SYSTEMD_UNIT=~"^mh-") OR ({edge}))'
    # Cloud Logging reads a time in a filter as RFC 3339, in UTC.
    start = since.astimezone(timezone.utc).isoformat()
    parts = [source, f'timestamp>="{start}"']
    if until:
        end = until.astimezone(timezone.utc).isoformat()
        parts.append(f'timestamp<"{end}"')
    if severity and unit == MODEL_CALLS:
        # A model call's record has no severity of its own: one that failed reads as a warning (entry_row).
        if SEVERITIES.index(severity) >= SEVERITIES.index("WARNING"):
            parts.append('NOT jsonPayload.status="ok"')
    elif severity:
        parts.append(f"severity>={severity}")
    if q:
        parts.append(f'SEARCH("{_quotable(q)}")')
    if user_id:
        # The gateway records the caller as its key's label, a colon and the X-Caller-Id Muxxy sent.
        parts.append(f'jsonPayload.caller_id=~":{_quotable(user_id)}$"')
    if repo:
        parts.append(f'jsonPayload.tag_project="{_quotable(repo)}"')
    return " AND ".join(parts)


def _quotable(text: str) -> str:
    """Text with its quotes and backslashes made spaces, which would end a quoted string of a filter early."""
    return re.sub(r"[\\\\\"]", " ", text)


# A stream ticket rides in the event stream's query string, so Cloud Run logs it with the request. It opens a
# user's read-only stream for five minutes: the logs page shows the request without it.
TICKET = re.compile(r"([?&]ticket=)[^&\s\"']+")


def without_tickets(value: Any) -> Any:
    """A log entry, or any part of one, with every stream ticket in it replaced."""
    if isinstance(value, str):
        return TICKET.sub(r"\1(hidden)", value)
    if isinstance(value, dict):
        return {k: without_tickets(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_tickets(v) for v in value]
    return value


def _request_line(request: dict[str, Any]) -> str:
    """A served request in a line: "GET /v1/tasks 200, 35 ms". Cloud Run logs each request this way, with no text."""
    url = without_tickets(str(request.get("requestUrl") or ""))
    path = "/" + url.split("://", 1)[-1].partition("/")[2] if "://" in url else url
    line = f"{request.get('requestMethod', 'request')} {path or '/'} {request.get('status', '')}".strip()
    latency = str(request.get("latency") or "")
    if latency.endswith("s") and latency[:-1].replace(".", "", 1).isdigit():
        line += f", {round(float(latency[:-1]) * 1000)} ms"
    return line


def entry_message(entry: dict[str, Any]) -> str:
    """What a log entry says, whatever shape it has. Never empty: an entry with no text of its own is described
    by what it records, so no row of the Logs page is blank.

    A service's line is its text. A request Cloud Run served has only its request, so the line is the method,
    path, status and time. An audit entry has its method and status. Any other structured entry is its fields.
    """
    payload = entry.get("jsonPayload") or {}
    text = payload.get("MESSAGE") or payload.get("message") or entry.get("textPayload") or ""
    if isinstance(text, (dict, list)):
        text = json.dumps(text, sort_keys=True)
    if str(text).strip():
        return str(text)
    if entry.get("httpRequest"):
        return _request_line(entry["httpRequest"])
    proto = entry.get("protoPayload") or {}
    if proto:
        status = (proto.get("status") or {}).get("message")
        return " ".join(str(part) for part in (proto.get("methodName"), proto.get("resourceName"), status) if part)
    fields = {k: v for k, v in payload.items() if not k.startswith("_") and k not in ("MESSAGE", "message")}
    if fields:
        return json.dumps(fields, sort_keys=True, default=str)[:2000]
    return f"(an entry with no text, in {str(entry.get('logName') or 'an unnamed log').rsplit('/', 1)[-1]})"


def blank_line(entry: dict[str, Any]) -> bool:
    """Whether the entry is an empty line a service printed, such as the gap in a traceback: the journal ships
    each line as an entry, and an empty one says nothing."""
    payload = entry.get("jsonPayload") or {}
    return "_SYSTEMD_UNIT" in payload and not str(payload.get("MESSAGE") or "").strip()


def model_call_line(payload: dict[str, Any], people: dict[str, str]) -> str:
    """A model call in a line: who it was for, its repo, the model that answered and what it cost, and how it
    ended when that was not well. "dave@example.com, acme/web, anthropic:claude-sonnet-5, $0.0123".

    people: each user's email by their id, the X-Caller-Id Muxxy sends (user_keys.caller_id)."""
    user = user_keys.recorded_user(payload.get("caller_id"))
    if not user:
        who = "Muxxy's own work"
    else:
        who = people.get(user) or "someone who is no longer a user"
    parts = [
        who,
        str(payload.get("tag_project") or "no repo"),
        str(payload.get("served_by") or "no model answered"),
        display.money_small(payload.get("total_usd")),
    ]
    status = str(payload.get("status") or "ok")
    if status != "ok":
        parts.append(f"ended: {status}")
    return ", ".join(parts)


def added_server(entry: dict[str, Any]) -> str:
    """The server that holds only task sandboxes this entry came from, by the name people read. Empty for the main
    server and the edge. The journal gives each line its host's name, short or with its domain."""
    host = str((entry.get("jsonPayload") or {}).get("_HOSTNAME") or "").partition(".")[0]
    return server_said(host) if added_servers.NAME.fullmatch(host) else ""


def entry_row(entry: dict[str, Any], people: dict[str, str] | None = None) -> dict[str, Any]:
    """One log entry as the page shows it: time, service, severity and message, with the whole entry. A message from
    a server that holds only task sandboxes starts with that server's name, since each runs the same services. people:
    each user's email by their id, for a model call's line."""
    payload = entry.get("jsonPayload") or {}
    if payload.get("event") == user_keys.REQUEST_COST:
        return {
            "time": entry.get("timestamp"),
            "service": MODEL_CALLS,
            "severity": "INFO" if str(payload.get("status") or "ok") == "ok" else "WARNING",
            "message": model_call_line(payload, people or {}),
            "entry": entry,
        }
    unit = payload.get("_SYSTEMD_UNIT", "")
    service = unit.removesuffix(".service").split("@")[0] if unit else EDGE
    severity = entry.get("severity", "DEFAULT")
    # Cloud Run gives a served request no severity of its own: one that failed is not a default line.
    status = (entry.get("httpRequest") or {}).get("status")
    if severity in ("DEFAULT", "INFO") and isinstance(status, int) and status >= 500:
        severity = "ERROR"
    server = added_server(entry)
    return {
        "time": entry.get("timestamp"),
        "service": service,
        "severity": severity,
        "message": (f"{server}: " if server else "") + without_tickets(entry_message(entry)),
        "entry": without_tickets(entry),
    }


def time_range(
    minutes: int, start: datetime | None = None, end: datetime | None = None
) -> tuple[datetime, datetime | None]:
    """The start and end a read covers: the last `minutes`, or from `start` to `end` (no end: up to now). A time
    with no zone is UTC. Raises BadRange when the end is not after the start."""
    start, end = (t.replace(tzinfo=timezone.utc) if t and not t.tzinfo else t for t in (start, end))
    since = (start or datetime.now(timezone.utc) - timedelta(minutes=minutes)).astimezone(timezone.utc)
    until = end.astimezone(timezone.utc) if end else None
    if until and until <= since:
        raise BadRange("The time range ends before it starts.", "Choose an end after the start.")
    return since, until


async def read_logs(
    unit: str | None,
    severity: str | None,
    since: datetime,
    q: str | None,
    *,
    until: datetime | None = None,
    page: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    project: str | None = None,
    user_id: str | None = None,
    repo: str | None = None,
    people: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One page of entries, newest first, and the token for the next older page (None when none is left).
    user_id and repo: only the model calls for that user and that repo. people: each user's email by their id.

    `page` is a token an earlier read returned, given with the same unit, severity, start, end and text, as
    Google requires. While Google answers with a token and no entries, the read goes on, up to EMPTY_TRIES pages,
    so one request never spins. Raises LogsLimited when Google's request limit is reached, and LogsError with
    Cloud Logging's or the metadata server's reason.
    """
    if unit and unit not in (EDGE, MODEL_CALLS) and unit not in UNITS:
        raise LogsError(f"no unit {unit}: the units are {', '.join(UNITS)}, {EDGE} and {MODEL_CALLS}")
    if (user_id or repo) and unit != MODEL_CALLS:
        raise BadFilter(
            "Only model calls name a person and a repo.", "Pick Model calls under Service, or clear the filter."
        )
    if severity and severity not in SEVERITIES:
        raise LogsError(f"no severity {severity}: use one of {', '.join(SEVERITIES)}")
    project = project or environment.MH_PROJECT()
    if not project:
        raise LogsError("MH_PROJECT is not set here, so there is no project to read logs from")
    async with remote.connect("google cloud", transport=transport, repeat=retrying.always) as cloud:
        try:
            token = await cloud.get(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
        except remote.Unreachable as err:
            raise LogsError("no Google credentials here: the metadata server did not answer") from err
        except remote.Refused as err:
            raise LogsError(f"the metadata server gave no token ({err.status})") from err
        body: dict[str, Any] = {
            "resourceNames": [f"projects/{project}"],
            "filter": log_filter(project, unit, severity, since, q, until, user_id, repo),
            "orderBy": "timestamp desc",
            "pageSize": PAGE_SIZE,
        }
        rows: list[dict[str, Any]] = []
        for _ in range(EMPTY_TRIES):
            if page:
                body["pageToken"] = page
            try:
                found = await cloud.post(ENTRIES_LIST, json=body, headers=remote.bearer(token["access_token"]))
            except remote.Refused as err:
                if err.status == 429:
                    raise LogsLimited(
                        "This project has reached Google's limit of 60 log reads a minute.",
                        "The entries shown stay. Wait a minute, then scroll or change a filter to read more.",
                    ) from err
                raise LogsError(f"Cloud Logging answered {err.status}: {capped(err.detail)}") from err
            rows = [entry_row(e, people) for e in (found or {}).get("entries", []) if not blank_line(e)]
            page = (found or {}).get("nextPageToken") or None
            if rows or not page:
                break
    return {"entries": rows, "next": page}
