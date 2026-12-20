"""The Advanced settings: the `advanced` configuration kind, one field for each setting a sysadmin tunes.

Each setting is declared once, in SETTINGS: its key in the Advanced document, its type, the range a save takes and
where its default comes from (a constant, an environment setting, a file under config/, or another kind's value).
The kind's check, the readers and the defaults `GET /v1/config` serves all read SETTINGS, so a setting is added in
one place. The console's Advanced tab lists the same keys (console/src/features/config/advanced.ts), and
tests/config/test_advanced.py fails when the two differ.

The document is flat: one key for each setting, and an object for a setting with one value for each issue size.

A reader asks `value(key)` each time it uses a setting: the active Advanced document's value, else the default. A
stored value the check refuses reads as the default. It is logged once and listed in what needs the operator until a
sysadmin saves a value the check takes (fallback.py). It never stops a service, since a stop would lock the sysadmin
out of the page that fixes it. `check_settings` reads every setting this way when a service starts.

The kind's first version is its seed: each value that moved here from another kind, copied when this kind's check
takes it (`seed`). The old keys stay in the other kinds' documents until a later change removes them, and no code
reads them there.
"""

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from meta_harness import fallback
from meta_harness.config.kinds import ISSUE_SIZES, MAX_TASK_USD, task_ceiling

log = logging.getLogger("meta_harness.settings")

KIND = "advanced"
# Where a sysadmin fixes a setting (problems.FIX_AT). A place that names the setting, `config:advanced.<key>`, is how
# System health knows the problem is over once the setting leaves the fallback list (health/checks.py).
PLACE = f"config:{KIND}"

# The types a setting may have. Each number type takes a range: `least`, with `above` when the value must be above
# it, and `most`.
AMOUNT = "amount"  # dollars and cents, stored as text to the cent, such as "10.00"
WHOLE_DOLLARS = "whole_dollars"
WHOLE_NUMBER = "whole_number"
DAYS = "days"  # a number of days, which may have a fraction
PERCENT = "percent"
SECONDS = "seconds"  # a whole number of seconds
SWITCH = "switch"  # true or false
TEXT = "text"
LABEL = "label"  # an issue label on one line, or "" for none
SIZES = "sizes"  # an object with one value for each issue size, each of the setting's `each` type
READERS = "readers"  # an object of readers by id, each with a label and the text that says who reads it
TYPES = (AMOUNT, WHOLE_DOLLARS, WHOLE_NUMBER, DAYS, PERCENT, SECONDS, SWITCH, TEXT, LABEL, SIZES, READERS)
NUMBERS = (AMOUNT, WHOLE_DOLLARS, WHOLE_NUMBER, DAYS, PERCENT, SECONDS)
WHOLE = (WHOLE_DOLLARS, WHOLE_NUMBER, SECONDS)

# The sections of the Advanced tab, in order.
SECTIONS = ("spending", "planning", "runs", "pull_requests", "timing")

# Where a setting's default comes from.
SOURCES = ("constant", "environment", "file", "kind")

# The longest a label may be, as a tracker takes one.
LABEL_CHARS = 255


def _nothing(others: dict[str, dict[str, Any]]) -> Decimal | None:
    return None


@dataclass(frozen=True)
class Setting:
    """One Advanced setting: what the check takes, what a reader gets when the document leaves it out, and what the
    console names it."""

    key: str
    section: str
    type: str
    # The field's name on the Advanced tab, which a message that names the setting uses.
    label: str
    # The default, asked on each use, so an environment setting or a file is read as it is now.
    default: Callable[[], Any]
    # Where the default comes from: one of SOURCES.
    source: str
    # The lowest value a save takes; above: the value must be above it, not at least it.
    least: Decimal | None = None
    above: bool = False
    # The highest value a save takes, given the other kinds' documents: None for no highest.
    most: Callable[[dict[str, dict[str, Any]]], Decimal | None] = _nothing
    # What the highest value is, said after it in a reason, with what to do.
    most_is: str = ""
    # The kinds `most` reads, which `value` reads beside the Advanced document.
    reads: tuple[str, ...] = ()
    # For SIZES: the type of each size's value.
    each: str = ""
    # For SIZES: the setting whose value a size left out takes, as the Advanced tab shows it.
    falls_to: str = ""
    # For SIZES: what a reader gets when every size is left out, as a person reads it.
    said_default: str = ""
    # More reasons the type and range do not give, for a value of the right type.
    rule: Callable[[Any], list[str]] = field(default=lambda given: [])


