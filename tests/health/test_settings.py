"""The sysadmin's System health settings: the shipped file passes, a bad safe value falls back, and any other
turns System health off with its reason, never stopping the planner, except a bad level, which stops it
(docs/technical-design.md, The settings)."""

import asyncio
import json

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
REPOS = {"repos": {"davecthomas/Meta-Harness": {}, "o/r": {}}}
OTHERS = {"trackers": TRACKERS, "repos": REPOS}
# The real read of the checkout's remote, which every other test replaces.
ORIGIN = settings.origin


@pytest.fixture
def document() -> dict:
    return {**settings.shipped(), "project": "VL"}


@pytest.fixture(autouse=True)
def no_fallbacks(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(settings, "_LISTED", {})
    monkeypatch.setattr(settings, "_MATCHED", {})
    monkeypatch.setattr(settings, "_report", None)


@pytest.fixture(autouse=True)
def runs_from(monkeypatch):
    """The deployment runs from a clone of Muxxy's own repo."""
    monkeypatch.setattr(settings, "origin", lambda: "davecthomas/meta-harness")


def served(monkeypatch, document: dict, others: dict = OTHERS) -> None:
    """The planner reads this document and these other kinds."""
    monkeypatch.setattr(store, "current_document", lambda kind: document if kind == "system_health" else others[kind])


def test_the_shipped_file_holds_the_specs_defaults_and_passes(document):
    shipped = settings.shipped()
    assert shipped["suggestions"] is True and shipped["file_issues"] == "ask" and shipped["auto_start"] == "off"
    assert shipped["tracker"] == "jira" and shipped["issue_type"] == "Bug" and shipped["assignee"] == ""
    # The label is no setting: every issue System health files carries the one label, unless it waits for a sysadmin.
    assert "label" not in shipped and settings.LABEL == "muxxy:system-health"
    assert shipped["high"] == {"per_day": 20, "spread": 3, "hours": 6}
    assert rules.Lines() == rules.Lines(**shipped["high"])
    assert (shipped["monthly_budget"], shipped["level"]) == ("200.00", "standard")
    # What the system already holds is not repeated: the repo, the goal's budget, and autonomy and auto_merge.
    assert not set(shipped) & settings.REMOVED
    assert settings.check(document, OTHERS) == []
    read = settings.read(document, OTHERS)
    assert read.lines == rules.Lines() and read.level == "standard" and read.project == "VL"
    # The repo a fix goes to is the one the deployment runs from, as the registry spells it.
    assert read.repo == "davecthomas/Meta-Harness"


def test_the_first_version_takes_the_trackers_default_project(monkeypatch):
    seen = {"trackers": TRACKERS, "repos": REPOS}
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["tracker"], seeded["project"]) == ("jira", "VL")
    assert settings.check(seeded, OTHERS) == []


def test_without_jira_the_first_version_uses_the_default_tracker(monkeypatch):
    seen = {"trackers": {"default": "github", "trackers": {"github": {}}}, "repos": {"repos": {}}}
    monkeypatch.setattr(store, "settled_document", lambda kind: seen[kind])
    seeded = settings.seed()
    assert (seeded["tracker"], seeded["project"]) == ("github", "")
    assert settings.check(seeded, seen) == []


def test_the_first_version_passes_with_no_default_project(monkeypatch):
    jira = {"site": "https://example.atlassian.net", "projects": {"VL": {}}}
    seen = {"trackers": {"default": "jira", "trackers": {"jira": jira}}, "repos": REPOS}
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
    # Nothing in the shipped file is bad; what it leaves unset keeps System health off and says so on Needs you, as
    # does the shipped registry, which holds no repo, so not Muxxy's own.
    assert all(
        "is not set yet" in fell["fix"] or fell["setting"] == "system_health.own_repo"
        for fell in fallback.DEFAULTED.values()
    ), fallback.DEFAULTED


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
        ("assignee", {"assignee": "two\nlines"}),
        ("monthly_budget", {"monthly_budget": "lots"}),
        ("monthly_budget", {"monthly_budget": "1000.01"}),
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
    served(monkeypatch, {**document, "assignee": "acc-ana", "auto_start": "all"})
    assert not settings.current().enabled and "system_health.auto_start" in sent[-1]
    served(monkeypatch, {**document, "assignee": "acc-ana"})
    assert settings.current().enabled and "system_health.auto_start" not in sent[-1]


@pytest.mark.parametrize("level", ["ask", "standard", "full", "yolo"])
def test_the_level_is_one_on_the_scale_every_goal_uses(document, level):
    chosen = {**document, "assignee": "acc-ana", "level": level}
    assert settings.check(chosen, OTHERS) == []
    read = settings.read(chosen, OTHERS)
    assert read.enabled and read.level == level


