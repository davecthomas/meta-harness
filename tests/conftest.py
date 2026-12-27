"""Tests use databases of their own on the same Postgres as MH_DATABASE_URL: mh_test_ and a short hash of the
checkout's folder, then the xdist worker when the run has workers.

Test tasks, goals and locks never land in the development database, where a
running meta-harness scheduler would admit them. MH_TEST_DATABASE_URL names
another test database; each worker of a `-n` run adds its name to it.
"""

import hashlib
import importlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, get_args, get_origin
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql

from meta_harness import db, retrying

import settling

# Every test client's request ends once the work behind it has ended (tests/settling.py).
settling.install()


def _reuse_field_checkers() -> None:
    """Gives a field the checker the first app made for it, since building them is most of an app's setup.

    A checker is reused only for a field of the same type with the same limits and settings, as each prints. How a
    default is made does not print in full, so two fields may share a checker and differ in that: FastAPI fills a
    default in itself, from the field and never from the checker (tests/test_field_checkers.py)."""
    try:
        fields = importlib.import_module("fastapi._compat.v2")
        build = fields.TypeAdapter
    except (ImportError, AttributeError):
        return  # FastAPI moved its private part: the tests run as before, only slower.
    made: dict[tuple[Any, ...], tuple[Any, Any]] = {}

    def reuse(annotated: Any, **settings: Any) -> Any:
        # A name the type mentions is looked up where FastAPI asked, never among this file's own names.
        settings["_parent_depth"] = 3
        if get_origin(annotated) is not Annotated:
            return build(annotated, **settings)
        kind, *rest = get_args(annotated)
        # The type is also there as it prints: `int | str` equals `str | int`, and their messages differ in order.
        # And a class that checks a value prints like any other class of its name.
        checks = tuple(id(getattr(one, "func", None)) for one in rest)
        key = (kind, repr(kind), repr(rest), checks, repr(settings))
        try:
            found = made.get(key)
        except TypeError:  # A type that cannot be a key.
            return build(annotated, **settings)
        if found is None:
            # The type is kept too, so no later one can take its address and its repr.
            found = made[key] = (build(annotated, **settings), annotated)
        return found[0]

    setattr(fields, "TypeAdapter", reuse)


_reuse_field_checkers()


# The checkout these tests are in.
ROOT = Path(__file__).resolve().parents[1]


def _test_database_url(base: str, *, explicit: str = "", root: Path = ROOT, worker: str = "") -> str:
    """The database one run's tests use, so that no other run on the machine uses it too.

    Tests empty shared tables and read whole ones, such as every goal with no title: each meets only the rows
    its own run wrote. Run across cores (pytest -n), each worker has a database of its own. Two checkouts that
    run at once against one Postgres, as builders in separate worktrees do, get databases of their own too. A
    checkout keeps its databases from one run to the next, so migrations do not start from nothing each time.
    """
    if explicit and not worker:
        return explicit
    parts = urlsplit(explicit or base)
    checkout = hashlib.sha256(str(root).encode()).hexdigest()[:8]
    name = parts.path.lstrip("/") if explicit else f"mh_test_{checkout}"
    return urlunsplit(parts._replace(path=f"/{name}_{worker}" if worker else f"/{name}"))


def _ensure_database(url: str) -> None:
    name = urlsplit(url).path.lstrip("/")
    admin = urlunsplit(urlsplit(url)._replace(path="/postgres"))
    with psycopg.connect(admin, autocommit=True, connect_timeout=3) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


TEST_DATABASE_URL = _test_database_url(
    db.database_url(),
    explicit=os.environ.get("MH_TEST_DATABASE_URL", ""),
    worker=os.environ.get("PYTEST_XDIST_WORKER", ""),
)
# Set where a database was promised, as in a task's sandbox: the tests then stop when it cannot be reached.
REQUIRED = os.environ.get("MH_REQUIRE_DATABASE") == "1"
NO_DATABASE = (
    "The test database cannot be reached, and this environment was given one (MH_REQUIRE_DATABASE=1). It may "
    "have been stopped for using too much memory. Stop running tests: every database test would wait and then "
    "skip. Say so in your answer; the next run gets a fresh database."
)
_unreachable = ""
try:
    _ensure_database(TEST_DATABASE_URL)
