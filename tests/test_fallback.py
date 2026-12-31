"""A setting with a safe default that is set badly falls back to it and says so (fallback.py, VL-14520)."""

from unittest.mock import Mock

import pytest

from meta_harness import environment, fallback
from meta_harness.planner import actions, needs


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})


def test_a_running_service_reports_its_effective_settings_every_five_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fallback, "_next_report", {})
    monkeypatch.setattr(fallback, "time", Mock(monotonic=Mock(side_effect=[1, 300, 301])))
    emit = Mock()
    fallback.report_if_due("run service", emit)
    emit.assert_called_once_with("settings_checked", {"service": "worker", "defaulted": []})
    fallback.defaulted("MH_TEST_SECONDS", "-1", 60, "positive")
    fallback.report_if_due("run service", emit)
    emit.assert_called_once()
    fallback.report_if_due("run service", emit)
    assert emit.call_count == 2
    emit.assert_called_with("settings_checked", fallback.checked("worker"))


def test_a_good_or_missing_setting_is_used_and_a_bad_one_falls_back_named_with_its_fix(monkeypatch, caplog):
    monkeypatch.delenv("MH_TEST_SECONDS", raising=False)
    assert fallback.seconds("MH_TEST_SECONDS", 60.0) == 60.0
    monkeypatch.setenv("MH_TEST_SECONDS", "0")
    assert fallback.seconds("MH_TEST_SECONDS", 60.0) == 0.0
    assert fallback.DEFAULTED == {}

    for bad in ("often", "-5", "nan", "inf"):
        monkeypatch.setenv("MH_TEST_SECONDS", bad)
        assert fallback.seconds("MH_TEST_SECONDS", 60.0) == 60.0, bad
    [found] = fallback.checked("planner")["defaulted"]
    assert found == {
        "setting": "MH_TEST_SECONDS",
        "value": "inf",
        "default": "60.0",
        "fix": "Set MH_TEST_SECONDS to a number of seconds, 0 or more, or remove it to keep 60.0, then restart the service",
    }
    assert "MH_TEST_SECONDS is 'inf'" in caplog.text


def test_an_address_that_is_no_web_address_falls_back_named_with_its_fix(monkeypatch):
    setting = environment.MH_SCHEDULER_URL
    monkeypatch.delenv(setting.name, raising=False)
    assert fallback.address(setting) == setting.default
    monkeypatch.setenv(setting.name, "http://10.0.0.4:9000")
    assert fallback.address(setting) == "http://10.0.0.4:9000"
    assert fallback.DEFAULTED == {}

    for bad in ("127.0.0.1:8304", "http://", "ftp://host", "http://host:port"):
        monkeypatch.setenv(setting.name, bad)
        assert fallback.address(setting) == setting.default, bad
    [found] = fallback.checked("worker")["defaulted"]
    assert (found["setting"], found["value"], found["default"]) == (setting.name, "http://host:port", setting.default)
    assert found["fix"].startswith("Set MH_SCHEDULER_URL to an address such as http://127.0.0.1:8304")


def test_each_services_newest_report_decides_what_needs_the_operator():
    class Events:
        def read(self, from_position=0, limit=500, before_position=None, **filters):
            assert filters == {"event_type": "settings_checked"}
            bad = {"setting": "MH_ADMISSION_SECONDS", "value": "x", "default": "3.0", "fix": "Set it"}
            return {
                "events": [
                    {"position": 1, "payload": {"service": "planner", "defaulted": [{**bad, "setting": "MH_A"}]}},
                    {"position": 2, "payload": {"service": "scheduler", "defaulted": [bad]}},
                    # The planner restarted with the setting fixed: its notice is gone.
                    {"position": 3, "payload": {"service": "planner", "defaulted": []}},
                ]
            }

    found = actions.for_settings(needs.settings_reports(Events()))

    assert [(n["action"], n["asks"], n["title"]) for n in found] == [
        ("fix_setting", "Fix a setting", "MH_ADMISSION_SECONDS")
    ]
    assert (
        found[0]["what"]
        == "MH_ADMISSION_SECONDS is set to 'x', which the scheduler cannot use, so it uses the default, 3.0. Set it."
    )


def test_a_setting_that_turns_system_health_off_says_so_plainly():
    """2026-12-05 the Overview said: System health.assignee is set to '""', which the planner can't use, so it
    uses the default, System health off. assignee isn't set yet."""
    report = {
        "service": "planner",
        "defaulted": [
            {
                "setting": "system_health.assignee",
                "value": '""',
                "default": actions.OFF_DEFAULT,
                "fix": "assignee isn't set yet. Fix it under Configuration, System health",
            }
        ],
    }
    [need] = actions.for_settings([report])
    assert need["what"] == ("System health is off: assignee isn't set yet. Fix it under Configuration, System health.")
    empty = {**report["defaulted"][0], "default": "3.0", "fix": "Set it"}
    [plain] = actions.for_settings([{"service": "planner", "defaulted": [empty]}])
    assert plain["what"].startswith("system_health.assignee is empty, which the planner cannot use")


def test_an_empty_setting_with_nothing_to_stand_in_says_what_it_leaves_undone_and_where_to_set_it(monkeypatch):
    """A Jira project with no pick-up status: no value to quote and no default to name, only what to set."""
    said = "The Jira project VL has no pick-up status. Choose one under Configuration, Issue trackers, Jira"
    sent: list[int] = []
    monkeypatch.setattr(fallback, "_resend", lambda: sent.append(1))

    assert fallback.unset("trackers.jira.projects.VL.pickup_status", said) is True
    assert fallback.unset("trackers.jira.projects.VL.pickup_status", said) is False, "told once"
    assert sent == [1]

    [need] = actions.for_settings([fallback.checked("planner")])

    assert need["what"] == f"{said}." and need["title"] == "trackers.jira.projects.VL.pickup_status"
    # Chosen in Issue trackers, which its button opens (actions.CHOOSE_PICKUP).
    assert (need["action"], need["asks"]) == ("choose_pickup", "Choose a pick-up status")
