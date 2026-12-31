"""The account Muxxy signs in to each tracker with (`Tracker.account`, `Tracker.login`), and Jira's two addresses for
it: the site's own for an API token, Atlassian's gateway for a service account's token, decided once per sign-in."""

import logging

import httpx
import psycopg
import pytest

from meta_harness import migrations, problems
from meta_harness.health import scheduled
from meta_harness.trackers import accounts, github, jira, own
from datetime import datetime, timedelta

from meta_harness.trackers.base import (
    ABILITIES,
    Account,
    FormerAccount,
    Login,
    TrackerError,
    TrackerSettingError,
    Unchecked,
    cannot,
)
from meta_harness.trackers.router import WithOwn

SITE = "https://example.atlassian.net"
CLOUD = "dec922b4-54d8-4925-a2eb-ad038f811fb6"
GATEWAY = f"https://api.atlassian.com/ex/jira/{CLOUD}"
SERVICE = "muxxy-abc@serviceaccount.atlassian.com"
REFUSED = httpx.Response(401, json={"errorMessages": ["Client must be authenticated to access this resource."]})
ME = {
    "accountId": "acc-1",
    "displayName": "Dave Thomas",
    "emailAddress": "dave@example.com",
    "accountType": "atlassian",
}
MUXXY = {"accountId": "svc-1", "displayName": "Muxxy", "accountType": "app"}
GRANTED = {key: {"havePermission": True} for key in jira.PERMISSIONS.values()}


class Atlassian:
    """A site and Atlassian's gateway, each answering only the paths it is given, and every request asked, by its
    method and its whole address. A path neither knows is refused (404)."""

    def __init__(
        self, site: dict | None = None, gateway: dict | None = None, tenant: object = None, host: str = SITE
    ) -> None:
        self.site, self.gateway, self.host = site or {}, gateway or {}, host
        self.tenant = httpx.Response(200, json={"cloudId": CLOUD}) if tenant is None else tenant
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        self.asked.append(f"{request.method} {url}")
        if url == f"{self.host}/_edge/tenant_info":
            # A site names its cloud id to anyone, so no sign-in is sent for it.
            assert "authorization" not in request.headers
            return self.tenant
        assert request.headers["authorization"].startswith("Basic "), "every other call signs in"
        for base, answers in ((GATEWAY, self.gateway), (self.host, self.site)):
            path = url[len(base + jira.REST) :] if url.startswith(base + jira.REST) else None
            if path is not None and path in answers:
                answer = answers[path]
                if callable(answer):
                    answer = answer(request)
                return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)
        return httpx.Response(404, json={"errorMessages": [f"nothing at {url}"]})


def adapter(
    atlassian: Atlassian, email: str = "dave@example.com", projects: dict | None = None, former: list | None = None
) -> jira.JiraTracker:
    site = jira.Site(site=atlassian.host, projects=projects or {})
    return jira.JiraTracker(
        email,
        "token",
        site=lambda: site,
        transport=httpx.MockTransport(atlassian),
        sign_ins=jira.SignIns(former=lambda: former or []),
    )


async def test_an_api_token_works_at_the_site_as_before_and_the_account_is_a_persons():
    site = Atlassian(site={"/myself": ME, "/issue/VL-7": {"key": "VL-7", "fields": {"summary": "Fix it"}}})
    tracker = adapter(site)

    assert await tracker.account() == Account("acc-1", "Dave Thomas", person=True)
    await tracker.read("jira:VL-7")
    await tracker.account()

    # Kept for the sign-in: asked once, and never through the gateway.
    assert site.asked == [f"GET {SITE}/rest/api/2/myself", f"GET {SITE}/rest/api/2/issue/VL-7"]


async def test_a_refused_call_never_moves_an_api_token_to_the_gateway():
    site = Atlassian(site={"/issue/VL-7": REFUSED, "/myself": ME})
    tracker = adapter(site)
    with pytest.raises(TrackerError, match="the token may have expired") as refused:
        await tracker.read("jira:VL-7")
    assert refused.value.status == 401
    with pytest.raises(TrackerError):
        await tracker.read("jira:VL-7")
    assert site.asked == [f"GET {SITE}/rest/api/2/issue/VL-7"] * 2


