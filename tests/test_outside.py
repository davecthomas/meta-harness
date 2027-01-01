"""The registry of outside systems: what each is called, which system a failure names, and which are down
(meta_harness/outside.py). These run without Postgres and reach no network."""

import logging
import re
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import fallback, github_status, outside, retrying, said
from meta_harness.planner import outside_api
from meta_harness.code_hosts import CodeHostError
from meta_harness.trackers.base import TrackerError

REQUIRED = (
    "github_actions",
    "github_api",
    "github_pulls",
    "github_git",
    "tracker_jira",
    "tracker_github_issues",
    "model_provider",
    "model_gateway",
    "sandbox_host",
    "temporal",
    "database",
    "event_service",
)


def _put_down(system: str, times: int | None = None) -> None:
    for _ in range(outside.GIVE_UPS if times is None else times):
        outside.gave_up(system, "it did not answer")


def test_the_registry_is_closed_and_names_every_system_with_muxxys_own_marked():
    assert set(outside.IDS) == set(REQUIRED)
    assert {s.id for s in outside.SYSTEMS if s.ours} == {"temporal", "database", "event_service"}
    for system in outside.SYSTEMS:
        assert system.name and system.called and system.holds
    assert {s.component for s in outside.SYSTEMS if s.component} == set(github_status.COMPONENTS)
    assert all(outside.get(s).url for s in ("github_actions", "tracker_jira"))
    assert outside.get("no_such_system") is None
    with pytest.raises(ValueError, match="no outside system"):
        outside.says("no_such_system")


@pytest.mark.parametrize("system", outside.SYSTEMS, ids=lambda s: s.id)
def test_what_a_person_reads_about_each_system_is_plain_and_asks_nothing_of_them(system):
    sentence = outside.says(system)
    assert said.leaks(sentence) == []
    assert sentence.endswith("Nothing is needed from you.") and "Muxxy picks up" in sentence
    assert "_" not in sentence, "a person never reads a system's id"
    assert said.say(sentence, {"tone": "formal"}).text == sentence, "the one writer leaves it as it is"
    assert said.leaks(said.say(sentence).text) == []
    waits = outside.waits(system)
    assert waits.endswith("Muxxy picks up when it recovers. Nothing is needed from you.") or waits == sentence
    assert outside.classify(f"{waits} (outside_system {system.id})") == system
    assert bool(system.slows) == bool(system.component), "only a part with a status page can report trouble"
    if system.slows:
        assert "outage" not in outside.says_trouble(system) and "outage" not in waits
    else:
        with pytest.raises(ValueError, match="no status page"):
            outside.says_trouble(system)


def test_github_actions_says_what_the_owner_was_promised():
    assert outside.says("github_actions") == (
        "GitHub Actions is having an outage, so checks and merges are waiting. Muxxy picks up when it recovers. "
        "Nothing is needed from you."
    )


class _Typed(Exception):
    """An error of a type the classifier knows by name, as the run service's are."""


def _named(name: str, text: str = "it did not answer") -> Exception:
    return type(name, (_Typed,), {})(text)


def _temporal(text: str, kind: str) -> Exception:
    err = _Typed(text)
    err.type = kind
    return err


def _model_call(text: str) -> Exception:
    """A failed model call as ai.py raises it: its own text, with the gateway's answer as its cause, whose text
    names the gateway and no code (remote.Refused)."""
    err = _named("AiError", text)
    err.__cause__ = RuntimeError(re.sub(r" \([a-z_]+\)", "", text, count=1))
    return err


