"""The page a person has open, as a conversation knows it: which page an address is, the goal or the task it shows,
what `open page` and no name mean from there, and what the `page` tool answers."""

import asyncio
import json

import pytest
from planner.test_talk_tools import NEEDS, session  # noqa: F401
from talk_people import Person

from meta_harness import work as works
from meta_harness.planner import talk, talk_actions, talk_catalog, talk_page, talk_tools
from meta_harness.planner.talk_page import Open

PAGES = talk_catalog.pages_sent(
    {
        "pages": [
            {"id": "tasks", "label": "Tasks", "says": "Every task.", "address": "/tasks"},
            {"id": "repos.templates", "label": "Repos: Templates", "says": "The templates.", "address": "/repos?tab=templates"},
            {"id": "repos", "label": "Repos", "says": "Every repo.", "address": "/repos"},
            {"id": "goal", "label": "A goal", "says": "One goal.", "address": "/goals/:goal", "takes": {"goal": {"kind": "goal"}}},
            {"id": "new", "label": "New goal", "says": "The form.", "address": "/goals/new"},
            {"id": "task", "label": "A task", "says": "One task.", "address": "/tasks/:task", "takes": {"task": {"kind": "task"}}},
            {"id": "task.spend", "label": "Task: Spend", "says": "What it spent.", "address": "/tasks/:task?tab=spend",
             "takes": {"task": {"kind": "task"}}},
            {"id": "task.secret", "label": "Task: Secret", "says": "A page.", "address": "/tasks/:task?tab=secret",
             "takes": {"task": {"kind": "task"}}, "may_open": False},
        ]
    }
)  # fmt: skip


@pytest.mark.parametrize(
    ("frame", "shows"),
    [
        ({"address": "/tasks"}, Open("Tasks", "Every task.")),
        ({"address": "/tasks/"}, Open("Tasks", "Every task.")),
        ({"address": "/tasks/t-1"}, Open("A task", "One task.", task="t-1")),
        ({"address": "/tasks/t-1?tab=spend"}, Open("Task: Spend", "What it spent.", task="t-1")),
        # A tab no entry names is still the page's own.
        ({"address": "/tasks/t-1?tab=notes"}, Open("A task", "One task.", task="t-1")),
        ({"address": "/repos?tab=templates"}, Open("Repos: Templates", "The templates.")),
        # An address with no id in it is its own page before it is a goal's.
        ({"address": "/goals/new"}, Open("New goal", "The form.")),
        ({"address": "/goals/g%2D1"}, Open("A goal", "One goal.", goal="g-1")),
        # A route with no entry, and an older console's frame: the frame's own title and ids.
        ({"address": "/goals/g-1/plan", "title": "Plan", "goal": "g-1"}, Open("Plan", goal="g-1")),
        ({"title": "Export button", "goal": "", "task": "t-2"}, Open("Export button", task="t-2")),
        ({"address": None, "title": 7, "goal": ["g-1"], "task": {}}, Open()),
        ({}, Open()),
        # What is no id is none, and every text has a most.
        ({"address": "/tasks/..%2Fgoals"}, Open("A task", "One task.")),
        ({"address": "/tasks/" + "t" * 100}, Open("A task", "One task.", task="t" * talk_page.ID_MOST)),
        ({"title": "T" * 999, "task": "t" * 999}, Open("T" * talk_page.TEXT_MOST, task="t" * talk_page.ID_MOST)),
    ],
)  # fmt: skip
def test_a_page_frame_is_read_as_the_page_it_names_and_what_that_shows(frame: dict, shows: Open):
    assert talk_page.at(frame, PAGES) == shows


def test_an_address_filled_in_from_a_pattern_is_read_back_as_the_same_ids():
    pattern = "/goals/:goal/tasks/:task?tab=spend"
    assert talk_page.holes(pattern) == ["goal", "task"]
    address = talk_page.filled(pattern, {"goal": "g-1", "task": "t-1"})
    assert address == "/goals/g-1/tasks/t-1?tab=spend"
    assert talk_page.read(pattern, address) == {"goal": "g-1", "task": "t-1"}
    assert talk_page.read(pattern, "/goals/g-1/tasks/t-1") is None and talk_page.read(pattern, "/goals/g-1") is None


@pytest.fixture
def held(session):  # noqa: F811
    """A conversation that has opened, whose console listed the pages above."""
    session.catalog = talk_catalog.Catalog({})
    session.catalog.set_pages(session.conversation, PAGES)
    held = talk._Held(Person(), session)
    held.opened.set()
    return held


