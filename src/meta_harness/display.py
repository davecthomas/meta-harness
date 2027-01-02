"""How Muxxy writes numbers, money, dates and times for people: one function for each kind of value.

Two Advanced settings decide how they read (config/advanced.py): `locale`, a BCP 47 tag such as en-US, sets the
separators, where "$" goes and how a date is laid out; `time_zone`, an IANA name such as America/Chicago, sets the
day and the hour a date or a time is written in. The currency is always US dollars: de-DE writes "1.234,50 $".
Muxxy's own words, such as "Today" or "5 minutes ago", stay English. The console writes the same values the same way
with console/src/display.ts, in the viewer's own time zone. Text read where the reader's time zone is unknown, such as
a tracker's issue or a pull request, names the zone after each time (zone_name): "Dec 18, 2026, 3:04 PM CST".

The two settings are read through `advanced.value`, as every reader of an Advanced setting reads them, so a stored
value that no longer works reads as the default and is listed in what needs the operator. They are read settled: the
committed documents, with no seed and no lock. A value is often written inside a transaction that has just seeded a
configuration kind on a fresh database, such as a save's reasons or a task's, and the usual read would wait on that
seed for good. One read lasts
HELD_SECONDS, since a page or a log line can write hundreds of values. Where there is no database, as in a unit
test or the command line, `advanced.value` answers the default. Workflow code must do no I/O and stay
deterministic, so a Temporal workflow writes with the defaults and never reads the settings.
"""

import datetime as dt
import logging
import re
import threading
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

from babel import Locale, UnknownLocaleError, localedata
from babel import dates as babel_dates
from babel import numbers as babel_numbers
from temporalio import workflow

log = logging.getLogger(__name__)

DEFAULT_LOCALE = "en-US"
DEFAULT_TIME_ZONE = "America/Chicago"
# Every amount is in US dollars, whatever the locale.
CURRENCY = "USD"
# How long one read of the two settings lasts in a process. A save reaches every service within it.
HELD_SECONDS = 5.0


# The last read of the settings: when, the locale and the time zone.
_held: tuple[float, str, str] | None = None
# Set while this thread reads the settings, so a value written during the read takes the defaults.
_reading = threading.local()


@cache
def locales() -> list[str]:
    """Every locale Babel knows, as BCP 47 tags (en-US, sr-Latn-RS), sorted: the choices of the Advanced setting
    `locale`."""
    return sorted({name.replace("_", "-") for name in localedata.locale_identifiers() if name != "root"})


@cache
def time_zones() -> list[str]:
    """Every time zone zoneinfo knows, sorted: the choices of the Advanced setting `time_zone`."""
    return sorted(available_timezones())


def settings() -> tuple[str, str]:
    """The locale and the time zone in force: the Advanced settings, read at most once every HELD_SECONDS. A
    workflow, a value written while the settings are read, and one written when they cannot be read take the
    defaults. A failed read is not held, so the next value reads them again: writing a value never fails because
    its settings could not be read."""
    global _held
    if workflow.in_workflow():
        return DEFAULT_LOCALE, DEFAULT_TIME_ZONE
    now, held = monotonic(), _held
    if held is not None and now - held[0] < HELD_SECONDS:
        return held[1], held[2]
    if getattr(_reading, "on", False):
        return (held[1], held[2]) if held is not None else (DEFAULT_LOCALE, DEFAULT_TIME_ZONE)
    from meta_harness.config import advanced

    _reading.on = True
    try:
        locale, zone = str(advanced.value("locale", settled=True)), str(advanced.value("time_zone", settled=True))
    except Exception as err:  # noqa: BLE001 - a value is written whether or not its settings could be read
        log.warning(
            "The display settings could not be read, so values use the default locale and time zone: %r",
            err,
            extra={"problem": "defect"},
        )
        return DEFAULT_LOCALE, DEFAULT_TIME_ZONE
    finally:
        _reading.on = False
    _held = (now, locale, zone)
    return locale, zone


@cache
def _babel(tag: str) -> Locale:
    """A BCP 47 tag as Babel reads it; en-US for one Babel cannot read."""
    try:
        return Locale.parse(tag, sep="-")
    except (ValueError, TypeError, UnknownLocaleError):
        return Locale.parse(DEFAULT_LOCALE, sep="-")


@cache
def _tz(name: str) -> dt.tzinfo:
    """An IANA time zone; America/Chicago for one zoneinfo cannot load, and UTC when that cannot load either."""
    for tried in (name, DEFAULT_TIME_ZONE):
        try:
            return ZoneInfo(tried)
        except (ValueError, KeyError, OSError):
            continue
    return dt.timezone.utc