EXCEPTIONS = [
    # A code host that did not answer, by what was asked of it.
    (CodeHostError("GitHub GET /repos/o/r answered 503: down"), "github_api"),
    (CodeHostError("GitHub PUT /repos/o/r/pulls/9/merge answered 502: bad gateway", status=502), "github_pulls"),
    (CodeHostError("git clone https://github.com/o/r timed out after 120s"), "github_git"),
    (CodeHostError("git push failed: RPC failed; HTTP 500"), "github_git"),
    (CodeHostError("the code host said nothing"), "github_api"),
    # A code host that refused for good is no outage.
    (CodeHostError("GitHub GET /repos/o/r answered 404: Not Found", retryable=False, status=404), None),
    (CodeHostError("GitHub PUT /repos/o/r/contents answered 403: forbidden", status=403), None),
    (CodeHostError("o/r is not a repo's owner/name", retryable=False), None),
    # Trackers.
    (
        TrackerError("Jira did not answer GET /rest/api/3/issue after several tries (ReadTimeout: no reply)."),
        "tracker_jira",
    ),
    (TrackerError("Jira refused POST /rest/api/3/issue (400): bad field.", retryable=False, status=400), None),
    (TrackerError("GitHub POST /repos/o/r/issues answered 503: down", status=503), "tracker_github_issues"),
    (TrackerError("no Jira project is named", retryable=False), None),
    # The run's own dependencies, by type.
    (_named("GatewayUnavailable"), "model_gateway"),
    (_named("SandboxUnavailable"), "sandbox_host"),
    (_named("SandboxError"), "sandbox_host"),
    (_named("HarnessUnavailable"), "sandbox_host"),
    (_named("ServiceLost"), "sandbox_host"),
    (_temporal("grant refused", "GatewayUnavailable"), "model_gateway"),
    (_temporal("no container", "SandboxUnavailable"), "sandbox_host"),
    (_named("RPCError", "deadline exceeded"), "temporal"),
    (psycopg.OperationalError("connection to server at 10.0.0.5 failed"), "database"),
    (psycopg.InterfaceError("the connection is closed"), "database"),
    (psycopg.errors.UniqueViolation("duplicate key"), None),
    # A model call the gateway answered with its own code: the code says whose failure it was (ai.py), whatever
    # error carries it and whatever its cause says.
    (_model_call("The HTTP Gateway answered 502 (provider_error): the provider failed."), "model_provider"),
    (_model_call("The HTTP Gateway answered 503 (run_grant_store_unavailable): Redis is down."), "model_gateway"),
    (_model_call("The HTTP Gateway answered 400 (invalid_request): bad schema."), None),
    # Anything else is read by its words, and plain trouble names no system.
    (RuntimeError("every candidate failed (3 runs)"), "model_provider"),
    (ValueError("the plan has no tasks"), None),
]


@pytest.mark.parametrize("err, system", EXCEPTIONS, ids=lambda v: v if isinstance(v, str) else None)
def test_an_exception_is_read_by_its_type_and_facts_before_its_words(err, system):
    found = outside.classify(err)
    assert (found.id if found else None) == system, f"{type(err).__name__}: {err}"


def test_an_http_error_names_the_system_its_host_belongs_to(monkeypatch):
    monkeypatch.setenv("MH_EVENTS_URL", "http://127.0.0.1:8301")
    monkeypatch.setenv("GATEWAY_URL", "https://gateway.test:8443")
    for url, system in (
        ("https://api.github.com/repos/o/r", "github_api"),
        ("https://github.com/o/r.git", "github_git"),
        ("https://acme.atlassian.net/rest/api/3/issue", "tracker_jira"),
        ("http://127.0.0.1:8301/v1/events", "event_service"),
        ("https://gateway.test:8443/v1/structured", "model_gateway"),
        ("https://www.githubstatus.com/api/v2/components.json", None),
        ("http://127.0.0.1:8303/v1/goals", None),
    ):
        assert outside.of_url(url) == system, url
        err = httpx.ConnectError("no route", request=httpx.Request("GET", url))
        assert (found.id if (found := outside.classify(err)) else None) == system, url