def _no_size_default() -> Decimal:
    from meta_harness.run_service.shared import DEFAULT_SPEND_LIMIT_USD

    return Decimal(DEFAULT_SPEND_LIMIT_USD)


def _task_ceiling(others: dict[str, dict[str, Any]]) -> Decimal:
    """The most one task may spend, from the task policy in others: its own when usable, else the default."""
    return task_ceiling(others.get("task_policy") or {})


def _most_any_limit(others: dict[str, dict[str, Any]]) -> Decimal:
    return MAX_TASK_USD


SETTINGS: dict[str, Setting] = {
    setting.key: setting
    for setting in (
        Setting(
            key="max_usd_by_size",
            section="spending",
            type=SIZES,
            each=AMOUNT,
            label="Task spend limit by size",
            default=dict,
            source="kind",
            least=Decimal(0),
            above=True,
            most=_task_ceiling,
            most_is=(
                "the most one task may spend. Lower it, or raise Most one task may spend on Configuration, "
                "Task policy first"
            ),
            reads=("task_policy",),
            falls_to="default_task_usd",
            said_default="the task spend limit with no size for each size it cannot use",
        ),
        Setting(
            key="default_task_usd",
            section="spending",
            type=AMOUNT,
            label="Task spend limit with no size",
            default=_no_size_default,
            source="constant",
            least=Decimal(0),
            above=True,
            most=_most_any_limit,
            most_is="the most any spend limit takes. Lower it",
        ),
    )
}

# The other kinds a setting's range reads.
READS = tuple(sorted({kind for setting in SETTINGS.values() for kind in setting.reads}))
# The settings that moved here from another kind: the kind and its key there, which the seed copies from.
MOVED: dict[str, tuple[str, str]] = {"max_usd_by_size": ("task_policy", "max_usd_by_size")}


def _dollars(amount: Decimal) -> str:
    """An amount as a reason writes it: "$1,000.00"."""
    return f"${amount:,.2f}"


def _shown(kind: str, number: Decimal) -> str:
    """A number of a type as a reason writes it."""
    if kind == AMOUNT:
        return _dollars(number)
    if kind == WHOLE_DOLLARS:
        return f"${number:,.0f}"
    if kind == PERCENT:
        return f"{number}%"
    return str(number)


def _number(kind: str, given: Any) -> Decimal | None:
    """A value as a number of a type: None when it is not one. An amount may be text, as the console stages it."""
    if isinstance(given, bool):
        return None
    if kind in WHOLE:
        return Decimal(given) if isinstance(given, int) else None
    if kind in (DAYS, PERCENT) and not isinstance(given, int | float):
        return None
    if kind == AMOUNT and not isinstance(given, int | float | str):
        return None
    try:
        number = Decimal(str(given))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


# How each number type reads in a reason, before its range.
_NUMBER_WORDS = {
    AMOUNT: "an amount",
    WHOLE_DOLLARS: "a whole number of dollars",
    WHOLE_NUMBER: "a whole number",
    DAYS: "a number of days",
    PERCENT: "a percent",
    SECONDS: "a whole number of seconds",
}
# How each other type reads in a reason.
_OTHER_WORDS = {
    SWITCH: "true or false",
    TEXT: "text",
    LABEL: "a label on one line, or empty for none",
    READERS: "an object of readers, each with a label and the text that says who reads it",
}


