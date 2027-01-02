"""Configuration versions in Postgres: save, read the active one, list, and roll back.

A kind with no versions is seeded from the deployment's file the first time
anything reads it, so a fresh deployment starts from what it shipped with.
"""

import json
import logging
import time
from copy import deepcopy
from decimal import Decimal
from collections.abc import Callable
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from meta_harness import db, display, errors
from meta_harness.config import ai_models, catalog
from meta_harness.config.kinds import KINDS, ConfigError, check_task_policy
from meta_harness.config.kinds import sandbox_ceiling
from meta_harness import environment

log = logging.getLogger("meta_harness.settings")

SOURCE_ENV = "MH_CONFIG_SOURCE"


def from_database() -> bool:
    """True when this deployment's services read configuration from here rather than from files."""
    return environment.by_name(SOURCE_ENV, "file") == "db"


def _row(conn: psycopg.Connection, row: tuple) -> dict[str, Any]:
    kind, version, document, edited_by, note, origin, rolled_back_from, created_at = row
    if kind == "ai_models":
        # Read Planning directly. Its runtime view already depends on this document.
        planning = active(conn, "planning")["document"] if ai_models.inherits_embedding(document) else None
        document = ai_models.upgraded(document, planning)
    return {
        "kind": kind,
        "version": version,
        "document": document,
        "edited_by": edited_by,
        "note": note,
        "origin": origin,
        "rolled_back_from": rolled_back_from,
        "created_at": created_at.isoformat(),
    }


COLUMNS = "v.kind, v.version, v.document, v.edited_by, v.note, v.origin, v.rolled_back_from, v.created_at"


def _active_row(conn: psycopg.Connection, kind: str) -> tuple | None:
    _known(kind)
    return conn.execute(
        f"SELECT {COLUMNS} FROM config.active a JOIN config.config_version v USING (kind, version) WHERE a.kind = %s",
        (kind,),
    ).fetchone()


def active(conn: psycopg.Connection, kind: str) -> dict[str, Any]:
    """The active version of a kind, seeding it from the deployment's file when it has none."""
    row = _active_row(conn, kind)
    return _row(conn, row) if row else _seed(conn, kind)


def active_version(conn: psycopg.Connection, kind: str) -> int | None:
    row = conn.execute("SELECT version FROM config.active WHERE kind = %s", (kind,)).fetchone()
    return row[0] if row else None


def versions(conn: psycopg.Connection, kind: str, limit: int = 50) -> list[dict[str, Any]]:
    _known(kind)
    rows = conn.execute(
        f"SELECT {COLUMNS} FROM config.config_version v WHERE v.kind = %s ORDER BY v.version DESC LIMIT %s",
        (kind, limit),
    ).fetchall()
    return [_row(conn, r) for r in rows]


def others(conn: psycopg.Connection, kind: str) -> dict[str, dict[str, Any]]:
    """The other kinds' active documents, which a document is checked against."""
    return {name: active(conn, name)["document"] for name in KINDS if name != kind}


def _snapshot(conn: psycopg.Connection, kind: str) -> ai_models.Snapshot:
    """Read the version a change will replace after any competing change has committed."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{kind}",))
    document = active(conn, kind)["document"]
    return ai_models.Snapshot(document, catalog.current(conn) if kind == "ai_models" else None)


def check(
    conn: psycopg.Connection,
    kind: str,
    document: dict[str, Any],
    *,
    before: ai_models.Snapshot | None = None,
    replace_embedding: bool = False,
) -> None:
    if kind == "ai_models":
        before = before or _snapshot(conn, kind)
        problems = ai_models.check(document, others(conn, kind), before, replace_embedding=replace_embedding)
        reasons = [problem.says for problem in problems]
    else:
        reasons = KINDS[kind].check(document, others(conn, kind))
    if reasons:
        raise ConfigError(reasons)


def proposed(kind: str, document: dict[str, Any]) -> dict[str, Any]:
    """A document someone proposes, as it is checked and saved: the AI models' in its one saved form
    (ai_models.normalized), every other kind's as it came."""
    return ai_models.normalized(document) if kind == "ai_models" else document


