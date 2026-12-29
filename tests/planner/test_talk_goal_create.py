# Created by Muxxy in run t-434057fc669d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What `do` sends to create a goal by voice, for each way the Creating goals table lists
(docs/specs/voice-find.md, "What `do` sends to create a goal"). Each create body passes `GoalIn` and
`specs.check`, and the draft body passes the draft route's own model. The last tests go through the create route."""

import asyncio
import uuid
from typing import Any

import pytest

from meta_harness import work as works
from meta_harness.planner import talk_actions, talk_catalog, talk_tools, watch
from meta_harness.planner.service import GoalIn
from meta_harness.planner.spec_draft import DraftFromSpecIn
from meta_harness.planner import specs

from .test_client_call import _console_headers, planner  # noqa: F401
from .test_goal_without_repos import MINE, world  # noqa: F401
from .test_planner import migrated, registry  # noqa: F401

ANA = works.Work.as_user("ana@example.test", role="user")
YOLO = {"words": ["yolo"], "value": "yolo"}
ASK = {"words": ["chill", "ask"], "value": "ask"}
DRAFT = {
    "id": "POST /v1/goals/draft-from-spec",
    "method": "POST",
    "path": talk_actions.DRAFT_PATH,
    "says": "Drafts a goal from a spec.",
    "phrases": ["draft a goal from a spec"],
    "takes": {
        "spec.repo": {"kind": "repo"},
        "spec.path": {"kind": "spec"},
        "spec.ref": {"kind": "issues"},
        "repos": {"kind": "repos"},
    },
    "changes": False,
    "question": True,
}
CREATE = {
    "id": "POST /v1/goals",
    "method": "POST",
    "path": talk_actions.GOAL_PATH,
    "says": "Creates a goal.",
    "phrases": ["create a goal"],
    "takes": {
        "statement": {"kind": "words"},
        "title": {"kind": "words"},
        "repos": {"kind": "repos"},
        "spec.repo": {"kind": "repo"},
        "spec.path": {"kind": "spec"},
        "spec.ref": {"kind": "issues"},
        "label": {"kind": "words"},
        "watch": {"kind": "switch"},
        "refs": {"kind": "issues"},
        "tracker": {"kind": "choice", "choices": [{"words": ["jira"], "value": "jira"}]},
        "autonomy": {"kind": "choice", "choices": [ASK, YOLO]},
        "max_usd": {"kind": "amount"},
    },
    "changes": True,
}
READS = {
    "/v1/repos": {"repos": [{"name": "acme/web"}, {"name": "acme/api"}]},
    "/v1/repos/acme/web/spec-files": {
        "files": [{"path": "docs/specs/voice-everywhere.md"}, {"path": "docs/specs/voice-find.md"}]
    },
}
DRAFTED = {"title": "Voice everywhere", "statement": "Let a person do everything by voice."}
BODY = {"statement": "Fix the export."}


class Service:
    """The planner's client: it answers reads and the draft route, and keeps each write's path and body."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def call(self, work, method, path, query=None, body=None):
        if method == "GET":
            return READS[path]
        self.writes.append((path, body))
        return DRAFTED if path == talk_actions.DRAFT_PATH else {"id": "g-1"}


class Screen:
    """A console that opens each page it is asked to, and keeps its address."""

    def __init__(self) -> None:
        self.console = talk_actions.Console(self.send)
        self.opened: list[object] = []

    async def send(self, kind: str, **fields: object) -> None:
        if kind == "open":
            self.opened.append(fields["address"])
            talk_actions.answered(self.console, {"type": "opened", "id": fields["id"], "ok": True})


@pytest.fixture(autouse=True)
def standing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def now(session, given):
        return {"title": "Export", "status": "active"}

    async def next_need(session):
        return {"count": 0, "need": None}

    monkeypatch.setattr(talk_tools, "goal", now)
    monkeypatch.setattr(talk_tools, "task", now)
    monkeypatch.setattr(talk_tools, "first_need", next_need)


def _session(service: Service) -> talk_tools.Session:
    catalog = talk_catalog.Catalog({"planner": lambda: {"hash": "h", "entries": [DRAFT, CREATE]}})
    catalog.refresh()
    session = talk_tools.Session(None, catalog=catalog, services={"planner": service})
    session.found = {DRAFT["id"], CREATE["id"]}
    return session


def _ask(session: talk_tools.Session, **given: object) -> dict:
    result, failed = asyncio.run(talk_actions.ask(session, ANA, {"id": DRAFT["id"], **given}))
    assert not failed, result
    return result


def _do(session: talk_tools.Session, screen: Screen, **given: object) -> dict:
    screen.console.speaks("Go")
    result, failed = asyncio.run(talk_actions.do(session, screen.console, ANA, given))
    assert not failed, result
    return result


def _create(session: talk_tools.Session, **given: object) -> dict:
    """The create call: asked first, then made on a clear yes. Returns the question's words."""
    screen = Screen()
    question = _do(session, screen, id=CREATE["id"], **given)["ask"]
    screen.console.speaks("Yes")
    _do(session, screen, id=question["id"])
    return question


