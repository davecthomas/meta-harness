"""Each user's own model provider keys, and the model profile the HTTP Gateway reads them through.

A user has one key for each provider (docs/technical-design.md, "Users"). TypeSafe's pays for Jev, the router's classifier. A key is written once to a secret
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
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx

from meta_harness import owners
from meta_harness import errors
from meta_harness import environment
from meta_harness import remote

log = logging.getLogger("meta_harness.user_keys")

PROVIDERS = ("anthropic", "openai", "google", "typesafe")
# What the console calls each provider.
NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google", "typesafe": "TypeSafe (Jev)"}
SETTING = "MH_USER_KEYS"
# The label of Muxxy's own API key at the gateway (HTTP_API_KEYS): the gateway keeps one issuer's keys apart
# from another's by it, so it is part of every secret's name.
LABEL_SETTING = "MH_GATEWAY_KEY_LABEL"
PREFIX = "aiapi-"
METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
SECRETS = "https://secretmanager.googleapis.com/v1"
KEY = re.compile(r"^[\x21-\x7e]{16,400}$")


class KeyError_(errors.OutsideError, RuntimeError):
    """A user's key could not be stored, read or removed. The message says what to do."""


class NoPayer(errors.Fault, RuntimeError):
    """A model call named nobody to pay for it while users' own keys are on. It is not made, since the
    deployment's keys would pay for a user's work. The message says what to do."""


class NoKeys(errors.SettingError, RuntimeError):
    """The user a model call is for has set no model key, and is not an admin whose work the deployment's keys
    pay for. The message says what to do."""


# Whose keys pay for the model calls made now: the owner of the goal being worked on. A service names them
# around its own work for a goal (work.Work.for_goal). A console user's own request needs no naming: they pay.
# Work.for_deployment names the deployment; work that never names a payer reads UNNAMED.
UNNAMED = object()
_payer: ContextVar[Any] = ContextVar("mh_payer", default=UNNAMED)
# The repo the work making a call now is about, for the gateway's cost and log records: empty when it is about
# none or several. Only work.Work sets it (Work.about).
_repo: ContextVar[str] = ContextVar("mh_repo", default="")
# Set by a service that can read the database: a user's profile id, None when the deployment's keys pay for
# their work, or NoKeys. Unset, as in a process that never names a payer, every call uses the deployment's keys.
_resolve: Callable[[str], str | None] | None = None
# The gateway's model calls that take a profile. Its other calls (embeddings) use the deployment's keys.
PROFILE_PATHS = (
    "/v1/completions",
    "/v1/structured",
    "/v1/conversations/turn",
    "/v1/transcriptions",
    "/v1/transcriptions/engines",
    "/v1/speech-to-speech",
    "/v1/speech-to-speech/capabilities",
)
PROFILE_HEADER = "X-Model-Profile"
# Who and what a call to the gateway is for, which it writes on each cost record (ai-api-unified-http's
# caller_context.py): the user as user_id gives it, never an address, and the repo as the gateway's project. The
# gateway's cost summary groups and filters by both. A run's calls take them from its grant (run_grants.issue).
CALLER_HEADER = "X-Caller-Id"
PROJECT_HEADER = "X-Project-Id"
# What a call is for, which the gateway keeps as its cost record's workflow_id: the event a Muxxy event records
# its cost on, or its job (spend.workflow). ai.py names it on each call.
WORKFLOW_HEADER = "X-Workflow-Id"
# The run grant's tag the gateway reads as a run's project, as PROJECT_HEADER is for a call Muxxy makes itself.
PROJECT_TAG = "project"
# A model call names its job here (config/ai_models.py's JOBS), so the payer's profile for that job is used:
# the one holding the job's other models, which the gateway tries when the first cannot be used. The header
# never leaves this process.
JOB_HEADER = "X-MH-Job"
# Agent Chat's jobs, the architects' turns and the ADR agent's. A room is one person's, so only that person's own keys
# pay for a call it makes, and only for the models they confirmed. Nobody needs these keys to work on a goal.
OWN_KEYS = ("chatroom", "decision")
# Set with _resolve by a service that can read the database: a payer's profile for one job, registered with
# the gateway, or None when the job has no second model for them.
_job_profile: Callable[[str, str], str | None] | None = None
# Keep the checked order with this call. A settings edit must not change the profile under a turn.
_chat_models: ContextVar[tuple[str, ...]] = ContextVar("mh_chat_models", default=())
# Set the same way: the providers a payer has a key for, or None when the deployment's keys pay for them.
_providers: Callable[[str], list[str] | None] | None = None


def payer() -> str | None:
    """Whose keys pay for a model call made now: the named payer, else the console user asking, else nobody."""
    named = _payer.get()
    return owners.asking() if named is UNNAMED else named


def named() -> bool:
    """Whether the work making a call now named who pays: a payer, the deployment, or a request's user."""
    return _payer.get() is not UNNAMED or owners.named()