async def test_a_service_accounts_email_chooses_the_gateway_once_its_myself_names_the_account():
    answers = {"/myself": MUXXY, "/issue/VL-7/comment": {"id": "10"}}
    site = Atlassian(gateway=answers)
    tracker = adapter(site, email=SERVICE)

    await tracker._call("POST", "/issue/VL-7/comment", json={"body": "hello"})
    assert site.asked == [
        f"GET {SITE}/_edge/tenant_info",
        f"GET {GATEWAY}/rest/api/2/myself",
        f"POST {GATEWAY}/rest/api/2/issue/VL-7/comment",
    ]

    # Kept for the sign-in, for every adapter of it: the next call goes straight there, and the account is known.
    site.asked.clear()
    assert await tracker.account() == Account("svc-1", "Muxxy", person=False)
    bound = tracker.bound(jira.Source(repos=("o/r",), settings={"project": "VL"}))
    await bound._call("POST", "/issue/VL-7/comment", json={"body": "again"})
    assert site.asked == [f"POST {GATEWAY}/rest/api/2/issue/VL-7/comment"]


async def test_the_gateway_is_kept_only_once_its_myself_answers_with_an_account():
    site = Atlassian(gateway={"/myself": {"displayName": "no id"}})
    tracker = adapter(site, email=SERVICE)
    with pytest.raises(TrackerError, match="did not say which account"):
        await tracker._call("GET", "/issue/VL-7")
    site.gateway["/myself"] = MUXXY
    site.gateway["/issue/VL-7"] = {"key": "VL-7", "fields": {}}
    site.asked.clear()
    await tracker._call("GET", "/issue/VL-7")
    assert site.asked[-2:] == [f"GET {GATEWAY}/rest/api/2/myself", f"GET {GATEWAY}/rest/api/2/issue/VL-7"]


async def test_a_host_outside_atlassian_cloud_never_sends_a_service_accounts_token_to_the_gateway(monkeypatch):
    monkeypatch.setenv("MH_JIRA_ALLOWED_HOSTS", "jira.example.com")
    host = "https://jira.example.com"
    site = Atlassian(site={"/myself": MUXXY}, host=host)
    tracker = adapter(site, email=SERVICE)

    assert (await tracker.account()).id == "svc-1"
    assert site.asked == [f"GET {host}/rest/api/2/myself"]


@pytest.mark.parametrize("tenant", [httpx.Response(200, text="<html>not json</html>"), httpx.Response(200, json=[])])
async def test_a_site_whose_cloud_id_answer_is_not_an_object_says_so(tenant):
    site = Atlassian(tenant=tenant)
    with pytest.raises(TrackerError, match="did not name its cloud id"):
        await adapter(site, email=SERVICE).read("jira:VL-7")
    assert not any(GATEWAY in asked for asked in site.asked)


async def test_a_sign_in_jira_refuses_at_myself_is_a_setting_to_fix_with_its_secret_named():
    with pytest.raises(TrackerSettingError) as refused:
        await adapter(Atlassian(site={"/myself": REFUSED})).account()
    assert refused.value.fix_at == "environment:MH_JIRA_TOKEN" and refused.value.status == 401
    assert "Check MH_JIRA_EMAIL and MH_JIRA_TOKEN" in str(refused.value)

    # The same at the gateway.
    with pytest.raises(TrackerSettingError):
        await adapter(Atlassian(gateway={"/myself": REFUSED}), email=SERVICE).account()