def save(conn: psycopg.Connection, kind: str, document: dict[str, Any], who: str, note: str | None) -> dict[str, Any]:
    """Checks a document and makes it the kind's active version. Raises ConfigError with every reason."""
    # Seed first, so the deployment's shipped version is always version 1 and can be rolled back to.
    active(conn, kind)
    document = proposed(kind, document)
    with conn.transaction():
        check(conn, kind, document)
        _read_by_services(conn, kind)
        return _insert(conn, kind, document, who, note, "edit", None)


def change(
    conn: psycopg.Connection,
    kind: str,
    who: str,
    update: Callable[[dict[str, Any], catalog.Catalog | None], tuple[dict[str, Any], str | None]],
) -> dict[str, Any]:
    """Apply an edit to the latest version under its lock. Check the result against the same snapshot."""
    with conn.transaction():
        before = _snapshot(conn, kind)
        document, note = update(deepcopy(before.active), before.current)
        document = proposed(kind, document)
        check(conn, kind, document, before=before, replace_embedding=True)
        _read_by_services(conn, kind)
        return _insert(conn, kind, document, who, note, "edit", None)


def rollback(
    conn: psycopg.Connection,
    kind: str,
    version: int,
    who: str,
    note: str | None,
    extra: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Makes an earlier version's document active again, as a new version, after checking it still fits. extra: the
    owning service's own check, which a save runs too (api.router's extra_check)."""
    _known(kind)
    with conn.transaction():
        row = conn.execute(
            f"SELECT {COLUMNS} FROM config.config_version v WHERE kind = %s AND version = %s", (kind, version)
        ).fetchone()
        if row is None:
            raise LookupError(f"{kind} has no version {version}")
        document = proposed(kind, _row(conn, row)["document"])
        check(conn, kind, document, replace_embedding=True)
        if extra is not None:
            extra(document)
        _read_by_services(conn, kind)
        return _insert(conn, kind, document, who, note or f"rolled back to version {version}", "rollback", version)


def _read_by_services(conn: psycopg.Connection, kind: str) -> None:
    """Refuses a version no service would read. Services take the coding tiers from the AI models router once it
    has one (ai_models.overlay), so a tiers version saved then changed nothing: the easy tier saved there on
    2026-12-06 never routed a task."""
    if kind == "tiers" and (active(conn, "ai_models")["document"].get("router")):
        raise errors.NotNow(
            "coding tiers are part of AI models, and services read them from there.",
            "Save them in Configuration, AI models.",
        )


# The kinds whose entries, by name, reach the deployment from the shipped files: the document's key holding them,
# the shipped document they come from, and the kinds whose earlier versions count as having held an entry. Tiers are
# left out: they are an ordered routing list, and an added tier changes routing. The spend limit by issue size
# reaches a deployment that had none, one size at a time: it ships in config/task_policy.json and lives on the
# Advanced settings, and a size the task policy held before it moved counts as held.
SHIPPED_ENTRIES: dict[str, tuple[str, Callable[[], dict[str, Any]], tuple[str, ...]]] = {
    "profiles": ("profiles", lambda: KINDS["profiles"].seed(), ("profiles",)),
    "skills": ("skills", lambda: KINDS["skills"].seed(), ("skills",)),
    "advanced": ("max_usd_by_size", lambda: KINDS["task_policy"].seed(), ("advanced", "task_policy")),
}
SHIPPED_BY = "meta-harness"


def add_shipped(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Adds to each kind in SHIPPED_ENTRIES the entries its shipped file has that no version ever had.

    So a profile added in code reaches a deployment that reads its configuration from here. An entry
    whose name is in any earlier version is never added again: an operator who changed or removed it
    meant to. Each addition is a new version, origin `shipped`, checked like any save. A kind whose
    additions would be refused is left as it is. Returns the versions saved.
    """
    saved = []
    for kind, (key, shipped_from, held_in) in SHIPPED_ENTRIES.items():
        current = active(conn, kind)
        shipped = shipped_from().get(key) or {}
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{kind}",))
            seen = {
                name
                for (name,) in conn.execute(
                    "SELECT DISTINCT jsonb_object_keys(document->%s) FROM config.config_version "
                    "WHERE kind = ANY(%s) AND jsonb_typeof(document->%s) = 'object'",
                    (key, list(held_in), key),
                ).fetchall()
            }
            added = {name: entry for name, entry in shipped.items() if name not in seen}
            if not added:
                continue
            document = {**current["document"], key: {**current["document"].get(key, {}), **added}}
            try:
                check(conn, kind, document)
            except ConfigError:
                continue
            note = f"added from the shipped file: {', '.join(sorted(added))}"
            saved.append(_insert(conn, kind, document, SHIPPED_BY, note, "shipped", None))
    return saved


