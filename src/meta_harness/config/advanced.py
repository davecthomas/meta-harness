"""The Advanced settings: the `advanced` configuration kind, one field for each setting a sysadmin tunes.

Each setting is declared once, in SETTINGS: its key in the Advanced document, its type, the range a save takes and
where its default comes from (a constant, an environment setting, a file under config/, or another kind's value).
The kind's check, the readers and the defaults `GET /v1/config` serves all read SETTINGS, so a setting is added in
one place. The console's Advanced tab lists the same keys (console/src/features/config/advanced.ts), and
tests/config/test_advanced.py fails when the two differ.

The document is flat: one key for each setting, and an object for a setting with one value for each issue size.

A reader asks `value(key)` each time it uses a setting: the active Advanced document's value, else the default. A
default read from an environment setting or a file outside the setting's range is held to the nearest end of it, and
said the same way as a stored value the check refuses. A stored value the check refuses reads as the default. It is logged once and listed in what needs the operator until a
sysadmin saves a value the check takes (fallback.py). It never stops a service, since a stop would lock the sysadmin
out of the page that fixes it. `check_settings` reads every setting this way when a service starts.

The kind's first version is its seed: each value that moved here from another kind, copied when this kind's check
takes it (`seed`). The old keys stay in the other kinds' documents until a later change removes them, and no code
reads them there.
"""

import json
import logging
import math
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Callable

from meta_harness import display, environment, fallback
from meta_harness.config.kinds import (
    ConfigError,
    DEFAULT_MAX_TURNS,
    DEFAULT_RUN_DAYS,
    ISSUE_SIZES,
    MAX_TASK_USD,
    task_ceiling,
)

if TYPE_CHECKING:
    from meta_harness.costs import sizing
    import psycopg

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
PERCENT = "percent"  # a whole percent
SECONDS = "seconds"  # a whole number of seconds
SWITCH = "switch"  # true or false
TEXT = "text"
LABEL = "label"  # an issue label on one line, or "" for none
SIZES = "sizes"  # an object with one value for each issue size, each of the setting's `each` type
READERS = "readers"  # an object of readers by id, each with a label and the text that says who reads it
CHOICE = "choice"  # one value from the list the setting's `choices` gives, which the Advanced tab offers
TYPES = (AMOUNT, WHOLE_DOLLARS, WHOLE_NUMBER, DAYS, PERCENT, SECONDS, SWITCH, TEXT, LABEL, SIZES, READERS, CHOICE)
NUMBERS = (AMOUNT, WHOLE_DOLLARS, WHOLE_NUMBER, DAYS, PERCENT, SECONDS)
WHOLE = (WHOLE_DOLLARS, WHOLE_NUMBER, PERCENT, SECONDS)

# The sections of the Advanced tab, in order.
SECTIONS = ("spending", "planning", "runs", "pull_requests", "timing", "display")

# Where a setting's default comes from.
SOURCES = ("constant", "environment", "file", "kind")

# The longest a label may be, as a tracker takes one.
LABEL_CHARS = 255


def _nothing(others: dict[str, dict[str, Any]]) -> Decimal | None:
    return None


def _no_choices(others: dict[str, dict[str, Any]]) -> list[str]:
    return []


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
    # The kinds `most` and `choices` read, which `value` reads beside the Advanced document.
    reads: tuple[str, ...] = ()
    # For SIZES: the type of each size's value.
    each: str = ""
    # For SIZES: the setting whose value a size left out takes, as the Advanced tab shows it.
    falls_to: str = ""
    # For SIZES: what a reader gets when every size is left out, as a person reads it.
    said_default: str = ""
    # More reasons the type and range do not give, for a value of the right type.
    rule: Callable[[Any], list[str]] = field(default=lambda given: [])
    # For a number: 0 is taken too, below `least`, and turns the setting off.
    or_zero: bool = False
    # Where a default from the environment or a file is read, as a sysadmin finds it: the variable, or the key and
    # its file. A default there outside the range is held to the nearest end of it (`default_of`).
    read_from: str = ""
    # For a whole number the Advanced tab shows as a switch: the value it stores when turned on. Off stores 0.
    switch_on: int | None = None
    # For CHOICE: every value a save takes, given the other kinds' documents, which `GET /v1/config` serves for the
    # field to offer.
    choices: Callable[[dict[str, dict[str, Any]]], list[str]] = _no_choices
    # For CHOICE: a saved value that has left the list since is read as it was saved, and the reader says so. Without
    # it, such a value reads as the default.
    kept: bool = False


def _no_size_default() -> Decimal:
    from meta_harness.run_service.shared import DEFAULT_SPEND_LIMIT_USD

    return Decimal(DEFAULT_SPEND_LIMIT_USD)


def _task_ceiling(others: dict[str, dict[str, Any]]) -> Decimal:
    """The most one task may spend, from the task policy in others: its own when usable, else the default."""
    return task_ceiling(others.get("task_policy") or {})


def _most_any_limit(others: dict[str, dict[str, Any]]) -> Decimal:
    return MAX_TASK_USD


