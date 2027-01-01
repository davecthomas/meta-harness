"""What a run gets from its harness profile and routing tier: limits, resources, allowlist, thinking."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from meta_harness.run_service import routing, sandbox
from meta_harness.run_service.activities import run_body
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness.run_service.shared import Candidate, HarnessRequest
from meta_harness.run_service.workflows import HARNESS_GRACE, harness_timeout

PROFILES = json.loads((REPO_ROOT / "config" / "harness_profiles.json").read_text())["profiles"]


def _candidate(**profile) -> Candidate:
    base = {"name": "pi-lean", "tools": ["read", "bash"], "max_turns": 80, "max_minutes": 45}
    return Candidate(label="x", profile_name="pi-lean", engine="claude", model="m", profile={**base, **profile})


def test_every_shipped_profile_passes_the_startup_check():
    assert {name: routing.profile_errors(name, p) for name, p in PROFILES.items()} == {n: [] for n in PROFILES}


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"tools": []}, "tools must be a non-empty list"),
        ({"max_minutes": 0}, "max_minutes must be a positive number"),
        ({"max_turns": True}, "max_turns must be a positive number"),
        ({"bash_allow": []}, "bash_allow must be a non-empty list"),
        ({"resources": {"cpu": 2}}, "resources.memory_gb must be a positive number"),
    ],
)
def test_a_malformed_profile_is_named_at_startup(change, error):
    profile = {**PROFILES["pi-lean"], **change}
    assert any(error in e for e in routing.profile_errors("pi-lean", profile))


def test_the_run_body_carries_the_allowlist_and_the_tier_thinking_level():
    request = HarnessRequest(
        run_id="run-task-a:run-1", prompt="p", candidate=_candidate(bash_allow=["ls"]), thinking="high"
    )

    body = run_body(request, "rg_key")

    assert body["profile"] == {
        "name": "pi-lean",
        "tools": ["read", "bash"],
        "max_turns": 80,
        "max_minutes": 45,
        "bash_allow": ["ls"],
    }
    assert body["thinking"] == "high"
    assert body["harness_session_id"] == "run-task-a.run-1"
    assert body["grant_key"] == "rg_key"


def test_a_pinned_run_sends_no_thinking_level_and_a_profile_without_an_allowlist_sends_none():
    body = run_body(HarnessRequest(run_id="r", prompt="p", candidate=_candidate()), "rg_key")

    assert "thinking" not in body
    assert "bash_allow" not in body["profile"]


def test_the_run_body_carries_the_repositorys_guidance_only_when_there_is_some():
    request = HarnessRequest(run_id="r", prompt="p", candidate=_candidate())
    assert run_body(request, "rg_key", "--- the repository's guidance: AGENTS.md ---")["guidance"].startswith("---")
    assert "guidance" not in run_body(request, "rg_key")
    assert "guidance" not in run_body(request, "rg_key", "")


def test_the_run_body_offers_needs_work_only_when_the_workflow_reads_that_end():
    """The harness offers the needs_work tool only when the body asks for it (images/harness-pi/server/main.ts)."""
    asked = HarnessRequest(run_id="r", prompt="p", candidate=_candidate(), needs_work=True)
    assert run_body(asked, "rg_key")["needs_work"] is True
    assert "needs_work" not in run_body(HarnessRequest(run_id="r", prompt="p", candidate=_candidate()), "rg_key")


def test_a_run_may_take_its_profile_minutes_plus_the_grace():
    assert harness_timeout(_candidate(max_minutes=120)) == timedelta(minutes=120) + HARNESS_GRACE
    assert harness_timeout(_candidate(max_minutes=45)) == timedelta(minutes=45) + HARNESS_GRACE


def test_sandbox_resources_come_from_the_profile():
    assert sandbox.Resources.from_profile(PROFILES["pi-careful"]) == sandbox.Resources(cpus=2, memory_gb=6)
    assert sandbox.Resources.from_profile({}) == sandbox.Resources()


def test_the_run_body_sends_the_models_output_limit_or_the_default(tmp_path, monkeypatch):
    path = tmp_path / "output_limits.json"
    path.write_text(json.dumps({"default": 100, "models": {"m": 500}}))
    monkeypatch.setattr(routing, "OUTPUT_LIMITS_PATH", path)
    listed = HarnessRequest(run_id="r", prompt="p", candidate=_candidate())
    other = HarnessRequest(run_id="r", prompt="p", candidate=replace(_candidate(), model="z"))

    assert run_body(listed, "k")["max_output_tokens"] == 500
    assert run_body(other, "k")["max_output_tokens"] == 100


@pytest.mark.parametrize(
    ("limits", "name"),
    [
        ({"models": {"m": 5}}, "output_limits.default"),
        ({"default": 0, "models": {}}, "output_limits.default"),
        ({"default": 9, "models": {"m": "big"}}, "output_limits.models.m"),
        ({"default": 9, "models": {"m": True}}, "output_limits.models.m"),
    ],
)
def test_a_bad_output_limit_stops_the_worker_with_its_name(tmp_path, monkeypatch, limits, name):
    path = tmp_path / "output_limits.json"
    path.write_text(json.dumps(limits))
    monkeypatch.setattr(routing, "OUTPUT_LIMITS_PATH", path)

    with pytest.raises(routing.CandidateError, match=name.replace(".", r"\.")):
        routing.validate()


def test_a_tier_model_with_no_limit_of_its_own_starts_the_worker_and_is_sent_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model the gateway lists today has no number in output_limits.json yet. It can code at once: the worker
    starts with it in a tier, and its run asks for the file's default, 64,000."""
    monkeypatch.setenv("MH_CONFIG_SOURCE", "file")
    tiers = json.loads((REPO_ROOT / "config" / "models.json").read_text())["router"]
    monkeypatch.setattr(routing, "_file_router", lambda: routing._versioned_router(1, json.dumps(tiers)))
    shipped = json.loads((REPO_ROOT / "config" / "output_limits.json").read_text())
    path = tmp_path / "output_limits.json"
    path.write_text(json.dumps({"default": shipped["default"], "models": {}}))
    monkeypatch.setattr(routing, "OUTPUT_LIMITS_PATH", path)

    assert any(line.startswith("tier easy: ") for line in routing.validate())
    unnamed = HarnessRequest(run_id="r", prompt="p", candidate=replace(_candidate(), model="new-today"))
    assert run_body(unnamed, "k")["max_output_tokens"] == 64_000