# The spend limits by issue size the task policy shipped with until 2026-12-05, and the note of the version
# that raised them. A medium task's $8.00 was spent by one stronger model's run, and a task held for it waited
# on a person for a few cents (docs/technical-design.md).
SIZE_LIMITS_BEFORE = {"small": "3.00", "medium": "8.00", "large": "20.00"}
SIZE_LIMITS_RAISED = "raised the spend limits by size that were still the earlier shipped ones"


def raise_shipped_size_limits(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Raises each of the task policy's spend limits by size that still equals the one it shipped with before,
    to the one it ships with now.

    A deployment's stored policy keeps its own limits when the shipped file changes, so without this the new
    defaults reach no deployment that was seeded earlier. A limit someone chose differs from the old shipped
    one and stays. Only a limit the policy was first stored with is raised, and only once: a deployment that
    was seeded with other limits, or that has the raising version, is left as it is, so a sysadmin who sets a
    limit to the old value keeps it. Returns the version saved, if any.
    """
    kind, key = "task_policy", "max_usd_by_size"
    shipped = KINDS[kind].seed().get(key) or {}
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{kind}",))
        done = conn.execute(
            "SELECT 1 FROM config.config_version WHERE kind = %s AND origin = 'shipped' AND note LIKE %s LIMIT 1",
            (kind, SIZE_LIMITS_RAISED + "%"),
        ).fetchone()
        if done:
            return []
        document = active(conn, kind)["document"]
        held = document.get(key)
        first = conn.execute(
            "SELECT document->%s FROM config.config_version WHERE kind = %s ORDER BY version LIMIT 1", (key, kind)
        ).fetchone()
        seeded = first[0] if first and isinstance(first[0], dict) else {}
        if not isinstance(held, dict):
            return []
        raised = {}
        for size, before in SIZE_LIMITS_BEFORE.items():
            try:
                same = held.get(size) is not None and Decimal(str(held[size])) == Decimal(before)
                same = same and seeded.get(size) is not None and Decimal(str(seeded[size])) == Decimal(before)
                more = shipped.get(size) is not None and Decimal(str(shipped[size])) > Decimal(before)
            except ArithmeticError:
                continue
            if same and more:
                raised[size] = shipped[size]
        if not raised:
            return []
        changed = {**document, key: {**held, **raised}}
        try:
            check(conn, kind, changed)
        except ConfigError as err:
            log.error(
                "the task policy's spend limits by size were not raised to the shipped ones: the policy with them "
                "would be refused (%s). Fix the task policy under Configuration, then set max_usd_by_size there",
                err,
                extra={"problem": "setup", "fix_at": "config:task_policy"},
            )
            return []
        raises = ", ".join(f"{size} to {display.money(raised[size])}" for size in sorted(raised))
        note = f"{SIZE_LIMITS_RAISED}: {raises}"
        return [_insert(conn, kind, changed, SHIPPED_BY, note, "shipped", None)]


def sync_locked(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Sets each locked skill (config.skills.locked) to its shipped files, when the active version differs, and takes
    out each locked copy of a skill Muxxy no longer ships: the check refuses every save of a document that holds one.

    A locked skill is one the control plane runs or quotes, so a deploy decides what it holds: the stored
    copy that runs load is the shipped one, whatever an earlier version held. Every other skill is left as
    it is, and rename_skills moves a renamed one. The change is one new version, origin `shipped`, checked like any
    save. Returns the versions saved.
    """
    from meta_harness.config import skills

    names = skills.locked()
    if not names:
        return []
    shipped, moved = skills.seed_skills()["skills"], skills.renamed()
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("config:skills",))
        held = active(conn, "skills")["document"].get("skills") or {}
        stale = sorted(name for name in names if held.get(name) != shipped[name])
        gone = sorted(
            name
            for name, skill in held.items()
            if name not in names and name not in moved and (skill.get("source") or {}).get("locked")
        )
        if not stale and not gone:
            return []
        kept = {name: skill for name, skill in held.items() if name not in gone}
        document = {"skills": {**kept, **{name: shipped[name] for name in stale}}}
        try:
            check(conn, "skills", document)
        except ConfigError as err:
            log.error(
                "the locked skills %s were not set to the shipped files: the skills with them would be refused (%s). "
                "Fix what the error names on the Skills page, then restart the planner",
                ", ".join([*stale, *gone]),
                err,
                extra={"problem": "setup", "fix_at": "config:skills"},
            )
            return []
        notes = [f"locked skills set to the shipped files: {', '.join(stale)}"] if stale else []
        notes += [f"removed the locked skills Muxxy no longer ships: {', '.join(gone)}"] if gone else []
        return [_insert(conn, "skills", document, SHIPPED_BY, "; ".join(notes), "shipped", None)]