except Exception as err:  # noqa: BLE001 - no Postgres: the database tests skip, or the run stops when one is required
    _unreachable = f"{type(err).__name__}: {err}"
os.environ["MH_DATABASE_URL"] = TEST_DATABASE_URL


def pytest_sessionstart(session: pytest.Session) -> None:
    """Stops the run before any test when a required database is not there."""
    if REQUIRED and _unreachable:
        pytest.exit(f"{NO_DATABASE} ({_unreachable})", returncode=3)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Stops the run when a required database goes away part-way: a test that skips for want of Postgres is
    the first sign, and hundreds more would follow it, each after a connection timeout."""
    if REQUIRED and report.skipped and "no Postgres" in str(report.longrepr):
        pytest.exit(NO_DATABASE, returncode=3)


@pytest.fixture
def model_catalog(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A subset of Gateway 3.3.0's offline export, with the deployment's providers set up."""
    from meta_harness.config import catalog

    for setting in catalog.PROVIDER_KEYS.values():
        monkeypatch.setenv(setting.name, "test-provider-key")
    kept = catalog.parse(json.loads((Path(__file__).parent / "config/gateway_catalog.json").read_text()))
    monkeypatch.setattr(catalog, "current", lambda conn=None: kept)
    return kept


@pytest.fixture
def extra_model_providers(monkeypatch: pytest.MonkeyPatch, model_catalog: Any) -> None:
    """Simulate a deployment with extra providers to test their classifier and embedding rules."""
    from meta_harness import environment
    from meta_harness.config import catalog

    for provider in ("bedrock", "openai-compatible", "voyage"):
        monkeypatch.setitem(
            catalog.PROVIDER_KEYS, provider, environment.Setting("TEST_PROVIDER_KEY", "test", secret=True)
        )


@pytest.fixture(autouse=True)
def plans_read_once_collected(monkeypatch):
    """A read of a plan waits for its collecting as long as the work takes. The console's two seconds
    (plan_api.PLAN_WAIT_SECONDS) made a test pass or fail by how fast its machine was: a test of the answer given
    while collecting goes on sets its own. The other reads that answer without what they waited for wait 15 and 70
    seconds (issue_finder.SEARCH_SECONDS, writing.PASS_SECONDS), which no test's work comes near."""
    from meta_harness.planner import plan_api

    monkeypatch.setattr(plan_api, "PLAN_WAIT_SECONDS", 30.0)


@pytest.fixture(autouse=True)
def no_lead_left():
    """A test whose app bid to lead and failed before it resigned leaves no bid behind: every later change in the
    worker would wait for a lead its closed loop can never give (passes.lead)."""
    from meta_harness import passes

    yield
    if passes._lead is not None and passes._lead.conn is not None:
        # Its lock goes with its connection, so a later test in this worker can lead the same service.
        passes._lead.conn.close()
    passes._lead = None
    passes._changing = 0


@pytest.fixture(autouse=True)
def requests_settle(request):
    """Each request waits for the work behind it (tests/settling.py), unless the test overlaps requests on purpose."""
    settling.enabled = request.node.get_closest_marker("overlapping") is None
    yield
    settling.enabled = True


@pytest.fixture(autouse=True)
def no_goal_is_on_muxxys_own_repo(monkeypatch):
    """No test's goal works on Muxxy's own repo unless the test says so: the tests name this checkout's repo as any
    repo, and on Muxxy's own only a Muxxy dev's goals and issues run (planner/muxxy_devs.py)."""
    from meta_harness.planner import muxxy_devs

    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "")
    # A deployment that cannot name its repo holds every repo's merge once there is a Muxxy dev (muxxy_devs.is_own).
    monkeypatch.setattr(muxxy_devs, "any_dev", lambda: False)


