"""A user's own values for settings the sysadmin gives a default for (docs/technical-design.md, "Users").

The sysadmin sets a default, and each user may override it for their own work:

- how the planner writes to them: its tone and how much technical detail it shares;
- the spend limit of a task of each size, and of planning, never above the sysadmin's own value;
- the model that runs each kind of task first (a routing tier's first candidate), picked from the models the
  sysadmin's tiers already name. The sysadmin's list for the tier follows it, so a pick never leaves a task with
  nothing to run;
- the model that plans their goals first, and the one that reviews their plans, documents and pull requests first
  (`job_models`), each picked from the sysadmin's list for that work, which follows it;
- a repo's own settings: the checks to run and the check that says a change is deployed (planner/repos.py).

A user's overrides are part of their settings (`planner.user_settings`, under `overrides`). The work a setting
is read for belongs to someone: the owner of the goal being worked on, or the console user asking
(`user_keys.payer`). The setting's reader asks here for that user's value and gets the default when they
have none, or when the work is the deployment's own.

A user's limit above the sysadmin's is refused when they save it (`check`), and is held to the sysadmin's when
read, since the sysadmin may lower a value after a user saved theirs. A limit they saved before and left alone never
stops a save of something else: `check` judges a limit only when they changed it.
"""

from __future__ import annotations

import re
import time
from collections.abc import Collection, Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from meta_harness import db, display, user_keys
from meta_harness.config import ai_models, catalog
from meta_harness.planner import settings

SIZES = ("small", "medium", "large")
REPO_NAME = re.compile(r"^[\w.-]+/[\w.-]+$")
MAX_CHECK_CHARS = 300
# The work besides coding that a person picks a model for. Each is a key of `job_models` in their overrides, beside
# the picks by tier in `models`: a sysadmin may give a tier any name, so the two are kept apart.
PLANNING, REVIEWS = "planning", "reviews"
# Each one's name and what its model does, as Settings shows them.
JOBS = {
    PLANNING: ("Planning", ai_models.BY_KEY["plan"].does),
    REVIEWS: (
        "Reviews",
        "Checks your plans, documents and pull requests. Muxxy skips the model that wrote the change",
    ),
}
# How long a user's overrides are remembered, so a burst of reads does not ask the database for each.
HELD_SECONDS = 15.0
_held: dict[str, tuple[float, dict[str, Any]]] = {}


def forget(user: str | None = None) -> None:
    """Drops what is remembered of a user's overrides, or of every user's: they just saved new ones."""
    if user is None:
        _held.clear()
    else:
        _held.pop(user.strip().lower(), None)


def of(user: str | None) -> dict[str, Any]:
    """A user's overrides as saved; empty for nobody and for a user with none. A database that cannot be read
    gives none: the defaults then apply, and the next read asks again."""
    if not user or not user.strip():
        return {}
    who = user.strip().lower()
    kept = _held.get(who)
    if kept and time.monotonic() - kept[0] < HELD_SECONDS:
        return kept[1]
    try:
        with db.session(autocommit=True) as conn:
            row = settings.saved_overrides(conn, who)
    except Exception:  # noqa: BLE001 - the defaults apply; the next read asks again
        return {}
    found = row[0] if row and isinstance(row[0], dict) else {}
    _held[who] = (time.monotonic(), found)
    return found


def current() -> dict[str, Any]:
    """The overrides of whoever the work being done now is for."""
    return of(user_keys.payer())


def _usd(value: Any) -> Decimal | None:
    try:
        found = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return found if found > 0 else None


def _under(mine: Any, ceiling: Any) -> Decimal | None:
    """A user's limit, held to the sysadmin's: None when they set none."""
    wanted, most = _usd(mine), _usd(ceiling)
    if wanted is None:
        return None
    return min(wanted, most) if most is not None else wanted


def planning(document: dict[str, Any], mine: dict[str, Any] | None = None) -> dict[str, Any]:
    """The planning configuration as it applies to this user's work: the sysadmin's, with the user's own voice
    and their own planning spend limits where they set any, each limit held to the sysadmin's."""
    found = current() if mine is None else mine
    if not found:
        return document
    changed = dict(document)
    voice = {k: v for k, v in (found.get("voice") or {}).items() if v}
    if voice:
        changed["voice"] = {**(document.get("voice") or {}), **voice}
    limits = found.get("planning") or {}
    for key in ("max_usd", "max_unasked_usd"):
        held = _under(limits.get(key), document.get(key))
        if held is not None:
            changed[key] = f"{held:.2f}"
    return changed


