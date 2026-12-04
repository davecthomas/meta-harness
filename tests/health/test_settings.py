"""The sysadmin's System health settings: the shipped file passes, a bad safe value falls back, any other stops the
planner naming it (docs/specs/system-health.md, The settings)."""

import asyncio
import json
from decimal import Decimal

import pytest

from meta_harness import fallback
from meta_harness.config import kinds, store
from meta_harness.health import rules, settings
from meta_harness.run_service.paths import REPO_ROOT

TRACKERS = {
    "default": "jira",
    "trackers": {
        "github": {},
        "jira": {"site": "https://example.atlassian.net", "default_project": "VL", "projects": {"VL": {}, "OPS": {}}},
    },
}
REPOS = {"repos": {"davecthomas/meta-harness": {}, "o/r": {}}}
POLICY = {"max_goal_usd": "100.00"}
OTHERS = {"trackers": TRACKERS, "repos": REPOS, "task_policy": POLICY}


@pytest.fixture
def document() -> dict:
    return {**settings.shipped(), "project": "VL"}


@pytest.fixture(autouse=True)
def no_fallbacks(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})


def test_the_shipped_file_holds_the_specs_defaults_and_passes(document):
    shipped = settings.shipped()
    assert shipped["suggestions"] is True and shipped["file_issues"] == "ask" and shipped["auto_start"] == "off"
    assert shipped["tracker"] == "jira" and shipped["issue_type"] == "Bug" and shipped["assignee"] == ""
    assert shipped["label"] == settings.SHIPPED_LABEL == "muxxy-sysadmin-system-health"
    assert shipped["repo"] == "davecthomas/meta-harness"
    assert shipped["high"] == {"per_day": 20, "spread": 3, "hours": 6}
    assert rules.Lines() == rules.Lines(**shipped["high"])
    assert (shipped["goal_budget"], shipped["goal_budget_mode"], shipped["monthly_budget"]) == (
        "25.00",
        "block",
        "200.00",
    )
    assert (shipped["starts_per_day"], shipped["autonomy"], shipped["auto_merge"]) == (3, "standard", False)
    assert settings.check(document, OTHERS) == []
    read = settings.read(document, OTHERS)
    assert read.lines == rules.Lines() and read.goal_budget == Decimal("25.00") and read.project == "VL"


def test_the_first_version_takes_the_trackers_default_project_and_a_registered_repo(monkeypatch):
    seen = {"trackers": TRACKERS, "repos": REPOS}
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["tracker"], seeded["project"], seeded["repo"]) == ("jira", "VL", "davecthomas/meta-harness")
    assert settings.check(seeded, OTHERS) == []


def test_without_jira_or_the_repo_the_first_version_uses_the_default_tracker_and_no_repo_yet(monkeypatch):
    seen = {"trackers": {"default": "github", "trackers": {"github": {}}}, "repos": {"repos": {}}}
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["tracker"], seeded["project"], seeded["repo"]) == ("github", "", "")
    assert settings.check(seeded, seen) == []


