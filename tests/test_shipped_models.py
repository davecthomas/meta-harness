"""Run the gateway image workflow's model checks and issue step with local catalogs and no network."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.load((ROOT / ".github/workflows/gateway-image.yml").read_text(), Loader=yaml.BaseLoader)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    (tmp_path / "deploy/vm").mkdir(parents=True)
    (tmp_path / "deploy/vm/gateway.ref").write_text("pinned\n")
    (tmp_path / "deploy/shipped_models.py").symlink_to(ROOT / "deploy/shipped_models.py")
    config = tmp_path / "config"
    config.mkdir()
    router = {
        "router": {
            "tiers": [{"models": ["harness:lean/chat:tier"], "description": "chat:example"}],
            "classifier": {"engine": "default", "fallbacks": [{"engine": "judge", "model": "classify"}]},
        },
    }
    planner = {
        "talk": {"engine": "voice", "model": "conversation"},
        "planning": {"candidate": "harness:plan/chat:plan", "similar_goals": {"model": "embed:vector"}},
        "job_fallbacks": {"plan": ["chat:backup"]},
    }
    (config / "models.json").write_text(json.dumps(router))
    (config / "planner.json").write_text(json.dumps(planner))
    (config / "task_policy.json").write_text('{"review": {"reviewers": ["harness:review/chat:review"]}}')
    (config / "other_harnesses.json").write_text('{"harnesses": [{"model": "chat:price"}]}')
    return tmp_path


def model(name: str, status: str, kind: str = "completions", engine: str = "chat") -> dict[str, Any]:
    return {
        "provider": "test",
        "model": name,
        "status": status,
        "sunset_date": "2027-01-22",
        "recommended_replacement": "successor",
        "uses": [{"capability": kind, "engines": [engine], "pricing": None}],
        "capabilities": [kind],
    }


def catalog(*models: dict[str, Any]) -> str:
    # The engine's list can omit retired models. Their uses still name the engines that ran them.
    document = {
        "service_version": "3.3.0",
        "library_version": "4.23.1",
        "engines": [{"engine": "chat", "capability": "completions", "models": []}],
        "models": models,
    }
    return json.dumps(document)


def run_steps(checkout: Path, *steps: str) -> subprocess.CompletedProcess[str]:
    """Run the workflow's shell with only the tools it needs and stand-ins for Docker, git and gh."""
    (checkout / "tr").symlink_to("/usr/bin/tr")
    (checkout / "python3").symlink_to(sys.executable)
    stubs = """
    docker() {
      case "$*" in
        "run --rm --network none pinned python -m ai_api_unified_http.catalog") /bin/cat old.json ;;
        "run --rm --network none newest python -m ai_api_unified_http.catalog") /bin/cat new.json ;;
        *) exit 2 ;;
      esac
    }
    git() { [[ "$1" != ls-remote ]]; }
    gh() { [[ "$1 $2" == "issue create" ]] && /bin/cat; }
    """
    return subprocess.run(
        ["/bin/bash", "-e", "-c", stubs + "\n".join(steps)],
        cwd=checkout,
        env={
            "PATH": str(checkout),
            "RUNNER_TEMP": str(checkout),
            "REF": "newest",
            "VERSION": "3.4.0",
            "PINNED": "3.3.0",
            "GITHUB_SERVER_URL": "https://example.test",
            "GITHUB_REPOSITORY": "owner/repo",
            "RUN": "check",
        },
        capture_output=True,
        text=True,
    )


def test_changes_to_each_file_run_a_separate_model_check_on_pull_requests() -> None:
    assert set(WORKFLOW["on"]["pull_request"]["paths"]) >= {
        "config/models.json",
        "config/planner.json",
        "config/task_policy.json",
        "config/other_harnesses.json",
        "deploy/shipped_models.py",
        "deploy/vm/gateway.ref",
    }
    job = WORKFLOW["jobs"]["pinned"]
    assert job["if"] == "github.event_name == 'pull_request'"
    assert "gateway_image.sh smoke" in job["steps"][-2]["run"]
    assert "shipped_models.py" in job["steps"][-1]["run"]
    assert "continue-on-error" not in job["steps"][-1]


@pytest.mark.parametrize(
    ("name", "kind", "engine", "file"),
    [
        ("tier", "completions", "chat", "models"),
        ("classify", "classification", "judge", "models"),
        ("conversation", "speech_to_speech", "voice", "planner"),
        ("vector", "embeddings", "embed", "planner"),
        ("plan", "completions", "chat", "planner"),
        ("backup", "completions", "chat", "planner"),
        ("review", "completions", "chat", "task_policy"),
    ],
)
def test_a_retired_model_fails_the_pull_request(checkout: Path, name: str, kind: str, engine: str, file: str) -> None:
    (checkout / "old.json").write_text(catalog(model(name, "retired", kind, engine)))
    result = run_steps(checkout, WORKFLOW["jobs"]["pinned"]["steps"][-1]["run"])
    assert result.returncode == 1, result.stderr
    assert f"::error file=config/{file}.json::{engine}:{name} is retired" in result.stdout