# The lists in a shipped profile whose new members reach a deployment's profile of the same name: the skills
# it loads and the commands its bash tool may run.
SHIPPED_PROFILE_LISTS = ("skills", "bash_allow")


def add_shipped_to_profiles(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Adds to each active profile the skills and bash commands its shipped profile has that no version of
    that profile ever had.

    So a skill the code starts to rely on, and the command that runs its script, reach a deployment that
    reads its profiles from here. A member any earlier version of the profile held is never added again: an
    operator who removed it meant to. A profile the deployment does not have is left out: add_shipped adds
    whole profiles. The change is one new version, origin `shipped`, checked like any save, and left unsaved
    when the check refuses it. Returns the versions saved.
    """
    from meta_harness.config import skills

    shipped = KINDS["profiles"].seed().get("profiles") or {}
    # A member a past version held under a skill's old name counts as held: an operator who took the old name off
    # a profile does not get the new one.
    moves = skills.renamed()
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("config:profiles",))
        current = active(conn, "profiles")
        document = json.loads(json.dumps(current["document"]))
        history = [
            row[0].get("profiles") or {}
            for row in conn.execute(
                "SELECT document FROM config.config_version WHERE kind = %s", ("profiles",)
            ).fetchall()
        ]
        notes = []
        for name, profile in (document.get("profiles") or {}).items():
            for key in SHIPPED_PROFILE_LISTS:
                wanted = (shipped.get(name) or {}).get(key)
                if not isinstance(wanted, list) or (key == "bash_allow" and not profile.get(key)):
                    continue
                seen = {
                    moves.get(member, member) for past in history for member in ((past.get(name) or {}).get(key) or [])
                }
                added = [member for member in wanted if member not in seen]
                if added:
                    profile[key] = [*(profile.get(key) or []), *added]
                    notes.append(f"{name} {key}: {', '.join(added)}")
        if not notes:
            return []
        try:
            check(conn, "profiles", document)
        except ConfigError:
            return []
        note = f"added from the shipped file: {'; '.join(notes)}"
        return [_insert(conn, "profiles", document, SHIPPED_BY, note, "shipped", None)]


def rename_skills(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Moves the active profiles off the locked skills a release renamed (skills.renamed), then drops the old skills.

    A profile that names an old skill names the new one in its place, or loses the old name when it has the new one
    already. Once no profile names an old skill, the skills document drops it: its files are gone from config/skills.
    Each change is a new version, origin `shipped`, checked like any save. A change the check refuses is left
    unsaved, with an error that says what to fix. Returns the versions saved: none once nothing names an old skill.
    """
    from meta_harness.config import skills

    moves = skills.renamed()
    if not moves:
        return []
    absent = sorted(set(moves.values()) - set(active(conn, "skills")["document"].get("skills") or {}))
    if absent:
        log.error(
            "the profiles stay on the old names of %s: the stored skills lack the new ones. Setting the locked skills "
            "to the shipped files was refused: fix the error logged for that on the Skills page, then restart the "
            "planner",
            ", ".join(absent),
            extra={"problem": "setup", "fix_at": "config:skills"},
        )
        return []
    saved = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("config:profiles",))
        document = json.loads(json.dumps(active(conn, "profiles")["document"]))
        notes = []
        for name, profile in (document.get("profiles") or {}).items():
            named = profile.get("skills")
            if not isinstance(named, list) or not any(skill in moves for skill in named):
                continue
            kept: list[str] = []
            for skill in named:
                new = moves[skill] if skill in moves else str(skill)
                if new not in kept:
                    kept.append(new)
            profile["skills"] = kept
            notes.append(f"{name}: {', '.join(f'{old} to {moves[old]}' for old in named if old in moves)}")
        if notes:
            try:
                check(conn, "profiles", document)
            except ConfigError as err:
                log.error(
                    "the profiles still name a renamed skill (%s): the renamed profiles would be refused (%s). Fix "
                    "what the error names in the profiles on the Configuration page, then restart the planner",
                    "; ".join(notes),
                    err,
                    extra={"problem": "setup", "fix_at": "config:profiles"},
                )
                return []
            saved.append(
                _insert(conn, "profiles", document, SHIPPED_BY, f"renamed skills: {'; '.join(notes)}", "shipped", None)
            )
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("config:skills",))
        held = active(conn, "skills")["document"].get("skills") or {}
        gone = sorted(old for old in moves if old in held)
        if gone:
            document = {"skills": {name: skill for name, skill in held.items() if name not in gone}}
            try:
                check(conn, "skills", document)
            except ConfigError as err:
                log.error(
                    "the renamed skills %s stay in the skills document: dropping them would be refused (%s). "
                    "Take them off every profile on the Configuration page, then restart the planner",
                    ", ".join(gone),
                    err,
                    extra={"problem": "setup", "fix_at": "config:profiles"},
                )
                return saved
            note = f"dropped renamed skills: {', '.join(f'{old} (now {moves[old]})' for old in gone)}"
            saved.append(_insert(conn, "skills", document, SHIPPED_BY, note, "shipped", None))
    return saved


