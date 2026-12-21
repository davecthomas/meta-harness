"""The account Muxxy signs in to each tracker with (`Tracker.account`, `Tracker.login`), and Jira's two addresses for
it: the site's own for an API token, Atlassian's gateway for a token with scopes, such as a service account's."""

import logging

import httpx
import pytest

from meta_harness.trackers import accounts, github, jira, own
from meta_harness.trackers.base import ABILITIES, Account, Login, TrackerError, TrackerSettingError, cannot
from meta_harness.trackers.router import WithOwn

SITE = "https://example.atlassian.net"
CLOUD = "dec922b4-54d8-4925-a2eb-ad038f811fb6"
GATEWAY = f"https://api.atlassian.com/ex/jira/{CLOUD}"
REFUSED = httpx.Response(401, json={"errorMessages": ["Client must be authenticated to access this resource."]})


class Atlassian:
    """The site and the gateway, each answering by path, and every request asked, with its host."""

    def __init__(self, site: dict | None = None, gateway: dict | None = None, tenant: dict | None = None) -> None:
        self.site, self.gateway = site or {}, gateway or {}
        self.tenant = {"cloudId": CLOUD} if tenant is None else tenant
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        self.asked.append(f"{request.method} {url}")
        if url == f"{SITE}/_edge/tenant_info":
            # A site names its cloud id to anyone, so no sign-in is sent for it.
            assert "authorization" not in request.headers
            return httpx.Response(200, json=self.tenant)
        assert request.headers["authorization"].startswith("Basic "), "every other call signs in"
        for base, answers in ((GATEWAY, self.gateway), (SITE, self.site)):
            if url.startswith(base + jira.REST):
                answer = answers.get(url[len(base + jira.REST) :], {})
                return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)
        raise AssertionError(f"nothing answers {url}")


def adapter(atlassian: Atlassian, email: str = "dave@example.com", projects: dict | None = None) -> jira.JiraTracker:
    site = jira.Site(site=SITE, projects=projects or {})
    return jira.JiraTracker(
        email, "token", site=lambda: site, transport=httpx.MockTransport(atlassian), sign_ins=jira.SignIns()
    )


ME = {
    "accountId": "acc-1",
    "displayName": "Dave Thomas",
    "emailAddress": "dave@example.com",
    "accountType": "atlassian",
}


async def test_an_api_token_works_at_the_site_as_before_and_the_account_is_a_persons():
    site = Atlassian(site={"/myself": ME, "/issue/VL-7": {"key": "VL-7", "fields": {"summary": "Fix it"}}})
    tracker = adapter(site)

    assert await tracker.account() == Account("acc-1", "Dave Thomas", person=True)
    await tracker.read("jira:VL-7")

    assert site.asked == [f"GET {SITE}/rest/api/2/myself", f"GET {SITE}/rest/api/2/issue/VL-7"]
    # Kept for the sign-in: asked once.
    await tracker.account()
    assert len(site.asked) == 2


async def test_a_token_the_site_refuses_goes_through_the_gateway_from_then_on_and_a_service_account_is_no_person():
    muxxy = {"accountId": "svc-1", "displayName": "Muxxy", "accountType": "app"}
    answers = {"/myself": muxxy, "/issue/VL-7/comment": {"id": "10"}}
    site = Atlassian(site={"/myself": REFUSED, "/issue/VL-7/comment": REFUSED, "/issue/VL-7": REFUSED}, gateway=answers)
    tracker = adapter(site, email="muxxy-abc@serviceaccount.atlassian.com")

    await tracker._call("POST", "/issue/VL-7/comment", json={"body": "hello"})
    # The site refused the call, so it went again, once, where the token works.
    assert site.asked == [
        f"POST {SITE}/rest/api/2/issue/VL-7/comment",
        f"GET {SITE}/_edge/tenant_info",
        f"GET {GATEWAY}/rest/api/2/myself",
        f"POST {GATEWAY}/rest/api/2/issue/VL-7/comment",
    ]

    site.asked.clear()
    assert await tracker.account() == Account("svc-1", "Muxxy", person=False)
    # And every call after it goes straight there, for every adapter of the same sign-in.
    bound = tracker.bound(jira.Source(repos=("o/r",), settings={"project": "VL"}))
    await bound._call("POST", "/issue/VL-7/comment", json={"body": "again"})
    assert site.asked == [f"GET {GATEWAY}/rest/api/2/myself", f"POST {GATEWAY}/rest/api/2/issue/VL-7/comment"]