def _at_most(most: int) -> Callable[[dict[str, dict[str, Any]]], Decimal]:
    """A highest value that reads no other kind."""
    return lambda others: Decimal(most)


# The environment setting the cap on Muxxy's model calls in 24 hours defaults to, and its default when that is left
# out (spend.py).
MODEL_CALLS_ENV, MODEL_CALLS_USD = "MH_MODEL_CALLS_DAY_USD", 100
# The disk one run may use when RUN_DISK_LIMIT_GB is left out (run_service/disk_watch.py).
DISK_GB = 10


def _model_calls_default() -> int:
    """MH_MODEL_CALLS_DAY_USD, else $100. One that is not a whole number of 1 or more falls back to $100 (fallback.py)."""
    return fallback.count(MODEL_CALLS_ENV, MODEL_CALLS_USD, least=1)


def _disk_default() -> int:
    """RUN_DISK_LIMIT_GB, else 10. One that is not a whole number of 1 or more falls back to 10 (fallback.py)."""
    return fallback.count(environment.RUN_DISK_LIMIT_GB.name, DISK_GB)


def _label_watch_default() -> int:
    """MH_LABEL_WATCH_SECONDS, else 300, 0 to stop every watch. One that is not a number of seconds falls back to 300
    (fallback.py); a fraction counts as the next whole second."""
    setting = environment.MH_LABEL_WATCH_SECONDS
    return math.ceil(fallback.seconds(setting.name, float(setting.default)))


def _sandbox_services_default() -> bool:
    """Whether MH_SANDBOX_SERVICES, the deployment's list of services beside a run, names the database."""
    from meta_harness.run_service import sandbox

    return any(s.strip() in sandbox.SERVICES for s in environment.MH_SANDBOX_SERVICES().split(","))


def _writing_pass_default() -> Decimal:
    """config/planner.json's writing_pass.daily_max_usd, which the writing pass's startup check holds above 0."""
    from meta_harness.run_service import writing

    return Decimal(str(writing.filed().get("daily_max_usd")))


def _document_rounds_default() -> int:
    """config/goal_types.json's spec.round_limit, else 2, read as the planner reads it (goal_types.round_limit)."""
    from meta_harness.planner import goal_types

    return goal_types.filed_round_limit()


def _file_headers_default() -> bool:
    from meta_harness.run_service import provenance_headers

    return bool(provenance_headers.settings().get("enabled"))


def _header_text_default() -> str:
    from meta_harness.run_service import provenance_headers

    return str(provenance_headers.settings().get("text") or "")


def _header_text_rule(given: Any) -> list[str]:
    """What the header's words may hold, as the file's check holds them (provenance_headers.text_problems)."""
    from meta_harness.run_service import provenance_headers

    return [f"file_header_text {problem}" for problem in provenance_headers.text_problems(given)]


def _alert_label_default() -> str:
    from meta_harness.planner import themes

    return str(themes.settings().get("security_alerts") or "")


def _alert_label_rule(given: Any) -> list[str]:
    """A label every tracker takes as one, as config/theme_labels.json's check holds it (themes.label_problem)."""
    from meta_harness.planner import themes

    problem = themes.label_problem("security_alert_label", given) if given else ""
    return [f"{problem}, or empty for none"] if problem else []


def _readers_default() -> dict[str, dict[str, str]]:
    from meta_harness.planner import narratives

    return dict(narratives.READERS)


def _readers_rule(given: Any) -> list[str]:
    """A reader list holds a reader: none at all is the default readers, which leaving the setting out gives."""
    return [] if given else ["narrative_readers must hold a reader. Remove it to use the default readers"]


def _planning_limit() -> Decimal:
    """The planner's spend limit for whoever the work is for: the planning configuration's max_usd, or the owner's
    own on Settings, held to it (overrides.planning). A stored configuration with no amount there reads the shipped
    one, and with neither, $1.00: the low side of a cap."""
    from meta_harness import overrides
    from meta_harness.config import kinds, store

    for found in (
        overrides.planning(store.current_document("planning")).get("max_usd"),
        kinds.KINDS["planning"].seed().get("max_usd"),
    ):
        number = _number(AMOUNT, found)
        if number is not None and number > 0:
            return number
    return Decimal("1.00")


def _whole_days_rule(given: Any) -> list[str]:
    """Whole days only, for a setting that counts them: its type takes a part of a day too."""
    return [] if Decimal(str(given)) % 1 == 0 else ["autoscale_days must be a whole number of days, such as 28"]


def _constant(found: Any) -> Callable[[], Any]:
    return lambda: found


def _locales(others: dict[str, dict[str, Any]]) -> list[str]:
    return display.locales()


def _time_zones(others: dict[str, dict[str, Any]]) -> list[str]:
    return display.time_zones()


