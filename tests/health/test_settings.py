"""The sysadmin's System health settings: the shipped file passes, a bad safe value falls back, and any other
turns System health off with its reason, never stopping the planner (docs/specs/system-health.md, The settings)."""

import asyncio
import json
import subprocess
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
    monkeypatch.setattr(settings, "_LISTED", {})
    monkeypatch.setattr(settings, "_report", None)


def served(monkeypatch, document: dict, others: dict = OTHERS) -> None:
    """The planner reads this document and these other kinds."""
    monkeypatch.setattr(store, "current_document", lambda kind: document if kind == "system_health" else others[kind])


def test_the_shipped_file_holds_the_specs_defaults_and_passes(document):
    shipped = settings.shipped()
    assert shipped["suggestions"] is True and shipped["file_issues"] == "ask" and shipped["auto_start"] == "off"
    assert shipped["tracker"] == "jira" and shipped["issue_type"] == "Bug" and shipped["assignee"] == ""
    assert shipped["label"] == settings.SHIPPED_LABEL == "muxxy-sysadmin-system-health"
    assert not set(shipped) & set(settings.RETIRED)
    assert shipped["high"] == {"per_day": 20, "spread": 3, "hours": 6}
    assert rules.Lines() == rules.Lines(**shipped["high"])
    assert (shipped["monthly_budget"], shipped["starts_per_day"], shipped["level"]) == ("200.00", 3, "standard")
    assert settings.check(document, OTHERS) == []
    read = settings.read(document, OTHERS)
    assert read.lines == rules.Lines() and read.monthly_budget == Decimal("200.00") and read.project == "VL"
    assert read.level == "standard" and read.repo == "davecthomas/meta-harness"


def test_the_first_version_takes_the_trackers_default_project(monkeypatch):
    seen = {"trackers": TRACKERS, "repos": REPOS, "task_policy": POLICY}
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["tracker"], seeded["project"]) == ("jira", "VL")
    assert not set(seeded) & set(settings.RETIRED)
    assert settings.check(seeded, OTHERS) == []


def test_without_jira_the_first_version_uses_the_default_tracker(monkeypatch):
    seen = {"trackers": {"default": "github", "trackers": {"github": {}}}, "repos": {"repos": {}}, "task_policy": {}}
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["tracker"], seeded["project"]) == ("github", "")
    assert settings.check(seeded, seen) == []


def test_the_first_version_passes_with_no_default_project(monkeypatch):
    jira = {"site": "https://example.atlassian.net", "projects": {"VL": {}}}
    seen = {
        "trackers": {"default": "jira", "trackers": {"jira": jira}},
        "repos": REPOS,
        "task_policy": {"max_goal_usd": "10.00"},
    }
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["project"], seeded["issue_type"]) == ("", "Bug")
    assert settings.check(seeded, seen) == []
    # Health stays off until a project is picked, and says so.
    read = settings.read(seeded, seen)
    assert not read.enabled and any(r.startswith("project is not set") for r in read.off_because)


def test_the_deployments_files_make_settings_the_planner_starts_with(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    settings.check_settings()
    assert settings.current().suggestions is True
    # Nothing in the shipped file is bad; what it leaves unset keeps System health off and says so on Needs you.
    assert all("is not set yet" in fell["fix"] for fell in fallback.DEFAULTED.values()), fallback.DEFAULTED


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
        ("issue_type", {"issue_type": " Bug"}),
        ("label", {"label": "has space"}),
        ("assignee", {"assignee": "two\nlines"}),
        ("monthly_budget", {"monthly_budget": "lots"}),
        ("starts_per_day", {"starts_per_day": -1}),
        ("level", {"level": "chill"}),
        ("level", {"level": None}),
    ],
)
def test_any_other_bad_setting_turns_system_health_off_and_the_planner_starts(
    monkeypatch, document, name, change, caplog
):
    bad = {**document, "assignee": "acc-ana", **change}
    reasons = settings.check(bad, OTHERS)
    assert len(reasons) == 1 and reasons[0].startswith(f"{name} "), reasons
    served(monkeypatch, bad)
    settings.check_settings()  # never raises
    read = settings.current()
    assert not read.enabled and read.off_because == tuple(reasons)
    # Needs you lists it as a setting to fix, logged once at ERROR.
    recorded = fallback.DEFAULTED[f"system_health.{name}"]
    # It says one thing to do: its own remedy, else where the settings are.
    assert recorded["default"] == "System health off"
    assert sum(recorded["fix"].count(start) for start in settings.REMEDIES) == 1, recorded["fix"]
    logged = [r for r in caplog.records if r.levelname == "ERROR" and "System health is off" in r.getMessage()]
    assert len(logged) == 1 and logged[0].problem == "setup"


