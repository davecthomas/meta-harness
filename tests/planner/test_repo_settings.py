"""The settings of one registered repo, set on the Repos page's Settings tab in its entry of the repos document: its
File headers and its theme labels. The repo's own come first, then the files under config/, then the Advanced
settings. The repos check refuses what Muxxy cannot use, a stored value it cannot use falls back without stopping a
service, and nothing Muxxy reads or writes registers a repo. No database, tracker or code host is called."""

import copy
from typing import Any

import pytest

from meta_harness import fallback
from meta_harness.config import kinds
from meta_harness.planner import repos, themes
from meta_harness.run_service import provenance_headers
import advanced_values

REPO = "acme/app"
FILED = {
    "security_alerts": "",
    "repos": {
        REPO: {"default": "filed-default", "themes": [{"label": "filed-console", "paths": ["console"]}]},
        "acme/unlisted": {"themes": [{"label": "filed-unlisted", "paths": ["src"]}]},
    },
}
OWN_THEMES = [
    {"label": "own-planner", "paths": ["src/planner"]},
    {"label": "own-alerts", "paths": ["src/planner/security_alerts.py"]},
]
HEADERS = {"enabled": True, "text": "Made by run $run_id.", "repos": {}, "styles": {"#": [".py"]}, "skip": []}


@pytest.fixture
def registry(monkeypatch) -> dict[str, Any]:
    """The repos document the services read, by repo: a test sets an entry's keys as a sysadmin's save would."""
    document: dict[str, Any] = {"repos": {REPO: {"default_checks": ["pytest"]}}}
    monkeypatch.setattr(repos, "_document", lambda: document)
    monkeypatch.setattr(themes, "settings", lambda: FILED)
    monkeypatch.setattr(provenance_headers, "settings", lambda: copy.deepcopy(HEADERS))
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    return document


def test_a_repos_own_file_headers_come_first_then_the_files_repos_then_advanced(registry, monkeypatch):
    advanced_values.given(monkeypatch, file_headers=False)
    assert provenance_headers.wanted(REPO) is False, "with nothing of the repo's own, File headers on Advanced"

    monkeypatch.setattr(provenance_headers, "settings", lambda: {**HEADERS, "repos": {REPO: True}})
    assert provenance_headers.wanted(REPO) is True, "the repo's entry in config/provenance.json"

    registry["repos"][REPO]["file_headers"] = False
    assert provenance_headers.wanted(REPO) is False, "the repo's own setting outranks the file"
    assert provenance_headers.wanted(REPO, True) is True, "and a goal's own choice outranks both"
    assert provenance_headers.wanted("ACME/App") is False, "a repo's name in any case"


def test_a_repos_own_themes_come_first_and_the_files_apply_while_it_has_none(registry):
    assert themes.of(REPO, "console/a.ts") == "filed-console"
    assert themes.label_for(REPO, ["README.md"]) == "filed-default"

    registry["repos"][REPO] |= {"themes": OWN_THEMES, "default_theme": "own-default"}
    assert themes.of(REPO, "console/a.ts") == ""
    assert themes.of(REPO, "src/planner/security_alerts.py") == "own-alerts", "the longest path holding it"
    assert themes.label_for(REPO, ["src/planner/sweep.py", "README.md"]) == "own-planner"
    assert themes.label_for(REPO, ["README.md"]) == "own-default"

    registry["repos"][REPO] = {"default_checks": ["pytest"], "themes": []}
    assert not themes.themed(REPO) and themes.label_for(REPO, ["src/a.py"]) == "", "an empty list: no themes here"


def test_reading_them_registers_no_repo_and_writes_nothing(registry):
    before = copy.deepcopy(registry)
    assert themes.of("acme/unlisted", "src/a.py") == "filed-unlisted", "the file's themes for a repo it names"
    assert provenance_headers.wanted("acme/unlisted") is True
    repos.check_settings()
    assert registry == before, "nothing is copied into the repos document"
    assert set(repos._parse(registry)) == {REPO.lower()}


def test_the_repos_check_refuses_what_muxxy_cannot_use():
    def check(**spec: Any) -> list[str]:
        return kinds.check_repos({"repos": {REPO: {"default_checks": [], **spec}}}, {})

    assert check(file_headers=True, themes=OWN_THEMES, default_theme="own-default") == []
    assert check(file_headers="yes") == [
        f"{REPO}: file_headers must be true or false, or left out for the deployment's"
    ]
    assert check(themes=[*OWN_THEMES, {"label": "two words", "paths": ["src/planner/"]}]) == [
        f"{REPO}: themes 3's label must be one label of up to 50 characters with no space or comma",
        f"{REPO}: themes 3 lists 'src/planner/', which themes 1 lists too: keep it in one",
    ]
    assert check(themes="console") == [f"{REPO}: themes must be a list of themes, each a label and the paths it covers"]
    assert check(themes=OWN_THEMES, default_theme="a,b") == [
        f"{REPO}: default_theme must be one label of up to 50 characters with no space or comma"
    ]
    assert check(default_theme="own-default") == [
        f"{REPO}: default_theme names the label of work no theme covers, so it needs themes. Add a theme, or remove it"
    ]


def test_a_stored_value_muxxy_cannot_use_falls_back_and_stops_nothing(registry, monkeypatch):
    advanced_values.given(monkeypatch, file_headers=True)
    registry["repos"][REPO] |= {"file_headers": "no", "themes": [{"label": "x y", "paths": ["src"]}]}

    repos.check_settings()

    assert provenance_headers.wanted(REPO) is True, "the deployment's File headers"
    assert themes.of(REPO, "console/a.ts") == "filed-console", "the file's themes"
    listed = {entry["setting"]: entry for entry in fallback.DEFAULTED.values()}
    assert set(listed) == {f"repos.{REPO}.file_headers", f"repos.{REPO}.themes"}
    assert "Repos, Settings" in listed[f"repos.{REPO}.file_headers"]["fix"]

    registry["repos"][REPO] |= {"file_headers": False, "themes": OWN_THEMES}
    repos.saved("repos")
    assert fallback.DEFAULTED == {}, "a saved value Muxxy can use leaves what needs the operator at once"