REASONS = [
    ("run 2 on harness:a/b:c ended for good: run_harness failed (GatewayUnavailable): no answer", "model_gateway"),
    ("run 1 on harness:a/b:c ended for good: run_harness failed (SandboxUnavailable): no container", "sandbox_host"),
    ("run 1 on harness:a/b:c ended for good: ended ERROR (model_error): overloaded", "model_provider"),
    # A model call's answer names the gateway, so its code says whose failure it was before its words do.
    ('ended ERROR (model_error): HTTP Gateway answered 502 (provider_error): "boom"', "model_provider"),
    ("ended ERROR (model_error): HTTP Gateway answered 502 (provider_unavailable): null", "model_provider"),
    ("ended ERROR (model_error): HTTP Gateway answered 502 (provider_auth_failed): null", "model_provider"),
    ("ended ERROR (model_error): HTTP Gateway answered 503 (run_grant_store_unavailable): null", "model_gateway"),
    ("ended ERROR (model_error): HTTP Gateway answered 503 (provider_not_configured): null", "model_gateway"),
    ("ended ERROR (model_error): HTTP Gateway answered 502: null", "model_gateway"),
    ("HTTP Gateway unavailable after 9 attempts (HTTP 503 run_grant_store_unavailable)", "model_gateway"),
    # A call refused for good says nothing, and its code does not outweigh a call that failed for a while.
    ("ended ERROR (spend_limit): HTTP Gateway answered 402 (run_grant_spend_limit): spent", None),
    (
        "HTTP Gateway answered 400 (invalid_request): bad; HTTP Gateway answered 502 (provider_error): x",
        "model_provider",
    ),
    (
        "HTTP Gateway answered 502 (provider_error): x; HTTP Gateway answered 503 (secret_store_unavailable): y",
        "model_gateway",
    ),
    ("every candidate failed (3 runs)", "model_provider"),
    ("none of the 3 attempts finished", "model_provider"),
    ("review round 2 got no verdict: harness:a/b:c: the model did not answer", "model_provider"),
    ("its review came back clean, and its security review gave no verdict: no reply", "model_provider"),
    ("merged as abc; the merge commit's checks did not finish in 120 minutes: deploy", "github_actions"),
    ("merged; deploy failed on the merge commit 0123456789ab with no output a fix run could act on", "github_actions"),
    ("run 1 ended for good: run_harness failed (CodeHostError): GitHub GET /repos/o/r answered 502: x", "github_api"),
    ("GitHub PUT /repos/o/r/pulls/9/merge answered 503: unavailable", "github_pulls"),
    ("git fetch origin main timed out after 120s", "github_git"),
    ("Jira did not answer POST /rest/api/3/issue after several tries (ReadTimeout: no reply)", "tracker_jira"),
    ("it has no RunTask workflow, for the 4th time: its workflows keep ending without finishing", "temporal"),
    ("psycopg.OperationalError: connection to server at 10.0.0.5 failed", "database"),
    ("GET api.github.com/repos/o/r failed after 5 tries in 45.0s: answered 503", "github_api"),
    # Marked by the code that knew the exception's type: the mark wins over the words.
    ("the tracker said nothing useful (outside_system tracker_jira)", "tracker_jira"),
    # The work's own failures, and what a person refused or lacks, name no system.
    ("run 2 finished, but pi changed nothing in o/r", None),
    ("the review loop used its 3 fix rounds", None),
    ("the task spent its $10.00 spend limit after 3 runs", None),
    ("GitHub GET /repos/o/r answered 404: Not Found", None),
    ("GitHub PUT /repos/o/r/pulls/9/merge answered 405: Required status check is expected", None),
    (
        "its pull request merged; the merge commit's checks: passed, but for deploy, which this merge did not break",
        None,
    ),
    ("", None),
]


@pytest.mark.parametrize("reason, system", REASONS, ids=[r[0][:50] or "empty" for r in REASONS])
def test_a_recorded_reason_names_its_system_and_the_works_own_failure_names_none(reason, system):
    found = outside.classify(reason)
    assert (found.id if found else None) == system, reason


def test_an_error_is_marked_with_its_system_and_a_person_never_reads_the_mark():
    marked = outside.mark("GitHub is not answering", outside.classify(CodeHostError("no answer")))
    assert marked == "GitHub is not answering (outside_system github_api)"
    assert outside.mark("as it was", None) == "as it was"
    assert outside.classify(marked).id == "github_api" and outside.classify("as it was") is None
    assert said.say(marked, {"tone": "formal"}).text == "GitHub is not answering."
    assert said.leaks(said.say(marked).text) == []


# --- down and recovery ---


def test_a_system_is_down_after_three_give_ups_in_the_window_and_up_at_the_first_success():
    assert (outside.GIVE_UPS, outside.WINDOW_SECONDS) == (3, 300.0)
    seen = [outside.Seen("tracker_jira", at, False) for at in (0.0, 100.0)]
    assert not outside.fold(seen, now=110.0).is_down("tracker_jira"), "two give-ups are not an outage"
    seen.append(outside.Seen("tracker_jira", 200.0, False))
    state = outside.fold(seen, now=210.0).of("tracker_jira")
    assert state.down and state.since == 0.0 and state.source == "observed" and not state.unsettled

    back = outside.fold([*seen, outside.Seen("tracker_jira", 260.0, True)], now=270.0).of("tracker_jira")
    assert not back.down and back.recovered_at == 260.0
    # Every other system is untouched, and one never observed is up.
    assert not outside.fold(seen, now=210.0).is_down("github_api")