def size_limit(size: str, default: Any, ceiling: Any, mine: dict[str, Any] | None = None) -> Any:
    """The spend limit of a task of this size for this user's work: theirs when they set one, held to the most
    one task may spend, else the sysadmin's default."""
    found = current() if mine is None else mine
    held = _under(((found or {}).get("budgets") or {}).get(size), ceiling)
    return f"{held:.2f}" if held is not None else default


def tier_models(tiers_document: dict[str, Any]) -> dict[str, list[str]]:
    """Each routing tier's candidates, in order, by the tier's name."""
    return {
        str(tier.get("name")): [str(m) for m in tier.get("models") or []]
        for tier in tiers_document.get("tiers") or []
        if isinstance(tier, dict) and tier.get("name")
    }


def allowed_models(tiers_document: dict[str, Any]) -> list[str]:
    """Every candidate the sysadmin's tiers name, each once, in their order: what a Settings page opened before the
    menus still reads (`models` in GET /v1/me/defaults)."""
    return list(dict.fromkeys(m for models in tier_models(tiers_document).values() for m in models))


def _models(pairs: Iterable[str]) -> list[str]:
    """The models of harness pairs as <engine>:<model>, in order, each once: a model as a person picks it, with no
    harness profile."""
    return list(dict.fromkeys(model for model in (ai_models.split(pair)[1] for pair in pairs) if model))


def models_by_tier(tiers_document: dict[str, Any]) -> dict[str, list[str]]:
    """Each routing tier's models as <engine>:<model>, in the order tried, each once, by the tier's name."""
    return {name: _models(pairs) for name, pairs in tier_models(tiers_document).items()}


def models_by_job(planning_document: dict[str, Any], task_policy: dict[str, Any]) -> dict[str, list[str]]:
    """The sysadmin's models for planning and for reviews as <engine>:<model>, in the order tried, each once. Reviews
    are of plans, documents and pull requests, so theirs are the pull request reviewers, which review documents too,
    then any plan reviewer not among them."""
    reviewers = (task_policy.get("review") or {}).get("reviewers") or []
    plan_reviewers = (planning_document.get("adversarial_review") or {}).get("reviewers") or []
    return {PLANNING: _models(ai_models.planners(planning_document)), REVIEWS: _models([*reviewers, *plan_reviewers])}


def _newest_named(model: str, named: Iterable[str]) -> str | None:
    """The newest version of this model that the sysadmin's lists name: one on the same engine, so of the same
    provider, whose name is the same once the version is taken out (catalog.family). None when they name no version of
    it, and for a name that gives no version to order by. It reads names alone, never the gateway's list."""
    engine, _, name = model.partition(":")
    family = catalog.family(name)
    if family is None:
        return None
    versions: dict[tuple[int, ...], str] = {}
    for other in named:
        other_engine, _, other_name = other.partition(":")
        found = catalog.family(other_name) if other_engine == engine else None
        if found and found[0] == family[0]:
            versions.setdefault(found[1], other)
    return versions[max(versions)] if versions else None


def _pick(chosen: list[str] | None, named: Collection[str]) -> str | None:
    """The model a saved pick means, as <engine>:<model>, from the models the sysadmin's lists name: the one place a
    saved pick is read. None when it is no pick, and Muxxy's choice runs.

    A pick is saved as a list of one model. A list of one harness pair, as the checkboxes before the menus saved it,
    is that pair's model. A longer list is no pick: those checkboxes started with the sysadmin's models ticked, so
    its first model may not be one the person chose.

    A pick the lists no longer name reads as the newest version of the same model that they do name
    (`_newest_named`): a sysadmin edited a list by hand, or went back to an earlier version, and saved no
    replacement that would have moved the pick. With no version of it there it is no pick."""
    if not chosen or len(chosen) != 1:
        return None
    value = str(chosen[0])
    model = value if value in named else ai_models.split(value)[1]
    # Only a pick the lists stopped naming is looked up by its family, so a route reads names it already holds.
    return model if model in named else _newest_named(model, named)


