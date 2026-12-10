"""A repo's open security alerts become issues, once each (planner/security_alerts.py)."""

import asyncio
import uuid

import pytest

from meta_harness.planner import repos, security_alerts
from meta_harness import code_hosts, problems
from meta_harness.code_hosts import github as github_adapter
from meta_harness.github_app import GitHubAppError

from .test_planner import Events, migrated  # noqa: F401
from .test_planning import WritingTracker


def _alert(kind: str, number: int, severity: str, summary: str = "SQL built from user input") -> dict:
    return {
        "kind": kind,
        "number": number,
        "severity": severity,
        "summary": summary,
        "where": "src/app.py",
        "fix": "2.15.0" if kind == "dependency" else "",
        "url": f"https://github.com/o/r/security/{kind}/{number}",
    }


@pytest.fixture
def repo(monkeypatch, migrated):  # noqa: F811
    name = f"acme/alerts-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(repos, "registry", lambda: {name.lower(): repos.Repo(name, "github", [])})
    return name


def _serve(monkeypatch, alerts: list[dict] | Exception) -> None:
    async def security_alerts_of(name):
        if isinstance(alerts, Exception):
            raise alerts
        return alerts

    monkeypatch.setattr(code_hosts.GitHub, "security_alerts", staticmethod(security_alerts_of))


def test_each_new_high_or_critical_alert_is_filed_once_and_a_lower_one_is_left(repo, monkeypatch):
    tracker, events = WritingTracker(), Events()
    _serve(
        monkeypatch,
        [
            _alert("code_scanning", 3, "high"),
            _alert("dependency", 7, "critical", "PyJWT accepts a forged key"),
            _alert("dependency", 8, "medium"),
        ],
    )

    filed = asyncio.run(security_alerts.file_all(tracker, events))

    assert len(filed) == 2 and [i.ref for i in tracker.created] == filed
    code, dependency = tracker.created
    assert code.title == "Code scanning alert, high: SQL built from user input" and code.labels == []
    assert "- Where: `src/app.py`" in code.body and "/security/code_scanning/3" in code.body
    assert "- Fixed in: 2.15.0" in dependency.body
    stored = [p for kind, p in events.events if kind == "security_alert_filed"]
    assert [(p["kind"], p["number"], p["severity"]) for p in stored] == [
        ("code_scanning", 3, "high"),
        ("dependency", 7, "critical"),
    ]

    # The next day's read files nothing it filed before, and takes a new one.
    _serve(monkeypatch, [_alert("code_scanning", 3, "high"), _alert("code_scanning", 4, "critical")])
    again = asyncio.run(security_alerts.file_all(tracker, events))
    assert len(again) == 1 and len(tracker.created) == 3


def test_a_tracker_that_refuses_leaves_the_alert_to_be_filed_at_the_next_read(repo, monkeypatch):
    tracker, events = WritingTracker(), Events()
    tracker.refuse_at = 1
    _serve(monkeypatch, [_alert("code_scanning", 3, "high")])

    assert asyncio.run(security_alerts.file_all(tracker, events)) == []
    assert len(asyncio.run(security_alerts.file_all(tracker, events))) == 1


def test_a_refusal_is_setup_with_its_remedy_and_an_outage_is_not(repo, monkeypatch, caplog):
    """GitHub answers 422 "The permissions requested are not granted to this installation" (production,
    2026-12-04), 403 for alerts turned off or its rate limit, and 5xx for its own trouble. Only a grant or a
    setting the sysadmin can change is setup."""
    grant = 'Grant the GitHub App "Code scanning alerts: Read-only"'
    cases = (
        (422, 'answered 422: {"message":"The permissions requested are not granted to this installation."}', grant),
        (403, 'answered 403: {"message":"Resource not accessible by integration"}', grant),
        (403, "answered 403", f"{grant}, or turn those alerts on for the repo"),
        (403, 'answered 403: {"message":"Code scanning is not enabled for this repository"}', "Turn those alerts on"),
        (403, 'answered 403: {"message":"Advanced Security must be enabled for this repository"}', "Turn those"),
        (403, 'answered 403: {"message":"API rate limit exceeded for installation"}', None),
        (403, 'answered 403: {"message":"You have exceeded a secondary rate limit"}', None),
        (422, 'answered 422: {"message":"Validation Failed"}', None),
        (502, "answered 502", None),
    )
    for status, said, remedy in cases:
        caplog.clear()
        _serve_kinds(monkeypatch, code_hosts.CodeHostError(f"GitHub {said}", retryable=False, status=status), [])
        with caplog.at_level("WARNING"):
            asyncio.run(security_alerts.file_all(WritingTracker(), Events()))
        [(message, mark)] = _marks(caplog)
        assert mark == ("setup" if remedy else "outside"), said
        assert (remedy or "The next day's read tries again") in message, said