def test_give_ups_spread_wider_than_the_window_or_with_a_success_between_are_no_outage():
    apart = [outside.Seen("model_gateway", at, False) for at in (0.0, 400.0, 800.0)]
    assert not outside.fold(apart, now=810.0).is_down("model_gateway")
    between = [
        outside.Seen("model_gateway", 0.0, False),
        outside.Seen("model_gateway", 10.0, False),
        outside.Seen("model_gateway", 20.0, True),
        outside.Seen("model_gateway", 30.0, False),
    ]
    found = outside.fold(between, now=40.0).of("model_gateway")
    assert not found.down and found.recovered_at is None, "it was never down, so it never recovered"


def test_a_down_system_nothing_has_tried_for_a_window_is_tried_by_one_and_a_failure_puts_it_back_down():
    seen = [outside.Seen("model_provider", at, False) for at in (0.0, 10.0, 20.0)]
    assert outside.fold(seen, now=30.0).of("model_provider").quiet_at == 320.0, "for who waits for that moment"
    quiet = outside.fold(seen, now=400.0).of("model_provider")
    assert not quiet.down and quiet.unsettled and quiet.recovered_at is None and quiet.quiet_at is None
    again = outside.fold([*seen, outside.Seen("model_provider", 410.0, False)], now=420.0).of("model_provider")
    assert again.down and again.since == 0.0, "one failure after the quiet is enough: nothing worked since"
    worked = outside.fold([*seen, outside.Seen("model_provider", 410.0, True)], now=420.0).of("model_provider")
    assert not worked.down and not worked.unsettled and worked.recovered_at == 410.0


async def test_what_the_code_reports_is_counted_and_an_unknown_system_or_an_unreadable_page_reads_as_up(monkeypatch):
    assert await outside.down() == []
    outside.gave_up("no_such_system")
    outside.worked("sandbox_host")
    _put_down("sandbox_host", 2)
    assert await outside.down() == []
    _put_down("sandbox_host", 1)
    [found] = await outside.down()
    assert (found.system.id, found.source) == ("sandbox_host", "observed") and found.since.tzinfo is UTC

    async def unreadable() -> dict[str, str]:
        raise httpx.ConnectError("no route to the status page")

    monkeypatch.setattr(outside, "_status_page", unreadable)
    assert [d.system.id for d in await outside.down()] == ["sandbox_host"], "an unread page takes GitHub as up"
    outside.worked("sandbox_host")
    health = await outside.health()
    assert await outside.down() == [] and health.of("sandbox_host").recovered_at is not None
    assert health.recovered_after("sandbox_host", datetime(2020, 1, 1, tzinfo=UTC)) is not None
    assert health.recovered_after("sandbox_host", datetime(2999, 1, 1, tzinfo=UTC)) is None


async def test_each_give_up_of_a_retried_call_counts_against_its_hosts_system_and_an_answer_ends_it():
    answers = {"status": 503}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(answers["status"], json={})

    async with httpx.AsyncClient(transport=retrying.async_transport(httpx.MockTransport(handler))) as http:
        for _ in range(outside.GIVE_UPS):
            assert (await http.get("https://acme.atlassian.net/rest/api/3/myself")).status_code == 503
        assert [d.system.id for d in await outside.down()] == ["tracker_jira"]
        # A refusal is an answer: the service is up, whatever it thought of the request.
        answers["status"] = 404
        await http.get("https://acme.atlassian.net/rest/api/3/myself")
    assert await outside.down() == []
    with httpx.Client(transport=retrying.transport(httpx.MockTransport(handler))) as http:
        http.get("https://api.github.com/repos/o/r")
    assert await outside.down() == []


async def test_github_is_read_from_its_status_page_every_part_once_a_minute(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "components": [
                    {"name": "Actions", "status": "major_outage"},
                    {"name": "Pull Requests", "status": "degraded_performance"},
                    {"name": "API Requests", "status": "operational"},
                    {"name": "Git Operations", "status": "operational"},
                    {"name": "Pages", "status": "major_outage"},
                ]
            },
        )

    github_status.forget()
    try:
        found = await github_status.components(httpx.MockTransport(handler))
        assert found == {"Actions": "major_outage", "Pull Requests": "degraded_performance"}
        assert await github_status.actions_down() is True and len(calls) == 1, "one reading stands for a minute"
    finally:
        github_status.forget()


