"""The theme label of an issue Muxxy files on its own comes from the paths it is about, through one file
(planner/themes.py, config/theme_labels.json). No tracker or database is called."""

import json

import pytest

from meta_harness.planner import themes

REPO = "acme/app"
CONFIG = {
    "security_alerts": "muxxy-health-security",
    "repos": {
        REPO: {
            "default": "muxxy-planner",
            "themes": [
                {"label": "muxxy-console", "paths": ["console/"]},
                {"label": "muxxy-planner", "paths": ["src/planner"]},
                {"label": "muxxy-health-security", "paths": ["src/planner/security_alerts.py", "images"]},
                {"label": "muxxy-runs", "paths": ["src/runs"]},
            ],
        },
        "acme/bare": {"themes": [{"label": "muxxy-runs", "paths": ["src"]}]},
    },
}


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setattr(themes, "settings", lambda: CONFIG)


def test_a_path_belongs_to_the_theme_that_lists_the_longest_path_holding_it(config):
    assert themes.of(REPO, "src/planner/sweep.py") == "muxxy-planner"
    assert themes.of(REPO, "./src/planner/security_alerts.py") == "muxxy-health-security"
    assert themes.of("ACME/App", "console/src/App.tsx") == "muxxy-console", "a repo's name in any case"
    assert themes.of(REPO, "src/plannerx.py") == "", "a folder holds what is inside it, not a name that starts alike"
    assert themes.of(REPO, "README.md") == "" and themes.of("acme/other", "src/planner/a.py") == ""


def test_the_label_that_covers_the_most_paths_wins_and_a_tie_goes_to_the_first_listed(config):
    paths = ["src/runs/a.py", "src/runs/b.py", "console/x.ts", "README.md"]
    assert themes.label_for(REPO, paths) == "muxxy-runs"
    assert themes.label_for(REPO, ["src/runs/a.py", "console/x.ts"]) == "muxxy-console"


def test_paths_no_theme_covers_take_the_repos_default_and_a_repo_without_themes_takes_none(config):
    assert themes.label_for(REPO, ["README.md"]) == "muxxy-planner"
    assert themes.label_for(REPO, []) == "muxxy-planner"
    assert themes.label_for("acme/bare", ["docs/a.md"]) == "", "no default: no label"
    assert themes.label_for("acme/other", ["src/a.py"]) == "" and not themes.themed("acme/other")
    assert themes.alerts_label() == "muxxy-health-security"


def test_the_shipped_file_passes_its_check_and_puts_each_area_under_its_label():
    themes.check_settings()
    repo = "davecthomas/meta-harness"
    assert themes.of(repo, "console/src/features/goals/GoalPage.tsx") == "muxxy-console"
    assert themes.of(repo, "src/meta_harness/planner/follow_ups.py") == "muxxy-planner"
    assert themes.of(repo, "src/meta_harness/trackers/jira.py") == "muxxy-planner"
    assert themes.of(repo, "src/meta_harness/run_service/writing.py") == "muxxy-planner", "the writing pass"
    assert themes.of(repo, "src/meta_harness/run_service/workflows.py") == "muxxy-runs"
    assert themes.of(repo, "src/meta_harness/scheduler/admission.py") == "muxxy-runs"
    assert themes.of(repo, "src/meta_harness/health/filing.py") == "muxxy-health-security"
    assert themes.of(repo, "src/meta_harness/planner/security_alerts.py") == "muxxy-health-security"
    assert themes.of(repo, "images/harness-pi/src/main.ts") == "muxxy-health-security"
    assert themes.of(repo, ".github/workflows/deploy.yml") == "muxxy-ci-deploy"
    assert themes.of(repo, "docs/technical-design.md") == "muxxy-ci-deploy"
    assert themes.label_for(repo, ["src/meta_harness/ai.py"]) == "muxxy-planner", "shared code: the default"
    assert themes.alerts_label() == "muxxy-health-security"


def test_a_file_the_planner_cannot_use_stops_it_at_startup_naming_the_file(monkeypatch, tmp_path):
    missing = tmp_path / "theme_labels.json"
    monkeypatch.setattr(themes, "PATH", missing)
    monkeypatch.setattr(themes, "settings", lambda: json.loads(missing.read_text(encoding="utf-8")))

    with pytest.raises(RuntimeError, match="theme_labels.json: not readable"):
        themes.check_settings()

    missing.write_text(json.dumps({"security_alerts": "has space", "repos": {}}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="theme_labels.json: security_alerts must be one label"):
        themes.check_settings()


def test_each_problem_is_said_with_what_to_write_instead():
    bad = {
        "security_alerts": "",
        "repos": {
            "nameonly": {"themes": []},
            REPO: {
                "default": "two words",
                "themes": [
                    {"label": "muxxy-a", "paths": ["src", "../up"]},
                    {"label": "muxxy-b,c", "paths": ["src/"]},
                    {"label": "muxxy-d", "paths": []},
                ],
            },
        },
    }

    found = themes.problems(bad)

    assert found == [
        "repos names 'nameonly': name each repo as owner/name",
        f"repos.{REPO}.default must be one label of up to 50 characters with no space or comma",
        f"repos.{REPO}.themes 1 lists '../up': write a folder or a file from the repo's root",
        f"repos.{REPO}.themes 2's label must be one label of up to 50 characters with no space or comma",
        f"repos.{REPO}.themes 2 lists 'src/', which repos.{REPO}.themes 1 lists too: keep it in one",
        f"repos.{REPO}.themes 3 must list the paths it covers",
    ]
    assert themes.problems([]) == ["it must be an object with repos and security_alerts"]
    assert themes.problems(CONFIG) == []