def _locale(locale: str | None) -> Locale:
    return _babel(locale or settings()[0])


def _zone(zone: str | None) -> dt.tzinfo:
    return _tz(zone or settings()[1])


def _decimal(value: Any) -> Decimal:
    """A value as a Decimal: nothing is 0. What is not a number raises, as a mistake to see."""
    return Decimal(str(value if value is not None and value != "" else 0))


def _places(places: int) -> str:
    """A pattern's decimal part with exactly this many places: ".00" for 2, nothing for 0."""
    return "." + "0" * places if places else ""


@cache
def _currency_pattern(locale: Locale, places: int) -> str:
    """The locale's currency pattern with this many decimal places. Every locale's pattern holds "0.00"."""
    return locale.currency_formats["standard"].pattern.replace("0.00", "0" + _places(places))


@cache
def _number_pattern(locale: Locale, places: int) -> str:
    """The locale's number pattern with exactly this many decimal places in place of its ".###"."""
    return re.sub(r"\.#+", _places(places), locale.decimal_formats[None].pattern)


def _rounded(value: Any, places: int) -> Decimal:
    """A value rounded half up to this many decimal places, as a person rounds: 2.5 is 3."""
    return _decimal(value).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def money(amount: Any, places: int = 2, *, locale: str | None = None) -> str:
    """An amount spent, a budget or a limit, in dollars and cents with its sign, rounded half up: "$1,234.56",
    "-$5.00"; de-DE "1.234,56 $". places: the decimal places, 2 unless an amount needs other. locale: only for text
    code reads back, which must not change with the setting."""
    known = _locale(locale)
    return babel_numbers.format_currency(
        _rounded(amount, places), CURRENCY, format=_currency_pattern(known, places), locale=known, currency_digits=False
    )


def money_small(amount: Any, *, locale: str | None = None) -> str:
    """One model call's cost, to the ten-thousandth of a dollar that spend is added up to: "$0.0123". In dollars
    and cents most calls would read "$0.00"."""
    return money(amount, 4, locale=locale)


def money_whole(amount: Any, *, locale: str | None = None) -> str:
    """An amount rounded half up to the dollar, such as a month's cost: "$1,235"."""
    return money(amount, 0, locale=locale)


def number(value: Any, places: int | None = None, *, locale: str | None = None) -> str:
    """A count or a measure, grouped, rounded half up: "1,234", "0.5"; de-DE "1.234". places: exactly this many
    decimal places; with none, up to two."""
    known = _locale(locale)
    if places is None:
        return babel_numbers.format_decimal(_rounded(value, 2), locale=known)
    return babel_numbers.format_decimal(_rounded(value, places), format=_number_pattern(known, places), locale=known)


def percent(value: Any, *, locale: str | None = None) -> str:
    """A number of percent, rounded half up to a whole one: 42 reads "42%"; de-DE "42 %"."""
    return babel_numbers.format_percent(_rounded(value, 0) / 100, locale=_locale(locale))


def _moment(value: dt.datetime | dt.date | str) -> dt.datetime | dt.date:
    """A value as a datetime, or a date for a day alone: ISO text is read, and a time with no zone is UTC."""
    if isinstance(value, str):
        text = value.strip()
        value = dt.date.fromisoformat(text) if len(text) == 10 else dt.datetime.fromisoformat(text)
    if isinstance(value, dt.datetime) and value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value


def _local(value: dt.datetime | dt.date | str, zone: str | None) -> dt.datetime | dt.date:
    """A moment in the time zone, or a day as it is."""
    moment = _moment(value)
    return moment.astimezone(_zone(zone)) if isinstance(moment, dt.datetime) else moment


def _day_of(value: dt.datetime | dt.date | str, zone: str | None) -> dt.date:
    local = _local(value, zone)
    return local.date() if isinstance(local, dt.datetime) else local


def _plain_spaces(text: str) -> str:
    """A time with an ordinary space before AM or PM. CLDR puts a narrow one there, which a search for "3:04 PM"
    misses, and browsers write an ordinary one."""
    return text.replace("\u202f", " ")


def date(value: dt.datetime | dt.date | str, *, locale: str | None = None, zone: str | None = None) -> str:
    """A day, in the time zone: "Dec 18, 2026"; de-DE "18.12.2026"."""
    return babel_dates.format_date(_day_of(value, zone), format="medium", locale=_locale(locale))