def _page(monkeypatch, now: dict[str, str]) -> dict[str, dict[str, str]]:
    """GitHub's status page lists these parts, as the test changes page["now"]."""
    page = {"now": now}

    async def status_page() -> dict[str, str]:
        return page["now"]

    monkeypatch.setattr(outside, "_status_page", status_page)
    return page


async def test_a_part_of_github_with_a_major_outage_is_down_and_recovers_when_the_page_stops_listing_it(monkeypatch):
    page = _page(monkeypatch, {"Actions": "major_outage", "Issues": "major_outage"})
    down = await outside.down()
    assert sorted(d.system.id for d in down) == ["github_actions", "tracker_github_issues"]
    assert {d.source for d in down} == {"status_page"}
    since = (await outside.health()).of("github_actions").since
    assert (await outside.health()).of("github_actions").since == since, "since when stays put between readings"

    page["now"] = {}
    health = await outside.health()
    assert health.down() == [] and health.of("github_actions").recovered_at is not None
    back = health.of("github_actions").recovered_at
    assert (await outside.health()).of("github_actions").recovered_at == back, "and so does when it came back"


@pytest.mark.parametrize("status", ["degraded_performance", "partial_outage", "under_maintenance"])
@pytest.mark.parametrize("system", [s for s in outside.SYSTEMS if s.component], ids=lambda s: s.id)
async def test_a_part_of_github_with_less_than_a_major_outage_has_trouble_and_is_not_down(monkeypatch, system, status):
    """2026-12-30: GitHub reported slow starts on some runners, and Muxxy said that every check and merge waited."""
    page = _page(monkeypatch, {system.component: status})
    health = await outside.health()
    assert health.down() == [] and not health.is_down(system) and health.has_trouble(system)
    assert health.first_down(outside.RUN_NEEDS) is None, "every task run still starts"
    [found] = health.troubled()
    assert (found.system, found.source) == (system, "status_page")
    assert (await outside.health()).of(system).since == health.of(system).since, "since when stays put"

    page["now"] = {}
    well = await outside.health()
    assert not well.has_trouble(system) and well.of(system).recovered_at is not None, "what was stuck is tried again"
    assert (await outside.health()).of(system).recovered_at == well.of(system).recovered_at


async def test_trouble_that_becomes_an_outage_is_down_and_recovers_when_the_outage_ends(monkeypatch):
    page = _page(monkeypatch, {"Actions": "partial_outage"})
    await outside.health()
    page["now"] = {"Actions": "major_outage"}
    worse = await outside.health()
    assert worse.is_down("github_actions") and not worse.has_trouble("github_actions")
    assert worse.of("github_actions").recovered_at is None, "getting worse is no recovery"

    page["now"] = {"Actions": "degraded_performance"}
    better = await outside.health()
    assert better.has_trouble("github_actions") and not better.is_down("github_actions")
    assert better.recovered_after("github_actions", None) is not None, "checks run again, so what waited goes on"


@pytest.mark.parametrize(
    "before,status,fails",
    [
        ({}, "major_outage", True),
        ({}, "partial_outage", True),
        # 2026-12-30: slow starts fail no check.
        ({}, "degraded_performance", False),
        ({}, "under_maintenance", False),
        # An outage that eases is not over: what failed in it is still the newest answer.
        ({"Actions": "partial_outage"}, "degraded_performance", True),
        ({"Actions": "major_outage"}, "degraded_performance", True),
    ],
)
async def test_what_failed_may_be_githubs_own_in_an_outage_a_partial_one_and_until_either_is_over(
    monkeypatch, before, status, fails
):
    page = _page(monkeypatch, before)
    await outside.health()
    page["now"] = {"Actions": status}
    for _ in range(2):
        assert (await outside.health()).fails("github_actions") is fails
    assert outside.health_now().fails("github_actions") is fails, "a read inside a loop agrees"
    page["now"] = {}
    assert not (await outside.health()).fails("github_actions")
    page["now"] = {"Actions": "degraded_performance"}
    assert not (await outside.health()).fails("github_actions"), "the next slow spell is its own"


