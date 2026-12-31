"""A repo's open security alerts become issues, once each (planner/security_alerts.py)."""

import asyncio
import uuid

import pytest

from meta_harness.planner import repos, security_alerts, sizing, splits, themes
from meta_harness import code_hosts, db, fallback, issue_text, problems
from meta_harness.health import scheduled
from meta_harness.trackers.base import MOVED, UNSET, Ready
from meta_harness.code_hosts import github as github_adapter
from meta_harness.github_app import GitHubAppError

from .test_issue_builder import spied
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


def test_an_alerts_issue_is_completed_before_it_is_filed_under_no_goal(repo, monkeypatch):
    """An alert's issue says where the alert is and how to fix it, with no acceptance checks or Paths: line: the
    issue builder drafts both, so a goal that watches the label takes it in complete."""
    tracker, events = WritingTracker(), Events()
    _serve(monkeypatch, [_alert("code_scanning", 3, "high")])

    asyncio.run(security_alerts.file_all(tracker, events))

    [issue] = tracker.created
    assert issue_text.acceptance_checks(issue.body) == ["make test"] and issue_text.issue_paths(issue.body) == ["src"]
    [drafted] = [p for kind, p in events.events if kind == "issue_fix_drafted"]
    assert drafted["goal_id"] == "" and drafted["ref"].startswith("draft:")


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

    # The worst first, so a pass cut at its most files it.
    assert len(filed) == 2 and [i.ref for i in tracker.created] == filed
    dependency, code = tracker.created
    assert code.title == "Code scanning alert, high: SQL built from user input"
    assert code.labels == dependency.labels == [themes.alerts_label()]
    assert "- Where: `src/app.py`" in code.body and "/security/code_scanning/3" in code.body
    assert "- Fixed in: 2.15.0" in dependency.body
    stored = [p for kind, p in events.events if kind == "security_alert_filed"]
    assert [(p["kind"], p["number"], p["severity"]) for p in stored] == [
        ("dependency", 7, "critical"),
        ("code_scanning", 3, "high"),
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
            "advisory": "",
            "rule": "",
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
        filed = asyncio.run(security_alerts.check(tracker, Events()))

    with db.session() as conn:
        [daily] = [source for source in scheduled.coverage(conn) if source.name == "security alerts"]
    assert daily.passed is False
    assert len(filed) == 1
    assert tracker.created[0].title.startswith("Code scanning" if read == "code" else "Dependency")
    [(said, mark)] = _marks(caplog)
    assert mark == "setup" and grant in said and repo in said


def test_a_repo_with_neither_grant_files_nothing_and_names_both_grants(repo, monkeypatch, caplog):
    refusal = code_hosts.CodeHostError(NOT_GRANTED_422, retryable=False, status=422)
    _serve_kinds(monkeypatch, refusal, code_hosts.CodeHostError("GitHub answered 403", retryable=False, status=403))

    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.check(WritingTracker(), Events())) == []

    with db.session() as conn:
        [daily] = [source for source in scheduled.coverage(conn) if source.name == "security alerts"]
    assert daily.passed is False and daily.failures >= 1
    marks = _marks(caplog)
    assert [mark for _, mark in marks] == ["setup", "setup"]
    assert "Code scanning alerts: Read-only" in marks[0][0] and "Dependabot alerts: Read-only" in marks[1][0]


def test_an_outage_on_one_kind_files_the_other_and_is_still_reported(repo, monkeypatch, caplog):
    _serve_kinds(monkeypatch, code_hosts.CodeHostError("GitHub answered 502", status=502), [DEPENDENCY_ALERT])
    tracker = WritingTracker()

    with caplog.at_level("WARNING"):
        filed = asyncio.run(security_alerts.check(tracker, Events()))

    assert len(filed) == 1 and tracker.created[0].title.startswith("Dependency")
    with db.session() as conn:
        [daily] = [source for source in scheduled.coverage(conn) if source.name == "security alerts"]
    assert daily.passed is False and daily.interval_seconds == security_alerts.EVERY_SECONDS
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