async def test_a_former_accounts_change_is_muxxys_only_while_muxxy_still_signed_in_with_it():
    until = datetime.fromisoformat("2026-12-22T10:00:00.000-0600")

    def change(by: str, at: datetime, email: str = "") -> dict:
        author = {"accountId": by, **({"emailAddress": email} if email else {})}
        return {"author": author, "created": at.isoformat(), "items": [{"field": "description"}]}

    history = {
        "values": [
            change("p1", until, "pat@example.com"),
            # Muxxy's account now: every change is Muxxy's.
            change("acc-1", until + timedelta(days=30)),
            # Dave's own account, Muxxy's sign-in until the switch: Muxxy's up to then, Dave's after.
            change("old-1", until, "dave@example.com"),
            change("old-1", until + timedelta(seconds=1), "dave@example.com"),
            # An account made for Muxxy before this one: always Muxxy's.
            change("svc-0", until + timedelta(days=30)),
        ],
        "isLast": True,
    }
    former = [FormerAccount("old-1", until), FormerAccount("svc-0", None)]
    tracker = adapter(Atlassian(site={"/myself": ME, "/issue/VL-7/changelog": history}), former=former)
    assert await tracker.editors("jira:VL-7") == ["pat@example.com", "dave@example.com"]

    # A change whose time can't be read is a person's.
    assert FormerAccount("old-1", until).made(None) is False and FormerAccount("svc-0").made(None) is True


def permissions(lacking: dict[str, set[str]], refused: set[str] = frozenset()):
    """Jira's /mypermissions for each project: every permission but the ones lacking, or a refusal."""

    def answer(request: httpx.Request) -> httpx.Response:
        project = request.url.params["projectKey"]
        assert request.url.params["permissions"] == ",".join(jira.PERMISSIONS.values())
        if project in refused:
            return httpx.Response(503, text="try later")
        held = {key: {"havePermission": key not in lacking.get(project, set())} for key in jira.PERMISSIONS.values()}
        return httpx.Response(200, json={"permissions": held})

    return answer


async def test_the_login_names_what_the_account_lacks_apart_from_what_it_could_not_check():
    answers = {"/myself": ME, "/mypermissions": permissions({"VL": {"ADD_COMMENTS", "TRANSITION_ISSUES"}}, {"OPS"})}
    site = Atlassian(site=answers)
    found = await adapter(site, projects={"VL": {}, "DOC": {}, "OPS": {}}).login()

    assert found.account == Account("acc-1", "Dave Thomas")
    assert found.missing == (
        "In the project VL, Muxxy's Jira account can't comment on issues or change an issue's status.",
    )
    [unchecked] = found.unchecked
    assert unchecked.where == "the project OPS" and unchecked.error.retryable
    assert unchecked.said("Jira").startswith("In the project OPS, Muxxy couldn't check what its Jira account may do:")
    # Each permission read went to the site, which this sign-in works at.
    reads = [asked for asked in site.asked if asked.endswith("/mypermissions")]
    assert len(reads) >= 3 and set(reads) == {f"GET {SITE}/rest/api/2/mypermissions"}


async def test_a_permissions_question_jira_refuses_is_a_token_without_its_scope():
    site = Atlassian(site={"/myself": ME, "/mypermissions": REFUSED})
    with pytest.raises(TrackerSettingError, match="read:jira-work") as refused:
        await adapter(site, projects={"VL": {}}).login()
    assert refused.value.fix_at == "environment:MH_JIRA_TOKEN"


async def test_a_service_accounts_permissions_are_read_through_the_gateway():
    site = Atlassian(gateway={"/myself": MUXXY, "/mypermissions": permissions({})})
    found = await adapter(site, email=SERVICE, projects={"VL": {}}).login()
    assert found == Login(Account("svc-1", "Muxxy", person=False))
    assert f"GET {GATEWAY}/rest/api/2/mypermissions" in site.asked
    assert not any(asked.startswith(f"GET {SITE}/rest") for asked in site.asked)


async def test_the_login_reads_who_the_account_is_afresh_so_an_outage_is_no_missing_permission():
    answers = {"/myself": ME, "/mypermissions": permissions({})}
    site = Atlassian(site=answers)
    tracker = adapter(site, projects={"VL": {}})
    assert (await tracker.login()).missing == ()

    site.site["/myself"] = httpx.Response(503, text="down")
    with pytest.raises(TrackerError) as down:
        await tracker.login()
    assert down.value.retryable and not isinstance(down.value, TrackerSettingError)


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


