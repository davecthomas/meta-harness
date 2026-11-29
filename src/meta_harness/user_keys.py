"""Each user's own model provider keys, and the model profile the HTTP Gateway reads them through.

A user has up to three keys, one for each provider (docs/specs/multi-user.md). A key is written once to a secret
store and never kept anywhere else: not in Postgres, not in a log, not in an event. Postgres holds only that a
key is set, its last four characters for the user to tell keys apart, and its id.

A key's id (`credential_ref`) is made here from the user and the provider, so no two users share one. A user's
model profile is a models document that names those ids. It is registered with the gateway, which reads each
key from the same secret store when a call names the profile (ai-api-unified-http 1.21.0, `PUT
/v1/model-profiles/{profile_id}`).

Whether this is on is one setting, MH_USER_KEYS:

    off              every call uses the deployment's own keys, as before. The default.
    gcp:<project>    keys are Google Secret Manager secrets in that project.
    file:<dir>       keys are files under that directory, for development and tests.

The gateway must be set to read the same store (HTTP_SECRET_BACKEND). A value that is none of these stops the
service: a misread setting here would send a user's calls out on the deployment's keys.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx

from meta_harness import owners

PROVIDERS = ("anthropic", "openai", "google")
# What the console calls each provider.
NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google"}
SETTING = "MH_USER_KEYS"
# The label of Muxxy's own API key at the gateway (HTTP_API_KEYS): the gateway keeps one issuer's keys apart
# from another's by it, so it is part of every secret's name.
LABEL_SETTING = "MH_GATEWAY_KEY_LABEL"
PREFIX = "aiapi-"
METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
SECRETS = "https://secretmanager.googleapis.com/v1"
KEY = re.compile(r"^[\x21-\x7e]{16,400}$")


class KeyError_(RuntimeError):
    """A user's key could not be stored, read or removed. The message says what to do."""


class NoKeys(RuntimeError):
    """The user a model call is for has set no model key, and is not an admin whose work the deployment's keys
    pay for. The message says what to do."""


# Whose keys pay for the model calls made now: the owner of the goal being worked on. A service names them
# around its own work for a goal (paying_for). A console user's own request needs no naming: they pay.
_payer: ContextVar[str | None] = ContextVar("mh_payer", default=None)
# Set by a service that can read the database: a user's profile id, None when the deployment's keys pay for
# their work, or NoKeys. Unset, as in a process that never names a payer, every call uses the deployment's keys.
_resolve: Callable[[str], str | None] | None = None
# The gateway's model calls that take a profile. Its other calls (embeddings) use the deployment's keys.
PROFILE_PATHS = ("/v1/completions", "/v1/structured", "/v1/conversations/turn")
PROFILE_HEADER = "X-Model-Profile"


@contextmanager
def paying_for(email: str | None) -> Iterator[None]:
    """A service's own work for one goal: inside it, model calls are paid for with that goal's owner's keys."""
    token = _payer.set(email.strip().lower() if email and email.strip() else None)
    try:
        yield
    finally:
        _payer.reset(token)


def payer() -> str | None:
    """Whose keys pay for a model call made now: the named payer, else the console user asking, else nobody."""
    return _payer.get() or owners.asking()


def install(resolve: Callable[[str], str | None] | None) -> None:
    """Sets how a payer's profile is found. A service that can read the database installs it at startup."""
    global _resolve
    _resolve = resolve


def stamp(request: httpx.Request) -> None:
    """Names the payer's model profile on a model call to the HTTP Gateway, so the gateway makes the call with
    that user's keys. Every HTTP client passes here (retrying.py), so no caller names the profile itself.

    Left alone: a call to anywhere else, a run's own call under its grant (the grant names the profile), a
    call with nobody to pay for it, and a call for someone the deployment's keys pay for.

    Raises:
        NoKeys: The payer has set no key, and their work is not the deployment's to pay for.
    """
    if _resolve is None or PROFILE_HEADER in request.headers:
        return
    gateway, key = os.environ.get("GATEWAY_URL", "").rstrip("/"), os.environ.get("GATEWAY_API_KEY", "")
    if not gateway or not key or not str(request.url).startswith(gateway):
        return
    if request.url.path not in PROFILE_PATHS or request.headers.get("Authorization") != f"Bearer {key}":
        return
    who = payer()
    if who and (found := _resolve(who)):
        request.headers[PROFILE_HEADER] = found


def backend() -> tuple[str, str]:
    """How keys are stored: ("off", ""), ("gcp", project) or ("file", directory).

    Raises:
        RuntimeError: MH_USER_KEYS is set to something else. The service stops.
    """
    raw = os.environ.get(SETTING, "off").strip()
    if raw in ("", "off"):
        return "off", ""
    kind, _, where = raw.partition(":")
    if kind in ("gcp", "file") and where.strip():
        return kind, where.strip()
    raise RuntimeError(
        f"{SETTING} is {raw!r}. Set it to off, gcp:<project> or file:<directory>, then restart the service"
    )


def enabled() -> bool:
    return backend()[0] != "off"


def label() -> str:
    return os.environ.get(LABEL_SETTING, "meta-harness").strip() or "meta-harness"


