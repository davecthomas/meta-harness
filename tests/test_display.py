"""Numbers, money, dates and times read one way in every message, in the locale and the time zone the Advanced settings
name (display.py). No database is needed: a reader with none gets the defaults."""

import datetime as dt
from decimal import Decimal

import pytest

from meta_harness import display, fallback
from meta_harness.config import advanced, store

# 21:04 UTC on Dec 18, 2026 is 3:04 PM in Chicago and 22:04 in Berlin.
MOMENT = dt.datetime(2026, 12, 18, 21, 4, 5, tzinfo=dt.timezone.utc)
NBSP = "\xa0"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Each test reads the settings anew, with none fallen back."""
    monkeypatch.setattr(display, "_held", None)
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: None)


def _settings(monkeypatch, document: dict) -> list[str]:
    """Makes the services read this Advanced document, and returns the kinds each read asked for."""
    asked: list[str] = []

    def current(kind: str) -> dict:
        asked.append(kind)
        return document if kind == "advanced" else {}

    # display.py reads settled (store.settled_document), so a caller holding a seed never waits on it.
    monkeypatch.setattr(store, "settled_document", current)
    return asked


@pytest.mark.parametrize(
    ("locale", "shown"),
    [
        ("en-US", ["$1,234.57", "-$5.00", "$0.0123", "$1,235", "1,234", "0.51", "42%"]),
        (
            "de-DE",
            [f"1.234,57{NBSP}$", f"-5,00{NBSP}$", f"0,0123{NBSP}$", f"1.235{NBSP}$", "1.234", "0,51", f"42{NBSP}%"],
        ),
    ],
)
def test_money_and_numbers_read_in_the_locale_and_the_currency_is_always_us_dollars(locale, shown):
    assert [
        display.money("1234.565", locale=locale),
        display.money(-5, locale=locale),
        display.money_small("0.01234", locale=locale),
        display.money_whole("1234.5", locale=locale),
        display.number(1234, locale=locale),
        display.number("0.505", locale=locale),
        display.percent(42, locale=locale),
    ] == shown


def test_amounts_round_half_up_and_nothing_is_zero():
    assert display.money("0.005") == "$0.01" and display.money("31.3457854") == "$31.35"
    assert display.money(Decimal("30.0000")) == "$30.00" and display.money(10) == "$10.00"
    assert display.money("2512.5") == "$2,512.50" and display.money_small("0.0034836") == "$0.0035"
    assert display.money(None) == "$0.00" and display.money_small(None) == "$0.0000"
    assert display.money_small("0.00005") == "$0.0001" and display.money_whole("2.5") == "$3"
    assert display.percent("12.5") == "13%" and display.number(2.5) == "2.5"
    with pytest.raises(ArithmeticError):
        display.money("lots")


@pytest.mark.parametrize(
    ("locale", "zone", "shown"),
    [
        ("en-US", "America/Chicago", ["Dec 18, 2026", "3:04 PM", "Dec 18, 2026, 3:04 PM"]),
        ("de-DE", "Europe/Berlin", ["18.12.2026", "22:04", "18.12.2026, 22:04"]),
    ],
)
def test_dates_and_times_read_in_the_locale_and_the_time_zone(locale, zone, shown):
    assert [
        display.date(MOMENT, locale=locale, zone=zone),
        display.time(MOMENT, locale=locale, zone=zone),
        display.date_time(MOMENT, locale=locale, zone=zone),
    ] == shown


@pytest.mark.parametrize(
    ("locale", "zone", "shown"),
    [
        ("en-US", "America/Chicago", ["3:04 PM CST", "Dec 18, 2026, 3:04 PM CST"]),
        ("de-DE", "Europe/Berlin", ["22:04 MEZ", "18.12.2026, 22:04 MEZ"]),
        ("en-US", "UTC", ["9:04 PM UTC", "Dec 18, 2026, 9:04 PM UTC"]),
        # en-US has no abbreviation for Berlin's zone, so the zone is its offset from GMT.
        ("en-US", "Europe/Berlin", ["10:04 PM GMT+01:00", "Dec 18, 2026, 10:04 PM GMT+01:00"]),
    ],
)
def test_text_for_a_reader_in_an_unknown_time_zone_names_the_zone(locale, zone, shown):
    assert [
        display.time(MOMENT, locale=locale, zone=zone, zone_name=True),
        display.date_time(MOMENT, locale=locale, zone=zone, zone_name=True),
    ] == shown
    summer = MOMENT.replace(month=7)
    assert display.time(summer, zone="America/Chicago", zone_name=True) == "4:04 PM CDT", "daylight time is named"


def test_a_time_served_with_until_reads_in_utc_on_the_24_hour_clock_whatever_the_settings(monkeypatch):
    _settings(monkeypatch, {"locale": "de-DE", "time_zone": "Europe/Berlin"})
    assert display.utc_time(MOMENT) == "21:04 UTC", "the console finds this form and shows the reader's own time"
    assert display.utc_time("2026-12-18T03:04:05-06:00") == "09:04 UTC"


def test_iso_text_and_a_time_with_no_zone_are_read_as_utc():
    assert display.date_time("2026-12-18T21:04:05Z") == "Dec 18, 2026, 3:04 PM"
    assert display.date_time("2026-12-18T21:04:05") == "Dec 18, 2026, 3:04 PM"
    assert display.date("2026-12-18") == "Dec 18, 2026", "a day alone is that day in any time zone"
    # Past midnight in UTC, still the day before in Chicago.
    assert display.date("2026-12-19T03:00:00+00:00") == "Dec 18, 2026"


@pytest.mark.parametrize("locale", ["en-US", "de-DE"])
def test_a_day_and_a_time_read_as_a_person_says_when(locale):
    def said(now: dt.datetime) -> str:
        return display.day_time(MOMENT, now=now, locale=locale)

    time = display.time(MOMENT, locale=locale)
    assert said(MOMENT) == f"Today, {time}"
    assert said(MOMENT + dt.timedelta(days=1)) == f"Yesterday, {time}"
    assert said(MOMENT + dt.timedelta(days=3)) == {"en-US": f"Dec 18, {time}", "de-DE": f"18. Dez., {time}"}[locale]
    # The same moment is an hour later on the clock one time zone to the east.
    assert display.day_time(MOMENT, now=MOMENT, locale="en-US", zone="America/New_York") == "Today, 4:04 PM"
    assert display.day_time(MOMENT, now=MOMENT, locale="en-US", zone="America/Chicago") == "Today, 3:04 PM"


@pytest.mark.parametrize("locale", ["en-US", "de-DE"])
def test_a_day_reads_today_yesterday_or_its_date(locale):
    def day(now: dt.datetime) -> str:
        return display.day(MOMENT, now=now, locale=locale)

    assert day(MOMENT) == "Today"
    assert day(MOMENT + dt.timedelta(days=1)) == "Yesterday"
    assert day(MOMENT + dt.timedelta(days=3)) == {"en-US": "Dec 18", "de-DE": "18. Dez."}[locale]
    assert day(MOMENT + dt.timedelta(days=30)) == {"en-US": "Dec 18, 2026", "de-DE": "18.12.2026"}[locale], (
        "a day of another year shows its year"
    )


def test_today_is_the_day_in_the_time_zone():
    evening = dt.datetime(2026, 12, 19, 3, 0, tzinfo=dt.timezone.utc)
    assert display.day(MOMENT, now=evening) == "Today", "9 PM in Chicago is still Dec 18"
    assert display.day(MOMENT, now=evening, zone="Europe/Berlin") == "Yesterday"


@pytest.mark.parametrize("locale", ["en-US", "de-DE"])
def test_ago_says_how_long_ago_in_words(locale):
    def ago(**since) -> str:
        return display.ago(MOMENT, now=MOMENT + dt.timedelta(**since), locale=locale)

    assert ago(seconds=20) == "just now" and ago(seconds=-60) == "just now"
    assert ago(minutes=1) == "1 minute ago" and ago(minutes=5) == "5 minutes ago"
    assert ago(hours=1) == "1 hour ago" and ago(hours=3) == "3 hours ago"
    assert ago(days=2) == "2 days ago"
    assert ago(days=1200) == {"en-US": "1,200 days ago", "de-DE": "1.200 days ago"}[locale]


@pytest.mark.parametrize("locale", ["en-US", "de-DE"])
def test_a_duration_reads_in_its_two_largest_units(locale):
    def duration(**length) -> str:
        return display.duration(dt.timedelta(**length), locale=locale)

    assert display.duration(45, locale=locale) == "45 s" and display.duration(0.4, locale=locale) == "0 s"
    assert duration(minutes=2, seconds=30) == "2 min 30 s" and duration(minutes=2) == "2 min"
    assert duration(hours=3, minutes=5) == "3 h 5 min" and duration(days=2, hours=4) == "2 d 4 h"
    assert duration(days=1500) == {"en-US": "1,500 d", "de-DE": "1.500 d"}[locale]


@pytest.mark.parametrize("locale", ["en-US", "de-DE"])
def test_a_duration_in_words_is_one_unit_spelled_out(locale):
    assert display.duration(45, words=True, locale=locale) == "45 seconds"
    assert display.duration(1, words=True, locale=locale) == "1 second"
    assert display.duration(60, words=True, locale=locale) == "1 minute"
    assert display.duration(600, words=True, locale=locale) == "10 minutes"
    assert display.duration(150, words=True, locale=locale) == "3 minutes", "whole minutes, rounded half up"
    assert display.duration(600, before_noun=True, locale=locale) == "10-minute"
    assert display.duration(30, before_noun=True, locale=locale) == "30-second"
    assert (
        display.duration(90_000, words=True, locale=locale)
        == {"en-US": "1,500 minutes", "de-DE": "1.500 minutes"}[locale]
    )


def test_every_value_reads_in_the_locale_and_the_time_zone_the_advanced_settings_name(monkeypatch):
    _settings(monkeypatch, {"locale": "de-DE", "time_zone": "Europe/Berlin"})
    assert display.settings() == ("de-DE", "Europe/Berlin")
    assert display.money(1234.5) == f"1.234,50{NBSP}$"
    assert display.date_time(MOMENT) == "18.12.2026, 22:04"


def test_with_no_setting_or_no_database_the_defaults_apply(monkeypatch):
    _settings(monkeypatch, {})
    assert display.settings() == ("en-US", "America/Chicago")

    def down(kind: str) -> dict:
        raise RuntimeError("the database is down")

    monkeypatch.setattr(display, "_held", None)
    monkeypatch.setattr(store, "current_document", down)
    assert display.settings() == ("en-US", "America/Chicago")
    assert display.money(1234.5) == "$1,234.50"


def test_a_stored_value_off_the_list_reads_as_the_default_and_needs_the_operator(monkeypatch):
    _settings(monkeypatch, {"locale": "xx-NOPE", "time_zone": "Mars/Base"})
    assert display.settings() == ("en-US", "America/Chicago")
    assert {"advanced.locale", "advanced.time_zone"} <= set(fallback.DEFAULTED)
    assert "Number and date format" in fallback.DEFAULTED["advanced.locale"]["fix"]


def test_one_read_of_the_settings_lasts_a_few_seconds(monkeypatch):
    asked = _settings(monkeypatch, {"locale": "de-DE"})
    clock = [100.0]
    monkeypatch.setattr(display, "monotonic", lambda: clock[0])
    for _ in range(50):
        display.money(1)
    reads = len(asked)
    assert reads == 2, "one read of each setting, not one per value"
    clock[0] += display.HELD_SECONDS + 1
    display.money(1)
    assert len(asked) == reads + 2, "read again once the last read is old"


def test_a_workflow_writes_with_the_defaults_and_reads_no_setting(monkeypatch):
    asked = _settings(monkeypatch, {"locale": "de-DE"})
    monkeypatch.setattr(display.workflow, "in_workflow", lambda: True)
    assert display.money(1234.5) == "$1,234.50"
    assert asked == []


def test_the_choices_are_bcp_47_tags_and_iana_time_zones():
    tags, zones = display.locales(), display.time_zones()
    assert {"en-US", "de-DE", "sr-Latn-RS"} <= set(tags) and not [tag for tag in tags if "_" in tag]
    assert "root" not in tags and tags == sorted(tags)
    assert {"America/Chicago", "Europe/Berlin", "UTC"} <= set(zones) and zones == sorted(zones)
    assert advanced.check({"locale": "de-DE", "time_zone": "Europe/Berlin"}) == []
    assert advanced.check({"locale": "de_DE"}) == [
        'locale must be a value from its list on the Advanced tab, such as "en-US"'
    ]


def test_a_value_is_written_in_the_defaults_when_the_settings_cannot_be_read(monkeypatch):
    """A settings read that raises, as one does while a test swaps advanced.SETTINGS for a list without the display
    settings, never stops a value being written. The failed read is not held, so the next value reads them again."""
    from meta_harness.config import advanced

    monkeypatch.setattr(advanced, "SETTINGS", {})
    assert display.settings() == (display.DEFAULT_LOCALE, display.DEFAULT_TIME_ZONE)
    assert display.money_whole(1234) == "$1,234"
    assert display._held is None

    asked: list[str] = []

    def answered(key: str, *, settled: bool = False) -> str:
        asked.append(key)
        return {"locale": "de-DE", "time_zone": "Europe/Berlin"}[key]

    monkeypatch.setattr(advanced, "value", answered)
    assert display.settings() == ("de-DE", "Europe/Berlin")
    assert asked == ["locale", "time_zone"]