@pytest.fixture(autouse=True)
def issues_let_tasks_start(monkeypatch):
    """The planner lets every task start with the text it has, unless the test says what a task's issue says now: a
    start in the Task API asks the planner, and no test calls another service (tasks/refreshing.py)."""
    from meta_harness.tasks import refreshing

    monkeypatch.setattr(refreshing, "ask", lambda task_id, anew, person: dict(GOES))


# What the planner answers of a task whose issue holds nothing (planner/refresh.py Found).
GOES = {"state": "go", "why": "", "waits": [], "written": False}


@pytest.fixture(autouse=True)
def tracker_sign_ins_read_afresh():
    """No test finds a Jira sign-in's address or account from what an earlier one worked out (trackers/jira.py)."""
    from meta_harness.trackers import accounts, jira

    jira.SIGN_INS.__init__()
    # Nor what a planner's check of a sign-in found.
    accounts._found.clear()
    accounts._last.clear()
    accounts._asked[0] = False


@pytest.fixture(autouse=True)
def trust_is_read_afresh():
    """No test reads whether a Muxxy dev is trusted from what an earlier one remembered (planner/trust.py)."""
    from meta_harness.planner import trust

    trust.forget()


@pytest.fixture
def conn():
    """A connection to the test database. Tests that use it skip when Postgres is not up."""
    try:
        connection = db.connect(autocommit=True)
    except Exception as err:  # noqa: BLE001 - any failure to connect means no database for this run
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with connection:
        yield connection


@pytest.fixture(autouse=True)
def no_retry_waits(monkeypatch):
    """Retries run in tests, against each test's fake service, without their backoff."""

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(retrying, "_sleep", lambda seconds: None)
    monkeypatch.setattr(retrying, "_async_sleep", no_wait)
    # Nor the pace sizing calls keep between them.
    from meta_harness.planner import sizing

    monkeypatch.setattr(sizing, "_sleep", no_wait)
    monkeypatch.setattr(sizing, "_pace", sizing._Pace())


# What a test's issues are completed with when no model is asked (no_model_for_issues).
DRAFTED = {
    "acceptance_checks": "- `make test`",
    "paths": "Paths: src",
    "testable_outcome": "The change shows in the tests.",
}


@pytest.fixture(autouse=True)
def no_model_for_issues(monkeypatch):
    """The issue builder completes, sizes and splits every issue Muxxy files, with model calls
    (planner/completing.py, planner/sizing.py, planner/splits.py). No test reaches a model or the code host for that.
    The parts an issue lacks are DRAFTED, as a model would draft them, free, and the repo lists no files. Sizing
    answers as when it is turned off, and the issue is filed unsized. A split the builder asks for (one that names
    the parts' origin line) is drafted as `split_parts` drafts it; a split of an issue a goal holds is asked of the
    model as before, which no test reaches. A test that hands a call a transport, as Fix with AI's, sizing's and
    Split's tests do, gets its own fake gateway's answer, and one that serves a tree of its own
    (code_hosts.GitHub.tree) gets it."""
    from meta_harness import code_hosts
    from meta_harness.planner import completing, sizing, splits

    real_tree, served = completing.repo_tree, code_hosts.GitHub.tree

    async def repo_tree(repo):
        return None if code_hosts.GitHub.tree is served else await real_tree(repo)

    monkeypatch.setattr(completing, "repo_tree", repo_tree)
    real_draft, real_size = completing.draft_fix, sizing.size_issue

    async def draft_fix(issue, parts, known_paths, checks, transport=None, tree=None):
        if transport is not None:
            return await real_draft(issue, parts, known_paths, checks, transport=transport, tree=tree)
        return {part: DRAFTED[part] for part in parts}, "test:drafter", "0"

    async def size_issue(issue, transport=None, **how):
        return None if transport is None else await real_size(issue, transport, **how)

    monkeypatch.setattr(completing, "draft_fix", draft_fix)
    monkeypatch.setattr(sizing, "size_issue", size_issue)
    real_split = splits.draft

    async def draft(issue, titles, transport=None, origin=""):
        if transport is not None or not origin:
            return await real_split(issue, titles, transport, origin)
        return split_parts(issue, titles, origin), "test:splitter", "0.0030"

    monkeypatch.setattr(splits, "draft", draft)