def user_id(email: str) -> str:
    """A user's id in key ids and as their profile's id: stable, and with none of an address's characters."""
    return "u-" + hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]


# What a user's secret may be for besides a model provider: their sign-in to a tracker.
OTHER_SECRETS = ("jira",)


def credential_ref(email: str, provider: str) -> str:
    """The id of one user's key for one provider, or of their token for a tracker."""
    if provider not in PROVIDERS and provider not in OTHER_SECRETS:
        raise KeyError_(f"{provider!r} is not a provider. Use one of {', '.join(PROVIDERS)}")
    return f"{user_id(email)}-{provider}"


def read(email: str, name: str, transport: httpx.BaseTransport | None = None) -> str | None:
    """A user's secret from the store, for a service that signs in as them itself (a tracker's token). None
    when they have stored none. A model provider's key is never read here: only the gateway reads those."""
    if name not in OTHER_SECRETS:
        raise KeyError_(f"{name!r} is not a secret this service reads. A model key is read only by the gateway")
    ref = credential_ref(email, name)
    kind, where = backend()
    if kind == "off":
        return None
    if kind == "file":
        path = Path(where) / label() / ref
        return path.read_text(encoding="utf-8") if path.is_file() else None
    with _client(transport) as client:
        auth = {"Authorization": f"Bearer {_token(client)}"}
        found = client.get(f"{SECRETS}/projects/{where}/secrets/{_secret_id(ref)}/versions/latest:access", headers=auth)
        if found.status_code == 404:
            return None
        if found.status_code != 200:
            raise _refused("read the token", found)
        return base64.b64decode(found.json()["payload"]["data"]).decode()


def check(key: str) -> str:
    """The key as it will be stored, or why it is not one."""
    cleaned = key.strip()
    if not KEY.match(cleaned):
        raise KeyError_(
            "that does not read as an API key: paste the whole key, with no spaces or line breaks, as the "
            "provider showed it"
        )
    return cleaned


def hint(key: str) -> str:
    """The last four characters, for a user to tell one key from another."""
    return key[-4:]


def _secret_id(ref: str) -> str:
    return f"{PREFIX}{label()}--{ref}"


def _token(client: httpx.Client) -> str:
    try:
        answer = client.get(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
        answer.raise_for_status()
        return str(answer.json()["access_token"])
    except (httpx.HTTPError, KeyError, ValueError) as err:
        raise KeyError_(
            f"Google Cloud gave this service no access token ({type(err).__name__}), so the key store cannot be "
            "reached. Try again in a minute"
        ) from err


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    from meta_harness import retrying

    return httpx.Client(timeout=20.0, transport=retrying.transport(transport))


def _refused(what: str, answer: httpx.Response) -> KeyError_:
    return KeyError_(
        f"the key store refused to {what} ({answer.status_code}). Try again, and if it keeps failing an admin "
        "checks the service account's Secret Manager access"
    )


def store(email: str, provider: str, key: str, transport: httpx.BaseTransport | None = None) -> str:
    """Writes a user's key to the secret store. Returns its id. The key is checked first (check)."""
    ref = credential_ref(email, provider)
    kind, where = backend()
    if kind == "off":
        raise KeyError_(f"users' own keys are not turned on in this deployment. An admin sets {SETTING}")
    if kind == "file":
        path = Path(where) / label() / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
        path.chmod(0o600)
        return ref
    secret = f"projects/{where}/secrets/{_secret_id(ref)}"
    with _client(transport) as client:
        auth = {"Authorization": f"Bearer {_token(client)}"}
        made = client.post(
            f"{SECRETS}/projects/{where}/secrets",
            params={"secretId": _secret_id(ref)},
            json={"replication": {"automatic": {}}},
            headers=auth,
        )
        # 409: the secret exists already, and gets a new version.
        if made.status_code not in (200, 409):
            raise _refused("make the secret", made)
        data = base64.b64encode(key.encode()).decode()
        added = client.post(f"{SECRETS}/{secret}:addVersion", json={"payload": {"data": data}}, headers=auth)
        if added.status_code != 200:
            raise _refused("store the key", added)
    return ref


def remove(email: str, provider: str, transport: httpx.BaseTransport | None = None) -> None:
    """Removes a user's key from the secret store. A key that is not there is already removed."""
    ref = credential_ref(email, provider)
    kind, where = backend()
    if kind == "off":
        return
    if kind == "file":
        (Path(where) / label() / ref).unlink(missing_ok=True)
        return
    with _client(transport) as client:
        auth = {"Authorization": f"Bearer {_token(client)}"}
        gone = client.delete(f"{SECRETS}/projects/{where}/secrets/{_secret_id(ref)}", headers=auth)
        if gone.status_code not in (200, 404):
            raise _refused("remove the key", gone)


def profile(email: str, providers: list[str]) -> dict[str, Any]:
    """A user's model profile: a models document that names the id of each key they have set, and no key.
    The gateway applies it to every call that names the profile."""
    return {"providers": {p: {"credential_ref": credential_ref(email, p)} for p in sorted(providers)}}