async def test_muxxys_own_calls_giving_up_put_a_part_of_github_down_while_its_page_says_trouble(monkeypatch):
    _page(monkeypatch, {"API Requests": "partial_outage"})
    _put_down("github_api")
    health = await outside.health()
    assert health.is_down("github_api") and health.of("github_api").source == "observed"
    outside.worked("github_api")
    after = await outside.health()
    assert not after.is_down("github_api") and after.has_trouble("github_api")


async def test_services_share_what_they_observe_so_they_agree_and_a_recovery_outlives_a_restart():
    sent: list[dict] = []

    def emit(event_type: str, payload: dict | None = None, **fields: object) -> str:
        assert event_type == "outside_observed"
        sent.append({"payload": payload, "time_utc": datetime.now(UTC).isoformat()})
        return "e"

    def read(from_position: int = 0, limit: int = 500, **filters: object) -> dict:
        assert filters["event_type"] == "outside_observed"
        return {"events": list(sent)}

    outside.install(emit, read)
    _put_down("model_gateway")
    assert len(sent) == 1, "a system that fails every call is shared once in a while, not every time"
    sent.clear()
    at = datetime.now(UTC).isoformat()
    sent.extend(
        {"payload": {"system": "tracker_jira", "ok": False, "source": "observed", "id": f"other-{n}"}, "time_utc": at}
        for n in range(3)
    )
    # Another service, with nothing observed of its own, reads the same record.
    outside.forget()
    outside.install(emit, read)
    assert [d.system.id for d in await outside.down()] == ["tracker_jira"]
    outside.worked("tracker_jira")
    assert sent[-1]["payload"]["ok"] is True, "the first answer after an outage is shared"
    outside.forget()
    outside.install(emit, read)
    health = await outside.health()
    assert health.down() == [] and health.of("tracker_jira").recovered_at is not None

    def broken(*args: object, **kwargs: object) -> dict:
        raise httpx.ConnectError("the event service is down")

    outside.forget()
    outside.install(emit, broken)
    assert await outside.down() == [], "an unreadable record reads as all up"


def _shared_record() -> tuple[list[dict], object, object]:
    """The shared record as the event service keeps it, with the emit and the read a service installs."""
    sent: list[dict] = []

    def emit(event_type: str, payload: dict | None = None, **fields: object) -> str:
        assert event_type == "outside_observed"
        sent.append({"payload": payload, "time_utc": datetime.now(UTC).isoformat()})
        return "e"

    def read(from_position: int = 0, limit: int = 500, **filters: object) -> dict:
        return {"events": list(sent)}

    return sent, emit, read


async def test_a_service_that_restarted_during_an_outage_records_the_answer_that_ends_it():
    """On Dec 22, 2026 the worker restarted with the deploy that ended an outage of the task machine. It knew of no
    give-up, so no sandbox it started counted, and the machine stayed unsettled: one waiting task every five
    minutes."""
    sent, emit, read = _shared_record()
    # What the worker shared before it restarted, longer ago than a window.
    before = (datetime.now(UTC) - timedelta(seconds=outside.WINDOW_SECONDS + 60)).isoformat()
    sent.extend(
        {"payload": {"system": "sandbox_host", "ok": False, "source": "observed", "id": f"b-{n}"}, "time_utc": before}
        for n in range(outside.GIVE_UPS)
    )
    outside.install(emit, read)
    assert outside.observed().of("sandbox_host").unsettled, "nothing has tried it for a window, and nothing worked"

    # The worker after its restart: nothing observed of its own, and nothing read yet.
    outside.forget()
    outside.install(emit, read)
    outside.worked("sandbox_host")
    assert len(sent) == outside.GIVE_UPS, "by itself it knows of no give-up, so its success is not recorded"

    await outside.answered("sandbox_host", "no_such_system")
    assert (sent[-1]["payload"]["system"], sent[-1]["payload"]["ok"]) == ("sandbox_host", True)
    # Every other service now reads the machine as back, for every task at once.
    outside.forget()
    outside.install(emit, read)
    state = (await outside.health()).of("sandbox_host")
    assert not state.down and not state.unsettled and state.recovered_at is not None


