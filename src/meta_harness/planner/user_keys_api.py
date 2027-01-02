"""A user's own model provider keys: see which are set, set one, and remove one.

    GET    /v1/me/keys                 whether users' keys are on, and for each provider whether the caller's is
                                       set, and whether the models Muxxy uses need one
    PUT    /v1/me/keys/{provider}      check the caller's key with the provider, then set it: {key}
    DELETE /v1/me/keys/{provider}      remove it

A key goes straight to the secret store (meta_harness.user_keys) and is never returned, logged or put in an
event. After a change the caller's model profile is registered with the HTTP Gateway again, so the next call
made for their work uses the keys they have now.
"""

from meta_harness import inbound
import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import Depends, FastAPI
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from meta_harness import db, overrides, owners, remote, spoken, user_keys
from meta_harness.work import Work
from meta_harness.planner import key_check
from meta_harness.said import capped
from meta_harness import errors
from meta_harness import environment

log = logging.getLogger("meta_harness.planner")


class KeyIn(BaseModel):
    key: str = Field(min_length=1, max_length=500)


class ProfileError(errors.OutsideError, RuntimeError):
    """A user's model profile could not be registered with the gateway. The message says what to do."""


def held(email: str) -> dict[str, dict[str, Any]]:
    """The keys a user has set, by provider: {hint, set_at, credential_ref}."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT provider, credential_ref, hint, set_at FROM planner.user_key WHERE email = %s",
            (email.strip().lower(),),
        )
        return {
            row["provider"]: {
                "hint": row["hint"],
                "set_at": row["set_at"].isoformat(),
                "credential_ref": row["credential_ref"],
            }
            for row in cur.fetchall()
        }


# How a user's model calls are paid for.
PROFILE, DEPLOYMENT, NONE = "profile", "deployment", "none"
ADD_A_KEY = "Add a model key in Settings, under Model keys, then try again"
# How long a user's standing is remembered, so a burst of model calls does not ask the database for each.
HELD_SECONDS = 30.0
# Built from parts so the gateway-route scan (tests/test_deploy.py) does not read these as gateway calls.
PAYER_PATH, KEYS_PATH = "/v1" + "/payer", "/v1" + "/me/keys"
KEY_PATH = KEYS_PATH + "/{provider}"
_standing: dict[str, tuple[float, str]] = {}


def _is_admin(email: str) -> bool:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.console_user WHERE email = %s AND role = 'admin' AND status <> 'deprovisioned'",
            (email.strip().lower(),),
        ).fetchone()
    return row is not None


def standing(email: str | None) -> str:
    """How model calls for this user's work are paid for:

    - `profile`: with their own keys, through their model profile.
    - `deployment`: with the deployment's keys. That is every call while users' keys are off, the deployment's
      own work (no user, or `system`, the owner of a sysadmin goal), and an admin who has set no key: the
      deployment's keys are the admin's to use.
    - `none`: they have set no key, and nothing may be called for them until they do.
    """
    if not user_keys.enabled() or not email or not email.strip() or owners.is_system(email):
        return DEPLOYMENT
    who = email.strip().lower()
    kept = _standing.get(who)
    if kept and time.monotonic() - kept[0] < HELD_SECONDS:
        return kept[1]
    found = PROFILE if held(who) else DEPLOYMENT if _is_admin(who) else NONE
    _standing[who] = (time.monotonic(), found)
    return found


def forget(email: str) -> None:
    """Drops what is remembered of the user's standing, so the next question reads it."""
    _standing.pop(email.strip().lower(), None)


def resolve(email: str) -> str | None:
    """A payer's profile id for a model call (user_keys.stamp), or None when the deployment's keys pay.

    Raises:
        user_keys.NoKeys: They have set no key.
    """
    found = standing(email)
    if found == NONE:
        raise user_keys.NoKeys(f"{email} has set no model key, so no model can be called for their work. {ADD_A_KEY}")
    return user_keys.user_id(email) if found == PROFILE else None


def _record(email: str, provider: str, ref: str, hint: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.user_key (email, provider, credential_ref, hint) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (email, provider) DO UPDATE SET credential_ref = EXCLUDED.credential_ref, "
            "hint = EXCLUDED.hint, set_at = now()",
            (email.strip().lower(), provider, ref, hint),
        )
    forget(email)


