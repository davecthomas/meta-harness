"""The owner's keys pay for every model call made for their work, in every service (docs/technical-design.md, "Users").

A security review found three calls that named no payer, so the deployment's keys paid: the run service's
writing pass, the planner's task naming and the Task Manager's reading of a failure.
"""

import httpx
import pytest

from meta_harness import user_keys
from meta_harness import work


@pytest.fixture(autouse=True)
def clean():
    before = user_keys._resolve, user_keys._job_profile, user_keys._providers
    yield
    user_keys._resolve, user_keys._job_profile, user_keys._providers = before
    user_keys._told.clear()
    user_keys._told_jobs.clear()


def _stamped(monkeypatch, payer: str | None) -> str | None:
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    request = httpx.Request("POST", "http://gateway.test/v1/structured", headers={"Authorization": "Bearer gw"})
    with work.current().paid_by(payer).run():
        user_keys.stamp(request)
    return request.headers.get(user_keys.PROFILE_HEADER)


def test_a_service_told_who_pays_sends_their_profile_and_nobody_elses(monkeypatch):
    user_keys.install(None)
    assert _stamped(monkeypatch, "ana@example.com") is None, "a service that knows no payers stamps nothing"

    user_keys.told("Ana@Example.com", "u-ana")
    user_keys.told("root@example.com", None)

    assert _stamped(monkeypatch, "ana@example.com") == "u-ana"
    assert _stamped(monkeypatch, "root@example.com") is None, "an admin with no key: the deployment's keys"
    assert _stamped(monkeypatch, "bo@example.com") is None, "a payer nobody told this service about"
    assert _stamped(monkeypatch, None) is None, "the deployment's own work"


def test_being_told_does_not_replace_a_services_own_way_of_finding_a_profile():
    user_keys.install(lambda email: "from-the-database")
    user_keys.told("ana@example.com", "u-ana")
    assert user_keys._resolve("ana@example.com") == "from-the-database"


def _job_stamped(monkeypatch, payer: str | None, job: str) -> httpx.Request:
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    request = httpx.Request(
        "POST",
        "http://gateway.test/v1/structured",
        headers={"Authorization": "Bearer gw", user_keys.JOB_HEADER: job},
    )
    with work.current().paid_by(payer).run():
        user_keys.stamp(request)
    return request


def test_a_call_that_names_its_job_uses_the_payers_profile_for_that_job(monkeypatch):
    user_keys.install(None)
    user_keys.told("ana@example.com", "u-ana", {"clean_up": "u-ana.clean_up"})

    cleaned = _job_stamped(monkeypatch, "ana@example.com", "clean_up")
    assert cleaned.headers[user_keys.PROFILE_HEADER] == "u-ana.clean_up"
    assert user_keys.JOB_HEADER not in cleaned.headers, "the job's name never leaves this process"
    # A job with no second model for them runs on their own profile, with their keys.
    assert _job_stamped(monkeypatch, "ana@example.com", "report").headers[user_keys.PROFILE_HEADER] == "u-ana"
    # Told again with no job profiles, the old one is forgotten.
    user_keys.told("ana@example.com", "u-ana")
    assert _job_stamped(monkeypatch, "ana@example.com", "clean_up").headers[user_keys.PROFILE_HEADER] == "u-ana"


def test_the_job_is_taken_off_a_call_nobody_pays_for(monkeypatch):
    user_keys.install(None)
    request = _job_stamped(monkeypatch, None, "report")
    assert user_keys.JOB_HEADER not in request.headers and user_keys.PROFILE_HEADER not in request.headers


def test_chatroom_requires_the_payers_personal_profile_and_an_approved_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(user_keys.SETTING, "file:/unused")
    ana = "ana@example.com"
    for resolve in (None, lambda _: None, lambda _: user_keys.user_id("bo@example.com")):
        user_keys.install(resolve)
        with pytest.raises(user_keys.NoKeys):
            _job_stamped(monkeypatch, ana, "chatroom")
    user_keys.install(user_keys.user_id, user_keys.job_id)
    for nobody in (None, "system"):
        with pytest.raises(user_keys.NoKeys):
            _job_stamped(monkeypatch, nobody, "chatroom")
    request = _job_stamped(monkeypatch, ana, "chatroom")
    assert request.headers[user_keys.PROFILE_HEADER] == user_keys.user_id(ana)
    assert user_keys.JOB_HEADER not in request.headers
    with user_keys.confirmed_chat_models(["first:a", "second:b"]):
        ordered = _job_stamped(monkeypatch, ana, "chatroom")
        assert ordered.headers[user_keys.PROFILE_HEADER] == user_keys.job_id(ana, "chatroom")
        assert user_keys.JOB_HEADER not in ordered.headers
    assert _job_stamped(monkeypatch, ana, "chatroom").headers[user_keys.PROFILE_HEADER] == user_keys.user_id(ana)
    monkeypatch.setenv(user_keys.SETTING, "off")
    with pytest.raises(user_keys.NoKeys):
        _job_stamped(monkeypatch, ana, "chatroom")


def test_chatroom_refuses_a_profile_for_another_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(user_keys.SETTING, "file:/unused")
    ana = "ana@example.com"
    with user_keys.confirmed_chat_models(["first:a", "second:b"]):
        old = user_keys.job_id(ana, "chatroom")
    user_keys.install(user_keys.user_id, lambda email, job: old)
    with user_keys.confirmed_chat_models(["second:b", "first:a"]), pytest.raises(user_keys.NoKeys):
        _job_stamped(monkeypatch, ana, "chatroom")


def test_a_service_that_reads_the_database_asks_it_for_the_job_profile(monkeypatch):
    asked = []
    user_keys.install(lambda email: "u-ana", lambda email, job: asked.append((email, job)) or "u-ana.report")
    assert _job_stamped(monkeypatch, "ana@example.com", "report").headers[user_keys.PROFILE_HEADER] == "u-ana.report"
    assert asked == [("ana@example.com", "report")]
    # The deployment's keys pay for someone with no profile: no job profile is asked for.
    user_keys.install(lambda email: None, lambda email, job: asked.append("never") or "x")
    assert user_keys.PROFILE_HEADER not in _job_stamped(monkeypatch, "root@example.com", "report").headers
    assert "never" not in asked


def test_every_single_model_call_names_its_job():
    """A call to the gateway's /v1/structured without its job would run with no second model."""
    import re
    from pathlib import Path

    from meta_harness.config import ai_models

    source = Path(user_keys.__file__).parent
    missing = []
    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for found in re.finditer(r"\.post\(\s*f\"\{url\}/v1/structured\"", text):
            call = text[found.start() : found.start() + 400]
            named = re.search(r'"X-MH-Job": "([a-z_]+)"', call)
            if not named or named.group(1) not in ai_models.JOB_KEYS:
                missing.append(str(path.relative_to(source)))
    assert missing == []


def test_system_healths_pass_names_the_deployment_as_its_payer(monkeypatch):
    """Production wrote no summary on 2026-12-05: the pass named nobody, so each model call was refused."""
    import asyncio

    from meta_harness.health import filing

    seen = []

    async def passed(tracker, events, host=None):
        seen.append(user_keys._payer.get())

    monkeypatch.setattr(filing, "_sweep", passed)
    assert user_keys._payer.get() is user_keys.UNNAMED
    asyncio.run(filing.sweep(None, None))
    assert seen == [None], "the deployment's own work: its keys pay"
