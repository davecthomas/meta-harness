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
from pathlib import Path
from typing import Any

import httpx

from meta_harness import retrying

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


def credential_ref(email: str, provider: str) -> str:
    """The id of one user's key for one provider."""
    if provider not in PROVIDERS:
        raise KeyError_(f"{provider!r} is not a provider. Use one of {', '.join(PROVIDERS)}")
    return f"{user_id(email)}-{provider}"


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