async def test_the_code_hosts_alerts_are_read_as_one_list_and_a_kind_turned_off_gives_none(monkeypatch):
    async def github(name, permissions, method, path, **kwargs):
        if path.endswith("/code-scanning/alerts"):
            raise code_hosts.CodeHostError("no analysis found", retryable=False, status=404)
        return [
            {
                "number": 7,
                "html_url": "https://github.com/o/r/security/dependabot/7",
                "dependency": {"package": {"name": "pyjwt"}},
                "security_advisory": {"severity": "High", "summary": "PyJWT accepts a forged key"},
                "security_vulnerability": {"first_patched_version": {"identifier": "2.15.0"}},
            }
        ]

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))

    assert await code_hosts.of().security_alerts("o/r") == [
        {
            "kind": "dependency",
            "number": 7,
            "severity": "high",
            "summary": "PyJWT accepts a forged key",
            "where": "pyjwt",
            "fix": "2.15.0",
            "url": "https://github.com/o/r/security/dependabot/7",
        }
    ]


NOT_GRANTED_422 = 'GitHub answered 422: {"message":"The permissions requested are not granted to this installation."}'
CODE_ALERT = {
    "number": 3,
    "html_url": "https://github.com/o/r/security/code-scanning/3",
    "rule": {"security_severity_level": "high", "description": "SQL built from user input"},
    "most_recent_instance": {"location": {"path": "src/app.py"}},
}
DEPENDENCY_ALERT = {
    "number": 7,
    "html_url": "https://github.com/o/r/security/dependabot/7",
    "dependency": {"package": {"name": "pyjwt"}},
    "security_advisory": {"severity": "critical", "summary": "PyJWT accepts a forged key"},
}


def _serve_kinds(monkeypatch, code: list | Exception, dependency: list | Exception) -> None:
    """The code host answers each kind of alert read with its list, or raises."""

    async def github(name, permissions, method, path, **kwargs):
        answer = code if path.endswith("/code-scanning/alerts") else dependency
        if isinstance(answer, code_hosts.CodeHostError):
            # What the adapter makes of the GitHub App's failure, as its _github does (github.app_failed).
            failed = GitHubAppError(str(answer), retryable=answer.retryable, status=answer.status)
            raise github_adapter.app_failed(failed, permissions)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))


def _marks(caplog) -> list[tuple[str, str | None]]:
    """Each warning, with the kind System health gives it (problems.mark)."""
    return [(r.getMessage(), problems.mark(r)) for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.parametrize(
    "refused, read, grant",
    [
        ("code", "dependency", "Code scanning alerts: Read-only"),
        ("dependency", "code", "Dependabot alerts: Read-only"),
    ],
)
def test_a_kind_without_its_grant_is_setup_and_the_other_kind_is_still_filed(
    repo, monkeypatch, caplog, refused, read, grant
):
    """An installation with Dependabot read access and no code scanning access is refused a code scanning token
    with a 422, and its Dependabot alerts are still filed (VL-15226). The reverse holds too."""
    refusal = code_hosts.CodeHostError(NOT_GRANTED_422, retryable=False, status=422)
    answers = {"code": [CODE_ALERT], "dependency": [DEPENDENCY_ALERT], refused: refusal}
    _serve_kinds(monkeypatch, answers["code"], answers["dependency"])
    tracker = WritingTracker()

    with caplog.at_level("WARNING"):
        filed = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert len(filed) == 1
    assert tracker.created[0].title.startswith("Code scanning" if read == "code" else "Dependency")
    [(said, mark)] = _marks(caplog)
    assert mark == "setup" and grant in said and repo in said


def test_a_repo_with_neither_grant_files_nothing_and_names_both_grants(repo, monkeypatch, caplog):
    refusal = code_hosts.CodeHostError(NOT_GRANTED_422, retryable=False, status=422)
    _serve_kinds(monkeypatch, refusal, code_hosts.CodeHostError("GitHub answered 403", retryable=False, status=403))

    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.file_all(WritingTracker(), Events())) == []

    marks = _marks(caplog)
    assert [mark for _, mark in marks] == ["setup", "setup"]
    assert "Code scanning alerts: Read-only" in marks[0][0] and "Dependabot alerts: Read-only" in marks[1][0]