async def test_an_answer_is_recorded_on_what_the_service_saw_when_the_shared_record_is_unreadable_or_slow(monkeypatch):
    sent: list[dict] = []

    def emit(event_type: str, payload: dict | None = None, **fields: object) -> str:
        sent.append(dict(payload or {}))
        return "e"

    def broken(*args: object, **kwargs: object) -> dict:
        raise httpx.ConnectError("the event service is down")

    outside.install(emit, broken)
    _put_down("model_gateway")
    await outside.answered("model_gateway")
    assert (sent[-1]["system"], sent[-1]["ok"]) == ("model_gateway", True)
    assert await outside.down() == []

    # A record that takes longer to read than an answer waits for: the answer is recorded, and nothing is raised.
    _put_down("sandbox_host")
    release = threading.Event()

    def slow(now: float | None = None) -> outside.Health:
        release.wait(5)
        return outside.Health()

    monkeypatch.setattr(outside, "observed", slow)
    monkeypatch.setattr(outside, "ANSWERED_SECONDS", 0.02)
    began = time.monotonic()
    try:
        await outside.answered("sandbox_host")
    finally:
        release.set()
    assert time.monotonic() - began < 2
    assert (sent[-1]["system"], sent[-1]["ok"]) == ("sandbox_host", True)


class _Record:
    """The shared record of outside systems, as the event client keeps it: what each service emitted."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def emit(self, event_type: str, payload: dict | None = None, **fields: object) -> str:
        assert event_type == "outside_observed"
        self.sent.append(dict(payload or {}))
        return "e"

    def read(self, from_position: int = 0, limit: int = 500, **filters: object) -> dict:
        return {"events": []}

    def told(self, source: str) -> list[tuple[str, bool]]:
        return [(p["system"], p["ok"]) for p in self.sent if p["source"] == source]


async def test_a_system_that_comes_up_when_its_window_ends_is_told_once_by_the_watch():
    """Nothing records the moment a quiet system reads as up again, so every page once read the systems every 30
    seconds to see it. The planner's watch tells it, and every other change of its reading."""
    record = _Record()
    outside.install(record.emit, record.read)
    _put_down("model_provider")
    record.sent.clear()
    start = time.time()

    assert (await outside.watch(start + 1)).is_down("model_provider")
    assert record.told("reading") == [("model_provider", False)], "a give-up the share interval kept back is told"
    record.sent.clear()
    await outside.watch(start + 2)
    assert record.sent == [], "nothing changed, so nothing is told"

    quiet = await outside.watch(start + outside.WINDOW_SECONDS + 60)
    assert quiet.of("model_provider").unsettled and not quiet.is_down("model_provider")
    [told] = record.sent
    assert (told["system"], told["ok"], told["source"]) == ("model_provider", True, "reading")
    assert "whole window" in told["why"]
    record.sent.clear()
    await outside.watch(start + outside.WINDOW_SECONDS + 90)
    assert record.sent == [], "told once"


def test_only_the_watchs_reading_says_that_a_system_went_down_or_came_back():
    """The Task Manager wakes for a reading alone: a try its own calls make would wake it with each."""
    reading = {"system": "github", "ok": False, "source": outside.READING, "why": "it did not answer"}
    assert outside.changed({"payload": reading})
    assert not outside.changed({"payload": {**reading, "source": "planner"}})
    assert not outside.changed({"payload": None})


def test_a_reading_event_observes_nothing():
    """It tells the pages to read again. Folded, it leaves every system as it was: a quiet system is still tried by
    one piece of work, and no recovery is made up."""
    seen = [outside.Seen("model_provider", at, False) for at in (0.0, 10.0, 20.0)]
    told = outside.Seen("model_provider", 400.0, True, outside.READING)
    assert outside.fold([*seen, told], now=410.0) == outside.fold(seen, now=410.0)
    state = outside.fold([*seen, told, outside.Seen("model_provider", 420.0, False)], now=430.0).of("model_provider")
    assert state.down and state.recovered_at is None, "one failure after the quiet still puts it back down"


async def test_the_watch_records_each_part_of_github_its_status_page_starts_or_stops_listing(monkeypatch):
    page: dict[str, dict[str, str]] = {"now": {}}

    async def status_page() -> dict[str, str]:
        return page["now"]

    monkeypatch.setattr(outside, "_status_page", status_page)
    record = _Record()
    outside.install(record.emit, record.read)
    await outside.watch()
    assert record.sent == []

    page["now"] = {"Actions": "major_outage"}
    await outside.watch()
    await outside.watch()
    assert record.told("status_page") == [("github_actions", False)]
    assert record.told("reading") == [("github_actions", False)]

    record.sent.clear()
    page["now"] = {}
    await outside.watch()
    await outside.watch()
    assert record.told("status_page") == [("github_actions", True)]
    assert record.told("reading") == [("github_actions", True)]