def split_parts(issue, titles: list[str], origin: str = "") -> list[dict[str, str]]:
    """The parts a test's split drafts, free: one for each suggested title, else two, each complete and waiting for
    the part before it, as splits.draft composes them."""
    from meta_harness.planner import splits

    names = titles or [f"{issue.title}: first half", f"{issue.title}: second half"]
    return [
        {
            "title": name,
            "body": splits.compose(
                f"Do {name}.",
                "The change shows in the tests.",
                issue.paths or ["src"],
                issue.checks or ["make test"],
                issue.ref,
                [place - 1] if place else None,
                origin,
            ),
        }
        for place, name in enumerate(names)
    ]


@pytest.fixture(autouse=True)
def spend_in_memory(monkeypatch):
    """What model calls cost is kept in memory, so a test of a feature that calls a model needs no database
    (meta_harness.spend.Memory). The tests of the ledger itself put the real one back."""
    from meta_harness import spend

    kept = spend.Memory()
    monkeypatch.setattr(spend, "ledger", kept)
    return kept


@pytest.fixture(autouse=True)
def outside_systems_up(monkeypatch):
    """Tests start with every outside system up and nothing observed (meta_harness.outside): no test reads
    GitHub's status page. A test of an outage puts a system down itself."""
    from meta_harness import outside

    async def all_operational() -> dict[str, str]:
        return {}

    outside.forget()
    monkeypatch.setattr(outside, "_status_page", all_operational)
    yield
    outside.forget()


# What plans_approved_as_is replaces, kept for real_plans to put back, the goals it approved as they are, and the
# issues of those goals that joined after (unplanned).
_REAL_PLANS: dict = {}
_AS_IS: set[str] = set()
_JOINED_AFTER: set[str] = set()


@pytest.fixture(autouse=True)
def plans_approved_as_is(monkeypatch):
    """Tests of a goal's issues and tasks start from a goal whose plan was approved as it is, keeping every issue,
    as such a goal ran before every goal was planned. Muxxy plans every goal first (docs/technical-design.md, "Creating a goal"):
    a started goal is made in planning, and an issue becomes a task only when its approved plan decided on it.

    A goal that plans its issues from its own words (a feature, or one with a specification) is planned for real,
    as it always was. Any other is approved as it is where its first planning run would start
    (plan_pass.first_run_missing). The tests of the rule take `real_plans`, which plans every goal for real."""
    from meta_harness import db
    from meta_harness.planner import plan_pass, specs, store

    _REAL_PLANS.setdefault("first_run_missing", plan_pass.first_run_missing)
    _REAL_PLANS.setdefault("plan_covers", store.plan_covers)
    missing, covers = _REAL_PLANS["first_run_missing"], _REAL_PLANS["plan_covers"]
    _AS_IS.clear()
    _JOINED_AFTER.clear()

    def approved_as_is(goal: dict) -> bool:
        if not missing(goal):
            return False
        with db.session(autocommit=True) as conn:
            # Planned from its own words: the planner's one rule for that (specs.from_text).
            if specs.from_text(conn, goal):
                return True
            conn.execute(
                "UPDATE planner.goal SET status = 'active', plan_approved_at = now(), "
                "started_at = COALESCE(started_at, now()) WHERE id = %s AND status = 'planning'",
                (goal["id"],),
            )
        _AS_IS.add(goal["id"])
        return False

    monkeypatch.setattr(plan_pass, "first_run_missing", approved_as_is)
    monkeypatch.setattr(
        store,
        "plan_covers",
        lambda conn, goal_id, ref: (goal_id in _AS_IS and ref not in _JOINED_AFTER) or covers(conn, goal_id, ref),
    )