def _document(kind: str, others: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Another kind's document: the one a save checks against, else the committed one. It takes no lock, since the
    check runs inside a save (store.settled_document)."""
    from meta_harness.config import store

    return others[kind] if kind in others else store.settled_document(kind)


def _machine_types(others: dict[str, dict[str, Any]]) -> list[str]:
    """Every machine type in Machine prices, the sizes the VM can run at."""
    from meta_harness.costs import scale

    return [entry["machine_type"] for entry in scale.machines(_document("machine_prices", others))]


def _machine_type_rule(key: str) -> Callable[[Any], list[str]]:
    """A machine type's name, whether or not Machine prices still lists it (Setting.kept)."""

    def rule(given: Any) -> list[str]:
        from meta_harness.costs import machine

        named = machine.MACHINE_TYPE.fullmatch(str(given))
        return [] if named else [f"{key} must be a Compute Engine machine type, such as e2-highmem-16"]

    return rule


# What a cap of a day or of one review says after its highest value.
_MOST_ANY = "the most any spend limit takes. Lower it"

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
            most_is=_MOST_ANY,
        ),
        Setting(
            key="model_calls_day_usd",
            section="spending",
            type=WHOLE_DOLLARS,
            label="Cap on Muxxy's model calls in 24 hours",
            default=_model_calls_default,
            source="environment",
            read_from=MODEL_CALLS_ENV,
            least=Decimal(1),
            most=_most_any_limit,
            most_is=_MOST_ANY,
        ),
        Setting(
            key="narratives_max_usd",
            section="spending",
            type=AMOUNT,
            label="Daily cap on narratives and What's left suggestions",
            default=_constant(Decimal("1.00")),
            source="constant",
            least=Decimal(0),
            above=True,
            most=_most_any_limit,
            most_is=_MOST_ANY,
        ),
        Setting(
            key="overview_max_usd",
            section="spending",
            type=AMOUNT,
            label="Daily cap on each person's Overview",
            default=_constant(Decimal("1.00")),
            source="constant",
            least=Decimal(0),
            above=True,
            most=_most_any_limit,
            most_is=_MOST_ANY,
        ),
        Setting(
            key="writing_pass_day_usd",
            section="spending",
            type=AMOUNT,
            label="Daily cap on the writing pass",
            default=_writing_pass_default,
            source="file",
            read_from="writing_pass.daily_max_usd in config/planner.json",
            least=Decimal(0),
            above=True,
            most=_most_any_limit,
            most_is=_MOST_ANY,
        ),
        Setting(
            key="review_max_usd",
            section="spending",
            type=AMOUNT,
            label="Spend limit of one review, of a plan or a document",
            default=_planning_limit,
            source="kind",
            least=Decimal(0),
            above=True,
            most=_most_any_limit,
            most_is=_MOST_ANY,
        ),
        Setting(
            key="default_overage_percent",
            section="spending",
            type=PERCENT,
            label="Default overage for a new goal",
            default=_constant(10),
            source="constant",
            least=Decimal(0),
            most=_at_most(1000),
        ),
        Setting(
            key="max_split_parts",
            section="planning",
            type=WHOLE_NUMBER,
            label="Most tasks from one issue",
            default=_constant(8),
            source="constant",
            least=Decimal(1),
            most=_at_most(20),
        ),
        Setting(
            key="max_new_tasks",
            section="planning",
            type=WHOLE_NUMBER,
            label="Most new tasks in one plan",
            default=_constant(5),
            source="constant",
            least=Decimal(0),
            above=True,
        ),
        Setting(
            key="plan_review_rounds",
            section="planning",
            type=WHOLE_NUMBER,
            label="Plan reviews Muxxy starts itself",
            default=_constant(2),
            source="constant",
            least=Decimal(0),
            above=True,
        ),
        Setting(
            key="document_review_rounds",
            section="planning",
            type=WHOLE_NUMBER,
            label="Document reviews Muxxy starts itself",
            default=_document_rounds_default,
            source="file",
            read_from="spec.round_limit in config/goal_types.json",
            least=Decimal(0),
            above=True,
        ),
        Setting(
            key="narratives_enabled",
            section="planning",
            type=SWITCH,
            label="Narratives and What's left suggestions",
            default=_constant(True),
            source="constant",
        ),
        Setting(
            key="narrative_readers",
            section="planning",
            type=READERS,
            label="Narrative readers",
            default=_readers_default,
            source="constant",
            rule=_readers_rule,
        ),
        Setting(
            key="max_turns_by_size",
            section="runs",
            type=SIZES,
            each=WHOLE_NUMBER,
            label="Turns per task by size",
            default=lambda: dict(DEFAULT_MAX_TURNS),
            source="constant",
            least=Decimal(0),
            above=True,
            said_default=", ".join(f"{size} {turns}" for size, turns in DEFAULT_MAX_TURNS.items()),
        ),
        Setting(
            key="step_up_turns",
            section="runs",
            type=WHOLE_NUMBER,
            label="Turns before a stronger model takes over",
            # 50: of the standard tier's finished runs from 2026-11-15 to 2026-12-21, 99% were done by turn 54, and
            # every run that hit its 80-turn limit was still going here (docs/specs/run-step-up.md).
            default=_constant(50),
            source="constant",
            least=Decimal(0),
        ),
        Setting(
            key="disk_per_run_gb",
            section="runs",
            type=WHOLE_NUMBER,
            label="Disk per run",
            default=_disk_default,
            source="environment",
            read_from=environment.RUN_DISK_LIMIT_GB.name,
            least=Decimal(1),
            most=_at_most(100),
        ),
        *(
            Setting(
                key=key,
                section="runs",
                type=DAYS,
                label=label,
                default=_constant(DEFAULT_RUN_DAYS[key]),
                source="constant",
                least=Decimal(0),
                above=True,
                most=_at_most(90),
            )
            for key, label in (
                ("closed_run_days", "Days Muxxy keeps a closed run's folder"),
                ("failed_run_days", "Days Muxxy keeps a failed run's folder"),
                ("egress_check_run_days", "Days Muxxy keeps a failed egress check's folder"),
            )
        ),
        Setting(
            key="sandbox_services",
            section="runs",
            type=SWITCH,
            label="Database beside every run",
            default=_sandbox_services_default,
            source="environment",
            read_from=environment.MH_SANDBOX_SERVICES.name,
        ),
        # How the VM's size is worked out from demand (costs/sizing.py).
        Setting(
            key="autoscale_minutes",
            section="runs",
            type=WHOLE_NUMBER,
            label="Minutes work must want a task sandbox to count",
            default=_constant(10),
            source="constant",
            least=Decimal(1),
            most=_at_most(60),
        ),
        Setting(
            key="autoscale_repeat_days",
            section="runs",
            type=WHOLE_NUMBER,
            label="Days a level must be reached",
            default=_constant(2),
            source="constant",
            least=Decimal(1),
            most=_at_most(7),
        ),
        Setting(
            key="autoscale_days",
            section="runs",
            type=DAYS,
            label="Days of demand Muxxy reads",
            default=_constant(28),
            source="constant",
            least=Decimal(7),
            # As long as the scheduler keeps each minute's demand (scheduler/slots.py KEPT_DAYS).
            most=_at_most(90),
            rule=_whole_days_rule,
        ),
        Setting(
            key="autoscale_spare_percent",
            section="runs",
            type=PERCENT,
            label="Spare room on the server",
            default=_constant(15),
            source="constant",
            least=Decimal(0),
            most=_at_most(100),
        ),
        # Whether Muxxy resizes its VM by itself, and the two sizes it stays between, with Machine prices as the only
        # limit where one is empty (costs/autoscale.py).
        Setting(
            key="autoscale",
            section="runs",
            type=SWITCH,
            label="Auto-scaling",
            default=_constant(False),
            source="constant",
        ),
        # The most the servers that hold only task sandboxes may cost together, whoever adds one. The code that holds
        # them to it is costs/added.py alone.
        Setting(
            key="added_servers_month_usd",
            section="runs",
            type=WHOLE_DOLLARS,
            label="Most to spend on added servers per month",
            default=_constant(300),
            source="constant",
            least=Decimal(0),
            most=_at_most(1500),
        ),
        *(
            Setting(
                key=key,
                section="runs",
                type=CHOICE,
                label=label,
                default=_constant(None),
                source="constant",
                choices=_machine_types,
                kept=True,
                rule=_machine_type_rule(key),
                reads=("machine_prices",),
            )
            for key, label in (
                ("autoscale_ceiling", "Most task sandboxes at once"),
                ("autoscale_floor", "Fewest task sandboxes at once"),
            )
        ),
        Setting(
            key="merge_wait_minutes",
            section="pull_requests",
            type=WHOLE_NUMBER,
            label="Repair the default branch",
            default=_constant(60),
            source="constant",
            least=Decimal(0),
            switch_on=60,
        ),
        Setting(
            key="file_headers",
            section="pull_requests",
            type=SWITCH,
            label="File headers",
            default=_file_headers_default,
            source="file",
            read_from="enabled in config/provenance.json",
        ),
        Setting(
            key="file_header_text",
            section="pull_requests",
            type=TEXT,
            label="File header text",
            default=_header_text_default,
            source="file",
            read_from="text in config/provenance.json",
            rule=_header_text_rule,
        ),
        Setting(
            key="security_alert_label",
            section="pull_requests",
            type=LABEL,
            label="Theme label of a security alert",
            default=_alert_label_default,
            source="file",
            read_from="security_alerts in config/theme_labels.json",
            rule=_alert_label_rule,
        ),
        Setting(
            key="label_watch_seconds",
            section="timing",
            type=SECONDS,
            label="How often label-watching goals look for new issues",
            default=_label_watch_default,
            source="environment",
            read_from=environment.MH_LABEL_WATCH_SECONDS.name,
            least=Decimal(60),
            most=_at_most(3600),
            or_zero=True,
        ),
        Setting(
            key="updates_min_seconds",
            section="timing",
            type=SECONDS,
            label="Least time between two planner updates on a goal",
            default=_constant(90),
            source="constant",
            least=Decimal(0),
            above=True,
        ),
        Setting(
            key="overview_min_seconds",
            section="timing",
            type=SECONDS,
            label="Least time between two Overview reports",
            default=_constant(300),
            source="constant",
            least=Decimal(0),
            above=True,
        ),
        Setting(
            key="locale",
            section="display",
            type=CHOICE,
            label="Number and date format",
            default=_constant("en-US"),
            source="constant",
            choices=_locales,
        ),
        Setting(
            key="time_zone",
            section="display",
            type=CHOICE,
            label="Time zone",
            default=_constant("America/Chicago"),
            source="constant",
            choices=_time_zones,
        ),
    )
}