async def test_the_watch_tells_every_page_when_trouble_starts_worsens_and_ends(monkeypatch):
    page = _page(monkeypatch, {})
    record = _Record()
    outside.install(record.emit, record.read)
    await outside.watch()
    for now, told in (
        ({"Actions": "degraded_performance"}, [("github_actions", False)]),
        ({"Actions": "partial_outage"}, []),
        ({"Actions": "major_outage"}, [("github_actions", False)]),
        ({}, [("github_actions", True)]),
    ):
        record.sent.clear()
        page["now"] = now
        await outside.watch()
        await outside.watch()
        assert record.told("reading") == told, now


def test_the_thresholds_are_settings_checked_at_startup_and_a_bad_one_falls_back(monkeypatch, caplog):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.delenv("MH_OUTSIDE_GIVE_UPS", raising=False)
    assert fallback.count("MH_OUTSIDE_GIVE_UPS", 3) == 3
    monkeypatch.setenv("MH_OUTSIDE_GIVE_UPS", "5")
    assert fallback.count("MH_OUTSIDE_GIVE_UPS", 3) == 5 and fallback.DEFAULTED == {}
    with caplog.at_level(logging.ERROR):
        for bad in ("0", "-1", "many", "2.5"):
            monkeypatch.setenv("MH_OUTSIDE_GIVE_UPS", bad)
            assert fallback.count("MH_OUTSIDE_GIVE_UPS", 3) == 3, bad
    assert fallback.DEFAULTED["MH_OUTSIDE_GIVE_UPS"]["fix"].startswith("Set MH_OUTSIDE_GIVE_UPS to a whole number")


# --- the endpoint every page reads ---


async def test_the_endpoint_lists_what_is_down_with_its_sentence_and_what_of_the_callers_work_it_holds():
    _put_down("model_provider")
    down = await outside.down()

    class Tasks:
        def list(self, statuses, goal_id, limit):
            waits = {"situation": "waits_on_outside", "owner": "outside", "system": "model_provider"}
            return [
                {"id": "t-1", "status": "failed", "standing": waits},
                {"id": "t-2", "status": "queued", "held": {"kind": "outside", "detail": {"system": "model_provider"}}},
                {"id": "t-3", "status": "running", "standing": {"situation": "working", "owner": "workflow"}},
            ]

    counts = {"model_provider": 2}
    answer = outside_api.view(down, counts, datetime(2026, 12, 2, 12, 0, tzinfo=UTC))
    assert answer["checked_at"] == "2026-12-02T12:00:00+00:00"
    [found] = answer["down"]
    assert set(found) == {"id", "name", "since", "says", "url", "source", "ours", "held"}
    assert (found["id"], found["name"], found["held"]) == ("model_provider", "Model provider", 2)
    assert found["says"] == outside.says("model_provider") and found["url"] is None and found["ours"] is False
    assert datetime.fromisoformat(found["since"]).tzinfo is not None
    assert outside_api.view([], {})["down"] == [] and answer["trouble"] == []


async def test_the_endpoint_lists_trouble_apart_from_what_is_down(monkeypatch):
    _page(monkeypatch, {"Actions": "degraded_performance"})
    monkeypatch.setattr(outside_api, "held", lambda tasks: {"github_actions": 1})
    app = FastAPI()
    outside_api.register(app, lambda: "dave", object())

    answer = TestClient(app).get("/v1/outside").json()

    assert answer["down"] == []
    [found] = answer["trouble"]
    assert (found["id"], found["held"], found["url"]) == ("github_actions", 1, outside.GITHUB_STATUS_URL)
    assert found["says"] == (
        "GitHub Actions is having trouble, so some checks may be late. Muxxy keeps working. Nothing is needed from you."
    )


def test_the_status_page_parts_and_the_systems_that_read_them_are_the_same_list():
    """A part read from the status page with no system to hold it, or a system naming a part never read, is drift."""
    in_systems = {system.component for system in outside.SYSTEMS if system.component}
    assert set(github_status.COMPONENTS) == in_systems


def test_a_stored_system_the_registry_no_longer_lists_reads_as_unknown():
    assert outside.get("github_webhooks") is None
    health = outside.Health({"github_webhooks": outside.State("github_webhooks", down=True, since=time.time())})
    assert health.down() == []
