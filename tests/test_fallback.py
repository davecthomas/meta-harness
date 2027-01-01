"""A setting with a safe default that is set badly falls back to it and says so (fallback.py, VL-14520)."""

import ast
from collections.abc import Callable, Iterable
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from meta_harness import cli, environment, fallback
from meta_harness.planner import actions, needs


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)


ENTRY = {"setting": "MH_ROOM", "value": "9", "default": "4", "fix": "Set it"}


@pytest.mark.parametrize(
    ("change", "left"),
    [
        (lambda: fallback.defaulted("MH_TEST_SECONDS", "-1", 60, "positive"), ["MH_EARLY", "MH_TEST_SECONDS"]),
        (lambda: fallback.defaulted("MH_EARLY", "-2", 60, "positive"), ["MH_EARLY"]),
        (lambda: fallback.note("MH_ROOM", ENTRY), ["MH_EARLY", "MH_ROOM"]),
        (lambda: fallback.unset("trackers.jira", "Choose one"), ["MH_EARLY", "trackers.jira"]),
        (lambda: fallback.clear("MH_EARLY"), []),
    ],
    ids=["a new bad setting", "another bad value", "noted", "found empty", "fixed"],
)
def test_a_service_sends_its_settings_once_as_it_starts_and_once_for_each_change(
    change: Callable[[], object], left: list[str]
) -> None:
    emit = Mock()
    fallback.defaulted("MH_EARLY", "-1", 60, "positive")
    emit.assert_not_called()

    fallback.report("run service", emit)
    early = {"setting": "MH_EARLY", "value": "-1", "default": "60"}
    emit.assert_called_once_with(
        "settings_checked",
        {"service": "worker", "defaulted": [{**early, "fix": fallback.DEFAULTED["MH_EARLY"]["fix"]}]},
    )

    change()
    assert emit.call_count == 2
    kind, sent = emit.call_args.args
    assert kind == "settings_checked" and [entry["setting"] for entry in sent["defaulted"]] == left
    change()
    assert emit.call_count == 2, "the same again is no change"


def test_a_report_that_cannot_be_sent_is_logged_and_the_service_runs(caplog: pytest.LogCaptureFixture) -> None:
    fallback.report("planner", Mock(side_effect=RuntimeError("the outbox is closed")))
    assert caplog.messages == ["could not send the settings report again: the outbox is closed"]


SRC = Path(fallback.__file__).parent


def _senders(files: Iterable[tuple[str, str]]) -> list[str]:
    """Each place in these files, a name and a text each, that sends a service's settings or starts that."""
    found = []
    for file, text in files:
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func)
            first = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
            emits = called.endswith("emit") and first == "settings_checked"
            if emits or called.endswith(("fallback.report", ".report_settings")):
                found.append(f"{file}: {called}")
    return sorted(found)


def test_one_place_sends_a_services_settings_and_no_pass_does() -> None:
    """A service with a send of its own, or a pass that repeats one, sent every service's settings every five minutes,
    and each made every admin's page read the needs again (1,206 per day in production)."""
    found = _senders((str(p.relative_to(SRC)), p.read_text(encoding="utf-8")) for p in sorted(SRC.rglob("*.py")))
    assert found == ["fallback.py: emit", "problems.py: fallback.report", "problems.py: reporter.report_settings"]
    timer = """
async def turn() -> None:
    self._emit("settings_checked", fallback.checked("planner"))
    fallback.report("planner", events.emit)
"""
    assert _senders([("new.py", timer)]) == ["new.py: fallback.report", "new.py: self._emit"]


def test_the_planner_reads_its_own_settings_before_it_starts_so_its_first_report_names_a_bad_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meta_harness.planner import service

    found: list[set[str]] = []
    monkeypatch.setenv("MH_SUPERVISOR_SECONDS", "often")
    monkeypatch.setenv("MH_COSTS_HARVEST_SECONDS", "daily")
    monkeypatch.setattr(cli, "_check_event_key", lambda: None)
    monkeypatch.setattr(cli, "_planner_parts", lambda: (Mock(), Mock(), Mock()))
    monkeypatch.setattr(cli, "_serve_logs", lambda name: None)
    monkeypatch.setattr(service, "create_app", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(cli, "_run", lambda *args: found.append(set(fallback.DEFAULTED)))
    served = CliRunner().invoke(cli.main, ["planner", "serve"])
    assert served.exit_code == 0, served.output
    assert found == [{"MH_SUPERVISOR_SECONDS", "MH_COSTS_HARVEST_SECONDS"}]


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
            bad = {"setting": "MH_TASKS_URL", "value": "x", "default": "http://127.0.0.1:8302", "fix": "Set it"}
            return {
                "events": [
                    {"position": 1, "payload": {"service": "planner", "defaulted": [{**bad, "setting": "MH_A"}]}},
                    {"position": 2, "payload": {"service": "scheduler", "defaulted": [bad]}},
                    # The planner restarted with the setting fixed: its notice is gone.
                    {"position": 3, "payload": {"service": "planner", "defaulted": []}},
                ]
            }

    found = actions.for_settings(needs.settings_reports(Events()))

    assert [(n["action"], n["asks"], n["title"]) for n in found] == [("fix_setting", "Fix a setting", "MH_TASKS_URL")]
    assert (
        found[0]["what"] == "MH_TASKS_URL is set to 'x', which the scheduler cannot use, so it uses the default, "
        "http://127.0.0.1:8302. Set it."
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