# The other kinds a setting's range reads.
READS = tuple(sorted({kind for setting in SETTINGS.values() for kind in setting.reads}))
# The other kinds `served` reads: a size's run slots come from the harness profiles' memory.
SERVED_FROM = (*READS, "profiles")
# The settings that moved here from another kind: the kind and the dotted path of the key there, which the seed
# copies from.
MOVED: dict[str, tuple[str, str]] = {
    "max_usd_by_size": ("task_policy", "max_usd_by_size"),
    "narratives_max_usd": ("planning", "narratives.max_usd"),
    "overview_max_usd": ("planning", "overview.max_usd"),
    "review_max_usd": ("planning", "adversarial_review.max_usd"),
    "max_split_parts": ("planning", "max_split_parts"),
    "max_new_tasks": ("planning", "max_new_tasks"),
    "plan_review_rounds": ("planning", "adversarial_review.max_rounds"),
    "narratives_enabled": ("planning", "narratives.enabled"),
    "narrative_readers": ("planning", "narratives.personas"),
    "max_turns_by_size": ("task_policy", "max_turns_by_size"),
    "closed_run_days": ("task_policy", "closed_run_days"),
    "failed_run_days": ("task_policy", "failed_run_days"),
    "egress_check_run_days": ("task_policy", "egress_check_run_days"),
    "merge_wait_minutes": ("task_policy", "merge_wait_minutes"),
    "updates_min_seconds": ("planning", "updates.min_seconds"),
    "overview_min_seconds": ("planning", "overview.min_seconds"),
}