async def _goes(held: talk._Held, address: str, **frame: str) -> None:
    """The person opens a page, and the console says so."""
    assert await talk._taken(held, json.dumps({"type": "page", "address": address, **frame}))


async def test_the_open_task_is_still_known_after_a_need_about_a_goal(held):
    """The person had a task's page open, Muxxy spoke of a need about a goal, and then "the current task" was no
    task at all."""
    await _goes(held, "/tasks/t-2")
    await talk_tools.needs(held.session, {})
    assert (held.session.goal, held.session.task) == (NEEDS[0]["goal_id"], "")
    assert (await talk_tools.task(held.session, {}))["title"] == "Fix the test"


async def test_open_page_is_the_page_whatever_was_spoken_of_last(held):
    await _goes(held, "/tasks/t-2")
    await talk_tools.task(held.session, {"name": "Add the button"})
    assert (await talk_tools.task(held.session, {}))["title"] == "Add the button"
    assert (await talk_tools.task(held.session, {"name": "Open page"}))["title"] == "Fix the test"
    # A task's page has the task's goal too.
    held.session.on(goal="g-1")
    assert (await talk_tools.goal(held.session, {"name": "open page"}))["title"] == "Export button"


async def test_a_page_with_no_task_is_named_when_its_task_is_asked_about(held):
    nowhere = await talk_tools.task(held.session, {"name": "open page"})
    assert nowhere["tell"] == "No page is known to be open. Ask the person which task they mean."
    await _goes(held, "/tasks")
    for name in ("open page", ""):
        answer = await talk_tools.task(held.session, {"name": name})
        assert answer["found"] == 0
        assert answer["tell"] == (
            "The person's open page is Tasks, which shows no task. Ask the person which task they mean."
        )


async def test_only_the_exact_name_means_the_open_page(held):
    await _goes(held, "/tasks/t-2")
    answer = await talk_tools.task(held.session, {"name": "the open page"})
    assert answer["found"] == 0 and "`open page`" in answer["tell"]


async def test_another_goal_or_task_moves_the_conversation_and_another_tab_does_not(held):
    session = held.session  # noqa: F811
    await _goes(held, "/tasks/t-2")
    assert (session.goal, session.task) == ("", "t-2")
    await talk_tools.task(session, {"name": "Add the button"})
    await _goes(held, "/tasks/t-2?tab=spend")
    assert (session.page.label, session.task) == ("Task: Spend", "t-1")
    await _goes(held, "/tasks/t-3")
    assert (session.page.task, session.task) == ("t-3", "t-3")
    # A page that shows no goal or task leaves the conversation on the one before.
    await _goes(held, "/repos")
    assert (session.page.task, session.task) == ("", "t-3")


@pytest.mark.parametrize(
    ("address", "say"),
    [
        ("/tasks/t-1", ["How is this task doing?", "What needs me?"]),
        ("/goals/g-1", ["How is this goal doing?", "What is in its plan?", "What needs me?"]),
        ("/repos", ["What needs me?", "How are my goals doing?"]),
    ],
)
async def test_the_page_is_offered_for_until_the_person_speaks(held, address: str, say: list[str]):
    held.opened.clear()
    await _goes(held, address)
    assert held.person.got == [], "a console shows no suggestion before the conversation has opened"
    held.opened.set()
    await _goes(held, address)
    assert [json.loads(frame) for frame in held.person.got] == [{"type": "suggest", "say": say}]
    held.spoke("Hello")
    await _goes(held, address)
    assert len(held.person.got) == 1


COST = {
    "id": "GET /v1/tasks/{task_id}/spend",
    "method": "GET",
    "path": "/v1/tasks/{task_id}/spend",
    "says": "Says where the task's money went.",
    "takes": {"task_id": {"kind": "task"}},
}
MERGE = {**COST, "id": "POST /v1/tasks/{task_id}/merge", "says": "Merges it.", "changes": True}
RAISE = {
    **MERGE,
    "id": "POST /v1/tasks/{task_id}/budget",
    "says": "Raises its limit.",
    "takes": {"task_id": {"kind": "task"}, "max_usd": {"kind": "amount"}},
    "at_once": True,
}
YOLO = {**MERGE, "id": "POST /v1/tasks/{task_id}/yolo", "says": "Leaves it to Muxxy.", "admin": True}
PAUSE = {**MERGE, "id": "POST /v1/goals/{goal_id}/pause", "says": "Pauses it.", "takes": {"goal_id": {"kind": "goal"}}}