# A payer's profile as another service told this one, for a service that cannot work it out itself: the run
# service asks the planner who pays for a task (GET /v1/payer) and keeps the answer here for its own calls.
_told: dict[str, str | None] = {}
_told_jobs: dict[tuple[str, str], str] = {}


def told(email: str, profile_id: str | None, jobs: dict[str, str] | None = None) -> None:
    """Keeps a payer's profile as the planner answered it, and makes it how this service finds one when it
    has no other way. None: the deployment's keys pay for them (an admin with no key of their own).
    jobs: their profile for each job that has a second model, by job."""
    global _resolve
    who = email.strip().lower()
    _told[who] = profile_id or None
    for job in [j for (w, j) in _told_jobs if w == who]:
        del _told_jobs[(who, job)]
    for job, found in (jobs or {}).items():
        if found:
            _told_jobs[(who, job)] = found
    if _resolve is None:
        _resolve = _told.get


def install(
    resolve: Callable[[str], str | None] | None,
    job_profile: Callable[[str, str], str | None] | None = None,
    providers: Callable[[str], list[str] | None] | None = None,
) -> None:
    """Sets how a payer's profile is found, their profile for one job, and the providers they have a key
    for. A service that can read the database installs them at startup."""
    global _resolve, _job_profile, _providers
    _resolve, _job_profile, _providers = resolve, job_profile, providers


def payer_providers() -> list[str] | None:
    """The providers the payer of a call made now has a key for. None when the deployment's keys pay, when
    nobody pays, and in a service that cannot tell: then no model is ruled out."""
    who = payer()
    if not who or _providers is None:
        return None
    try:
        return _providers(who)
    except NoKeys:
        return None


def can_pay(provider: str | None) -> bool:
    """Whether a call made now to one provider's model has a key to run on: the payer's own, or the
    deployment's where it pays for their work. False for a payer who has set no key for that provider. A
    provider of None is a model that needs no user's key."""
    who = payer()
    if provider is None or not who or _providers is None:
        return True
    try:
        mine = _providers(who)
    except NoKeys:
        return False
    return mine is None or provider in mine


@contextmanager
def confirmed_chat_models(models: list[str]) -> Iterator[None]:
    """Limit a turn to the approved models the owner has keys for, including on a retry."""
    token = _chat_models.set(tuple(models))
    try:
        yield
    finally:
        _chat_models.reset(token)


def chat_models() -> tuple[str, ...]:
    """The exact order to register at the gateway, without a second settings read."""
    return _chat_models.get()


def stamp(request: httpx.Request) -> None:
    """Names the payer's model profile on a model call to the HTTP Gateway, so the gateway makes the call with
    that user's keys. Every HTTP client passes here (retrying.py), so no caller names the profile itself.

    Left alone: a call to anywhere else, a run's own call under its grant (the grant names the profile), a
    call with nobody to pay for it, and a call for someone the deployment's keys pay for. A job of OWN_KEYS requires
    the owner's own keys, even for an admin, and only the fallbacks confirmed for this call.

    Raises:
        NoKeys: The payer has set no key, and their work is not the deployment's to pay for.
        NoPayer: Users' keys are on, and the work named nobody to pay: not even the deployment.
    """
    job = request.headers.get(JOB_HEADER)
    if job is not None:
        del request.headers[JOB_HEADER]
    gateway, key = environment.GATEWAY_URL().rstrip("/"), environment.GATEWAY_API_KEY()
    signed = (
        gateway
        and key
        and str(request.url).startswith(gateway)
        and request.url.path in PROFILE_PATHS
        and request.headers.get("Authorization") == f"Bearer {key}"
    )
    if job in OWN_KEYS:
        who = payer()
        if (
            not signed
            or not who
            or owners.is_system(who)
            or owners.is_service_actor(who)
            or not enabled()
            or _resolve is None
            or _resolve(who) != user_id(who)
        ):
            raise NoKeys("Agent Chat needs your own model key.", "Add one in Settings.")
        profile_id = _job_profile(who, job) if _job_profile and len(chat_models()) > 1 else None
        if profile_id and profile_id != job_id(who, job):
            raise NoKeys("The Agent Chat model list changed. Try again.")
        request.headers[PROFILE_HEADER] = profile_id or user_id(who)
    if not signed:
        return
    _attribute(request)
    if _resolve is None or PROFILE_HEADER in request.headers:
        return
    if not named() and enabled():
        raise NoPayer(
            f"a model call to {request.url.path} named nobody to pay, so it was not made. The deployment's keys "
            "would have paid for a user's work. This is a fault in Muxxy, not a setting: report it with this line"
        )
    who = payer()
    if who and (found := _resolve(who)):
        if job:
            found = (_job_profile(who, job) if _job_profile else _told_jobs.get((who, job))) or found
        request.headers[PROFILE_HEADER] = found


def caller_id(user: str | None) -> str | None:
    """The id the gateway's cost records name a user by: user_id, never an address. None for the deployment."""
    return user_id(user) if user else None


# The gateway's record of one request in its cost file: what it cost, its caller and its repo (ai_api_unified's
# request cost event). It adds up the calls inside it, which the gateway also records one by one.
REQUEST_COST = "ai_api_request_cost"