def replace_engines(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Moves the active tiers' candidates off engines that cannot run a harness (REPLACED_ENGINES).

    Every run on such a candidate fails on its first model call, so no operator meant to keep one. The
    change is a new version, origin `shipped`, checked like any save, and nothing else in the document
    moves. Returns the versions saved: none when the tiers name no replaced engine.
    """
    from meta_harness.run_service.routing import replace_engine

    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("config:tiers",))
        current = active(conn, "tiers")
        document = json.loads(json.dumps(current["document"]))
        moved = []
        for tier in document.get("tiers", []):
            models = tier.get("models", [])
            tier["models"] = [replace_engine(str(m)) for m in models]
            moved += [f"{old} to {new}" for old, new in zip(models, tier["models"]) if old != new]
        if not moved:
            return []
        check(conn, "tiers", document)
        note = f"moved off an engine a harness cannot use: {'; '.join(moved)}"
        return [_insert(conn, "tiers", document, SHIPPED_BY, note, "shipped", None)]


def _seed(conn: psycopg.Connection, kind: str) -> dict[str, Any]:
    document = KINDS[kind].seed()
    with conn.transaction():
        # Another reader may have seeded it a moment ago.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{kind}",))
        existing = _active_row(conn, kind)
        if existing:
            return _row(conn, existing)
        return _insert(conn, kind, document, "seed", KINDS[kind].seeded_from, "seed", None)


def _insert(
    conn: psycopg.Connection,
    kind: str,
    document: dict[str, Any],
    who: str,
    note: str | None,
    origin: str,
    rolled_back_from: int | None,
) -> dict[str, Any]:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{kind}",))
    [(latest,)] = conn.execute(
        "SELECT coalesce(max(version), 0) FROM config.config_version WHERE kind = %s", (kind,)
    ).fetchall()
    version = latest + 1
    [row] = conn.execute(
        "INSERT INTO config.config_version AS v (kind, version, document, edited_by, note, origin, rolled_back_from) "
        f"VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {COLUMNS}",
        (kind, version, Jsonb(document), who, note, origin, rolled_back_from),
    ).fetchall()
    conn.execute(
        "INSERT INTO config.active (kind, version) VALUES (%s, %s) "
        "ON CONFLICT (kind) DO UPDATE SET version = EXCLUDED.version, changed_at = now()",
        (kind, version),
    )
    return _row(conn, row)


def announce(events: Any, saved: dict[str, Any], who: str) -> None:
    """Sends the `config_changed` event of a version just made active. A pass it wakes in another service reads the goals
    from this one at once, so the budget policy they are shown by is read anew first."""
    budget_policy(fresh=True)
    events.emit(
        "config_changed",
        {name: saved[name] for name in ("kind", "version", "origin", "note", "rolled_back_from")},
        actor=who,
    )


def _known(kind: str) -> None:
    if kind not in KINDS:
        raise KeyError(kind)


# A process that reads configuration keeps the document of the active version, and rereads only
# when the active version moves.
_cache: dict[str, tuple[int, dict[str, Any]]] = {}


def active_document(kind: str) -> tuple[int, dict[str, Any]]:
    """The active version number and document of a kind, from this process's cache when it is current."""
    with db.session(autocommit=True) as conn:
        version = active_version(conn, kind)
        cached = _cache.get(kind)
        if cached and version is not None and cached[0] == version:
            return cached
        row = _active_row(conn, kind)
        current = _row(conn, row) if row else _seed(conn, kind)
        # An inherited model can change with Planning while this version stays the same.
        if row and kind == "ai_models" and ai_models.inherits_embedding(row[2]):
            return current["version"], current["document"]
    _cache[kind] = (current["version"], current["document"])
    return _cache[kind]


# The kinds whose models a service reads from the models document (ai_models.overlay).
MODELS_FROM = ("tiers", "planning", "task_policy")


def current_document(kind: str) -> dict[str, Any]:
    """The document a service uses for a kind: the active version when this deployment reads configuration
    from the database, otherwise the deployment's file."""
    if from_database():
        document = active_document(kind)[1]
        if kind in MODELS_FROM:
            return ai_models.overlay(kind, document, active_document("ai_models")[1])
        return document
    _known(kind)
    return KINDS[kind].seed()


def snapshot(conn: psycopg.Connection, kind: str, *, lock: bool) -> dict[str, Any]:
    """Read a saved document in the caller's snapshot without seeding a version on a preview."""
    _known(kind)
    if not from_database():
        return KINDS[kind].seed()
    row = conn.execute(
        "SELECT v.document FROM config.active a JOIN config.config_version v USING (kind, version) "
        "WHERE a.kind = %s" + (" FOR SHARE OF a" if lock else ""),
        (kind,),
    ).fetchone()
    if row is None and lock:
        raise ConfigError([f"Check {kind} in Configuration before switching."])
    return row[0] if row else KINDS[kind].seed()


def settled_document(kind: str) -> dict[str, Any]:
    """A kind's document as a service would read it, for another kind's first version: the committed active
    version where services read the database, else (or while it has none) the deployment's file. It seeds
    nothing and takes no lock, so a seed may call it from inside a save without waiting on that save's own
    uncommitted seeds."""
    _known(kind)
    if from_database():
        with db.session(autocommit=True) as conn:
            return snapshot(conn, kind, lock=False)
    return KINDS[kind].seed()


def task_spend_ceiling() -> Decimal:
    """The most one task may spend: the task policy's max_task_usd, else TASK_SPEND_CEILING_USD. No task runs
    without this ceiling, whatever its own limit or the budget policy says. A policy that cannot be read, or
    names no usable amount, answers the default: the ceiling never opens because a read failed."""
    from meta_harness.run_service.shared import TASK_SPEND_CEILING_USD

    default = Decimal(TASK_SPEND_CEILING_USD)
    try:
        ceiling = Decimal(str(current_document("task_policy").get("max_task_usd") or default))
    except Exception:  # noqa: BLE001 - an unreadable policy must not unbound anything
        return default
    return ceiling if ceiling.is_finite() and ceiling > 0 else default


def goal_spend_ceiling() -> Decimal:
    """The most one goal may spend: the task policy's max_goal_usd, else GOAL_SPEND_CEILING_USD. Every goal's
    budget stops at or below it. A goal with no budget of its own has no total cap (budget.capped), and each of
    its tasks still stops at its own limit. A policy that cannot be read, or names no usable amount, answers the
    default: the ceiling never opens because a read failed."""
    from meta_harness.config.kinds import GOAL_SPEND_CEILING_USD

    try:
        ceiling = Decimal(str(current_document("task_policy").get("max_goal_usd") or GOAL_SPEND_CEILING_USD))
    except Exception:  # noqa: BLE001 - an unreadable policy must not unbound anything
        return GOAL_SPEND_CEILING_USD
    return ceiling if ceiling.is_finite() and ceiling > 0 else GOAL_SPEND_CEILING_USD


# How long budget_policy answers from its last read: the planner asks once for every goal it serves.
BUDGET_POLICY_SECONDS = 5.0
_budget_policy: tuple[float, str] | None = None


def budget_policy(fresh: bool = False) -> str:
    """The task policy's budget_policy: `block`, the default, or `track`, under which no budget or spend limit
    stops work and spend is only recorded. A policy that cannot be read answers block: the safe one. A save
    reaches every service within BUDGET_POLICY_SECONDS."""
    global _budget_policy
    now = time.monotonic()
    if not fresh and _budget_policy is not None and now - _budget_policy[0] < BUDGET_POLICY_SECONDS:
        return _budget_policy[1]
    try:
        policy = current_document("task_policy").get("budget_policy") or "block"
    except Exception:  # noqa: BLE001 - an unreadable policy must not unbound anything
        policy = "block"
    _budget_policy = (now, policy if policy == "track" else "block")
    return _budget_policy[1]


def max_usd_for_size(size: str | None) -> str | None:
    """The spend limit Task spend limit by size, on the Advanced settings, gives a task of this issue size, as a
    dollar string; None when the issue was not sized, or no usable limit is set for its size (one above the task
    ceiling is not, and neither is one the settings cannot read). The task then takes the limit with no size when
    its run starts (run_service/task_activities.py)."""
    if not size:
        return None
    from meta_harness.config import advanced

    limit = advanced.value("max_usd_by_size").get(size)
    ceiling = task_spend_ceiling()
    # A limit above the ceiling would get the task refused, so it gives none.
    if limit is None or limit > ceiling:
        return None
    # The user the work is for may have set their own limit for a task of this size, held to the ceiling.
    from meta_harness import overrides

    return str(overrides.size_limit(size, limit, ceiling))


def _checked_policy() -> dict[str, Any]:
    """The active task policy, once it passes every check but whether it fits the VM and the ones only a new save
    makes (check_task_policy's stored).

    Raises:
        ConfigError: The task policy is one the save check would refuse for another reason.
    """
    policy = current_document("task_policy")
    reasons = check_task_policy(policy, None, fits_vm=False, stored=True)
    if reasons:
        raise ConfigError([f"task_policy: {r}" for r in reasons])
    return policy


def max_parallel(*, report: bool = False) -> int:
    """The most sandboxes at once: the task policy's max_parallel, or what the servers hold now when that is less, as
    after the main server shrank or while an added one does not answer. So less room never stops the scheduler. With
    auto-scaling on it is what the servers hold, whatever the policy says, so the room Muxxy added is used.

    report True, for the scheduler: a policy over what every server holds is logged and listed in what needs the
    operator until it fits (fallback.note). A server that does not answer counts for that until it is removed: its
    trouble is told by its own name (scheduler/servers.py). Other readers, such as the planner's `/v1/limits`, leave
    report False.

    Raises:
        ConfigError: The task policy is one the save check would refuse for another reason, or MH_MAX_SANDBOXES
            is not a positive whole number.
    """
    asked = int(_checked_policy()["max_parallel"])
    ceiling = sandbox_ceiling()
    if ceiling is None:
        if report:
            _fits_the_vm()
        return asked
    from meta_harness.scheduler import servers

    added = servers.added_room()
    room, most = ceiling + added.now, ceiling + added.every
    follows = _follows_the_vm()
    if report and (follows or asked <= most):
        _fits_the_vm()
    elif report and asked != _recorded_room():
        _more_than_the_vm(asked, most, alone=not added.servers)
    return room if follows else min(asked, room)


def _recorded_room() -> int | None:
    """How many task sandboxes the servers held as last recorded. For the moments between a server's removal and its
    record, a policy that allowed them all still says this number, and follow_the_servers is about to change it."""
    from meta_harness.costs import machine

    with db.session(autocommit=True) as conn:
        last = machine.last(conn)
    return last.slots if last else None


def follow_the_servers(conn: psycopg.Connection, before: int | None, now: int | None) -> dict[str, Any] | None:
    """After servers were added or removed: a task policy that allowed as many task sandboxes at once as they held goes
    on allowing them all. before, now: how many they held and hold. Returns the version saved, None when the policy
    says another number, which a person chose."""
    if not from_database() or before is None or now is None or before == now:
        return None
    kind = "task_policy"
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{kind}",))
        document = active(conn, kind)["document"]
        if document.get("max_parallel") != before:
            return None
        note = f"the servers can now run {display.number(now)} task sandboxes at once, and the policy allowed them all"
        return _insert(conn, kind, {**document, "max_parallel": now}, SHIPPED_BY, note, "edit", None)


def _follows_the_vm() -> bool:
    """Whether auto-scaling is on (the Auto-scaling switch), so the limit follows the servers' room."""
    from meta_harness.config import advanced

    return bool(advanced.value("autoscale"))


MORE_THAN_THE_VM = "task_policy.max_parallel"


def _more_than_the_vm(asked: int, room: int, alone: bool) -> None:
    """Records that the task policy asks for more sandboxes at once than the servers have room for, as after the main
    server shrank: the scheduler runs on the room, and logs the error and lists it in what needs the operator once for
    each pair of numbers (fallback.note). alone: whether the main server is the only one. Its line keeps the words System
    health knows it by."""
    from meta_harness import fallback

    fix = f"Set Task sandboxes at once in the task policy (Configuration) to {room} or fewer"
    entry = {"setting": MORE_THAN_THE_VM, "value": str(asked), "default": str(room), "fix": fix}
    if not fallback.note(MORE_THAN_THE_VM, entry):
        return
    # A setting the servers outgrew is the sysadmin's to fix, not a defect (docs/technical-design.md).
    if not alone:
        log.error(
            "the task policy asks for %d task sandboxes at once, more than the %d the servers can run. %s",
            asked,
            room,
            fix,
            extra={"problem": "setup", "fix_at": "config:task_policy"},
        )
        return
    log.error(
        "the task policy asks for %d tasks at once, more than the %d this VM has room for beside System health's: "
        "running %d. %s",
        asked,
        room,
        room,
        fix,
        extra={"problem": "setup", "fix_at": "config:task_policy"},
    )


def _fits_the_vm() -> None:
    """Drops the record _more_than_the_vm made once the task policy fits the servers again, so what needs the operator
    stops listing it without a restart."""
    from meta_harness import fallback

    fallback.clear(MORE_THAN_THE_VM)