async def test_an_account_whose_email_is_a_service_accounts_is_no_person_whatever_its_type():
    service = {"accountId": "svc-2", "displayName": "Muxxy", "accountType": "atlassian"}
    tracker = adapter(Atlassian(site={"/myself": service}), email="muxxy-xyz@serviceaccount.atlassian.com")
    assert not (await tracker.account()).person


async def test_a_token_refused_at_both_says_what_to_check_and_the_gateway_is_not_asked_again_for_a_while():
    site = Atlassian(site={"/issue/VL-7": REFUSED}, gateway={"/myself": REFUSED})
    tracker = adapter(site)

    with pytest.raises(TrackerError, match="the token may have expired") as refused:
        await tracker.read("jira:VL-7")
    assert refused.value.status == 401 and "a scope this call needs" in str(refused.value)

    site.asked.clear()
    with pytest.raises(TrackerError):
        await tracker.read("jira:VL-7")
    assert site.asked == [f"GET {SITE}/rest/api/2/issue/VL-7"]


async def test_a_gateway_that_did_not_answer_is_asked_again_at_the_next_call():
    busy = httpx.Response(503, text="try later")
    site = Atlassian(site={"/issue/VL-7": REFUSED}, gateway={"/myself": busy})
    tracker = adapter(site)
    with pytest.raises(TrackerError, match="the token may have expired"):
        await tracker.read("jira:VL-7")

    site.gateway = {"/myself": ME, "/issue/VL-7": {"key": "VL-7", "fields": {"summary": "Fix it"}}}
    assert (await tracker.read("jira:VL-7")).title == "Fix it"
    assert site.asked[-1] == f"GET {GATEWAY}/rest/api/2/issue/VL-7"


async def test_a_site_that_names_no_cloud_id_keeps_its_own_refusal():
    site = Atlassian(site={"/issue/VL-7": REFUSED}, tenant={})
    with pytest.raises(TrackerError, match="the token may have expired"):
        await adapter(site).read("jira:VL-7")
    assert not any(GATEWAY in asked for asked in site.asked)


async def test_muxxys_own_changes_are_told_by_the_accounts_id_in_an_issues_history():
    history = {
        "values": [
            {"author": {"accountId": "p1", "emailAddress": "pat@example.com"}, "items": [{"field": "summary"}]},
            {"author": {"accountId": "acc-1"}, "items": [{"field": "description"}]},
        ],
        "isLast": True,
    }
    tracker = adapter(Atlassian(site={"/myself": ME, "/issue/VL-7/changelog": history}))
    assert await tracker.editors("jira:VL-7") == ["pat@example.com"]


async def test_the_login_names_each_project_permission_the_account_lacks_in_plain_words():
    granted = {key: {"havePermission": True} for key in jira.PERMISSIONS.values()}
    lacking = {**granted, "ADD_COMMENTS": {"havePermission": False}, "TRANSITION_ISSUES": {"havePermission": False}}

    class Projects(Atlassian):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/mypermissions"):
                project = request.url.params["projectKey"]
                self.asked.append(f"permissions {project} {request.url.params['permissions']}")
                if project == "OPS":
                    return REFUSED
                return httpx.Response(200, json={"permissions": lacking if project == "VL" else granted})
            return super().__call__(request)

    site = Projects(site={"/myself": ME})
    found = await adapter(site, projects={"VL": {}, "DOC": {}, "OPS": {}}).login()

    assert found.account == Account("acc-1", "Dave Thomas")
    assert (
        found.missing[1]
        == "In the project VL, Muxxy's Jira account can't comment on issues or change an issue's status."
    )
    assert found.missing[0].startswith(
        "Muxxy couldn't read what its Jira account may do in the project OPS: Jira refused"
    )
    assert len(found.missing) == 2
    assert f"permissions VL {','.join(jira.PERMISSIONS.values())}" in site.asked