def _zone_name(local: dt.datetime, known: Locale) -> str:
    """A moment's time zone as the locale names it: its abbreviation where the locale has one, "CST" in en-US and
    "MEZ" in de-DE, else its offset from GMT, "GMT+01:00"."""
    name = babel_dates.format_time(local, "z", locale=known)
    return babel_dates.format_time(local, "OOOO", locale=known) if name[:1] in "+-" else name


def _time(value: dt.datetime | str, locale: str | None, zone: str | None, zone_name: bool) -> str:
    local = _local(value, zone)
    if not isinstance(local, dt.datetime):
        raise ValueError(f"a time needs a moment, not the day {local.isoformat()}")
    known = _locale(locale)
    shown = _plain_spaces(babel_dates.format_time(local, format="short", locale=known))
    return f"{shown} {_zone_name(local, known)}" if zone_name else shown


def time(
    value: dt.datetime | str, *, locale: str | None = None, zone: str | None = None, zone_name: bool = False
) -> str:
    """A time of day, in the time zone: "3:04 PM"; de-DE "15:04". zone_name: the time zone named after it, "3:04 PM
    CST", for text whose reader's own time zone is unknown, such as a tracker's issue or a pull request."""
    return _time(value, locale, zone, zone_name)


def utc_time(value: dt.datetime | str) -> str:
    """A time of day in UTC on the 24-hour clock, "21:04 UTC", whatever the settings: the form a sentence names a
    time in when it also serves that time as `until`. The console finds the time by this form and shows the reader's
    own time in its place (console/src/components/Said.tsx), so it never changes with the locale."""
    local = _local(value, "UTC")
    if not isinstance(local, dt.datetime):
        raise ValueError(f"a time needs a moment, not the day {local.isoformat()}")
    return f"{local.hour:02d}:{local.minute:02d} UTC"


def date_time(
    value: dt.datetime | str, *, locale: str | None = None, zone: str | None = None, zone_name: bool = False
) -> str:
    """A day and a time, in the time zone: "Dec 18, 2026, 3:04 PM"; de-DE "18.12.2026, 15:04". zone_name: the time
    zone named after it, "Dec 18, 2026, 3:04 PM CST", for text whose reader's own time zone is unknown."""
    joined = str(_locale(locale).datetime_formats["medium"])
    shown = _time(value, locale, zone, zone_name)
    return joined.replace("{1}", date(value, locale=locale, zone=zone)).replace("{0}", shown)


def _now(now: dt.datetime | str | None) -> dt.datetime:
    moment = _moment(now) if now is not None else dt.datetime.now(dt.timezone.utc)
    if not isinstance(moment, dt.datetime):
        raise ValueError(f"now needs a moment, not the day {moment.isoformat()}")
    return moment


def day(
    value: dt.datetime | dt.date | str,
    *,
    now: dt.datetime | str | None = None,
    locale: str | None = None,
    zone: str | None = None,
) -> str:
    """A day as a card or a list names it, in the time zone: "Today", "Yesterday", else the month and the day,
    "Dec 18" (de-DE "18. Dez."), with the year when it is not this year's: "Dec 18, 2025"."""
    shown, today = _day_of(value, zone), _day_of(_now(now), zone)
    if shown == today:
        return "Today"
    if shown == today - dt.timedelta(days=1):
        return "Yesterday"
    if shown.year != today.year:
        return date(shown, locale=locale)
    return babel_dates.format_skeleton("MMMd", shown, locale=_locale(locale))


def day_time(
    value: dt.datetime | str,
    *,
    now: dt.datetime | str | None = None,
    locale: str | None = None,
    zone: str | None = None,
) -> str:
    """A day and a time as a person says when something happened, in the time zone: "Today, 9:14 AM",
    "Yesterday, 4:57 PM", else "Dec 18, 3:04 PM"; de-DE "18. Dez., 15:04"."""
    joined = str(_locale(locale).datetime_formats["medium"])
    shown = _time(value, locale, zone, False)
    return joined.replace("{1}", day(value, now=now, locale=locale, zone=zone)).replace("{0}", shown)


def _half_up(value: float) -> int:
    """A count rounded half up, as a person rounds it: 2.5 is 3."""
    return int(_rounded(value, 0))


def _counted(count: int, unit: str, locale: str | None) -> str:
    return f"{number(count, locale=locale)} {unit}{'' if count == 1 else 's'}"