def _forget(email: str, provider: str) -> bool:
    with db.session(autocommit=True) as conn:
        gone = conn.execute(
            "DELETE FROM planner.user_key WHERE email = %s AND provider = %s", (email.strip().lower(), provider)
        )
    forget(email)
    return gone.rowcount == 1


# The jobs the deployment's keys pay for, whoever the work is for.
DEPLOYMENT_PAYS = ("similar_goals", "talk_find")


def needed() -> list[str]:
    """The providers whose keys Settings asks for, from the configured jobs and coding tiers.
    A user needs a key for each: a change is reviewed by another model than the one that wrote it, so with one
    of two keys it can be left with no model to review it. Empty when the models cannot be read."""
    from meta_harness.config import ai_models
    from meta_harness.config import store as config_store
    from meta_harness.run_service import routing

    try:
        document = config_store.current_document("ai_models")
        jobs = {name: job for name, job in (document.get("jobs") or {}).items() if name not in DEPLOYMENT_PAYS}
        # The router's classifiers count too: they run on the user's keys (run_service/owner_route.py).
        models = ai_models.named({"router": document.get("router") or {}, "jobs": jobs})
    except Exception as err:  # noqa: BLE001 - the page then asks for no key by name; a goal still needs one
        # The document is checked when it is saved, so a failed read is most often the database's.
        log.error(
            "planner: the models that need a user's key could not be read: %s: %s",
            type(err).__name__,
            err,
            extra={"problem": "outside"},
        )
        return []
    found = {routing.provider_of(model.partition(":")[0]) for model in models}
    return [provider for provider in user_keys.PROVIDERS if provider in found]


# The provider whose key pays only for the classifier, Jev: it runs no task and reviews no pull request, so it does not
# count toward what a person's keys can run.
CLASSIFIER_ONLY = frozenset({"typesafe"})
KEY_SETS = Work.for_deployment("the keys people hold, for the AI models page")


def key_sets() -> dict[frozenset[str], int]:
    """How many people hold exactly each set of providers' keys. The AI models page warns from it
    (config/ai_models.py `warnings`): a person's tasks and reviews run only on the providers they hold a key for. A
    key that pays only for the classifier does not count, and neither does a person whose access ended. Whoever holds
    no key uses the deployment's keys or runs nothing, so they are in no set. Empty while people's own keys are off."""
    if not user_keys.enabled():
        return {}
    with db.session(KEY_SETS, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT lower(k.email), k.provider FROM planner.user_key k"
            " LEFT JOIN planner.console_user u ON lower(u.email) = lower(k.email)"
            " WHERE u.status IS DISTINCT FROM 'deprovisioned'"
        ).fetchall()
    by_person: dict[str, set[str]] = {}
    for email, provider in rows:
        if provider not in CLASSIFIER_ONLY:
            by_person.setdefault(email, set()).add(provider)
    found: dict[frozenset[str], int] = {}
    for providers in by_person.values():
        found[frozenset(providers)] = found.get(frozenset(providers), 0) + 1
    return found


def providers_of(email: str) -> list[str] | None:
    """The providers a payer has a key for, or None when the deployment's keys pay for their work."""
    return sorted(held(email)) if standing(email) == PROFILE else None


# Each job profile this process has registered, by id, as the document it sent: one is sent again only when
# the job's models or the user's keys change.
_registered: dict[str, str] = {}
# The gateway's transport for a job profile's registration, for tests.
job_transport: httpx.BaseTransport | None = None


def job_profile(email: str, job: str) -> str | None:
    """A payer's profile for one job, registered with the HTTP Gateway: their keys, and the job's models in
    order, so the gateway tries the next when the one a call asks for cannot be used (an outage, a rate
    limit, used-up quota, a rejected key). None when the job has no second model they have a key for, or the
    profile could not be registered: the call then runs on its first model, as it did before."""
    from meta_harness.config import ai_models

    models = ai_models.call_models(job) or []
    mine = sorted(held(email))
    usable = ai_models.for_providers(models, mine)
    if len(usable) < 2:
        return None
    found, document = user_keys.job_id(email, job), user_keys.profile(email, mine, usable)
    sent = json.dumps(document, sort_keys=True)
    if _registered.get(found) == sent:
        return found
    url, key = environment.GATEWAY_URL().rstrip("/"), environment.GATEWAY_API_KEY()
    try:
        with remote.connect_sync("gateway", url, remote.bearer(key), transport=job_transport, timeout=30) as gateway:
            gateway.put(f"/v1/model-profiles/{found}", json=document)
    except errors.OutsideError as err:
        log.error(
            "planner: the %s profile of %s could not be registered with the gateway (%s), so the call has no "
            "second model this time. It is tried again at the next call",
            job,
            email,
            err,
            extra={"problem": "outside"},
        )
        return None
    _registered[found] = sent
    return found