class Planner:
    """The planner's client: it keeps the path of each call."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def call(self, work, method, path, query=None, body=None) -> dict:
        self.paths.append(path)
        return {"total": "one dollar"}


def _offering(held: talk._Held, *entries: dict) -> talk_tools.Session:
    """The conversation, with these entries in its catalog beside its pages."""
    held.session.catalog = talk_catalog.Catalog({"planner": lambda: {"hash": "h", "entries": list(entries)}})
    held.session.catalog.refresh()
    held.session.catalog.set_pages(held.session.conversation, PAGES)
    return held.session


def _page(session: talk_tools.Session, role: str = "user") -> dict:  # noqa: F811
    with works.Work.as_user("ana@example.test", role=role).run():
        result, failed = asyncio.run(talk_tools.answer(session, "page", {}))
    assert not failed
    return result


def test_page_answers_with_the_page_its_task_and_what_can_be_done_there(held):
    session = _offering(held, MERGE, COST, RAISE, YOLO, PAUSE)  # noqa: F811
    session.by_words.add(MERGE["id"])
    asyncio.run(_goes(held, "/tasks/t-1?tab=spend"))
    session.on(task="t-2")
    result = _page(session)
    assert (result["page"], result["shows"]) == ("Task: Spend", "What it spent.")
    assert result["task"] == asyncio.run(talk_tools.task(session, {"name": "Add the button"}))
    # Each under the tool that takes it, with no input the page gives. A sysadmin's change, a page the person may not
    # open and what takes a goal are left out.
    assert result["offers"] == {
        "ask": [{"id": COST["id"], "says": COST["says"]}],
        "open": [{"id": "task", "says": "One task."}, {"id": "task.spend", "says": "What it spent."}],
        "do": [
            {"id": RAISE["id"], "says": "Raises its limit.", "takes": {"max_usd": {"kind": "amount"}}, "at_once": True},
            {"id": MERGE["id"], "says": "Merges it."},
        ],
        "more": 0,
    }
    assert talk_tools.said_next(session, "page", result, False) == ["Merge", "What needs me?"]
    # `ask` takes one of them with no `find` first, about the task on the page.
    service = session.services["planner"] = Planner()
    answer, failed = asyncio.run(
        talk_actions.ask(session, works.Work.as_user("ana@example.test"), {"id": COST["id"], "task": "open page"})
    )
    assert not failed and answer == {"total": "one dollar"} and service.paths == ["/v1/tasks/t-1/spend"]
    assert MERGE["id"] in session.found and MERGE["id"] not in session.by_words
    assert YOLO["id"] not in session.found and "task.secret" not in session.found


def test_page_gives_a_sysadmin_a_sysadmins_entry(held):
    session = _offering(held, YOLO)  # noqa: F811
    asyncio.run(_goes(held, "/tasks/t-1"))
    assert [one["id"] for one in _page(session, role="admin")["offers"]["do"]] == [YOLO["id"]]


def test_page_answers_about_a_goal_and_cuts_its_changes_first(held, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(talk_tools, "OFFERED_MOST", 3)
    question = {**PAUSE, "id": "GET /v1/goals/{goal_id}/plan", "says": "Reads its plan.", "changes": False}
    # A change that runs at once is kept before one that asks first, wherever the catalog lists it.
    resume = {**PAUSE, "id": "POST /v1/goals/{goal_id}/resume", "says": "Resumes it.", "at_once": True}
    session = _offering(held, PAUSE, {**PAUSE, "id": "cancel"}, resume, question)  # noqa: F811
    asyncio.run(_goes(held, "/goals/g-1"))
    result = _page(session)
    assert result["goal"]["title"] == "Speed up the build" and "task" not in result
    offers = result["offers"]
    assert [[one["id"] for one in offers[tool]] for tool in ("ask", "open", "do")] == [
        [question["id"]],
        ["goal"],
        [resume["id"]],
    ]
    assert offers["more"] == 2 and not {"cancel", PAUSE["id"]} & session.found
    assert talk_tools.said_next(session, "page", result, False) == [
        "Approve the plan",
        "What is in its plan?",
        "What needs me?",
    ]


def test_page_with_no_goal_or_task_says_what_it_shows_and_none_known_asks(held):
    session = _offering(held, MERGE)  # noqa: F811
    assert list(_page(session)) == ["tell"]
    asyncio.run(_goes(held, "/repos"))
    assert _page(session) == {"page": "Repos", "shows": "Every repo."}
    assert talk_tools.said_next(session, "page", _page(session), False) == ["What needs me?"]