def _rule_words(setting: Setting, kind: str, most: Decimal | None) -> str:
    """What a value of a type and the setting's range must be, in words."""
    if kind not in NUMBERS:
        return _OTHER_WORDS[kind]
    words = _NUMBER_WORDS[kind]
    least = setting.least
    if least is not None and most is not None:
        reach = f"above {_shown(kind, least)} and at most" if setting.above else f"from {_shown(kind, least)} to"
        words = f"{words} {reach} {_shown(kind, most)}"
    elif least is not None:
        words = f"{words} above {_shown(kind, least)}" if setting.above else f"{words}, {_shown(kind, least)} or more"
    elif most is not None:
        words = f"{words} of at most {_shown(kind, most)}"
    return f'{words}, such as "10.00"' if kind == AMOUNT else words


def _one(setting: Setting, kind: str, name: str, given: Any, most: Decimal | None) -> list[str]:
    """Problems with one value of a type, named name in each reason."""
    if kind in NUMBERS:
        number = _number(kind, given)
        least = setting.least
        low = number is not None and least is not None and (number <= least if setting.above else number < least)
        if number is None or low:
            return [f"{name} must be {_rule_words(setting, kind, most)}"]
        if most is not None and number > most:
            then = f", {setting.most_is}" if setting.most_is else ". Lower it"
            return [f"{name} is {_shown(kind, number)}, above {_shown(kind, most)}{then}"]
        return setting.rule(given)
    if kind == SWITCH and not isinstance(given, bool):
        return [f"{name} must be {_rule_words(setting, kind, most)}"]
    if kind == TEXT and not isinstance(given, str):
        return [f"{name} must be {_rule_words(setting, kind, most)}"]
    if kind == LABEL and (
        not isinstance(given, str) or "\n" in given or given != given.strip() or len(given) > LABEL_CHARS
    ):
        return [f"{name} must be {_rule_words(setting, kind, most)}"]
    if kind == READERS and not _readers(given):
        return [f"{name} must be {_rule_words(setting, kind, most)}"]
    return setting.rule(given)


def _readers(given: Any) -> bool:
    """Whether a value is a reader list: an object of readers by id, each a label and who reads it, both text."""
    return isinstance(given, dict) and all(
        isinstance(reader, dict)
        and all(isinstance(reader.get(part), str) and reader[part].strip() for part in ("label", "reader"))
        for reader in given.values()
    )


def problems(setting: Setting, given: Any, others: dict[str, dict[str, Any]]) -> list[str]:
    """Problems with a setting's value, given the other kinds' documents. Each reason starts with what it is about:
    the setting's key, or `<key>.<size>` for one size, so the console shows it beside that field."""
    most = setting.most(others)
    if setting.type != SIZES:
        return _one(setting, setting.type, setting.key, given, most)
    if not isinstance(given, dict):
        return [
            f"{setting.key} must be an object from issue size ({', '.join(ISSUE_SIZES)}) to "
            f"{_NUMBER_WORDS.get(setting.each, _OTHER_WORDS.get(setting.each, setting.each))}"
        ]
    reasons = []
    for size, each in given.items():
        if size not in ISSUE_SIZES:
            reasons.append(
                f"{setting.key}: {size} is not an issue size. Use {', '.join(ISSUE_SIZES[:-1])} or {ISSUE_SIZES[-1]}"
            )
        else:
            reasons += _one(setting, setting.each, f"{setting.key}.{size}", each, most)
    return reasons


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """The save's check: every reason the document is refused. others: the other kinds' active documents, which a
    range may read, such as the task policy's most one task may spend."""
    if not isinstance(document, dict):
        return ["the Advanced settings must be an object of settings, by key"]
    others = others or {}
    reasons = [f"{key} is not an Advanced setting. Remove it" for key in document if key not in SETTINGS]
    for setting in SETTINGS.values():
        if setting.key in document:
            reasons += problems(setting, document[setting.key], others)
    return reasons


def _normal(kind: str, given: Any) -> Any:
    """A value the check takes, as a reader uses it: a number type as a Decimal, or an int for a whole one."""
    if kind in NUMBERS:
        number = _number(kind, given)
        return int(number) if kind in WHOLE and number is not None else number
    return given