class Events:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def emit(self, name: str, payload: dict, **_: object) -> None:
        self.events.append((name, payload))


@pytest.fixture
def checks(monkeypatch):
    """A check against a configuration of Jira and GitHub, keeping each account it finds in a list."""
    monkeypatch.setattr(accounts.registry, "document", lambda: {"trackers": {"jira": {}, "github": {}}})
    monkeypatch.setattr(accounts, "_found", {})
    monkeypatch.setattr(accounts, "_last", [])
    monkeypatch.setattr(accounts, "_asked", [False])
    recorded: list[tuple[str, Account]] = []
    monkeypatch.setattr(accounts, "record", lambda scheme, account: recorded.append((scheme, account)))
    return recorded


async def test_the_check_keeps_what_each_tracker_says_and_reports_only_what_is_missing_as_a_grant(checks, caplog):
    events = Events()
    unchecked = Unchecked("the project OPS", TrackerError("Jira did not answer"))
    short = Login(
        Account("acc-1", "Dave Thomas"),
        ("In the project VL, Muxxy's Jira account can't comment on issues.",),
        (unchecked,),
    )

    with caplog.at_level(logging.WARNING, logger=accounts.__name__):
        await accounts.check(Planner(jira=short, github=Login()), events)

    found = accounts.kept("jira")
    assert found["account"] == {"id": "acc-1", "name": "Dave Thomas", "person": True}
    assert found["missing"] == list(short.missing) and found["failed"] == ""
    assert found["unchecked"] == [unchecked.said("Jira")]
    assert found["every_seconds"] == accounts.CHECK_SECONDS
    assert accounts.kept("github")["account"] is None
    assert checks == [("jira", short.account)]

    [grant] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert problems.mark(grant) == "setup" and problems.fix_at(grant) == "config:trackers"
    assert "can't comment on issues" in grant.getMessage() and "OPS" not in grant.getMessage()
    [not_checked] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert problems.mark(not_checked) == "outside" and "OPS" in not_checked.getMessage()

    # Each console is told what it found, and told again only when that changes.
    assert [name for name, _ in events.events] == ["tracker_login_checked"] * 2
    await accounts.check(Planner(jira=short, github=Login()), events)
    assert len(events.events) == 2
    await accounts.check(Planner(jira=Login(Account("acc-1", "Dave Thomas")), github=Login()), events)
    assert events.events[-1] == (
        "tracker_login_checked",
        {
            "tracker": "jira",
            "account": {"id": "acc-1", "name": "Dave Thomas", "person": True},
            "missing": [],
            "unchecked": [],
            "failed": "",
        },
    )


async def test_after_a_good_check_an_outage_or_a_refused_sign_in_is_no_missing_permission(checks, caplog):
    good = Login(Account("acc-1", "Dave Thomas"))
    await accounts.check(Planner(jira=good))
    assert accounts.kept("jira")["missing"] == []

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=accounts.__name__):
        await accounts.check(Planner(jira=TrackerError("Jira did not answer after several tries")))
        refused = TrackerSettingError("Jira refused Muxxy's sign-in", fix_at="environment:MH_JIRA_TOKEN", status=401)
        await accounts.check(Planner(jira=refused))
    assert accounts.kept("jira")["missing"] == [] and accounts.kept("jira")["failed"].startswith("Jira refused")
    outage, setting = [r for r in caplog.records if r.name == accounts.__name__]
    # One log call, marked by the error it carries.
    assert problems.mark(outage) == "outside" and problems.fix_at(outage) is None
    assert problems.mark(setting) == "setup" and problems.fix_at(setting) == "environment:MH_JIRA_TOKEN"