def _shown(kind: str, number: Decimal) -> str:
    """A number of a type as a reason writes it."""
    if kind == AMOUNT:
        return display.money(number)
    if kind == WHOLE_DOLLARS:
        return display.money_whole(number)
    if kind == PERCENT:
        return display.percent(number)
    return display.number(number)


def _number(kind: str, given: Any) -> Decimal | None:
    """A value as a number of a type: None when it is not one. An amount may be text, as the console stages it."""
    if isinstance(given, bool):
        return None
    if kind in WHOLE:
        return Decimal(given) if isinstance(given, int) else None
    if kind == DAYS and not isinstance(given, int | float):
        return None
    # A Decimal comes only from a default read from a file or the environment: a stored document holds JSON.
    if kind == AMOUNT and not isinstance(given, int | float | str | Decimal):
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
    if setting.or_zero:
        words = f"0, or {words}"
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
        if setting.or_zero and number == 0:
            return setting.rule(given)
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


def _choice(setting: Setting, given: Any, others: dict[str, dict[str, Any]], kept: bool) -> list[str]:
    """Problems with a value picked from the setting's list. kept: a value that has left the list since is taken."""
    if isinstance(given, str) and (kept or given in setting.choices(others)):
        return setting.rule(given)
    example = setting.default() or next(iter(setting.choices(others)), "")
    return [f'{setting.key} must be a value from its list on the Advanced tab, such as "{example}"']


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
    if setting.type == CHOICE:
        return _choice(setting, given, others, setting.kept)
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
    return reasons or _autoscale_problems(document, others)


# The two sizes Muxxy keeps its VM between, the largest first.
_LIMITS = ("autoscale_ceiling", "autoscale_floor")
# What a save says when the two sizes Muxxy keeps its VM between do not fit each other. The console shows it at the size
# it is about (advanced.ts `refused`).
PICK_FLOOR = "Fewest task sandboxes at once must be no more than the most."