def picks(tiers_document: dict[str, Any], mine: dict[str, Any] | None = None) -> dict[str, str]:
    """The model this user picked for each kind of task, as <engine>:<model>, by the tier's name (`_pick`), from the
    models any tier names. A tier with no pick is left out, and so is a pick for a tier that is gone."""
    found = current() if mine is None else mine
    saved = (found or {}).get("models") or {}
    if not saved:
        return {}
    by_tier = models_by_tier(tiers_document)
    named = dict.fromkeys(model for models in by_tier.values() for model in models)
    return {tier: pick for tier in by_tier if (pick := _pick(saved.get(tier), named))}


def job_picks(planning_document: dict[str, Any], task_policy: dict[str, Any], mine: dict[str, Any]) -> dict[str, str]:
    """The model this user picked for planning and for reviews, as <engine>:<model>, by PLANNING and REVIEWS
    (`_pick`), each from the sysadmin's list for that work. One with no pick is left out."""
    saved = mine.get("job_models") or {}
    if not saved:
        return {}
    by_job = models_by_job(planning_document, task_policy)
    return {job: pick for job, named in by_job.items() if (pick := _pick(saved.get(job), named))}


def as_saved(picked: dict[str, str]) -> dict[str, list[str]]:
    """A user's picks (`picks`, `job_picks`) in the form they are saved in and served to Settings: a list of one
    <engine>:<model> for each. So what is saved is what the menus show, whichever form it was saved in."""
    return {name: [model] for name, model in picked.items()}


def _can_run(models: list[str], providers: list[str] | None) -> list[str]:
    """The models a person's keys can run, in order. providers: the ones they have a key for. None when the
    deployment's keys pay, and every model is."""
    return models if providers is None else ai_models.for_providers(models, providers)


def job_pick(job: str, owner: str) -> str | None:
    """The model a goal's owner picked for planning or for reviews (PLANNING, REVIEWS), as <engine>:<model>, for work
    on a goal of theirs. None when they picked none, their keys cannot run it, or the work is the deployment's own."""
    from meta_harness.config import store
    from meta_harness.planner import user_keys_api

    mine = of(owner)
    if not (mine.get("job_models") or {}).get(job):
        return None
    pick = job_picks(store.current_document("planning"), store.current_document("task_policy"), mine).get(job)
    return pick if pick and _can_run([pick], user_keys_api.providers_of(owner)) else None


def pick_first(pairs: list[str], pick: str | None) -> list[str]:
    """The sysadmin's candidates for planning or for a review, harness pairs in the order tried, with the person's
    pick's own pair first and the rest in order, so no model is tried twice. With no pick, and with one the list does
    not name, the list as it is."""
    first = [pair for pair in pairs if pick and ai_models.split(pair)[1] == pick][:1]
    return [*first, *(pair for pair in pairs if ai_models.split(pair)[1] != pick)] if first else pairs


def _with_pick(tier: dict[str, Any], pick: str) -> dict[str, Any]:
    """A tier whose first candidate is the user's pick, on the tier's harness profile, which is its first pair's.
    The sysadmin's candidates follow as saved, less the pick's own model, so no model is tried twice."""
    saved = [str(pair) for pair in tier.get("models") or []]
    if not saved:
        return tier
    first = ai_models.pairs({"profile": ai_models.split(saved[0])[0], "models": [pick]})
    return {**tier, "models": [*first, *(pair for pair in saved if ai_models.split(pair)[1] != pick)]}


def tiers(tiers_document: dict[str, Any], mine: dict[str, Any] | None = None) -> dict[str, Any]:
    """The routing tiers as they apply to this user's work: the sysadmin's, with the user's pick tried first in each
    tier they picked a model for (`picks`), and the sysadmin's list for that tier after it."""
    picked = picks(tiers_document, mine)
    if not picked:
        return tiers_document
    changed = dict(tiers_document)
    changed["tiers"] = [
        _with_pick(tier, picked[str(tier.get("name"))])
        if isinstance(tier, dict) and str(tier.get("name")) in picked
        else tier
        for tier in tiers_document.get("tiers") or []
    ]
    return changed