def resolved(setting: Setting, document: Any, others: dict[str, dict[str, Any]]) -> tuple[Any, list[str]]:
    """A setting's value in a document as a reader uses it, and the reasons a value it holds was left out. A value
    the check refuses reads as the default. For a size setting, each size the check refuses is left out, so it
    reads as that size's default, and the others are kept."""
    default = setting.default()
    if not isinstance(document, dict) or setting.key not in document:
        return default, []
    given = document[setting.key]
    reasons = problems(setting, given, others)
    if setting.type != SIZES:
        return (default, reasons) if reasons else (_normal(setting.type, given), [])
    if not isinstance(given, dict):
        return default, reasons
    most = setting.most(others)
    kept = {
        size: _normal(setting.each, each)
        for size, each in given.items()
        if size in ISSUE_SIZES and not _one(setting, setting.each, f"{setting.key}.{size}", each, most)
    }
    return {**default, **kept}, reasons


def _said_default(setting: Setting, default: Any) -> str:
    """A setting's default as what needs the operator says it."""
    if setting.type == SIZES and not default:
        return setting.said_default or "none"
    if setting.type == AMOUNT and isinstance(default, Decimal):
        return _dollars(default)
    return json.dumps(default, default=str)


def fix(setting: Setting) -> str:
    """What a sysadmin does about a stored value Muxxy cannot use."""
    return f"Save a value for {setting.label} on Configuration, Advanced. It applies at once, with no restart"


def _fell_back(setting: Setting, given: Any, default: Any, reasons: list[str]) -> None:
    """Records a stored value the reader left out, logged and listed in what needs the operator the first time this
    process meets it (fallback.note)."""
    name = f"{KIND}.{setting.key}"
    raw = json.dumps(given, default=str)[:200]
    shown = _said_default(setting, default)
    entry = {"setting": name, "value": raw, "default": shown, "fix": fix(setting)}
    if not fallback.note(name, entry):
        return
    # A setting set wrong is the sysadmin's to fix, not a defect (docs/technical-design.md).
    log.error(
        "the Advanced setting %s is %s, which Muxxy cannot use (%s): using %s. %s",
        setting.key,
        raw,
        "; ".join(reasons),
        shown,
        fix(setting),
        extra={"problem": "setup", "fix_at": f"{PLACE}.{setting.key}"},
    )


def value(key: str) -> Any:
    """A setting as a reader uses it now: the active Advanced document's value, else its default. A value the check
    refuses reads as the default, and is logged and listed in what needs the operator until a sysadmin saves one it
    takes. A document that cannot be read answers the default, the lower side of every cap. Never raises."""
    from meta_harness.config import store

    setting = SETTINGS[key]
    try:
        document = store.current_document(KIND)
        others = {kind: store.current_document(kind) for kind in setting.reads}
    except Exception:  # noqa: BLE001 - an unreadable document answers the default, as a setting left out does
        return setting.default()
    found, reasons = resolved(setting, document, others)
    if reasons:
        _fell_back(setting, document[key], setting.default(), reasons)
    else:
        fallback.clear(f"{KIND}.{key}")
    return found


def no_size_limit() -> Decimal:
    """The spend limit of a task whose issue gave none and whose size gives none: Task spend limit with no size,
    held to the most one task may spend, as a task's own limit is. A save never refuses it for being above that."""
    from meta_harness.config import store

    return min(value("default_task_usd"), store.task_spend_ceiling())


def check_settings(keys: tuple[str, ...] | None = None) -> None:
    """Reads the Advanced settings a service uses once, as it starts, so a stored value the check refuses is logged
    and listed in what needs the operator from the start. keys: the settings it reads, every one when None. A
    service checks only what it reads again, or a setting it lists would stay listed after a sysadmin fixes it.
    Never raises: the service starts on the defaults."""
    for key in SETTINGS if keys is None else keys:
        value(key)


