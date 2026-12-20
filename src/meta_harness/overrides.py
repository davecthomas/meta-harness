"""A user's own values for settings the sysadmin gives a default for (docs/technical-design.md, "Users").

The sysadmin sets a default, and each user may override it for their own work:

- how the planner writes to them: its tone and how much technical detail it shares;
- the spend limit of a task of each size, and of planning, never above the sysadmin's own value;
- which models run each kind of task (a routing tier's candidates, in the order they are tried), picked from
  the candidates the sysadmin's tiers already name;
- a repo's own settings: the checks to run and the check that says a change is deployed (planner/repos.py).

A user's overrides are part of their settings (`planner.user_settings`, under `overrides`). The work a setting
is read for belongs to someone: the owner of the goal being worked on, or the console user asking
(`user_keys.payer`). The setting's reader asks here for that user's value and gets the default when they
have none, or when the work is the deployment's own.

A user's limit above the sysadmin's is refused when they save it (`check`), and is held to the sysadmin's when
read, since the sysadmin may lower a value after a user saved theirs.
"""

from __future__ import annotations

import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from meta_harness import db, display, user_keys

SIZES = ("small", "medium", "large")
REPO_NAME = re.compile(r"^[\w.-]+/[\w.-]+$")
MAX_CHECK_CHARS = 300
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
            row = conn.execute(
                "SELECT settings->'overrides' FROM planner.user_settings WHERE identity = %s", (who,)
            ).fetchone()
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
    """The candidates a user may pick from: every one the sysadmin's tiers name, each once, in their order."""
    return list(dict.fromkeys(m for models in tier_models(tiers_document).values() for m in models))


def tiers(tiers_document: dict[str, Any], mine: dict[str, Any] | None = None) -> dict[str, Any]:
    """The routing tiers as they apply to this user's work: the sysadmin's, with the user's own candidates for
    a tier where they picked any. A candidate the sysadmin's tiers no longer name is left out, and a tier left
    with none keeps the sysadmin's."""
    found = current() if mine is None else mine
    picked = (found or {}).get("models") or {}
    if not picked:
        return tiers_document
    allowed = set(allowed_models(tiers_document))
    changed = dict(tiers_document)
    changed["tiers"] = [
        {**tier, "models": kept}
        if isinstance(tier, dict) and (kept := [m for m in picked.get(str(tier.get("name"))) or [] if m in allowed])
        else tier
        for tier in tiers_document.get("tiers") or []
    ]
    return changed


def check(
    mine: dict[str, Any],
    planning_document: dict[str, Any],
    task_ceiling: Any,
    tiers_document: dict[str, Any] | None = None,
) -> list[str]:
    """Why a user's overrides cannot be saved, each with what to do; empty when they can."""
    reasons: list[str] = []
    for repo, mine_for in (mine.get("repos") or {}).items():
        if not REPO_NAME.match(repo):
            reasons.append(f"{repo} is not a repo's name. Write it as owner/name, as GitHub does")
        long = [c for c in (mine_for or {}).get("default_checks") or [] if not c.strip() or len(c) > MAX_CHECK_CHARS]
        if long:
            reasons.append(
                f"a check for {repo} is empty or over {MAX_CHECK_CHARS} characters. Write each check as one command"
            )
    names, allowed = tier_models(tiers_document or {}), set(allowed_models(tiers_document or {}))
    for tier, models in (mine.get("models") or {}).items():
        if tier not in names:
            reasons.append(f"{tier} is not a kind of task here. Pick one of {', '.join(names) or 'none'}")
            continue
        unknown = [m for m in models if m not in allowed]
        if unknown:
            reasons.append(
                f"{', '.join(unknown)} is not a model this deployment offers for a {tier} task. Pick from the list"
            )
    most_task = _usd(task_ceiling)
    for size in SIZES:
        value = (mine.get("budgets") or {}).get(size)
        if value is None:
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
        if value is None:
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