@pytest.fixture
def unplanned() -> set[str]:
    """The issues of goals approved as they are that joined after their plan was approved, so no plan covers them:
    the issue builder makes each ready as its goal takes it in (planner/taking_in.py), and it then waits for a plan.
    Add an issue's ref to make it one; discard it once a plan takes it in."""
    return _JOINED_AFTER


@pytest.fixture
def split_by_hand(unplanned, monkeypatch):
    """Makes an issue one a person splits: it joined its goal after the plan (`unplanned`) and Muxxy has no split
    try left on it, so the sweep holds it, once it is sized too large for one run, with Split and Run as one task
    (planner/taking_in.py). Call it with the issue's ref."""
    from meta_harness.supervisor import too_large

    by_hand: set[str] = set()
    tries_left = too_large.tries_left
    monkeypatch.setattr(too_large, "tries_left", lambda ref: ref not in by_hand and tries_left(ref))

    def hold(ref: str) -> None:
        by_hand.add(ref)
        unplanned.add(ref)

    return hold


@pytest.fixture
def real_plans(monkeypatch):
    """Goals as Muxxy makes them: started in planning, planned for real, and running only what a plan covers."""
    from meta_harness.planner import plan_pass, store

    monkeypatch.setattr(plan_pass, "first_run_missing", _REAL_PLANS["first_run_missing"])
    monkeypatch.setattr(store, "plan_covers", _REAL_PLANS["plan_covers"])


def _error_breaks(client, response) -> str:
    """Why a test client's error answer breaks the rule for what a person reads; empty when it does not."""
    from meta_harness import said

    # A 422 answers a request that was written wrong, to whoever wrote it, and names the request's own fields.
    if response.status_code < 400 or response.status_code == 422:
        return ""
    if "json" not in response.headers.get("content-type", ""):
        return ""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(detail, str) or not detail:
        return ""
    where = f"{response.request.method} {response.request.url.path} answered {response.status_code}"
    state = getattr(getattr(client, "app", None), "state", None)
    if not getattr(state, "scrubs_details", False):
        return f"{where} from an app with no error handler: call said.install_scrubber(app) where the app is made"
    # An id or an issue ref a caller needs, and a value in a code span, are not sentences (said.checked).
    broke = said.breaks(said._CODE_SPAN.sub("", said._KEEP.sub("", detail)))
    return f"{where} with {detail!r}, which breaks the rule: {broke}" if broke else ""


@pytest.fixture(autouse=True)
def error_answers_follow_the_text_rule(monkeypatch, request):
    """Every error a service answers a test with, but a 422, is text a person reads (said.breaks), from an app
    with the shared handler: a test client is checked wherever a test builds one. A test of the rule itself, which
    answers with text that breaks it on purpose, is marked `breaks_the_text_rule`."""
    if request.node.get_closest_marker("breaks_the_text_rule"):
        return
    from starlette.testclient import TestClient

    asked = TestClient.request

    def checked(self, *args, **kwargs):
        response = asked(self, *args, **kwargs)
        broke = _error_breaks(self, response)
        assert not broke, broke
        return response

    monkeypatch.setattr(TestClient, "request", checked)


@pytest.fixture
def unchecked_text(monkeypatch):
    """Lets a test of an adapter's own behavior hand it plain strings: the adapters otherwise take only text
    that came through the outbound pipeline (outbound.require), which tests/outbound proves on its own."""
    from meta_harness import outbound

    monkeypatch.setattr(outbound, "require", lambda text, what, destination, title=False: None)