def test_on_jira_an_alert_is_filed_in_the_sites_default_project_and_waits_while_there_is_none(
    repo, monkeypatch, caplog
):
    """The filing is for no goal, so it uses the project a new goal starts with. In one week of production it was
    logged 125 times, as it asked for a goal's project and found none."""
    from meta_harness.trackers import GitHubTracker, Issue, Trackers, registry
    from meta_harness.trackers.jira import JiraTracker, Site

    site = {"site": "https://example.atlassian.net", "projects": {"PROJ": {}}}
    monkeypatch.setattr(registry, "document", lambda: {"default": "jira", "trackers": {"jira": site}})
    created: list[tuple[str, str]] = []

    async def create_issue(self, repo_name, title, body, labels, parent=None):
        project = self._project()
        created.append((project, title))
        number = 1_000_000 + uuid.uuid4().int % 10**6
        return Issue(f"jira:{project}-{number}", repo_name, number, title, body, labels, "open")

    async def list_open(self, repo_name, label):
        return []

    monkeypatch.setattr(JiraTracker, "create_issue", create_issue)
    monkeypatch.setattr(JiraTracker, "list_open", list_open)
    jira = JiraTracker("bot@example.com", "t", site=lambda: Site(site=site["site"], projects=site["projects"]))
    trackers = Trackers([GitHubTracker(None), jira], default=registry.default)
    _serve_kinds(monkeypatch, [CODE_ALERT], [])

    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.file_all(trackers, Events())) == []
    [record] = [r for r in caplog.records if "could not be filed" in r.getMessage()]
    assert problems.mark(record) == "defect" and "no Jira project is named" in record.getMessage()
    assert created == [] and security_alerts._known(repo) == set()

    # A project with no pick-up status gets nothing filed: nothing there would be picked up (ready.chosen).
    site["default_project"] = "PROJ"
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert asyncio.run(security_alerts.file_all(trackers, Events())) == []
    [record] = [r for r in caplog.records if "could not be filed" in r.getMessage()]
    assert "The Jira project PROJ has no pick-up status" in record.getMessage() and created == []

    async def make_ready(self, ref):
        return Ready(MOVED, "trackers.jira.projects.PROJ.pickup_status")

    monkeypatch.setattr(JiraTracker, "make_ready", make_ready)
    site["projects"] = {"PROJ": {"pickup_status": "Ready for Development"}}
    [ref] = asyncio.run(security_alerts.file_all(trackers, Events()))

    assert ref.startswith("jira:PROJ-") and [project for project, _ in created] == ["PROJ"]
    assert security_alerts._known(repo) == {("code_scanning", 3)}


def _scan(number: int, cve: str, where: str = "library/harness-pi", severity: str = "high") -> dict:
    """An image scan's alert, as Trivy uploads it: its rule is the CVE it found."""
    return {
        "kind": "code_scanning",
        "number": number,
        "severity": severity,
        "summary": f"{cve} lets an archive write outside its folder",
        "where": where,
        "fix": "8.0.0",
        "url": f"https://github.com/o/r/security/code-scanning/{number}",
        "advisory": cve,
        "rule": cve,
    }


def _codeql(number: int, rule: str, where: str) -> dict:
    return {**_alert("code_scanning", number, "high"), "rule": rule, "where": where, "advisory": ""}


class ReadyTracker(WritingTracker):
    """A tracker that moves an issue to its project's pick-up status, as Jira's does, or refuses to. unset: the
    project names no pick-up status."""

    def __init__(self, refuse: bool = False, unset: bool = False):
        super().__init__()
        self.ready: list[str] = []
        self.refuse, self.unset = refuse, unset

    async def make_ready(self, ref):
        if self.refuse:
            from meta_harness.trackers import TrackerSettingError

            raise TrackerSettingError("its workflow has no move to 'Ready for Development'", fix_at="config:trackers")
        if self.unset:
            return Ready(UNSET, "trackers.jira.projects.VL.pickup_status", "The Jira project VL has no pick-up status")
        self.ready.append(ref)
        return Ready(MOVED, "trackers.jira.projects.VL.pickup_status")