def test_a_fixed_setting_leaves_needs_you_and_the_report_is_sent_again(monkeypatch, document):
    sent = []
    settings.install_report(lambda: sent.append(dict(fallback.DEFAULTED)))
    served(monkeypatch, {**document, "assignee": "acc-ana", "level": "chill"})
    assert not settings.current().enabled and "system_health.level" in sent[-1]
    served(monkeypatch, {**document, "assignee": "acc-ana"})
    assert settings.current().enabled and "system_health.level" not in sent[-1]


def test_a_system_health_level_is_one_goals_use_and_a_bad_one_is_refused(document):
    for level in ("ask", "standard", "full"):
        assert settings.check({**document, "level": level}, OTHERS) == []
        assert settings.read({**document, "level": level}, OTHERS).level == level
    assert any("task policy offers" in r for r in settings.check({**document, "level": "yolo"}, OTHERS))
    assert any("level must be one of" in r for r in settings.check({**document, "level": "chill"}, OTHERS))


def test_a_document_with_a_removed_key_loads_and_a_save_drops_the_key(document):
    old = {
        **document,
        "repo": "o/gone",
        "goal_budget": "25.00",
        "goal_budget_mode": "block",
        "autonomy": "yolo",
        "auto_merge": True,
    }
    assert settings.check(old, OTHERS) == []
    read = settings.read(old, OTHERS)
    assert read.enabled is False and read.level == "standard" and read.repo == "davecthomas/meta-harness"
    assert settings.without_retired(old) == document