FILE = {"source": "file", "repo": "acme/web", "path": "docs/specs/voice-everywhere.md"}
ISSUE = {"source": "issue", "ref": "jira:VL-1400"}
ROWS = {
    "from a spec": (
        {"spec.path": "voice everywhere", "repos": ["web"]},
        {"spec": FILE, "repos": ["acme/web"]},
        {"spec": FILE, "repos": ["acme/web"], "autonomy": "yolo", **DRAFTED},
        {"spec.path": "voice everywhere", "repos": ["web"], "autonomy": "YOLO", **DRAFTED},
    ),
    "a label, not a watch": (
        None,
        None,
        {"label": "export", "repos": ["acme/web"], **BODY},
        {"label": "export", "repos": ["web"], **BODY},
    ),
    "a watch": (
        None,
        None,
        {
            "label": "export",
            "watch": True,
            "title": watch.title("export"),
            "statement": watch.statement("export"),
            "max_usd": 25.0,
        },
        {"label": "export", "watch": True, "max_usd": 25},
    ),
    "named issues": (
        None,
        None,
        {"tracker": "jira", "refs": ["jira:VL-1523", "jira:VL-1530"], **BODY},
        {"tracker": "Jira", "refs": ["VL-1523", "vl-1530"], **BODY},
    ),
    "an epic": (
        {"spec.ref": "jira:VL-1400"},
        {"spec": ISSUE},
        {"spec": ISSUE, "tracker": "jira", **DRAFTED},
        {"spec.ref": "jira:VL-1400", "tracker": "jira", **DRAFTED},
    ),
    "a description": (
        None,
        None,
        {"repos": ["acme/web", "acme/api"], "autonomy": "ask", **BODY},
        {"repos": ["web", "api"], "autonomy": "chill", **BODY},
    ),
}


@pytest.mark.parametrize("way", ROWS)
def test_each_way_to_create_a_goal_by_voice_builds_a_body_the_routes_take(way: str):
    draft_says, draft_body, create_body, create_says = ROWS[way]
    service, session = Service(), None
    session = _session(service)
    if draft_says is not None:
        _ask(session, **draft_says)
        path, sent = service.writes[-1]
        assert (path, sent["spec"]) == (talk_actions.DRAFT_PATH, draft_body["spec"])
        assert sent.get("repos", []) == draft_body.get("repos", [])
        specs.check(DraftFromSpecIn(**sent).spec)
    question = _create(session, **create_says)
    path, sent = service.writes[-1]
    assert (path, sent) == (talk_actions.GOAL_PATH, create_body)
    goal = GoalIn(**sent)
    if goal.spec is not None:
        specs.check(goal.spec)
    if way == "named issues":
        assert goal.repos == []
    # The question reads back the title, the repos and the level.
    assert question.get("title") == sent.get("title")
    assert question.get("repos", "") == ", ".join(sent.get("repos", []))
    assert question.get("level") == sent.get("autonomy")


def test_a_watch_with_no_budget_asks_for_it_and_sends_nothing():
    service, session = Service(), None
    session = _session(service)
    screen = Screen()
    result = _do(session, screen, id=CREATE["id"], label="export", watch=True)
    assert result["tell"] == talk_actions.NO_BUDGET and "ask" not in result
    assert service.writes == [] and screen.console.asked is None


def test_a_watch_given_other_words_for_its_statement_is_refused():
    service, session = Service(), None
    session = _session(service)
    screen = Screen()
    screen.console.speaks("Go")
    result, failed = asyncio.run(
        talk_actions.do(
            session,
            screen.console,
            ANA,
            {"id": CREATE["id"], "label": "x", "watch": True, "max_usd": 5, "statement": "Do more."},
        )
    )
    assert failed and watch.statement("x") in result["error"]
    assert service.writes == []


def test_a_label_goal_with_no_statement_asks_what_it_should_do():
    service, session = Service(), None
    session = _session(service)
    result = _do(session, Screen(), id=CREATE["id"], label="export", repos=["web"])
    assert result["tell"] == talk_actions.NO_STATEMENT and service.writes == []


def test_a_spec_name_that_fits_two_files_asks_which():
    service, session = Service(), None
    session = _session(service)
    result = _ask(session, **{"spec.path": "voice", "repos": ["web"]})
    assert result["found"] == 2 and service.writes == []


def _on_the_route(client: Any) -> talk_tools.Session:
    """A conversation whose `do` calls the planner's own routes, on a console that lists New goal."""
    catalog = talk_catalog.Catalog({"planner": client.spoken})
    catalog.refresh()
    session = talk_tools.Session(None, catalog=catalog, services={"planner": client})
    page = {"id": "page:/goals/new", "says": "The form for creating a goal.", "address": "/goals/new"}
    catalog.set_pages(session.conversation, talk_catalog.pages_sent({"pages": [page]}))
    session.found = {CREATE["id"]}
    return session


@pytest.mark.db
def test_a_goal_described_by_voice_with_no_repo_named_is_created(planner, world):  # noqa: F811
    console, client = planner
    world.answer = [{"name": MINE, "reason": "It holds the exports."}]
    session, screen, statement = _on_the_route(client), Screen(), f"Add exports {uuid.uuid4().hex[:8]}."
    question = _do(session, screen, id=CREATE["id"], statement=statement)["ask"]
    screen.console.speaks("Yes")
    assert _do(session, screen, id=question["id"])["ran"]
    listed = console.get("/v1/goals?limit=1000", headers=_console_headers(str(ANA.for_user), "user")).json()["goals"]
    [goal] = [one for one in listed if one["statement"] == statement]
    assert (goal["repos"], goal["modality"], goal["source"]) == ([MINE], "feature", ["prompt"])
    assert screen.opened == []


@pytest.mark.db
def test_a_goal_by_voice_the_create_route_refuses_opens_new_goal_with_its_reason(planner, world):  # noqa: F811
    _, client = planner
    session, screen = _on_the_route(client), Screen()
    question = _do(session, screen, id=CREATE["id"], statement="Add exports.")["ask"]
    screen.console.speaks("Yes")
    result, failed = asyncio.run(talk_actions.do(session, screen.console, ANA, {"id": question["id"]}))
    assert failed and "Pick your repos." in result["error"]
    assert result["tell"] == talk_actions.NEW_GOAL_OPEN and screen.opened == [talk_actions.NEW_GOAL_PAGE]