def coding(tiers_document: dict[str, Any], providers: list[str] | None) -> dict[str, Any]:
    """What a person picks their coding models from on Settings: each kind of task with its description, Muxxy's
    choice for it, the sysadmin's models for it in the order tried, and the models it may be too much for; and the
    models they may pick for any of them.

    Muxxy's choice is the first model of the sysadmin's list for the tier that the person's keys can run, and None
    when they can run none. The models are every one the tiers name, each once. A tier's `weaker` are the models the
    sysadmin lists for easier tiers alone, each with the tiers that list it: a person may pick one, and Settings
    warns them. The sysadmin's own lists decide it, so nothing here ranks a model. providers: the ones the person has
    a key for, whose models alone are offered. None when the deployment's keys pay, and every model is."""
    by_tier = models_by_tier(tiers_document)
    described = {
        str(tier.get("name")): str(tier.get("description") or "")
        for tier in tiers_document.get("tiers") or []
        if isinstance(tier, dict)
    }
    offered = _can_run(list(dict.fromkeys(model for models in by_tier.values() for model in models)), providers)
    # The tiers that list each model, easiest first, as the tiers are ordered.
    listed = {model: [name for name, models in by_tier.items() if model in models] for model in offered}
    easier: list[str] = []
    tiers_of: list[dict[str, Any]] = []
    for name, models in by_tier.items():
        mine = _can_run(models, providers)
        tiers_of.append(
            {
                "name": name,
                "description": described.get(name, ""),
                "choice": next(iter(mine), None),
                "models": mine,
                "weaker": {model: of for model, of in listed.items() if set(of) <= set(easier)},
            }
        )
        easier.append(name)
    return {"tiers": tiers_of, "models": offered}


def job_choices(
    planning_document: dict[str, Any], task_policy: dict[str, Any], providers: list[str] | None
) -> list[dict[str, Any]]:
    """What a person picks their planning and reviews models from on Settings, one row each: what the pick is saved
    under (`job`), its name, what its model does, Muxxy's choice, and the models they may pick, in the order tried.
    Those are the sysadmin's models for that work that the person's keys can run, and Muxxy's choice is the first, or
    None when there is none. providers: as `coding` takes them."""
    rows = []
    for job, models in models_by_job(planning_document, task_policy).items():
        name, does = JOBS[job]
        mine = _can_run(models, providers)
        rows.append({"job": job, "name": name, "description": does, "choice": next(iter(mine), None), "models": mine})
    return rows


def _kept(value: Any, was: Any) -> bool:
    """Whether a limit is the one the user had saved already: they left it alone."""
    now = _usd(value)
    return now is not None and now == _usd(was)


def check(
    mine: dict[str, Any],
    planning_document: dict[str, Any],
    task_ceiling: Any,
    saved: dict[str, Any] | None = None,
) -> list[str]:
    """Why a user's overrides cannot be saved, each with what to do; empty when they can.

    saved: their overrides as they were. A limit they left alone is not judged. The sysadmin may lower a ceiling
    below a limit a user saved, and that limit must not stop them from saving anything else: it is held to the
    ceiling when it is read. Their picks of a model are not judged at all, since a pick that no longer fits is read
    past (`_pick`)."""
    was = saved or {}
    reasons: list[str] = []
    for repo, mine_for in (mine.get("repos") or {}).items():
        if not REPO_NAME.match(repo):
            reasons.append(f"{repo} is not a repo's name. Write it as owner/name, as GitHub does")
        long = [c for c in (mine_for or {}).get("default_checks") or [] if not c.strip() or len(c) > MAX_CHECK_CHARS]
        if long:
            reasons.append(
                f"a check for {repo} is empty or over {MAX_CHECK_CHARS} characters. Write each check as one command"
            )
    most_task = _usd(task_ceiling)
    for size in SIZES:
        value = (mine.get("budgets") or {}).get(size)
        if value is None or _kept(value, (was.get("budgets") or {}).get(size)):
            continue
        wanted = _usd(value)
        if wanted is None:
            reasons.append(f"the spend limit for a {size} task must be more than $0. Leave it empty to use the default")
        elif most_task is not None and wanted > most_task:
            reasons.append(
                f"the spend limit for a {size} task is {display.money(wanted)}, above {display.money(most_task)}, "
                f"the most one task may spend here. Set {display.money(most_task)} or less"
            )
    names = {"max_usd": "one planning run", "max_unasked_usd": "planning the planner starts by itself"}
    for key, name in names.items():
        value = (mine.get("planning") or {}).get(key)
        if value is None or _kept(value, (was.get("planning") or {}).get(key)):
            continue
        wanted, most = _usd(value), _usd(planning_document.get(key))
        if wanted is None:
            reasons.append(f"the spend limit for {name} must be more than $0. Leave it empty to use the default")
        elif most is not None and wanted > most:
            reasons.append(
                f"the spend limit for {name} is {display.money(wanted)}, above the deployment's "
                f"{display.money(most)}. Set {display.money(most)} or less"
            )
    return reasons