def test_one_cve_found_in_many_places_is_one_issue_and_a_new_alert_for_it_is_a_comment(repo, monkeypatch):
    """An image scan reported one CVE 8 times, and the planner filed 8 issues for one fix (production,
    2026-12-10)."""
    tracker, events = ReadyTracker(), Events()
    _serve(monkeypatch, [_scan(n, "CVE-2026-53613") for n in range(198, 230, 4)])
    drafts = spied(monkeypatch)

    [ref] = asyncio.run(security_alerts.file_all(tracker, events))

    [issue] = tracker.created
    assert [d.key.split(":")[0] for d in drafts] == ["security-alert"], "filed by the issue builder"
    assert issue.title.startswith("Code scanning alerts, high: CVE-2026-53613: ")
    assert issue.labels == [themes.alerts_label()] and tracker.ready == [ref]
    assert issue.body.count("- Alert: ") == 8 and "8 open security alerts that one change fixes" in issue.body
    assert len([p for kind, p in events.events if kind == "security_alert_filed" and p["ref"] == ref]) == 8

    # The next day the scan finds it once more: the open issue is told, and nothing new is filed.
    _serve(monkeypatch, [*(_scan(n, "CVE-2026-53613") for n in range(198, 230, 4)), _scan(240, "CVE-2026-53613")])
    assert asyncio.run(security_alerts.file_all(tracker, events)) == [ref]
    assert len(tracker.created) == 1 and tracker.ready == [ref]
    [(told, said)] = tracker.comments
    assert told == ref and "/code-scanning/240" in said and "The same change fixes it." in said
    assert "/code-scanning/198" not in said


def test_an_alerts_issue_too_large_for_one_run_is_filed_as_its_parts_and_the_last_holds_the_alerts(repo, monkeypatch):
    async def size_issue(issue, transport=None, **how):
        size = "small" if splits.is_part(issue.body) else "large"
        return sizing.parse({"size": size, "reasons": [], "missing": [], "split": []}, issue, "test:sizer", "0")

    monkeypatch.setattr(sizing, "size_issue", size_issue)
    tracker, events = ReadyTracker(), Events()
    _serve(monkeypatch, [_scan(n, "CVE-2026-53613") for n in (198, 202)])

    filed = asyncio.run(security_alerts.file_all(tracker, events))

    first, last = tracker.created
    assert filed == [first.ref, last.ref] and tracker.ready == filed
    assert {p["ref"] for kind, p in events.events if kind == "security_alert_filed"} == {last.ref}
    _serve(monkeypatch, [_scan(n, "CVE-2026-53613") for n in (198, 202, 206)])
    assert asyncio.run(security_alerts.file_all(tracker, events)) == [last.ref]
    assert [told for told, _ in tracker.comments] == [last.ref]


def test_every_cve_of_one_package_is_one_issue(repo, monkeypatch):
    """The 22 CVEs of node-tar in the sandbox image were filed one issue each."""
    tar = "usr/local/lib/node_modules/npm/node_modules/tar/package.json"
    tracker = ReadyTracker()
    _serve(monkeypatch, [_scan(n, f"CVE-2026-1401{n}", tar) for n in range(10, 15)] + [_scan(99, "CVE-2026-9496")])

    filed = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert len(filed) == 2
    package, other = tracker.created
    assert package.title == f"Code scanning alerts, high: 5 advisories in {tar}"
    assert other.title.startswith("Code scanning alert, high: CVE-2026-9496")


def test_a_codeql_rule_is_one_issue_in_each_file(repo, monkeypatch):
    tracker = ReadyTracker()
    _serve(
        monkeypatch,
        [
            _codeql(230, "py/path-injection", "src/github.py"),
            _codeql(231, "py/path-injection", "src/github.py"),
            _codeql(232, "py/path-injection", "src/skills.py"),
        ],
    )

    assert len(asyncio.run(security_alerts.file_all(tracker, Events()))) == 2
    assert [issue.body.count("/code_scanning/") for issue in tracker.created] == [2, 1]


def test_a_dependency_alert_and_an_image_alert_for_one_cve_are_one_issue(repo, monkeypatch):
    tracker = ReadyTracker()
    dependency = {**_alert("dependency", 7, "critical", "tar writes outside its folder"), "advisory": "CVE-2026-1"}
    _serve(monkeypatch, [dependency, _scan(3, "cve-2026-1")])

    assert len(asyncio.run(security_alerts.file_all(tracker, Events()))) == 1
    assert tracker.created[0].title.startswith("Security alerts, critical: CVE-2026-1: ")


def test_an_alert_whose_issue_was_closed_is_filed_again_as_a_new_issue(repo, monkeypatch):
    tracker = ReadyTracker()
    _serve(monkeypatch, [_scan(1, "CVE-2026-2")])
    [first] = asyncio.run(security_alerts.file_all(tracker, Events()))
    tracker.issues[first].state = "closed"

    _serve(monkeypatch, [_scan(1, "CVE-2026-2"), _scan(2, "CVE-2026-2")])
    [second] = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert second != first and len(tracker.created) == 2 and not getattr(tracker, "comments", [])