def test_a_bad_level_is_refused_at_save_and_stops_the_planner_naming_it(monkeypatch, document):
    bad = {**document, "assignee": "acc-ana", "level": "turbo"}
    reasons = settings.check(bad, OTHERS)
    assert len(reasons) == 1 and reasons[0].startswith("level ") and "full (Assertive)" in reasons[0], reasons
    served(monkeypatch, bad)
    with pytest.raises(RuntimeError, match=r"system_health\.level: level must be one of"):
        settings.check_settings()
    assert not settings.current().enabled


def test_a_stored_document_with_a_removed_key_loads_and_ignores_it(monkeypatch, document):
    old = {
        **document,
        "assignee": "acc-ana",
        "repo": "o/gone",
        "goal_budget": "500.00",
        "goal_budget_mode": "warn",
        "autonomy": "yolo",
        "auto_merge": "on",
        # The schedule went too: fixes merge as soon as they are ready, so its windows, even a bad one, say nothing.
        "schedule": {"timezone": "Mars/Base", "off_hours": {"from": 19, "to": 5}, "quiet": {"from": 0, "to": 30}},
        # And the label, which is fixed now: even one no tracker could hold says nothing.
        "label": "has space",
    }
    old.pop("level")
    assert settings.check(old, OTHERS) == []
    served(monkeypatch, old)
    settings.check_settings()  # never raises
    read = settings.current()
    # The old keys say nothing: the repo is Muxxy's own and the level the shipped one.
    assert read.enabled and read.repo == "davecthomas/Meta-Harness" and read.level == "standard"
    assert fallback.DEFAULTED == {}
    # A first version from a shipped file that still held them drops them.
    monkeypatch.setattr(settings, "shipped", lambda: old)
    monkeypatch.setattr(store, "settled_document", lambda kind: OTHERS[kind])
    assert not set(settings.seed()) & settings.REMOVED


def test_muxxys_own_repo_is_the_one_it_runs_from_and_one_not_registered_keeps_health_off(monkeypatch, document):
    chosen = {**document, "assignee": "acc-ana"}
    unregistered = {**OTHERS, "repos": {"repos": {"o/r": {}}}}
    # Saving does not depend on it: no setting names it.
    assert settings.check(chosen, unregistered) == []
    read = settings.read(chosen, unregistered)
    assert not read.enabled and read.repo == ""
    assert read.off_because == (
        "Muxxy's own repo davecthomas/meta-harness is not a registered repo, so a fix has no repo to go to. "
        "Register it under Repos",
    )
    assert settings.stopped(read) == "Muxxy files no issues until Muxxy's own repo is registered."
    assert fallback.DEFAULTED["system_health.own_repo"]["fix"].startswith("Muxxy's own repo")
    monkeypatch.setattr(settings, "origin", lambda: "")
    read = settings.read(chosen, OTHERS)
    assert not read.enabled and "Run Muxxy from a clone of its repo" in read.off_because[0]


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("https://github.com/davecthomas/meta-harness.git", "davecthomas/meta-harness"),
        ("https://github.com/davecthomas/meta-harness", "davecthomas/meta-harness"),
        ("git@github.com:davecthomas/meta-harness.git", "davecthomas/meta-harness"),
        ("ssh://git@github.com/davecthomas/meta-harness.git/", "davecthomas/meta-harness"),
    ],
)
def test_the_repo_it_runs_from_is_read_from_the_checkouts_origin(monkeypatch, url, name):
    import subprocess

    ORIGIN.cache_clear()
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=f"{url}\n"))
    try:
        assert ORIGIN() == name
    finally:
        ORIGIN.cache_clear()


