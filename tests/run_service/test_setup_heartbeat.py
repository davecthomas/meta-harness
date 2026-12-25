# Created by the meta-harness in run t-5804ee4f7c74:run-2 on harness:pi-lean/claude:claude-sonnet-5-5.

"""run_harness heartbeats through all of its setup, a re-attach does not read guidance again, and a run keeps the
disk limit and database setting it read as it took its lease."""

import asyncio
import dataclasses
from types import SimpleNamespace

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness.run_service import activities
from meta_harness.run_service.shared import Candidate, HarnessRequest


def _request() -> HarnessRequest:
    candidate = Candidate(label="x", profile_name="pi-lean", engine="claude", model="m", profile={"image": "img"})
    return HarnessRequest(run_id="t-1:run-1", prompt="p", candidate=candidate, repo="o/r", guidance=True)


@pytest.fixture
def setup(monkeypatch):
    """Stubs every step of the setup. Returns the calls made and a box whose `created` a test sets."""
    calls: list[str] = []
    box = SimpleNamespace(created=True, url="http://box", token="t", proxy=None)

    async def lease(*args, **kwargs):
        calls.append("lease")
        box.services = args[5]
        return box

    async def clone(*args, **kwargs):
        return None

    async def guidance(*args, **kwargs):
        calls.append("guidance")
        await asyncio.sleep(0.08)
        return "told"

    async def grant(*args, **kwargs):
        calls.append("grant")
        await asyncio.sleep(0.08)
        return "key"

    async def stop(*args, **kwargs):
        raise ApplicationError("setup done", non_retryable=False)

    async def revoke(*args, **kwargs):
        return False

    monkeypatch.setattr(activities, "SETUP_HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(activities.run_grants, "gateway_key", lambda: "k")
    monkeypatch.setattr(activities, "_clone", clone)
    monkeypatch.setattr(activities, "_lease", lease)
    monkeypatch.setattr(activities, "_guidance", guidance)
    monkeypatch.setattr(activities, "_issue_grant", grant)
    monkeypatch.setattr(activities, "_start_or_reattach", stop)
    monkeypatch.setattr(activities, "_revoke_grant", revoke)
    return calls, box


async def _run(beats: list, earlier: dict | None = None) -> None:
    env = ActivityEnvironment()
    if earlier is not None:
        env.info = dataclasses.replace(env.info, heartbeat_details=(earlier,))
    env.on_heartbeat = lambda *details: beats.append(details)
    with pytest.raises(ApplicationError, match="setup done"):
        await env.run(activities.run_harness, _request())


async def test_guidance_and_the_grant_heartbeat_while_they_run(setup, monkeypatch):
    calls, _ = setup
    beats: list = []
    stamps: dict[str, int] = {}
    for name in ("_guidance", "_issue_grant"):
        inner = getattr(activities, name)

        def wrap(inner=inner, name=name):
            async def timed(*args, **kwargs):
                before = len(beats)
                try:
                    return await inner(*args, **kwargs)
                finally:
                    stamps[name] = len(beats) - before

            return timed

        monkeypatch.setattr(activities, name, wrap())

    await _run(beats)

    assert calls == ["lease", "guidance", "grant"]
    assert stamps["_guidance"] >= 3 and stamps["_issue_grant"] >= 3


async def test_a_reattach_skips_the_guidance_and_a_fresh_start_reads_it(setup):
    calls, box = setup
    box.created = False
    await _run([], {"started": True, "last_event_id": 3})
    assert "guidance" not in calls and "grant" in calls

    calls.clear()
    box.created = True
    await _run([])
    assert "guidance" in calls


async def test_a_run_keeps_what_it_started_from_before_it_starts_and_only_then(setup, monkeypatch):
    """A canceled run is recorded with what is kept here: once it goes on, nothing reads it again."""
    calls, box = setup

    async def keep(tag, request, ref, disk_gb):
        calls.append(f"start of {request.run_id} with {disk_gb} GB")

    monkeypatch.setattr(activities, "_keep_start", keep)
    monkeypatch.setattr(activities.disk_watch, "limit_gb", lambda: 10)

    await _run([])
    assert calls == ["lease", "guidance", "grant", "start of t-1:run-1 with 10 GB"]

    calls.clear()
    box.created = False
    await _run([], {"started": True, "last_event_id": 3, "disk_limit_gb": 10, "sandbox_services": False})
    assert calls == ["lease", "grant"]


async def test_a_box_leased_but_never_started_still_gets_the_guidance(setup, monkeypatch):
    calls, box = setup
    box.created = False
    beats: list = []

    async def fails(*args, **kwargs):
        raise ApplicationError("grant down", non_retryable=False)

    working = activities._issue_grant
    monkeypatch.setattr(activities, "_issue_grant", fails)
    env = ActivityEnvironment()
    env.on_heartbeat = lambda *details: beats.append(details)
    with pytest.raises(ApplicationError, match="grant down"):
        await env.run(activities.run_harness, _request())
    saved = beats[-1][-1] if beats else None
    assert not (saved or {}).get("started")

    calls.clear()
    monkeypatch.setattr(activities, "_issue_grant", working)
    await _run([], saved)
    assert "guidance" in calls


def _settings(monkeypatch, document: dict) -> None:
    """Makes the run read this Advanced document, as it would read the active version."""
    from meta_harness.config import store

    monkeypatch.setattr(store, "current_document", lambda kind: document if kind == "advanced" else {})


async def test_a_run_reads_its_disk_limit_and_database_at_its_lease_and_keeps_them_in_its_progress(setup, monkeypatch):
    _, box = setup
    _settings(monkeypatch, {"disk_per_run_gb": 25, "sandbox_services": True})
    beats: list = []
    await _run(beats)
    assert box.services == ("postgres",), "a profile that names no services takes Database beside every run"
    kept = beats[-1][-1]
    assert (kept["disk_limit_gb"], kept["sandbox_services"]) == (25, True)


async def test_a_save_during_the_run_changes_neither_value_it_leased_with(setup, monkeypatch):
    _, box = setup
    # The first attempt leased with 5 GB and no database; a sysadmin then saved others. The retried attempt keeps
    # what the run read first.
    _settings(monkeypatch, {"disk_per_run_gb": 25, "sandbox_services": True})
    beats: list = []
    await _run(beats, {"last_event_id": 0, "disk_limit_gb": 5, "sandbox_services": False})
    assert box.services == ()
    kept = beats[-1][-1]
    assert (kept["disk_limit_gb"], kept["sandbox_services"]) == (5, False)