@pytest.fixture(autouse=True)
def local_repos_under_tmp(monkeypatch, tmp_path_factory):
    """The bare repos tests make sit under pytest's temporary directory, so that is the one place a task may
    name a local repo (meta_harness.local_repos)."""
    monkeypatch.setenv("MH_LOCAL_REPO_ROOTS", str(tmp_path_factory.getbasetemp()))


@pytest.fixture(autouse=True)
def no_event_service_to_reach(monkeypatch):
    """An event sent to the event service's default address goes nowhere: no test runs one there. One test
    that reached code with a client of its own left an event in that client's outbox, and its sender tried the
    address again every 30 seconds for the rest of the run, five tries each time, in every CI log. A test of
    the client names its own address and is left alone."""
    from meta_harness.events import client

    sent = client.EventClient._send

    def send(self, batch):
        if self.base_url == client.DEFAULT_URL:
            return None
        return sent(self, batch)

    monkeypatch.setattr(client.EventClient, "_send", send)


@pytest.fixture(autouse=True)
def event_clients_closed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A test closes each event client it sends with before the test ends. One test's client sent through a
    test app from its outbox's thread and was never closed. A send was still running when the app shut down,
    and the app waited on it until the test timed out, one run in many. Here the test fails every time.

    A client of the default address is left alone: its sends go nowhere (no_event_service_to_reach), and code
    under test keeps one for the whole run."""
    from meta_harness.events import client

    started: list[client.EventClient] = []
    start = client.EventClient._start_sender

    def recorded(self: client.EventClient) -> None:
        if self._sender is None and self.base_url != client.DEFAULT_URL:
            started.append(self)
        start(self)

    monkeypatch.setattr(client.EventClient, "_start_sender", recorded)
    yield
    running = [made for made in started if made._sender.is_alive()]
    for made in running:
        made.close(timeout=1)  # so it sends nothing into the next test
    assert not running, (
        f"{len(running)} event client(s) still sent from their outbox when the test ended "
        f"({', '.join(made.base_url for made in running)}). Close each one before the app it sends through stops."
    )


def _allowed_hosts() -> set[str]:
    """Where a test may connect: this machine, and the test database's host."""
    return {"localhost", "127.0.0.1", "::1", "0.0.0.0", "", urlsplit(TEST_DATABASE_URL).hostname or ""}


@pytest.fixture(autouse=True)
def no_outside_network(monkeypatch):
    """No test reaches a host outside this machine and its database: the name does not resolve, at once.

    A test that left a client unfaked used to pass or fail by the network it ran on. Where a made-up host
    was refused at once the test passed; in a task's sandbox the lookup hung, a wait in the code under test
    ran out, and three overview tests failed there on every run while passing everywhere else.
    """
    import ipaddress
    import socket

    allowed = _allowed_hosts()
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def local(host: object) -> bool:
        name = host.decode() if isinstance(host, bytes) else str(host or "")
        if name in allowed:
            return True
        try:
            return ipaddress.ip_address(name).is_loopback
        except ValueError:
            return False

    def getaddrinfo(host, *args, **kwargs):
        if not local(host):
            raise socket.gaierror(socket.EAI_NONAME, f"tests reach no outside host: {host!r} was asked for")
        return real_getaddrinfo(host, *args, **kwargs)

    resolved: set[str] = set()

    def remembering(host, *args, **kwargs):
        found = getaddrinfo(host, *args, **kwargs)
        resolved.update(str(info[4][0]) for info in found)
        return found

    def connect(self, address):
        # A Unix socket's address is a path; an allowed name's addresses were resolved through getaddrinfo.
        if isinstance(address, tuple) and not local(address[0]) and str(address[0]) not in resolved:
            raise ConnectionRefusedError(f"tests reach no outside host: {address[0]!r} was asked for")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", remembering)
    monkeypatch.setattr(socket.socket, "connect", connect)