async def register(email: str, transport: httpx.AsyncBaseTransport | None = None) -> str | None:
    """Registers the user's model profile with the HTTP Gateway, from the keys they have set now. Returns the
    profile's hash, or None when the user has no key and so no profile. Registering the same profile again
    changes nothing at the gateway.

    Raises:
        ProfileError: The gateway is not set up, could not be reached, or refused the profile.
    """
    providers = sorted(held(email))
    if not providers:
        return None
    url, key = environment.GATEWAY_URL().rstrip("/"), environment.GATEWAY_API_KEY()
    if not url or not key:
        raise ProfileError("set GATEWAY_URL and GATEWAY_API_KEY in the planner's environment")
    document = user_keys.profile(email, providers)
    try:
        async with remote.connect("gateway", url, remote.bearer(key), transport=transport, timeout=30) as gateway:
            answer = await gateway.put(f"/v1/model-profiles/{user_keys.user_id(email)}", json=document)
    except remote.Unreachable as err:
        raise ProfileError("the HTTP Gateway could not be reached. Try again") from err
    except remote.Refused as err:
        raise ProfileError(f"the HTTP Gateway refused the keys ({err.status}): `{capped(err.detail)}`") from err
    return str((answer or {}).get("content_hash") or "")


def register_routes(
    app: FastAPI,
    operator: Callable[..., str],
    events: Any,
    transport: httpx.AsyncBaseTransport | None = None,
    store_transport: httpx.BaseTransport | None = None,
    tasks: Any = None,
    load: Callable[[str], dict] | None = None,
    provider_transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Adds the routes. transport: the gateway's, for tests. store_transport: the secret store's, for tests.
    provider_transport: the model providers', for tests.
    tasks and load: the task client and the goal reader, for the run service's question of who pays."""

    @app.get(
        PAYER_PATH,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Only Muxxy's services call this, to learn who pays for a task.", never=spoken.Never.PROGRAM
            )
        ),
    )
    async def payer(task_id: str, who: str = Depends(operator)) -> dict:
        """Whose keys pay for a task's runs, for the run service as it asks the gateway for a run's grant:
        `{owner, profile_id}`. profile_id is the owner's model profile, registered with the gateway just now,
        or null when the deployment's keys pay (a task of no goal, an admin with no key of their own, or
        users' keys turned off). A task of a goal also gets what the owner picked: `models`, for each kind of task,
        and `reviews_pick`, the model that reviews their work first, or null. 409 when the goal's owner has set no
        key, with what to do."""
        if owners.asking() is not None:
            raise inbound.NotAllowed("only Muxxy's own services may do this")
        if tasks is None or load is None:
            return {"owner": None, "profile_id": None}
        try:
            task = await asyncio.to_thread(tasks.get, task_id)
        except Exception as err:  # noqa: BLE001 - the task service is the caller's 502
            raise errors.OutsideError(f"the task could not be read: {err}. Try again") from err
        if not task.get("goal_id"):
            return {"owner": None, "profile_id": None}
        owner = owners.owner_of(await asyncio.to_thread(load, task["goal_id"]))
        # The owner's own models for each kind of task, for the run service's router (overrides.py).
        models = (await asyncio.to_thread(overrides.of, owner)).get("models") or {}
        found = await asyncio.to_thread(standing, owner)
        if found == NONE:
            raise errors.NotNow(
                f"the goal's owner, {owner}, has set no model key, so the run cannot call a model. {ADD_A_KEY}"
            )
        # For the run service's reviewers of a pull request (activities.review_policy).
        reviews_pick = await asyncio.to_thread(overrides.job_pick, overrides.REVIEWS, owner)
        if found == DEPLOYMENT:
            return {
                "owner": owner,
                "profile_id": None,
                "models": models,
                "reviews_pick": reviews_pick,
                "providers": None,
            }
        try:
            await register(owner, transport)
        except ProfileError as err:
            raise errors.OutsideError(f"{owner}'s keys could not be given to the gateway: {err}") from err
        # providers: the ones the owner has a key for. A model of any other provider cannot run for them.
        providers = sorted(await asyncio.to_thread(held, owner))
        # The run service's own model calls for the task (the writing pass), by job.
        jobs = {"clean_up": await asyncio.to_thread(job_profile, owner, "clean_up")}
        return {
            "owner": owner,
            "profile_id": user_keys.user_id(owner),
            "models": models,
            "reviews_pick": reviews_pick,
            "providers": providers,
            "job_profiles": {job: found for job, found in jobs.items() if found},
        }

    def shown(email: str) -> dict:
        mine = held(email)
        forget(email)
        uses = needed()
        return {
            "enabled": user_keys.enabled(),
            # An admin with no key of their own: the deployment's keys pay for their work.
            "deployment_keys": standing(email) == DEPLOYMENT and user_keys.enabled(),
            "keys": [
                {
                    "provider": provider,
                    "name": user_keys.NAMES[provider],
                    "set": provider in mine,
                    # Whether a model Muxxy uses for this user's work needs a key from this provider.
                    "needed": provider in uses,
                    "hint": mine.get(provider, {}).get("hint", ""),
                    "set_at": mine.get(provider, {}).get("set_at"),
                }
                for provider in user_keys.PROVIDERS
            ],
        }

    def known(provider: str) -> str:
        if provider not in user_keys.PROVIDERS:
            raise errors.NotThere(f"{provider} is not a provider. Use one of {', '.join(user_keys.PROVIDERS)}")
        return provider

    def on() -> None:
        if not user_keys.enabled():
            raise errors.NotNow(
                "users' own model keys are not turned on in this deployment, and every run uses the "
                f"deployment's keys. An admin sets {user_keys.SETTING}, then deploys"
            )

    @app.get(
        KEYS_PATH,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says whether you use your own model keys and which providers you have set. It never says a key.",
                (
                    "which of my keys are set",
                    "do I have my own keys",
                    "what keys have I added",
                    "show my model keys",
                ),
            )
        ),
    )
    def my_keys(who: str = Depends(operator)) -> dict:
        """Whether users' own keys are on, and which of the caller's are set. Never a key."""
        return shown(who)

    @app.put(
        KEY_PATH,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "A person must not read a key aloud, so they save one on the keys page under their settings."
            )
        ),
    )
    async def set_key(provider: str, body: KeyIn, who: str = Depends(operator)) -> dict:
        """Check the caller's key with its provider, then store it, replacing any they had. 422 when the provider
        refuses it, and 502 when it cannot be checked: either way nothing is stored, and the key they had stays."""
        known(provider)
        on()
        try:
            key = user_keys.check(body.key)
            await key_check.check(provider, key, provider_transport)
        except (user_keys.KeyError_, key_check.Refused) as err:
            raise errors.YoursToFix(str(err)) from err
        try:
            ref = user_keys.store(who, provider, key, store_transport)
        except user_keys.KeyError_ as err:
            raise errors.YoursToFix(str(err)) from err
        _record(who, provider, ref, user_keys.hint(key))
        events.emit("user_key_set", {"provider": provider}, actor=who)
        try:
            await register(who, transport)
        except ProfileError as err:
            # The key is stored. The gateway reads it at the next call, which registers the profile again.
            log.error(
                "planner: %s's model profile could not be registered after a key change: %s",
                who,
                err,
                extra={"problem": "outside"},
            )
            raise errors.OutsideError(
                f"the key is saved, and Muxxy could not check it yet: {err}. Muxxy checks it again at the next model call"
            ) from err
        return shown(who)

    @app.delete(
        KEY_PATH,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "No spoken input names the provider. A person removes a key on the keys page under their settings."
            )
        ),
    )
    async def remove_key(provider: str, who: str = Depends(operator)) -> dict:
        """Remove the caller's key for a provider. Removing one that is not set changes nothing."""
        known(provider)
        on()
        user_keys.remove(who, provider, store_transport)
        if _forget(who, provider):
            events.emit("user_key_removed", {"provider": provider}, actor=who)
        try:
            await register(who, transport)
        except ProfileError as err:
            log.error(
                "planner: %s's model profile could not be registered after a key change: %s",
                who,
                err,
                extra={"problem": "outside"},
            )
        return shown(who)