def test_an_outage_on_one_kind_files_the_other_and_is_still_reported(repo, monkeypatch, caplog):
    _serve_kinds(monkeypatch, code_hosts.CodeHostError("GitHub answered 502", status=502), [DEPENDENCY_ALERT])
    tracker = WritingTracker()

    with caplog.at_level("WARNING"):
        filed = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert len(filed) == 1 and tracker.created[0].title.startswith("Dependency")
    # An outage is no grant of the sysadmin's: logged, unmarked, and read again the next day.
    [(said, mark)] = _marks(caplog)
    assert mark == "outside" and "502" in said and "The next day's read tries again" in said


async def test_an_outage_on_one_kind_raises_with_the_other_kinds_alerts(monkeypatch):
    _serve_kinds(monkeypatch, [CODE_ALERT], code_hosts.CodeHostError("GitHub answered 502", status=502))

    with pytest.raises(code_hosts.AlertsPartlyRead) as raised:
        await code_hosts.of().security_alerts("o/r")

    assert raised.value.status == 502 and [a["kind"] for a in raised.value.found] == ["code_scanning"]


def test_a_kind_turned_off_and_an_outage_on_the_other_is_reported_as_the_outage(repo, monkeypatch, caplog):
    _serve_kinds(
        monkeypatch,
        code_hosts.CodeHostError("no analysis found", retryable=False, status=404),
        code_hosts.CodeHostError("GitHub answered 502", status=502),
    )

    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.file_all(WritingTracker(), Events())) == []

    [(said, mark)] = _marks(caplog)
    assert mark == "outside" and "dependency alerts: GitHub answered 502" in said


def test_both_kinds_failing_differently_keep_both_errors(repo, monkeypatch, caplog):
    _serve_kinds(
        monkeypatch,
        code_hosts.CodeHostError("GitHub answered 502", status=502),
        code_hosts.CodeHostError('GitHub answered 422: {"message":"Validation Failed"}', retryable=False, status=422),
    )

    with pytest.raises(code_hosts.AlertsPartlyRead) as raised:
        asyncio.run(code_hosts.of().security_alerts("o/r"))
    assert [(kind, err.status) for kind, err in raised.value.errors] == [("code_scanning", 502), ("dependency", 422)]
    assert "code scanning alerts: GitHub answered 502" in str(raised.value) and "Validation Failed" in str(raised.value)

    with caplog.at_level("WARNING"):
        asyncio.run(security_alerts.file_all(WritingTracker(), Events()))
    marks = _marks(caplog)
    assert [mark for _, mark in marks] == ["outside", "outside"]
    assert "502" in marks[0][0] and "Validation Failed" in marks[1][0]


TOKEN_POST = "GitHub POST /app/installations/9/access_tokens answered"


@pytest.mark.parametrize(
    "status, text",
    [
        (401, '{"message":"A JSON web token could not be decoded"}'),
        (403, '{"message":"This installation has been suspended"}'),
        (403, '{"message":"API rate limit exceeded"}'),
    ],
)
async def test_a_refused_token_that_names_no_missing_grant_is_an_outage(monkeypatch, status, text):
    """A token request refused for another reason than a missing grant is never alerts turned off: it is kept as a
    failure, so it is reported and read again."""
    refusal = code_hosts.CodeHostError(f"{TOKEN_POST} {status}: {text}", retryable=False, status=status)
    _serve_kinds(monkeypatch, refusal, [DEPENDENCY_ALERT])

    with pytest.raises(code_hosts.AlertsPartlyRead) as raised:
        await code_hosts.of().security_alerts("o/r")

    assert [(kind, err.status) for kind, err in raised.value.errors] == [("code_scanning", status)]
    assert [a["kind"] for a in raised.value.found] == ["dependency"]


@pytest.mark.parametrize("status", [403, 422])
def test_a_token_refused_for_a_missing_grant_is_setup_with_its_remedy(repo, monkeypatch, caplog, status):
    said = f'{TOKEN_POST} {status}: {{"message":"The permissions requested are not granted to this installation."}}'
    _serve_kinds(monkeypatch, code_hosts.CodeHostError(said, retryable=False, status=status), [])

    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.file_all(WritingTracker(), Events())) == []

    [(message, mark)] = _marks(caplog)
    assert mark == "setup" and 'Grant the GitHub App "Code scanning alerts: Read-only" in its settings' in message


