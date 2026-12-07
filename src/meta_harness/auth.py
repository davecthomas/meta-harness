"""API keys for the control plane's HTTP interfaces.

Keys come from the environment as `label:key` pairs separated by commas, the
same form ai-api-unified-http uses. The label names the caller in every task
and event. In the cloud the values come from Secret Manager.
"""

import hmac

from fastapi import Header

from meta_harness import environment, errors, owners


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
        raise NotAllowed(f"{actor!r} is the owner of Muxxy's own goals and acts for no caller. Name yourself")


def admin_only(role: str | None = Header(default=None, alias="X-MH-Role")) -> None:
    """Refuses a console user who is not an admin. The edge names the role of who it acts for on every request
    it forwards; a service or an operator key acting for itself sends none. The edge checks the role first:
    this is the same rule held where the change is made, so a mistake in the edge's path rules is not enough."""
    if role is not None and role != "admin":
        raise NotAllowed("only an admin may do this; an admin can change your role")