def test_main_shipped_file_loads_enabled_and_carries_the_old_autonomy(document):
    old = json.loads(
        subprocess.run(
            ["git", "show", "origin/main:config/system_health.json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    old = {k: v for k, v in old.items() if k != "level"}
    old = {**old, "autonomy": "standard", "project": document["project"], "assignee": "acc-ana"}
    assert settings.check(old, OTHERS) == []
    read = settings.read(old, OTHERS)
    assert read.level == "standard" and read.enabled is True
    assert settings.read({**old, "autonomy": "ask"}, OTHERS).level == "ask"
    assert settings.read({**old, "autonomy": "yolo"}, OTHERS).level == "standard"
    assert settings.without_retired(old)["level"] == "standard" and "autonomy" not in settings.without_retired(old)


def test_the_repo_is_the_registered_one_the_deployment_runs_from():
    assert settings.own_repo({"Davecthomas/Meta-Harness": {}, "o/r": {}}) == "Davecthomas/Meta-Harness"
    assert settings.own_repo({"o/r": {}}) == ""


def test_an_empty_project_issue_type_or_assignee_is_saved_and_keeps_health_off_until_set(document):
    empty = {**document, "project": "", "issue_type": "", "assignee": ""}
    assert settings.check(empty, OTHERS) == []
    read = settings.read(empty, OTHERS)
    assert not read.enabled and [r.split(" ")[0] for r in read.off_because] == [
        "project",
        "issue_type",
        "assignee",
    ]
    # A fresh deployment is never silently off: Needs you names each value to set.
    assert sorted(fallback.DEFAULTED) == [f"system_health.{n}" for n in ("assignee", "issue_type", "project")]
    assert all(
        fell["fix"].endswith("Fix it under Configuration, System health") for fell in fallback.DEFAULTED.values()
    )
    assert settings.read({**document, "assignee": "acc-ana"}, OTHERS).enabled


def test_the_health_page_says_why_health_is_off_in_one_short_sentence(document):
    # The page's sentence sits beside its button to the settings: what to set and what to fix, by name, no remedy.
    unset = settings.read({**document, "assignee": ""}, OTHERS)
    assert settings.stopped(unset) == "Muxxy files no issues until an assignee is set."
    both = settings.read({**document, "assignee": "", "project": "", "issue_type": ""}, OTHERS)
    assert settings.stopped(both) == "Muxxy files no issues until a project, an issue type and an assignee are set."
    one = settings.read({**document, "assignee": "acc-ana", "level": "chill"}, OTHERS)
    assert settings.stopped(one) == "Muxxy files no issues until the level setting is fixed."
    two = settings.read({**document, "assignee": "acc-ana", "project": "NOPE", "level": "chill"}, OTHERS)
    assert settings.stopped(two) == "Muxxy files no issues until 2 settings are fixed: project, level."
    mixed = settings.read({**document, "assignee": "", "level": "chill"}, OTHERS)
    assert settings.stopped(mixed) == "Muxxy files no issues until an assignee is set and the level setting is fixed."
    assert settings.stopped(settings.read({**document, "assignee": "acc-ana"}, OTHERS)) == ""


def test_each_reason_carries_one_remedy_its_own_or_where_the_settings_are(document):
    # Only a last sentence is a remedy: one mid-text is never cut.
    assert settings.split_remedy("repo o/gone is not registered. Pick one, or register it") == (
        "repo o/gone is not registered",
        "Pick one, or register it",
    )
    assert settings.split_remedy("a. Pick one. It is the most a goal spends") == (
        "a. Pick one. It is the most a goal spends",
        "",
    )
    assert settings.remedied("repo o/gone is not registered. Pick one") == "repo o/gone is not registered. Pick one"
    assert settings.remedied("assignee is not set yet") == f"assignee is not set yet. {settings.FIX}"
    # Joined, each reason keeps its own: the refusals name a remedy for every one.
    assert settings.off_saying(("assignee is not set yet", "repo o/gone is not registered. Pick one")) == (
        f"assignee is not set yet. {settings.FIX}; repo o/gone is not registered. Pick one"
    )
    settings.read({**document, "assignee": "", "project": "NOPE", "level": "chill"}, OTHERS)
    assert len(fallback.DEFAULTED) == 3
    for fell in fallback.DEFAULTED.values():
        assert sum(fell["fix"].count(start) for start in settings.REMEDIES) == 1, fell["fix"]


def test_the_log_line_that_turns_health_off_keeps_its_template(document, caplog):
    # A dismissal of the problem this line makes is kept by its signature, which its template is part of.
    settings.read({**document, "assignee": "acc-ana", "project": "NOPE"}, OTHERS)
    logged = [r for r in caplog.records if r.getMessage().startswith("System health is off")]
    assert [r.msg for r in logged] == ["System health is off: %s. %s"]
    assert logged[0].args[1].startswith("Pick one") and "Pick one" not in logged[0].args[0]


def test_a_setting_that_is_not_one_is_refused_at_save_and_ignored_at_startup(document):
    assert settings.check({**document, "colour": "red"}, OTHERS) == ["colour is not a System health setting. Remove it"]
    assert settings.read({**document, "colour": "red"}, OTHERS).level == "standard"


def test_the_kind_is_registered_with_its_seed_and_check():
    kind = kinds.KINDS["system_health"]
    assert kind.title == "System health"
    assert kind.check({"suggestions": "x"}, {}) and json.loads(
        (REPO_ROOT / "config" / "system_health.json").read_text()
    )


class Tracker:
    def __init__(self, lists: dict, fails: Exception | None = None) -> None:
        self.lists, self.fails, self.asked = lists, fails, []

    async def choices(self, setting: str, scope: dict | None = None) -> list[dict]:
        self.asked.append((setting, scope))
        if self.fails:
            raise self.fails
        return [{"value": v, "label": v} for v in self.lists.get(setting, [])]


class Trackers:
    def __init__(self, tracker: Tracker) -> None:
        self.tracker = tracker

    def adapter(self, scheme: str) -> Tracker:
        return self.tracker


def test_a_name_the_tracker_does_not_list_turns_system_health_off_in_the_background(monkeypatch, document):
    chosen = {**document, "assignee": "acc-gone"}
    served(monkeypatch, chosen)
    tracker = Tracker({"issue_type": ["Bug", "Task"], "assignee": ["acc-ana"]})
    asyncio.run(settings.check_lists(Trackers(tracker)))  # never raises
    assert {("issue_type", ("project", "VL")), ("assignee", ("project", "VL"))} == {
        (name, tuple(scope.items())[0]) for name, scope in tracker.asked
    }
    read = settings.current()
    assert not read.enabled and "assignee acc-gone is not one VL lists. Pick one from the list" in read.off_because
    assert "system_health.assignee" in fallback.DEFAULTED
    # Another name saved since is not held to the list's answer about the old one.
    served(monkeypatch, {**document, "assignee": "acc-ana"})
    assert settings.current().enabled


def test_a_list_the_tracker_cannot_give_leaves_system_health_as_it_was(monkeypatch, document, caplog):
    from meta_harness.trackers.base import TrackerError

    served(monkeypatch, {**document, "assignee": "acc-ana"})
    asyncio.run(settings.check_lists(Trackers(Tracker({}, fails=TimeoutError("Jira did not answer")))))
    outage = [r for r in caplog.records if "could not read" in r.getMessage()]
    assert outage and not hasattr(outage[0], "problem"), "an outage is not marked setup"
    asyncio.run(settings.check_lists(Trackers(Tracker({}, fails=TrackerError("no project VL", retryable=False)))))
    assert any(r.problem == "setup" for r in caplog.records if "could not be checked" in r.getMessage())
    # A tracker that keeps no such list (GitHub has no issue types) checks nothing either.
    asyncio.run(settings.check_lists(Trackers(Tracker({"assignee": ["acc-ana"]}))))
    assert settings.current().enabled