def saved(kind: str) -> None:
    """Reads every Advanced setting again after a save or rollback of a kind they read, so a fixed value leaves what
    needs the operator at the save, not at its next use. The planner's configuration API calls it."""
    if kind == KIND or kind in READS:
        check_settings()


def _wire(kind: str, number: Any) -> Any:
    """A value as `GET /v1/config` serves it: a number type as text, an amount to the cent."""
    if isinstance(number, Decimal):
        return f"{number:.2f}" if kind == AMOUNT else str(number)
    return number


def served(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each setting's default and range, by key, for the Advanced tab to show rather than copy: its type, its
    default, and least, above and most where its type has them. A size setting serves the default of each size,
    and the setting a size left out takes (falls_to). document: the active Advanced document, which a size's
    default reads; others: the other kinds' active documents, which a range reads."""
    found: dict[str, dict[str, Any]] = {}
    for setting in SETTINGS.values():
        kind = setting.each if setting.type == SIZES else setting.type
        most = setting.most(others)
        default = setting.default()
        if setting.type == SIZES and setting.falls_to:
            taken, _ = resolved(SETTINGS[setting.falls_to], document, others)
            each = min(taken, most) if most is not None and isinstance(taken, Decimal) else taken
            default = {size: each for size in ISSUE_SIZES}
        entry: dict[str, Any] = {"type": setting.type, "section": setting.section}
        if setting.type == SIZES:
            entry |= {
                "each": setting.each,
                "sizes": list(ISSUE_SIZES),
                "default": {size: _wire(kind, v) for size, v in default.items()},
            }
            if setting.falls_to:
                entry["falls_to"] = setting.falls_to
        else:
            entry["default"] = _wire(kind, default)
        if setting.least is not None:
            entry |= {"least": _wire(kind, setting.least), "above": setting.above}
        if most is not None:
            entry["most"] = _wire(kind, most)
        found[setting.key] = entry
    return found


def seed() -> dict[str, Any]:
    """The kind's first version: each value that moved here (MOVED), copied from the kind it was in when this kind's
    check takes it, or for a size setting each size it takes. What it refuses is logged and left out, so the
    setting uses its default there. Read with
    store.settled_document, which takes no lock: the seed may run inside the save that seeds those kinds on a fresh
    database. Where services read files, it is built from the files on each read."""
    from meta_harness.config import store

    wanted = {kind for kind, _ in MOVED.values()} | set(READS)
    others = {kind: store.settled_document(kind) for kind in sorted(wanted)}
    document: dict[str, Any] = {}
    for key, (kind, old) in MOVED.items():
        source = others.get(kind) or {}
        if old not in source:
            continue
        setting, given = SETTINGS[key], source[old]
        reasons = problems(setting, given, others)
        if reasons and setting.type == SIZES and isinstance(given, dict):
            # Each size the check takes is copied, as a reader keeps the good sizes of a stored value.
            most = setting.most(others)
            kept = {
                size: each
                for size, each in given.items()
                if size in ISSUE_SIZES and not _one(setting, setting.each, f"{key}.{size}", each, most)
            }
            _left_out(key, kind, old, {size: each for size, each in given.items() if size not in kept}, reasons)
            if kept:
                document[key] = kept
            continue
        if reasons:
            _left_out(key, kind, old, given, reasons)
            continue
        document[key] = given
    return document


# The values the seed left out, by key and value, so a file read on every use logs each once a process.
_LEFT_OUT: set[tuple[str, str]] = set()


def _left_out(key: str, kind: str, old: str, given: Any, reasons: list[str]) -> None:
    raw = json.dumps(given, default=str)[:200]
    if (key, raw) in _LEFT_OUT:
        return
    _LEFT_OUT.add((key, raw))
    log.warning(
        "the Advanced settings left out %s's %s, %s, which their check refuses (%s): %s uses its default there. %s",
        kind,
        old,
        raw,
        "; ".join(reasons),
        SETTINGS[key].label,
        fix(SETTINGS[key]),
        extra={"problem": "setup", "fix_at": PLACE},
    )