async def test_alerts_turned_off_are_skipped_without_a_word(monkeypatch, caplog):
    _serve_kinds(monkeypatch, code_hosts.CodeHostError("GitHub GET answered 404", status=404), [])

    with caplog.at_level("WARNING"):
        assert await code_hosts.of().security_alerts("o/r") == []
    assert _marks(caplog) == []


def test_a_filing_with_no_place_to_fix_is_muxxys_own_fault_and_the_other_alerts_are_still_filed(
    repo, monkeypatch, caplog
):
    """On 2026-12-10 this filing failed 41 times in a day as a setup problem: it asks for a goal's project, and
    the filing is for no goal, so the sysadmin had no setting to change."""
    from meta_harness.trackers import TrackerSettingError

    tracker = WritingTracker()
    made = tracker.create_issue

    async def create_issue(repo_name, title, body, labels, *args, **kwargs):
        if title.startswith("Code scanning"):
            raise TrackerSettingError("no Jira project is named: choose it when creating the goal.")
        return await made(repo_name, title, body, labels, *args, **kwargs)

    tracker.create_issue = create_issue
    _serve_kinds(monkeypatch, [CODE_ALERT], [DEPENDENCY_ALERT])

    with caplog.at_level("WARNING"):
        filed = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert len(filed) == 1 and tracker.created[0].title.startswith("Dependency")
    [record] = [r for r in caplog.records if "could not be filed" in r.getMessage()]
    assert problems.mark(record) == "defect" and "no Jira project is named" in record.getMessage()


def test_a_filing_refused_for_a_setting_with_a_place_is_setup_with_that_place(repo, monkeypatch, caplog):
    from meta_harness.trackers import TrackerSettingError

    tracker = WritingTracker()

    async def create_issue(repo_name, title, body, labels, *args, **kwargs):
        raise TrackerSettingError("Jira's site is not set", fix_at="config:trackers")

    tracker.create_issue = create_issue
    _serve_kinds(monkeypatch, [CODE_ALERT], [])

    with caplog.at_level("WARNING"):
        asyncio.run(security_alerts.file_all(tracker, Events()))

    [record] = [r for r in caplog.records if "could not be filed" in r.getMessage()]
    assert (problems.mark(record), problems.fix_at(record)) == ("setup", "config:trackers")


def test_a_jira_filing_for_no_goal_waits_for_the_sites_default_project(repo, monkeypatch, caplog):
    """With Jira as the default tracker, the filing asked for a goal's project and failed 125 times in a week. It
    writes to the project a new goal starts with, once the site names one."""
    import httpx

    from meta_harness.trackers import Issue, Trackers
    from meta_harness.trackers import registry as tracker_registry
    from meta_harness.trackers.jira import JiraTracker, Site

    created: list[tuple[str, str]] = []

    async def create_issue(self, repo_name, title, body, labels, parent=None):
        project = self._project()
        created.append((project, title))
        return Issue(f"jira:{project}-1", repo_name, 1, title, body, list(labels), "open")

    async def list_open(self, repo_name, label):
        self._project()
        return []

    monkeypatch.setattr(JiraTracker, "create_issue", create_issue)
    monkeypatch.setattr(JiraTracker, "list_open", list_open)
    site = {"site": "https://acme.atlassian.net"}
    monkeypatch.setattr(tracker_registry, "document", lambda: {"default": "jira", "trackers": {"jira": site}})
    refuses = httpx.MockTransport(lambda request: httpx.Response(500))
    jira = JiraTracker("bot@example.com", "t", site=lambda: Site(site=site["site"]), transport=refuses)
    trackers, events = Trackers([jira], default=lambda: "jira"), Events()
    _serve_kinds(monkeypatch, [CODE_ALERT], [])

    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.file_all(trackers, events)) == []
    [record] = [r for r in caplog.records if "could not be filed" in r.getMessage()]
    assert "no Jira project is named" in record.getMessage() and problems.mark(record) == "defect"
    assert created == [] and security_alerts._known(repo) == set()

    site["default_project"] = "PROJ"
    assert asyncio.run(security_alerts.file_all(trackers, events)) == ["jira:PROJ-1"]
    assert [project for project, _ in created] == ["PROJ"]
    assert security_alerts._known(repo) == {("code_scanning", 3)}