async def test_whether_muxxy_writes_under_a_persons_name(checks, monkeypatch):
    # A tracker with no sign-in of Muxxy's own writes under none.
    assert not accounts.posts_as_person("github") and not accounts.posts_as_person(own.SCHEME)
    # Jira before a check, or after one that could not be made: as its sign-in's email says.
    monkeypatch.setenv("MH_JIRA_EMAIL", SERVICE)
    assert not accounts.posts_as_person("jira"), "a service account's email is Muxxy's own, with no check made"
    monkeypatch.setenv("MH_JIRA_EMAIL", "dave@example.com")
    assert accounts.posts_as_person("jira")
    await accounts.check(Planner(jira=TrackerError("Jira did not answer")))
    assert accounts.posts_as_person("jira")
    await accounts.check(Planner(jira=Login(Account("acc-1", "Dave Thomas"))))
    assert accounts.posts_as_person("jira")
    await accounts.check(Planner(jira=Login(Account("svc-1", "Muxxy", person=False))))
    assert not accounts.posts_as_person("jira")

    # A tracker taken out of the configuration has nothing kept.
    monkeypatch.setattr(accounts.registry, "document", lambda: {"trackers": {}})
    await accounts.check(Planner(jira=Login()))
    assert accounts.kept("jira") is None and accounts.posts_as_person("jira")


async def test_the_pass_checks_at_start_then_each_hour_or_soon_after_a_save_of_the_trackers(checks, monkeypatch):
    asked: list[int] = []

    async def check(trackers, events=None):
        asked.append(1)

    monkeypatch.setattr(accounts, "check", check)
    await accounts.turn(Planner(), Events())
    await accounts.turn(Planner(), Events())
    assert len(asked) == 1, "checked as it starts, then not again before the hour"

    accounts.saved("repos")
    await accounts.turn(Planner(), Events())
    assert len(asked) == 1, "a save of another kind asks nothing"
    accounts.saved("trackers")
    await accounts.turn(Planner(), Events())
    assert len(asked) == 2

    monkeypatch.setattr(accounts, "_last", [accounts._last[0] - accounts.CHECK_SECONDS])
    await accounts.turn(Planner(), Events())
    assert len(asked) == 3


@pytest.mark.db
async def test_removing_a_tracker_ends_its_deadlines_but_a_missing_adapter_does_not(
    checks: object, conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations.apply(conn)
    await accounts.check(Planner(jira=TrackerError("Jira did not answer")))
    await accounts.check(Planner())
    assert "tracker sign-in check:jira" in {check.name for check in scheduled.coverage(conn)}
    monkeypatch.setattr(accounts.registry, "document", lambda: {"trackers": {}})
    await accounts.check(Planner())
    assert "tracker sign-in check:jira" not in {check.name for check in scheduled.coverage(conn)}


@pytest.mark.db
async def test_a_tick_between_sign_in_checks_is_not_a_success(checks: object, conn: psycopg.Connection) -> None:
    migrations.apply(conn)
    events = Events()
    await accounts.turn(Planner(jira=TrackerError("Jira did not answer"), github=Login()), events)
    [failed] = [source for source in scheduled.coverage(conn) if source.name.startswith("tracker sign-in check:")]
    assert failed.name == "tracker sign-in check:jira"
    assert failed.passed is False and failed.interval_seconds == accounts.CHECK_SECONDS
    good = Planner(jira=Login())
    await accounts.turn(good, events)
    assert failed in scheduled.coverage(conn)
    accounts.saved("trackers")
    await accounts.turn(good, events)
    [passed] = [source for source in scheduled.coverage(conn) if source.name == failed.name]
    assert passed.passed is True and passed.failures == 0


async def test_a_check_that_could_not_run_is_tried_again_at_the_next_look(checks, monkeypatch):
    tries: list[int] = []

    async def check(trackers, events=None):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("the configuration could not be read")

    monkeypatch.setattr(accounts, "check", check)
    with pytest.raises(RuntimeError):
        await accounts.turn(Planner(), Events())
    assert accounts._last == [], "no check ran, so none is counted"
    await accounts.turn(Planner(), Events())
    assert len(tries) == 2 and accounts._last