def _autoscale_problems(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    """Why a document whose settings are each fine is refused for what the three autoscale ones say together. A size
    that has left Machine prices is refused only with auto-scaling on, so a save can always turn it off."""
    if document.get("autoscale") is True:
        gone = [r for key in _LIMITS if key in document for r in _choice(SETTINGS[key], document[key], others, False)]
        if gone:
            return gone
    ceiling, floor = (document.get(key) for key in _LIMITS)
    if not ceiling or not floor:
        return []
    slots = {size.machine_type: size.slots for size in _servers(others)}
    return [PICK_FLOOR] if ceiling in slots and slots.get(floor, 0) > slots[ceiling] else []


def _servers(others: dict[str, dict[str, Any]]) -> "list[sizing.Priced]":
    """Each machine type in Machine prices with its run slots, at the largest harness profile's memory."""
    from meta_harness import capacity
    from meta_harness.costs import sizing

    sandbox = capacity.largest_sandbox_gb(_document("profiles", others).get("profiles") or {})
    return sizing.priced(_document("machine_prices", others), sandbox)


def _automatic(key: str, document: dict[str, Any], sizes: "list[sizing.Priced]") -> dict[str, Any] | None:
    """The size that stands for one of auto-scaling's two while its field is empty, given the other one saved. None
    when Machine prices holds no size to pick."""
    from meta_harness.costs import sizing

    ceiling, floor = (None if limit == key else document.get(limit) for limit in _LIMITS)
    ends = sizing.span(sizing.Rule(minutes=0, repeat_days=0, days=0, ceiling=ceiling, floor=floor), sizes, None)
    return ends[1 if key == "autoscale_ceiling" else 0].said() if ends else None


def turn_off_autoscale(conn: "psycopg.Connection", who: str, note: str) -> dict[str, Any] | None:
    """Turns off Auto-scaling, when a person chooses the VM's size. Returns the version saved, None when it
    was off. The rest of the document is kept as it is and not checked again, so no other setting can stop it. Where
    services read files, no one saves a setting, and nothing changes."""
    from meta_harness.config import store

    if not store.from_database():
        return None
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{KIND}",))
        document = store.active(conn, KIND)["document"]
        if document.get("autoscale") is not True:
            return None
        return store._insert(conn, KIND, {**document, "autoscale": False}, who, note, "edit", None)


def _normal(kind: str, given: Any) -> Any:
    """A value the check takes, as a reader uses it: a number type as a Decimal, or an int for a whole one."""
    if kind in NUMBERS:
        number = _number(kind, given)
        return int(number) if kind in WHOLE and number is not None else number
    return given


def default_of(setting: Setting) -> tuple[Any, Any]:
    """A setting's default as a reader uses it, and the value it was held from, or None. A default read from the
    environment or a file outside the setting's range is held to the nearest end of it: above the highest value, to
    that; below the lowest a save takes, to that, which for a whole number above a bound is the next one up. The
    source's own startup check holds the rest, as before."""
    found = setting.default()
    if setting.source not in ("environment", "file") or setting.type not in NUMBERS:
        return found, None
    number = _number(setting.type, found)
    if number is None or (setting.or_zero and number == 0):
        return found, None
    least, most = setting.least, setting.most({})
    if most is not None and number > most:
        return _end(setting.type, most), found
    if least is not None and number < least and (setting.or_zero or not setting.above):
        return _end(setting.type, least), found
    if least is not None and number <= least and setting.above and setting.type in WHOLE:
        # Above the lowest: for a whole number, the next one up.
        return _end(setting.type, least + 1), found
    return found, None


def _end(kind: str, bound: Decimal) -> Any:
    """An end of a setting's range as a reader uses the setting's value: an int for a whole number type."""
    return int(bound) if kind in WHOLE else bound


def resolved(setting: Setting, document: Any, others: dict[str, dict[str, Any]]) -> tuple[Any, list[str]]:
    """A setting's value in a document as a reader uses it, and the reasons a value it holds was left out. A value
    the check refuses reads as the default. For a size setting, each size the check refuses is left out, so it
    reads as that size's default, and the others are kept."""
    default, _ = default_of(setting)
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
        return display.money(default)
    return json.dumps(default, default=str)


# How a message that names a setting says a sysadmin can change it, before the field's name (rule 11 of
# docs/specs/advanced-settings.md): every message the server writes about a setting says "A sysadmin can raise" or
# "A sysadmin can turn on" with the field's name, or the same words inside a sentence.
CAN_CHANGE = ("sysadmin can raise ", "sysadmin can turn on ")


def named(text: str) -> str:
    """The key of the setting a message names, as it says a sysadmin can change it ("A sysadmin can raise Disk per
    run"), or "" when it names none. Muxxy Health's button opens that field (health/destination.py). The longest name
    is matched first, so a name that starts another is not taken for it."""
    for setting in sorted(SETTINGS.values(), key=lambda s: -len(s.label)):
        if any(f"{words}{setting.label}" in text for words in CAN_CHANGE):
            return setting.key
    return ""


def fix(setting: Setting) -> str:
    """What a sysadmin does about a stored value Muxxy cannot use."""
    return f"Save a value for {setting.label} on Configuration, Advanced. It applies at once, with no restart"


def fix_held(setting: Setting) -> str:
    """What a sysadmin does about a default from the environment or a file that is outside the setting's range."""
    return (
        f"Set {setting.read_from} to {_rule_words(setting, setting.type, setting.most({}))}, or save a value for "
        f"{setting.label} on Configuration, Advanced"
    )


def _held(setting: Setting, given: Any, held: Any) -> None:
    """Records a default from the environment or a file that was held to the setting's range, logged and listed in
    what needs the operator the first time this process meets it (fallback.note), under the setting's name: a value
    saved on the Advanced tab then clears it, as it clears a stored value the check refused."""
    name = f"{KIND}.{setting.key}"
    raw = json.dumps(given, default=str)[:200]
    shown = _said_default(setting, held)
    entry = {"setting": name, "value": raw, "default": shown, "fix": fix_held(setting)}
    if not fallback.note(name, entry):
        return
    # A setting set wrong is the sysadmin's to fix, not a defect (docs/technical-design.md).
    log.error(
        "the default of the Advanced setting %s, %s from %s, is outside its range: using %s. %s",
        setting.key,
        raw,
        setting.read_from,
        shown,
        fix_held(setting),
        extra={"problem": "setup", "fix_at": f"{PLACE}.{setting.key}"},
    )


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


def value(key: str, *, settled: bool = False) -> Any:
    """A setting as a reader uses it now: the active Advanced document's value, else its default. A value the check
    refuses reads as the default, and is logged and listed in what needs the operator until a sysadmin saves one it
    takes, and so does a default held to the range (default_of) while it is in force. A document that cannot be read
    answers the default, the lower side of every cap, and never raises.

    settled: read the committed documents with store.settled_document, which seeds nothing and takes no lock. A
    reader that may run while its own caller holds an uncommitted seed of a kind, such as the text a save writes on
    a fresh database (display.py), passes it: the usual read would wait on that seed for good."""
    from meta_harness.config import store

    setting = SETTINGS[key]
    read = store.settled_document if settled else store.current_document
    default, held_from = _default(setting)
    try:
        document = read(KIND)
        others = {kind: read(kind) for kind in setting.reads}
    except Exception:  # noqa: BLE001 - an unreadable document answers the default, as a setting left out does
        return default
    return _taken(setting, document, others, default, held_from)


def values(*keys: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Several settings from one read of the documents, each as `value` gives it, and the Advanced document they were
    read from. A reader that takes settings together uses it: with a read for each, one that failed would leave it
    some settings as saved and the rest at their defaults, such as auto-scaling on with its largest size gone. When
    a document cannot be read, every setting is its default and the document is None."""
    from meta_harness.config import store

    settings = [SETTINGS[key] for key in keys]
    try:
        document = store.current_document(KIND)
        others = {kind: store.current_document(kind) for kind in {kind for s in settings for kind in s.reads}}
    except Exception:  # noqa: BLE001 - unreadable documents answer every default together, never a part of them
        return {setting.key: _default(setting)[0] for setting in settings}, None
    return {setting.key: _taken(setting, document, others, *_default(setting)) for setting in settings}, document


def _default(setting: Setting) -> tuple[Any, Any]:
    """A setting's default as a reader uses it and the value it was held from (default_of), or the shipped default
    when the document that default is read from cannot be read."""
    try:
        return default_of(setting)
    except Exception:  # noqa: BLE001 - a default read from a document that cannot be read answers the shipped one
        return setting.default(), None


def _taken(setting: Setting, document: Any, others: dict[str, dict[str, Any]], default: Any, held_from: Any) -> Any:
    """A setting's value in the documents read, with what `value` records of it: a stored value the check refuses, a
    default held to the range, or neither."""
    found, reasons = resolved(setting, document, others)
    if reasons:
        _fell_back(setting, document[setting.key], default, reasons)
    elif held_from is not None and setting.key not in document:
        _held(setting, held_from, default)
    else:
        fallback.clear(f"{KIND}.{setting.key}")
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
    default, and least, above and most where its type has them, with or_zero when 0 is taken too and switch_on for a
    number the tab shows as a switch. A choice setting serves every value a save takes (choices). A size setting
    serves the default of each size, and the setting a size left out takes (falls_to). document: the active Advanced document, which a size's
    default reads; others: the other kinds' active documents (SERVED_FROM). The two sizes of auto-scaling also serve
    how many task sandboxes each size runs and what it costs (servers), and the size that stands for an empty field
    (automatic), since their fields say both."""
    found: dict[str, dict[str, Any]] = {}
    sizes = _servers(others)
    for setting in SETTINGS.values():
        kind = setting.each if setting.type == SIZES else setting.type
        most = setting.most(others)
        default, _ = default_of(setting)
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
        if setting.or_zero:
            entry["or_zero"] = True
        if setting.switch_on is not None:
            entry["switch_on"] = setting.switch_on
        if setting.type == CHOICE:
            entry["choices"] = setting.choices(others)
        if setting.key in _LIMITS:
            entry["servers"] = [size.said() for size in sizes]
            entry["automatic"] = _automatic(setting.key, document, sizes)
        found[setting.key] = entry
    return found


def seed() -> dict[str, Any]:
    """The kind's first version: each value that moved here (MOVED), copied from the kind it was in (copied).
    Read with store.settled_document, which takes no lock: the seed may run inside the save that seeds those kinds
    on a fresh database. Where services read files, it is built from the files on each read."""
    from meta_harness.config import store

    wanted = {kind for kind, _ in MOVED.values()} | set(READS)
    others = {kind: store.settled_document(kind) for kind in sorted(wanted)}
    return copied(MOVED, others)


# The note of the version that copies moved settings into an Advanced document seeded before they moved.
COPIED_NOTE = "copied from Task policy and Planning"


def add_moved(conn: "psycopg.Connection") -> list[dict[str, Any]]:
    """At planner start: copies into the active Advanced document each moved setting no Advanced version ever held,
    from the kind it was in, as the seed does (copied).

    A deployment's Advanced document is seeded once, so a setting that moves here after that reaches it only this
    way. Without it, the value a sysadmin set in Task policy or Planning would fall to its default once the readers
    moved. A setting any version held is never copied again: a sysadmin who changed or removed it meant to. The
    copy is one new version, origin `shipped`, checked like any save, and left unsaved when the check refuses it.
    Returns the version saved, if any."""
    from meta_harness.config import store

    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"config:{KIND}",))
        current = store.active(conn, KIND)
        held = {
            key
            for (key,) in conn.execute(
                "SELECT DISTINCT jsonb_object_keys(document) FROM config.config_version "
                "WHERE kind = %s AND jsonb_typeof(document) = 'object'",
                (KIND,),
            ).fetchall()
        }
        missing = {key: place for key, place in MOVED.items() if key not in held}
        if not missing:
            return []
        wanted = {kind for kind, _ in missing.values()} | set(READS)
        others = {kind: store.active(conn, kind)["document"] for kind in sorted(wanted)}
        added = copied(missing, others)
        if not added:
            return []
        document = {**current["document"], **added}
        try:
            store.check(conn, KIND, document)
        except ConfigError:
            return []
        note = f"{COPIED_NOTE}: {', '.join(sorted(added))}"
        return [store._insert(conn, KIND, document, store.SHIPPED_BY, note, "shipped", None)]