def test_the_deployments_files_make_settings_the_planner_starts_with(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    settings.check_settings()
    assert settings.current().suggestions is True
    assert not fallback.DEFAULTED


@pytest.mark.parametrize(
    ("name", "change", "default"),
    [
        ("suggestions", {"suggestions": "yes"}, True),
        ("file_issues", {"file_issues": "always"}, "ask"),
        ("high.per_day", {"high": {"per_day": 0, "spread": 3, "hours": 6}}, 20),
        ("high.spread", {"high": {"per_day": 20, "spread": "3", "hours": 6}}, 3),
        ("high.hours", {"high": {"per_day": 20, "spread": 3, "hours": -1}}, 6),
    ],
)
def test_a_bad_safe_setting_falls_back_and_is_recorded_once(document, name, change, default):
    bad = {**document, **change}
    assert [r for r in settings.check(bad, OTHERS) if r.startswith(f"{name} ")], "the save refuses it"
    read = settings.read(bad, OTHERS)
    value = getattr(read.lines, name.split(".")[1]) if name.startswith("high.") else getattr(read, name)
    assert value == default
    assert f"system_health.{name}" in fallback.DEFAULTED
    calls = []
    settings.read(bad, OTHERS, defaulted=lambda *args: calls.append(args) or args[2])
    assert calls and calls[0][0] == name


def test_a_bad_value_is_logged_once_per_process(document, caplog):
    bad = {**document, "suggestions": "yes"}
    settings.read(bad, OTHERS)
    settings.read(bad, OTHERS)
    logged = [r for r in caplog.records if "system_health.suggestions" in r.getMessage()]
    assert len(logged) == 1 and logged[0].problem == "setup"


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("auto_start", {"auto_start": "all"}),
        ("tracker", {"tracker": "linear"}),
        ("project", {"project": "NOPE"}),
        ("project", {"project": ""}),
        ("issue_type", {"issue_type": ""}),
        ("label", {"label": "has space"}),
        ("assignee", {"assignee": "two\nlines"}),
        ("repo", {"repo": "o/unregistered"}),
        ("goal_budget", {"goal_budget": "150.00"}),
        ("goal_budget", {"goal_budget": "0"}),
        ("goal_budget_mode", {"goal_budget_mode": "warn"}),
        ("monthly_budget", {"monthly_budget": "lots"}),
        ("starts_per_day", {"starts_per_day": -1}),
        ("autonomy", {"autonomy": "full"}),
        ("autonomy", {"autonomy": "yolo"}),
        ("auto_merge", {"auto_merge": "on"}),
    ],
)
def test_any_other_bad_setting_stops_the_planner_naming_it(document, name, change):
    bad = {**document, **change}
    reasons = settings.check(bad, OTHERS)
    assert len(reasons) == 1 and reasons[0].startswith(f"{name} "), reasons
    with pytest.raises(settings.SettingsError) as raised:
        settings.read(bad, OTHERS)
    assert raised.value.reasons == reasons
    assert "Configuration, System health" in str(raised.value)
    assert not fallback.DEFAULTED


def test_the_goal_budget_is_held_to_the_task_policys_ceiling(document):
    assert settings.check({**document, "goal_budget": "50.00"}, {**OTHERS, "task_policy": {"max_goal_usd": "40.00"}})
    assert settings.check({**document, "goal_budget": "50.00"}, OTHERS) == []


def test_an_empty_assignee_or_repo_does_not_stop_the_planner(document):
    assert settings.check({**document, "assignee": "", "repo": ""}, OTHERS) == []


def test_a_setting_that_is_not_one_is_refused_at_save_and_ignored_at_startup(document):
    assert settings.check({**document, "colour": "red"}, OTHERS) == ["colour is not a System health setting. Remove it"]
    assert settings.read({**document, "colour": "red"}, OTHERS).autonomy == "standard"


def test_the_kind_is_registered_with_its_seed_and_check():
    kind = kinds.KINDS["system_health"]
    assert kind.title == "System health"
    assert kind.check({"suggestions": "x"}, {}) and json.loads(
        (REPO_ROOT / "config" / "system_health.json").read_text()
    )


class Tracker:
    def __init__(self, lists: dict, fails: bool = False) -> None:
        self.lists, self.fails, self.asked = lists, fails, []

    async def choices(self, setting: str, scope: dict | None = None) -> list[dict]:
        self.asked.append((setting, scope))
        if self.fails:
            raise RuntimeError("Jira did not answer")
        return [{"value": v, "label": v} for v in self.lists.get(setting, [])]


class Trackers:
    def __init__(self, tracker: Tracker) -> None:
        self.tracker = tracker

    def adapter(self, scheme: str) -> Tracker:
        return self.tracker


def test_a_name_the_tracker_does_not_list_stops_the_planner(document):
    chosen = settings.read({**document, "assignee": "acc-gone"}, OTHERS)
    tracker = Tracker({"issue_type": ["Bug", "Task"], "assignee": ["acc-ana"]})
    with pytest.raises(settings.SettingsError, match="assignee acc-gone is not one VL lists"):
        asyncio.run(settings.check_lists(Trackers(tracker), chosen))
    assert ("issue_type", {"project": "VL"}) in tracker.asked


def test_a_list_the_tracker_cannot_give_does_not_stop_the_planner(document, caplog):
    chosen = settings.read({**document, "assignee": "acc-ana"}, OTHERS)
    asyncio.run(settings.check_lists(Trackers(Tracker({}, fails=True)), chosen))
    assert any(r.problem == "setup" for r in caplog.records if "could not be checked" in r.getMessage())
    # A tracker that keeps no such list (GitHub has no issue types) checks nothing either.
    asyncio.run(settings.check_lists(Trackers(Tracker({"assignee": ["acc-ana"]})), chosen))