def test_an_alert_filed_before_alerts_were_grouped_takes_in_the_new_alerts_for_its_cve(repo, monkeypatch):
    """The issues filed one per alert stay. A new alert for one's CVE goes on the first that is still open."""
    tracker = ReadyTracker()
    old = [tracker.add(repo, 5_000_000 + n, labels=[]) for n in range(2)]
    tracker.issues[old[0]].state = "closed"
    for n, ref in enumerate(old):
        security_alerts._remember(repo, [_scan(n + 1, "CVE-2026-3")], ref)
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.security_alert SET fixes = '{}' WHERE repo = %s", (repo.lower(),))

    _serve(monkeypatch, [_scan(1, "CVE-2026-3"), _scan(2, "CVE-2026-3"), _scan(3, "CVE-2026-3")])
    assert asyncio.run(security_alerts.file_all(tracker, Events())) == [old[1]]

    assert tracker.created == [] and [ref for ref, _ in tracker.comments] == [old[1]]
    assert security_alerts._known(repo) == {("code_scanning", 1), ("code_scanning", 2), ("code_scanning", 3)}


def test_a_new_issue_the_tracker_will_not_move_is_still_filed_and_says_where_to_fix_it(repo, monkeypatch, caplog):
    tracker = ReadyTracker(refuse=True)
    _serve(monkeypatch, [_scan(1, "CVE-2026-4")])

    with caplog.at_level("WARNING"):
        [ref] = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert security_alerts._known(repo) == {("code_scanning", 1)}
    [record] = [r for r in caplog.records if "pick-up status" in r.getMessage()]
    assert ref in record.getMessage()
    assert (problems.mark(record), problems.fix_at(record)) == ("setup", "config:trackers")


def test_a_project_with_no_pickup_status_is_logged_as_setup_once_however_many_issues_go_there(
    repo, monkeypatch, caplog
):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    tracker = ReadyTracker(unset=True)
    _serve(monkeypatch, [_scan(1, "CVE-2026-4", "pkg-1"), _scan(2, "CVE-2026-5", "pkg-2")])

    with caplog.at_level("WARNING"):
        refs = asyncio.run(security_alerts.file_all(tracker, Events()))

    assert len(refs) == 2 and tracker.ready == []
    [record] = [r for r in caplog.records if "pick-up status" in r.getMessage()]
    assert refs[0] in record.getMessage() and "The Jira project VL has no pick-up status" in record.getMessage()
    assert (problems.mark(record), problems.fix_at(record)) == ("setup", "config:trackers")
    assert list(fallback.DEFAULTED) == ["trackers.jira.projects.VL.pickup_status"], "listed in what needs you"


def test_the_most_a_pass_files_counts_issues_and_the_rest_wait_for_the_next_read(repo, monkeypatch):
    tracker = ReadyTracker()
    _serve(monkeypatch, [_scan(n, f"CVE-2026-{n}", f"pkg-{n}") for n in range(1, security_alerts.MOST + 3)])

    assert len(asyncio.run(security_alerts.file_all(tracker, Events()))) == security_alerts.MOST
    assert len(asyncio.run(security_alerts.file_all(tracker, Events()))) == 2


async def test_the_code_host_names_each_alerts_advisory_and_rule(monkeypatch):
    trivy = {**CODE_ALERT, "rule": {"id": "CVE-2026-53613", "security_severity_level": "high", "description": "x"}}
    codeql = {**CODE_ALERT, "number": 4, "rule": {"id": "py/path-injection", "security_severity_level": "high"}}
    cve = {**DEPENDENCY_ALERT, "security_advisory": {"severity": "high", "cve_id": "CVE-2026-1", "ghsa_id": "GHSA-a"}}
    ghsa = {
        **DEPENDENCY_ALERT,
        "number": 8,
        "security_advisory": {"severity": "high", "ghsa_id": "ghsa-cm62-gvxx-vmxx"},
    }
    _serve_kinds(monkeypatch, [trivy, codeql], [cve, ghsa])

    found = await code_hosts.of().security_alerts("o/r")

    assert [(a["advisory"], a["rule"]) for a in found] == [
        ("CVE-2026-53613", "CVE-2026-53613"),
        ("", "py/path-injection"),
        ("CVE-2026-1", ""),
        ("GHSA-CM62-GVXX-VMXX", ""),
    ]