def ago(value: dt.datetime | str, *, now: dt.datetime | str | None = None, locale: str | None = None) -> str:
    """How long ago, in words: "just now" under a minute, then "5 minutes ago", "3 hours ago", "2 days ago". A
    moment after now is just now."""
    moment = _moment(value)
    if not isinstance(moment, dt.datetime):
        raise ValueError(f"ago needs a moment, not the day {moment.isoformat()}")
    minutes = _half_up(max(0.0, (_now(now) - moment).total_seconds()) / 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{_counted(minutes, 'minute', locale)} ago"
    hours = _half_up(minutes / 60)
    if hours < 24:
        return f"{_counted(hours, 'hour', locale)} ago"
    return f"{_counted(_half_up(hours / 24), 'day', locale)} ago"


def duration(
    length: float | dt.timedelta, *, words: bool = False, before_noun: bool = False, locale: str | None = None
) -> str:
    """A length of time in its two largest units, from seconds or a timedelta: "45 s", "2 min 30 s", "3 h 5 min",
    "2 d 4 h". words: in one unit spelled out, as a sentence about a time limit says it: whole minutes from a minute
    up, else seconds, "10 minutes", "45 seconds". before_noun: that unit in the form that goes before a noun,
    "10-minute", as in "its 10-minute time limit"."""
    seconds = max(0, _half_up(length.total_seconds() if isinstance(length, dt.timedelta) else float(length)))
    if words or before_noun:
        unit, count = ("minute", max(1, _half_up(seconds / 60))) if seconds >= 60 else ("second", seconds)
        return f"{number(count, locale=locale)}-{unit}" if before_noun else _counted(count, unit, locale)

    def two(big: int, big_unit: str, small: int, small_unit: str) -> str:
        first = f"{number(big, locale=locale)} {big_unit}"
        return f"{first} {number(small, locale=locale)} {small_unit}" if small else first

    if seconds < 60:
        return f"{number(seconds, locale=locale)} s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return two(minutes, "min", seconds, "s")
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return two(hours, "h", minutes, "min")
    days, hours = divmod(hours, 24)
    return two(days, "d", hours, "h")


def model_name(name: str) -> str:
    """A model's name for people: the name alone, with no engine and no harness profile. Both
    harness:pi-lean/claude:claude-opus-5-6 and claude:claude-opus-5-6 read claude-opus-5-6. An engine alone, which a
    classifier may be, reads as it is. Nobody outside Configuration knows a harness profile, so every sentence,
    notice and label for people names a model through here."""
    # The one reader of a harness pair (config/ai_models.py), which imports this module.
    from meta_harness.config import ai_models

    _, model = ai_models.split(name)
    return model.partition(":")[2] or model


def listed(names: list[str]) -> str:
    """Names as a sentence lists them: "a", "a and b", "a, b and c"."""
    return " and ".join(part for part in (", ".join(names[:-1]), *names[-1:]) if part)


def _load_defaults() -> None:
    """Writes each kind of value once in the default locale and time zone, so Babel and zoneinfo read their files
    now, outside any workflow. A workflow writes only in the defaults, and the Temporal sandbox refuses a file
    opened while a workflow runs, so a value it writes comes from what is loaded here. The worker passes babel
    through the sandbox (run_service/worker.py), so a workflow uses this copy of it. It also writes a time with its
    zone named and a time in UTC, so the zone names and UTC load here. And it writes a time limit in words, as a
    sentence about a check that stopped says it inside a workflow (said.py CHECK_WORDS)."""
    moment = dt.datetime(2000, 1, 2, 3, 4, tzinfo=dt.timezone.utc)
    for places in (0, 2, 4):
        money(1234.5, places, locale=DEFAULT_LOCALE)
        number(1234.5, places, locale=DEFAULT_LOCALE)
    number(1234.5, locale=DEFAULT_LOCALE)
    percent(42, locale=DEFAULT_LOCALE)
    date_time(moment, locale=DEFAULT_LOCALE, zone=DEFAULT_TIME_ZONE)
    day(moment, now=moment + dt.timedelta(days=3), locale=DEFAULT_LOCALE, zone=DEFAULT_TIME_ZONE)
    date_time(moment, locale=DEFAULT_LOCALE, zone=DEFAULT_TIME_ZONE, zone_name=True)
    utc_time(moment)
    for length in (45, 600, 4000):
        duration(length, locale=DEFAULT_LOCALE)
        duration(length, words=True, locale=DEFAULT_LOCALE)
        duration(length, before_noun=True, locale=DEFAULT_LOCALE)


_load_defaults()