@pytest.mark.parametrize(
    ("name", "status", "file"),
    [
        ("tier", "deprecated", "models"),
        ("price", "deprecated", "other_harnesses"),
        ("price", "retired", "other_harnesses"),
    ],
)
def test_deprecations_and_price_comparisons_only_warn(checkout: Path, name: str, status: str, file: str) -> None:
    (checkout / "old.json").write_text(catalog(model(name, status)))
    result = run_steps(checkout, WORKFLOW["jobs"]["pinned"]["steps"][-1]["run"])
    assert result.returncode == 0, result.stderr
    assert f"::warning file=config/{file}.json::chat:{name} is {status}" in result.stdout
    assert "2027-01-22" in result.stdout and "successor" in result.stdout


def test_only_named_models_on_the_matching_engine_count(checkout: Path) -> None:
    pinned = catalog(
        model("plan", "active"),
        model("tier", "retired", engine="another"),
        model("example", "retired"),
        model("default", "retired", "classification", "default"),
    )
    (checkout / "old.json").write_text(pinned)
    result = run_steps(checkout, WORKFLOW["jobs"]["pinned"]["steps"][-1]["run"])
    assert result.returncode == 0, result.stderr
    assert not result.stdout


def test_daily_offer_lists_changes_even_when_the_new_image_retires_a_shipped_model(checkout: Path) -> None:
    job = WORKFLOW["jobs"]["newer"]
    assert job["if"] == "github.event_name != 'pull_request'"
    smoke, compare, offer = job["steps"][-3:]
    assert "gateway_image.sh smoke" in smoke["run"]
    assert compare["if"] == offer["if"] == "steps.newest.outputs.newer == 'true'"
    assert compare["env"]["REF"] == "${{ steps.newest.outputs.ref }}"
    pinned = catalog(
        model("review", "deprecated"),
        model("custom", "active", "classification", "judge"),
        model("conversation", "active", "speech_to_speech", "voice"),
        model("unchanged", "deprecated"),
        model("gone", "retired"),
    )
    newest = catalog(
        model("review", "retired"),
        model("custom", "retired", "classification", "judge"),
        model("conversation", "deprecated", "speech_to_speech", "voice"),
        model("vector", "deprecated", "embeddings", "embed"),
        model("unchanged", "deprecated"),
        model("gone", "retired"),
        model("available", "active"),
        model("picture", "retired", "images"),
        model("movie", "deprecated", "videos"),
        model("read-aloud", "deprecated", "text_to_speech"),
    )
    (checkout / "old.json").write_text(pinned)
    (checkout / "new.json").write_text(newest)
    result = run_steps(checkout, compare["run"], offer["run"])
    assert result.returncode == 0, result.stderr
    issue = result.stdout
    assert "## Models that change" in issue
    assert "`review` (test): retired" in issue and "Shipped in `config/task_policy.json`" in issue
    assert "`conversation` (test): deprecated" in issue and "`vector` (test): deprecated" in issue
    assert "`custom` (test): retired. Sunset: 2027-01-22. Suggested replacement: `successor`.\n" in issue
    assert issue.count("\n- ") == 4
    assert issue.index("Compare Models that change with Configuration → AI models") < issue.index("Merge it")
    assert "Check every job, coding tier and classifier, even for models the shipped files don't name." in issue
    assert "A model the new image retires can stop work as soon as you merge." in issue


def test_the_issue_lists_a_model_once_across_uses_and_reports_missing_details(checkout: Path) -> None:
    review = model("review", "retired")
    review.update(
        sunset_date=None,
        recommended_replacement=None,
        capabilities=["classification", "completions"],
        uses=[
            {"capability": "classification", "engines": ["judge"]},
            {"capability": "completions", "engines": ["alias", "chat"]},
        ],
    )
    (checkout / "old.json").write_text(catalog(model("review", "active")))
    (checkout / "new.json").write_text(catalog(review))
    compare, offer = WORKFLOW["jobs"]["newer"]["steps"][-2:]
    result = run_steps(checkout, compare["run"], offer["run"])
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("`review`") == 1
    assert (
        "Sunset: No date given. Suggested replacement: None given. Shipped in `config/task_policy.json`."
        in result.stdout
    )