def test_an_empty_project_issue_type_or_assignee_is_saved_and_keeps_health_off_until_set(document):
    empty = {**document, "project": "", "issue_type": "", "assignee": ""}
    assert settings.check(empty, OTHERS) == []
    read = settings.read(empty, OTHERS)
    assert not read.enabled and [r.split(" ")[0] for r in read.off_because] == ["project", "issue_type", "assignee"]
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
    both = settings.read({**document, "assignee": "", "issue_type": ""}, OTHERS)
    assert settings.stopped(both) == "Muxxy files no issues until an issue type and an assignee are set."
    one = settings.read({**document, "assignee": "acc-ana", "level": "turbo"}, OTHERS)
    assert settings.stopped(one) == "Muxxy files no issues until the level setting is fixed."
    two = settings.read({**document, "assignee": "acc-ana", "project": "NOPE", "level": "turbo"}, OTHERS)
    assert settings.stopped(two) == "Muxxy files no issues until 2 settings are fixed: project, level."
    mixed = settings.read({**document, "assignee": "", "level": "turbo"}, OTHERS)
    assert settings.stopped(mixed) == ("Muxxy files no issues until an assignee is set and the level setting is fixed.")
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
    settings.read({**document, "assignee": "", "project": "NOPE", "level": "turbo"}, {**OTHERS, "repos": {"repos": {}}})
    assert len(fallback.DEFAULTED) == 4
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
    assert outage and outage[0].problem == "outside", "an outage is another system's, not a setting"
    asyncio.run(settings.check_lists(Trackers(Tracker({}, fails=TrackerError("no project VL", retryable=False)))))
    assert any(r.problem == "setup" for r in caplog.records if "could not be checked" in r.getMessage())
    # A tracker that keeps no such list (GitHub has no issue types) checks nothing either.
    asyncio.run(settings.check_lists(Trackers(Tracker({"assignee": ["acc-ana"]}))))
    assert settings.current().enabled


class Jira(Tracker):
    """A tracker that finds an account by an email it does not show, as Jira's does."""

    def __init__(self, accounts: dict[str, str]) -> None:
        super().__init__({})
        self.accounts, self.searched = accounts, []

    async def account_for(self, email: str, scope: dict | None = None) -> str:
        self.searched.append((email, scope))
        return self.accounts.get(email, "")


def test_with_no_assignee_picked_issues_go_to_the_sysadmins_own_tracker_account(monkeypatch, document):
    served(monkeypatch, document)
    before = settings.current()
    assert not before.enabled and before.unset == ("assignee",)
    assert before.off_because == ("assignee is not set yet: no account on the tracker matches a sysadmin's email",)
    tracker = Jira({"ana@example.com": "acc-ana"})
    asyncio.run(settings.match_assignee(Trackers(tracker), lambda: ["first@example.com", "ana@example.com"]))
    assert tracker.searched == [("first@example.com", {"project": "VL"}), ("ana@example.com", {"project": "VL"})]
    read = settings.current()
    assert read.enabled and read.assignee == "acc-ana" and read.assignee_matched and not read.unset
    assert "system_health.assignee" not in fallback.DEFAULTED
    # A match stands: the tracker is not asked again at each pass.
    asyncio.run(settings.match_assignee(Trackers(tracker), lambda: ["ana@example.com"]))
    assert len(tracker.searched) == 2
    # Another project has its own people, so the match does not carry over.
    served(monkeypatch, {**document, "project": "OPS"})
    assert not settings.current().enabled
    # A picked assignee is used as it is, and nothing is looked for.
    served(monkeypatch, {**document, "assignee": "acc-bo"})
    asyncio.run(settings.match_assignee(Trackers(tracker), lambda: ["ana@example.com"]))
    picked = settings.current()
    assert picked.assignee == "acc-bo" and not picked.assignee_matched and len(tracker.searched) == 2


def test_no_matching_account_keeps_system_health_off_and_is_looked_for_again_later(monkeypatch, document):
    served(monkeypatch, document)
    tracker = Jira({})
    asyncio.run(settings.match_assignee(Trackers(tracker), lambda: ["ana@example.com"]))
    asyncio.run(settings.match_assignee(Trackers(tracker), lambda: ["ana@example.com"]))
    assert len(tracker.searched) == 1 and not settings.current().enabled
    monkeypatch.setattr(settings, "MATCH_SECONDS", 0.0)
    tracker.accounts["ana@example.com"] = "acc-ana"
    asyncio.run(settings.match_assignee(Trackers(tracker), lambda: ["ana@example.com"]))
    assert settings.current().assignee == "acc-ana"


def test_a_tracker_that_lists_people_by_email_matches_from_its_list_and_an_outage_never_raises(monkeypatch, document):
    served(monkeypatch, document)

    class Listed(Tracker):
        async def choices(self, setting: str, scope: dict | None = None) -> list[dict]:
            return [{"value": "acc-bo", "label": "Bo"}, {"value": "acc-ana", "label": "Ana (Ana@Example.com)"}]

    asyncio.run(settings.match_assignee(Trackers(Listed({})), lambda: ["ana@example.com"]))
    assert settings.current().assignee == "acc-ana"
    monkeypatch.setattr(settings, "_MATCHED", {})
    asyncio.run(settings.match_assignee(Trackers(Tracker({}, fails=TimeoutError("down"))), lambda: ["a@example.com"]))
    assert settings._MATCHED == {}, "an outage is not kept as no match"
