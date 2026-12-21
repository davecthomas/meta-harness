"""API keys for the control plane's HTTP interfaces.

Keys come from the environment as `label:key` pairs separated by commas, the
same form ai-api-unified-http uses. The label names the caller in every task
and event. In the cloud the values come from Secret Manager.
"""

import hmac

from fastapi import Header
from starlette.requests import HTTPConnection

from meta_harness import access_levels, environment, errors, owners


class NoKey(errors.YoursToFix):
    """The request carries no API key."""

    answers_with = 401


class NotAllowed(errors.YoursToFix):
    """The caller is known and may not do this."""

    answers_with = 403


def parse_keys(value: str) -> dict[str, str]:
    """`label:key,label:key` to {key: label}. A malformed entry stops the service."""
    keys: dict[str, str] = {}
    for entry in filter(None, (part.strip() for part in value.split(","))):
        label, sep, key = entry.partition(":")
        if not sep or not label or not key:
            raise ValueError(f"an API key entry is label:key, not {entry!r}")
        if owners.is_system(label):
            raise ValueError(
                f"an API key is labeled {label!r}, the name of the owner of Muxxy's own goals, which no caller may "
                "have. Give the key another label, then restart the service"
            )
        keys[key] = label
    return keys


def keys_from_env(name: str) -> dict[str, str]:
    return parse_keys(environment.by_name(name, ""))


def bearer(authorization: str | None = Header(default=None)) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise NoKey("send Authorization: Bearer <API key>")
    return authorization[len("Bearer ") :]


def label_for(key: str, keys: dict[str, str]) -> str | None:
    for known, label in keys.items():
        if hmac.compare_digest(known, key):
            return label
    return None


def not_system(actor: str | None) -> None:
    """Refuses a request that names `system` as who is acting: it owns Muxxy's own goals, and whatever a caller
    makes is recorded as theirs (created_by, a cost's operator)."""
    if owners.is_system(actor):
        raise NotAllowed(f"{actor!r} is the name of Muxxy's own goals. Send your own name as who is acting")


def table_refusal(who: str, role: str, method: str, path: str) -> NotAllowed | errors.NotThere | None:
    """The error for a request about an area of the access table (access_levels.py) that the person, in this role,
    does not hold at the level the request needs, or None when they do or it is about no area. The edge asks it of
    every request it forwards or answers, and every service's routes ask it again (held_to_table), of the same path,
    so the two never disagree. Every change in the table is a sysadmin's, so the error names them. An area whose
    level is none answers 403, but for the ones that answer 404 (access_levels.UNSAID)."""
    found = access_levels.asks(method, path)
    if found is None:
        return None
    area, wanted = found
    held = access_levels.level(role, area, who)
    if access_levels.at_least(held, wanted):
        return None
    if access_levels.at_least(held, access_levels.READ):
        return NotAllowed(
            f"{who or 'You'} can read this, but not change it.", "Only a sysadmin can change it. Ask a sysadmin."
        )
    if area in access_levels.UNSAID:
        return errors.NotThere("There is nothing here. Check the address, or go back to the page you came from")
    return NotAllowed(f"{who or 'You'} cannot see this.", "Only a sysadmin can see it. Ask a sysadmin.")


def held_to_table(
    connection: HTTPConnection,
    role: str | None = Header(default=None, alias="X-MH-Role"),
    actor: str | None = Header(default=None, alias="X-MH-Actor"),
) -> None:
    """Refuses a console user a request about an area of the access table their role does not hold at the level it
    needs (table_refusal). Every service's app depends on it, so it holds every route. The edge names the role of who
    it acts for on every request it forwards; a service or an operator key acting for itself sends none, and passes.
    The edge checks first: this is the same rule held where the change is made, so a mistake in the edge is not
    enough. A WebSocket is no read: it asks the level of a change."""
    if role is None:
        return
    method = str(connection.scope.get("method") or "WEBSOCKET")
    refused = table_refusal(actor or "", access_levels.role_of(role), method, connection.scope["path"])
    if refused is not None:
        raise refused