def copied(keys: dict[str, tuple[str, str]], others: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The values of moved settings as Advanced takes them, from the kinds they were in: each value the check takes,
    for a size setting each size it takes, and a number the old reader took held to the nearest end of the range,
    so no value a sysadmin set falls to the default when it moves. What it cannot use is logged and left out, so
    the setting uses its default there. keys: the settings to copy, as MOVED gives them; others: the kinds' active
    documents."""
    document: dict[str, Any] = {}
    for key, (kind, old) in keys.items():
        given = _at(others.get(kind) or {}, old)
        # Left out, or an empty object, which the kind read as its default: the setting starts at its default.
        if given is None or given == {}:
            continue
        setting = SETTINGS[key]
        most = setting.most(others)
        reasons = problems(setting, given, others)
        if not reasons:
            document[key] = given
            continue
        if setting.type == SIZES and isinstance(given, dict):
            kept, dropped = {}, {}
            for size, each in given.items():
                usable = _usable(setting, setting.each, f"{key}.{size}", each, most) if size in ISSUE_SIZES else None
                if usable is None:
                    dropped[size] = each
                else:
                    kept[size] = usable
            if dropped:
                _left_out(key, kind, old, dropped, reasons)
            if any(kept[size] != given[size] for size in kept):
                _held_moved(key, kind, old, {size: given[size] for size in kept}, kept)
            if kept:
                document[key] = kept
            continue
        usable = _usable(setting, setting.type, key, given, most)
        if usable is None:
            _left_out(key, kind, old, given, reasons)
            continue
        _held_moved(key, kind, old, given, usable)
        document[key] = usable
    return document


def _usable(setting: Setting, kind: str, name: str, given: Any, most: Decimal | None) -> Any:
    """A moved value as the check takes it: the value itself, a number the old reader took held to the nearest end
    of the range, or None when there is none. The old readers took a whole number written as text or with a
    fraction of zero, and read a number as a switch by whether it was zero."""
    if not _one(setting, kind, name, given, most):
        return given
    if kind == SWITCH:
        return bool(given) if isinstance(given, int | float) and not isinstance(given, bool) else None
    if kind not in NUMBERS or isinstance(given, bool):
        return None
    try:
        number = Decimal(str(given))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or (kind in WHOLE and number != number.to_integral_value()):
        return None
    least = setting.least
    if least is not None and (number <= least if setting.above else number < least):
        if setting.above:
            return None
        number = least
    if most is not None and number > most:
        number = most
    if kind == AMOUNT:
        held: Any = f"{number:.2f}"
    elif kind in WHOLE or number == number.to_integral_value():
        held = int(number)
    else:
        held = float(number)
    return held if not _one(setting, kind, name, held, most) else None


def _at(document: dict[str, Any], path: str) -> Any:
    """The value at a dotted path of a document, such as narratives.max_usd; None when any part is left out."""
    found: Any = document
    for part in path.split("."):
        if not isinstance(found, dict) or part not in found:
            return None
        found = found[part]
    return found


# The values the seed left out, by key and value, so a file read on every use logs each once a process.
_LEFT_OUT: set[tuple[str, str]] = set()


def _held_moved(key: str, kind: str, old: str, given: Any, held: Any) -> None:
    """Logs a moved value the check refused that Advanced took held to the nearest value it takes, once a process."""
    raw, kept = json.dumps(given, default=str)[:200], json.dumps(held, default=str)[:200]
    if (key, f"{raw}->{kept}") in _LEFT_OUT:
        return
    _LEFT_OUT.add((key, f"{raw}->{kept}"))
    log.warning(
        "the Advanced settings took %s's %s, %s, as %s, the nearest value their check takes: %s is %s. %s",
        kind,
        old,
        raw,
        kept,
        SETTINGS[key].label,
        kept,
        fix(SETTINGS[key]),
        extra={"problem": "setup", "fix_at": PLACE},
    )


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