def recorded_user(caller: str | None) -> str:
    """The user id in a cost record's caller, which the gateway writes as its key's label, a colon and the
    X-Caller-Id Muxxy sent (caller_id). Empty for a call that named nobody: Muxxy's own work."""
    _, _, user = str(caller or "").partition(":")
    return "" if user == "none" else user


def emails_by_id(emails: Iterable[str]) -> dict[str, str]:
    """Each email by the user id the gateway's records name it by (user_id)."""
    return {user_id(email): email for email in emails}


def _attribute(request: httpx.Request) -> None:
    """Names, on a model call under Muxxy's key (stamp decides which), the user and the repo the work in effect is
    for, so the gateway's cost record can be split by each. Only a call for one person's work, a call their keys
    would pay for (PROFILE_PATHS): an embeddings call reads many goals at once, such as the similar-goals check,
    and the deployment pays for it. A run's own calls never pass here: its grant names both. A header the caller
    set stays."""
    caller, repo = caller_id(payer()), _repo.get()
    if caller and CALLER_HEADER not in request.headers:
        request.headers[CALLER_HEADER] = caller
    if repo and PROJECT_HEADER not in request.headers:
        request.headers[PROJECT_HEADER] = repo


def backend() -> tuple[str, str]:
    """How keys are stored: ("off", ""), ("gcp", project) or ("file", directory).

    Raises:
        RuntimeError: MH_USER_KEYS is set to something else. The service stops.
    """
    raw = environment.by_name(SETTING, "off").strip()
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
    return environment.by_name(LABEL_SETTING, "meta-harness").strip() or "meta-harness"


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


def _token(client: remote.SyncRemote) -> str:
    try:
        answer = client.get(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
        return str(answer["access_token"])
    except (errors.OutsideError, KeyError, TypeError) as err:
        # Google Cloud's metadata server did not give one: an outage, which the error says by its kind.
        log.warning("no access token for the key store: %s: %s", type(err).__name__, err, extra={"problem": "outside"})
        raise KeyError_(
            "Google Cloud gave this service no access token, so the key store cannot be reached. Try again in a minute"
        ) from err


def _client(transport: httpx.BaseTransport | None) -> remote.SyncRemote:
    return remote.connect_sync("google cloud", transport=transport, timeout=20.0)


def _refused(what: str, answer: remote.Refused) -> KeyError_:
    return KeyError_(
        f"the key store refused to {what} ({answer.status}). Try again. If it keeps failing, ask an admin to "
        "check the service account's access to Secret Manager"
    )


def store(email: str, provider: str, key: str, transport: httpx.BaseTransport | None = None) -> str:
    """Writes a user's key to the secret store. Returns its id. The key is checked first (check)."""
    ref = credential_ref(email, provider)
    kind, where = backend()
    if kind == "off":
        raise KeyError_(f"users' own keys are not turned on in this deployment. An admin turns them on with {SETTING}")
    if kind == "file":
        path = Path(where) / label() / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
        path.chmod(0o600)
        return ref
    secret = f"projects/{where}/secrets/{_secret_id(ref)}"
    with _client(transport) as client:
        auth = {"Authorization": f"Bearer {_token(client)}"}
        try:
            client.post(
                f"{SECRETS}/projects/{where}/secrets",
                params={"secretId": _secret_id(ref)},
                json={"replication": {"automatic": {}}},
                headers=auth,
            )
        except remote.Refused as err:
            # 409: the secret exists already, and gets a new version.
            if err.status != 409:
                raise _refused("make the secret", err) from err
        data = base64.b64encode(key.encode()).decode()
        try:
            client.post(f"{SECRETS}/{secret}:addVersion", json={"payload": {"data": data}}, headers=auth)
        except remote.Refused as err:
            raise _refused("store the key", err) from err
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
        try:
            client.delete(f"{SECRETS}/projects/{where}/secrets/{_secret_id(ref)}", headers=auth)
        except remote.Refused as err:
            if err.status != 404:
                raise _refused("remove the key", err) from err


def job_id(email: str, job: str) -> str:
    """Give each order confirmed for a job of OWN_KEYS its own id, so a later call cannot overwrite a live profile."""
    if job in OWN_KEYS:
        order = hashlib.sha256("\0".join(chat_models()).encode()).hexdigest()[:16]
        return f"{user_id(email)}.{job}.{order}"
    return f"{user_id(email)}.{job}"


def profile(email: str, providers: list[str], fallbacks: list[str] | None = None) -> dict[str, Any]:
    """A user's model profile: a models document that names the id of each key they have set, and no key.
    The gateway applies it to every call that names the profile. fallbacks: a job's models in order, each
    <engine>:<model>, which the gateway tries after the one a call asks for (ai-api-unified's
    completions.fallbacks)."""
    document: dict[str, Any] = {
        "providers": {p: {"credential_ref": credential_ref(email, p)} for p in sorted(providers)}
    }
    if fallbacks:
        document["completions"] = {"fallbacks": list(fallbacks)}
    return document