def test_every_ability_a_tracker_checks_has_its_words_and_a_list_reads_as_one_sentence():
    assert set(jira.PERMISSIONS) == set(ABILITIES)
    assert cannot("Jira", "the project VL", ["read"]) == "In the project VL, Muxxy's Jira account can't read issues."
    many = cannot("Jira", "the project VL", ["read", "create", "assign"])
    assert many == "In the project VL, Muxxy's Jira account can't read issues, create issues or assign issues."


async def test_a_tracker_with_no_sign_in_of_muxxys_own_has_no_account_and_nothing_to_check():
    for tracker in (github.GitHubTracker(), own.OwnTracker()):
        assert await tracker.account() is None
        assert await tracker.login() == Login()
    # A goal's tracker answers as its outside tracker does.
    pair = WithOwn(adapter(Atlassian(site={"/myself": ME})), own.OwnTracker())
    assert (await pair.account()).id == "acc-1"


class Planner:
    """The planner's trackers, as `accounts.check` asks them for each tracker's adapter."""

    def __init__(self, **logins: object) -> None:
        self.logins = logins

    def adapter(self, scheme: str) -> object:
        found = self.logins.get(scheme)

        class One:
            async def login(self) -> Login:
                if isinstance(found, Exception):
                    raise found
                return found

        return One() if found is not None else None


async def test_the_check_keeps_what_each_set_up_tracker_says_and_reports_what_is_missing(monkeypatch, caplog):
    monkeypatch.setattr(accounts.registry, "document", lambda: {"trackers": {"jira": {}, "github": {}}})
    monkeypatch.setattr(accounts, "_found", {})
    short = Login(
        Account("acc-1", "Dave Thomas"), ("In the project VL, Muxxy's Jira account can't comment on issues.",)
    )

    with caplog.at_level(logging.ERROR, logger=accounts.__name__):
        await accounts.check(Planner(jira=short, github=Login()))

    assert accounts.kept("jira") == {
        "account": {"id": "acc-1", "name": "Dave Thomas", "person": True},
        "missing": list(short.missing),
        "failed": "",
    }
    assert accounts.kept("github") == {"account": None, "missing": [], "failed": ""}
    [report] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert report.problem == "setup" and report.fix_at == "config:trackers"
    assert "can't comment on issues" in report.getMessage() and "A Jira admin grants it" in report.getMessage()
    # Muxxy signs in to Jira as a person here, so what it writes shows under their name.
    assert accounts.posts_as_person("jira")


async def test_a_check_that_could_not_be_made_says_why_and_a_service_account_is_known_as_muxxys_own(
    monkeypatch, caplog
):
    monkeypatch.setattr(accounts.registry, "document", lambda: {"trackers": {"jira": {}}})
    monkeypatch.setattr(accounts, "_found", {})

    await accounts.check(Planner(jira=TrackerError("Jira did not answer after several tries")))
    assert accounts.kept("jira")["failed"] == "Jira did not answer after several tries"
    assert accounts.posts_as_person("jira")

    await accounts.check(Planner(jira=Login(Account("svc-1", "Muxxy", person=False))))
    assert accounts.kept("jira")["missing"] == [] and not accounts.posts_as_person("jira")

    # A setting to fix is a setup problem, and a tracker that did not answer is an outside one.
    unset = TrackerSettingError("Jira's site is not set", fix_at="config:trackers")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=accounts.__name__):
        await accounts.check(Planner(jira=unset))
        await accounts.check(Planner(jira=TrackerError("Jira did not answer")))
    marks = [(r.problem, getattr(r, "fix_at", "")) for r in caplog.records if r.name == accounts.__name__]
    assert marks == [("setup", "config:trackers"), ("outside", "")]

    # A tracker taken out of the configuration has nothing kept.
    monkeypatch.setattr(accounts.registry, "document", lambda: {"trackers": {}})
    await accounts.check(Planner(jira=Login()))
    assert accounts.kept("jira") is None and accounts.posts_as_person("jira")
