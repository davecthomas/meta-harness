"""The `look` tool: the newest things of a kind, or what is new, held to one goal or one task, each with when it
happened and a page `open` takes. Its kinds are the table's (planner/things.py), and the rows here are made up."""

import asyncio
import uuid

import pytest
from planner import test_talk_tools
from planner.test_talk_actions import Opens, _open
from planner.test_talk_page import PAGES
from planner.test_talk_tools import TASKS, session  # noqa: F401

from meta_harness import display
from meta_harness.planner import overview_activity, talk_catalog, talk_lines, talk_page, talk_tools, things, things_more

# Long past, so nothing here is from the last day.
AT = "2025-03-04T18:30:00+00:00"


class Finds:
    """A made-up kind's finder: it gives these, no more than it is asked for, and keeps what it was asked."""

    def __init__(self, *found: things.Thing) -> None:
        self.found, self.asked = list(found), []

    async def __call__(self, source, *, goal: str, task: str, which: str, most: int) -> list[things.Thing]:
        self.asked.append({"goal": goal, "task": task, "which": which})
        return self.found[:most]


def _check(n: int, **more: str) -> things.Thing:
    return {
        "id": f"c-{n}",
        "name": f"Checks {n}",
        "says": "The checks passed.",
        "at": AT,
        "task": "Fix the test",
    } | more


@pytest.fixture
def checks(monkeypatch) -> Finds:
    """A kind that belongs to a task, and the kinds `task` and `plan`, which belong to a goal."""
    finds = Finds(_check(1), _check(2, says="The checks failed."))
    for row in (
        things.Row("checks", ("checks", "CI"), finds, page="task.spend"),
        things.Row("task", ("task",), finds, narrows=("running", "done"), parts=("checks",), page="task"),
        things.Row("plan", ("plan",), finds),
    ):
        monkeypatch.setitem(things.ROWS, row.name, row)
    return finds


@pytest.fixture
def talking(session) -> talk_tools.Session:  # noqa: F811
    """A conversation whose console listed its pages, with a person in another time zone than the deployment's."""
    session.catalog = talk_catalog.Catalog({})
    session.catalog.set_pages(session.conversation, PAGES)
    session.zone = "Asia/Tokyo"
    return session


class News:
    """The Overview's Activity with no limit on its age (overview_activity.latest)."""

    def __init__(self, *items: dict) -> None:
        self.items, self.asked = list(items), []

    def __call__(self, events, limit: int, *, goal_id: str = "", task_id: str = "", now=None) -> dict:
        self.asked.append((goal_id, task_id))
        return {"items": self.items[:limit], "more": len(self.items) > limit}


GOAL = {"kind": "goal", "id": "g-2", "label": "Export button"}
TASK = {"kind": "task", "id": "t-2", "label": "Fix the test"}
PULL = {"kind": "pr", "id": "https://example.test/pr/1", "label": "PR acme/app#12"}


def _item(*line: str | dict, context: tuple = ()) -> dict:
    return {"id": str(uuid.uuid4()), "at": AT, "action": "x", "line": list(line), "context": list(context)}


@pytest.fixture
def news(monkeypatch) -> News:
    told = News(_item("Task ", TASK, " finished.", context=(" · ", GOAL)))
    monkeypatch.setattr(overview_activity, "latest", told)
    return told


async def test_look_gives_the_newest_of_a_kind_ended_ones_too_and_says_when_there_are_more(talking, checks):
    answer = await talk_tools.look(talking, {"kind": "checks"})
    when = display.day_time(AT, zone="Asia/Tokyo")
    assert when != display.day_time(AT) and "3:30" in when
    assert answer == {
        "kind": "checks",
        "things": [
            {"name": "Checks 1", "says": "The checks passed.", "when": when, "task": "Fix the test", "page": "task.spend"},
            {"name": "Checks 2", "says": "The checks failed.", "when": when, "task": "Fix the test", "page": "task.spend"},
        ],
        "more": False,
    }  # fmt: skip
    # Naming no goal or task asks for the person's own, and leaves the conversation on what it was on.
    assert checks.asked == [{"goal": "", "task": "", "which": ""}] and (talking.goal, talking.task) == ("", "")
    checks.found = [_check(n) for n in range(20)]
    answer = await talk_tools.look(talking, {"kind": "checks"})
    assert [one["name"] for one in answer["things"]] == [f"Checks {n}" for n in range(talk_tools.MOST)]
    assert answer["more"] is True


async def test_look_with_no_kind_gives_what_is_new_however_long_ago(talking, checks, news):
    news.items += [
        _item(PULL, " merged.", context=(TASK, " · ", GOAL)),
        # An approved plan links its tasks, and the line is about the goal alone.
        _item("Plan approved for ", GOAL, ".", context=(TASK, " · ", PULL)),
    ]
    answer = await talk_tools.look(talking, {})
    when = display.day_time(AT, zone="Asia/Tokyo")
    assert answer == {
        "things": [
            {"says": "Task Fix the test finished.", "when": when, "goal": "Export button", "task": "Fix the test", "page": "task"},
            {"says": "PR acme/app#12 merged.", "when": when, "goal": "Export button", "task": "Fix the test"},
            {"says": "Plan approved for Export button.", "when": when, "goal": "Export button"},
        ],
        "more": False,
    }  # fmt: skip
    assert news.asked == [("", "")]
    news.items *= talk_tools.MOST
    answer = await talk_tools.look(talking, {})
    assert (len(answer["things"]), answer["more"]) == (talk_tools.MOST, True)


@pytest.mark.parametrize(
    ("kind", "of", "held"),
    [
        ("checks", "export button", ("g-2", "")),
        ("checks", "Fix the test", ("", "t-2")),
        ("", "Speed up", ("g-1", "")),
        ("", "Write the docs", ("", "t-3")),
        # No task has a plan or a task of its own, so a task's words stand for its goal.
        ("plan", "Fix the test", ("g-2", "")),
        # A goal is titled "Write the docs index". The task's whole title is what the person said.
        ("checks", "write the docs", ("", "t-3")),
        ("plan", "write the docs", ("g-2", "")),
        # The open page shows a task, which has checks. Its goal has the tasks.
        ("checks", "open page", ("", "t-2")),
        ("task", "Open page", ("g-2", "")),
    ],
)
async def test_of_holds_it_to_one_goal_or_one_task(talking, checks, news, monkeypatch, kind, of, held):
    longer = {"id": "g-7", "title": "Write the docs index", "status": "active"}
    monkeypatch.setattr(test_talk_tools, "GOALS", [*test_talk_tools.GOALS, longer])
    talking.page = talk_page.Open("A task", "One task.", task="t-2")
    await talk_tools.look(talking, {"kind": kind, "of": of})
    goal, task = held
    assert (checks.asked or news.asked) == ([{"goal": goal, "task": task, "which": ""}] if kind else [held])
    # The conversation is on it now, so "how is it doing" needs no name.
    assert talking.goal == (goal or "g-2") and (not task or talking.task == task)


async def test_open_page_with_only_a_goal_is_that_goal_and_with_neither_asks(talking, checks):
    nowhere = await talk_tools.look(talking, {"kind": "checks", "of": "open page"})
    assert nowhere["tell"] == "No page is known to be open. Ask the person which task they mean." and not checks.asked
    talking.page = talk_page.Open("A goal", "One goal.", goal="g-1")
    await talk_tools.look(talking, {"kind": "checks", "of": "open page"})
    assert checks.asked == [{"goal": "g-1", "task": "", "which": ""}]


@pytest.mark.parametrize(("kind", "held"), [("checks", ("", "t-9")), ("plan", ("g-9", ""))])
async def test_of_most_recent_is_the_newest_task_or_goal_as_the_kind_belongs(talking, checks, monkeypatch, kind, held):
    async def newest(session, about: str, which: str):  # noqa: F811
        return {"id": f"{about[0]}-9", "title": "Newest"}, None

    monkeypatch.setattr(talk_tools, "_most_recent", newest)
    monkeypatch.setattr(type(talking.tasks), "get", lambda self, task_id: {"id": task_id, "goal_id": "g-9"})
    await talk_tools.look(talking, {"kind": kind, "of": "most recent"})
    assert checks.asked == [{"goal": held[0], "task": held[1], "which": ""}]


async def test_words_that_fit_several_are_offered_by_title_and_ones_that_fit_none_ask_again(talking, checks):
    answer = await talk_tools.look(talking, {"kind": "checks", "of": "the"})
    assert answer == {"found": 4, "which": ["Speed up the build", "Add the button", "Fix the test", "Write the docs"]}
    assert talk_tools.said_next(talking, "look", answer, False) == answer["which"]
    # A kind no task has belongs to a goal, so a goal that fits is the one meant.
    assert (await talk_tools.look(talking, {"kind": "plan", "of": "the"}))["kind"] == "plan"
    assert checks.asked == [{"goal": "g-1", "task": "", "which": ""}]
    none = await talk_tools.look(talking, {"kind": "checks", "of": "billing"})
    assert none["found"] == 0 and none["tell"].startswith("No goal or task fits that name.")


async def test_a_goal_and_its_task_of_one_title_need_no_question(talking, checks, monkeypatch):
    """The person could not tell the two apart by title, so asking which would go round in circles."""
    monkeypatch.setitem(TASKS[1], "title", "Export button")
    await talk_tools.look(talking, {"kind": "checks", "of": "Export button"})
    # The task that was just spoken of is the one meant, though it has ended and its goal has not.
    monkeypatch.setitem(TASKS[1], "status", "closed")
    talking.on(goal="g-2", task="t-2")
    await talk_tools.look(talking, {"kind": "checks", "of": "Export button"})
    assert [(one["goal"], one["task"]) for one in checks.asked] == [("g-2", ""), ("", "t-2")]


@pytest.mark.parametrize(
    ("given", "holds", "about"),
    [
        ({"kind": "task", "which": "merged"}, "Use one of: running, done.", "tasks"),
        ({"kind": "checks", "which": "failed"}, "Leave `which` out.", "checks"),
        ({"which": "failed"}, "Leave `which` out, or give a kind.", "what is new"),
        ({"kind": "builds"}, "Use one of:", "your goals and tasks"),
    ],
)
async def test_a_word_the_kind_does_not_take_is_an_error_that_names_what_it_takes(talking, checks, given, holds, about):
    took = talk_tools.Took()
    answer, failed = await talk_tools.answer(talking, "look", given, took)
    assert failed and holds in answer["error"] and checks.asked == []
    # The person reads what to do, and none of what the model was told.
    line = talk_lines.called(str(uuid.uuid4()), "look", answer, failed, took)
    assert line.says == f"Understood a question about {about}. Not answered: {talk_tools.WHY_NO_KIND}"


async def test_which_reaches_the_kinds_finder(talking, checks):
    await talk_tools.look(talking, {"kind": "task", "which": "done"})
    assert checks.asked == [{"goal": "", "task": "", "which": "done"}]


def test_open_takes_the_page_and_the_title_a_look_answer_gives(talking, checks):
    screen = Opens({"ok": True})
    one = asyncio.run(talk_tools.look(talking, {"kind": "checks"}))["things"][0]
    result, failed, _ = _open(talking, screen, id=one["page"], task=one["task"])
    assert not failed and result == {"opened": "What it spent.", "about": "Fix the test"}
    assert [(kind, sent["address"]) for kind, sent in screen.frames] == [("open", "/tasks/t-2?tab=spend")]


def test_open_is_to_be_given_the_task_of_a_thing_that_has_one(talking, checks):
    """A thing of a task names its goal too. With the goal alone, `open` shows the task the conversation is on."""
    checks.found = [_check(1, goal="Export button", task="Write the docs")]
    talking.on(goal="g-2", task="t-2")
    one = asyncio.run(talk_tools.look(talking, {"kind": "checks"}))["things"][0]
    screen = Opens({"ok": True})
    _open(talking, screen, id=one["page"], task=one["task"])
    assert [sent["address"] for _, sent in screen.frames] == ["/tasks/t-3?tab=spend"]
    [schema] = [each for each in talk_tools.schemas() if each["name"] == "look"]
    assert "with its `task` when it has one, else its `goal`" in schema["description"]


def test_open_takes_a_task_found_by_look_by_its_own_name(talking, checks):
    checks.found = [{"id": "t-3", "name": "Write the docs", "says": "It is queued.", "at": AT}]
    screen = Opens({"ok": True})
    one = asyncio.run(talk_tools.look(talking, {"kind": "task"}))["things"][0]
    _open(talking, screen, id=one["page"], task=one["task"])
    assert [sent["address"] for _, sent in screen.frames] == ["/tasks/t-3"]


async def test_a_thing_held_to_one_goal_or_task_has_its_title_and_so_its_page(talking, checks, monkeypatch):
    """A finder gives no title of what whoever asked named, and `open` needs one."""
    checks.found = [_check(1, task="")]
    [one] = (await talk_tools.look(talking, {"kind": "checks", "of": "fix the test"}))["things"]
    assert (one["task"], one["page"]) == ("Fix the test", "task.spend")
    # A task's words stand for its goal here, so the title is the goal's.
    monkeypatch.setitem(things.ROWS, "plan", things.Row("plan", ("plan",), checks, page="goal"))
    checks.found = [{"id": "p-1", "name": "Version 1 of the plan", "says": "It was saved.", "at": AT}]
    [one] = (await talk_tools.look(talking, {"kind": "plan", "of": "fix the test"}))["things"]
    assert (one["goal"], one["page"]) == ("Export button", "goal")


@pytest.mark.parametrize(
    ("page", "task"),
    [
        ("task.runs", "Fix the test"),
        # The console sent it, and the person may not open it.
        ("task.secret", "Fix the test"),
        # With no title, `open` would show the task the conversation is on.
        ("task.spend", ""),
    ],
    ids=["not sent", "not theirs", "no title"],
)
async def test_an_answer_holds_no_page_that_open_could_not_show(talking, checks, monkeypatch, page, task):
    monkeypatch.setitem(things.ROWS, "checks", things.Row("checks", ("checks",), checks, page=page))
    checks.found = [_check(1, task=task)]
    [one] = (await talk_tools.look(talking, {"kind": "checks"}))["things"]
    assert "page" not in one and one["name"] == "Checks 1"


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"kind": "checks"}, "Understood a question about checks, and answered it."),
        ({"kind": "task"}, "Understood a question about tasks, and answered it."),
        ({"kind": "checks", "of": "the"}, "Understood a question about checks. Asked you for more."),
        ({}, "Understood a question about what is new, and answered it."),
    ],
)
async def test_a_look_call_keeps_a_line_that_names_its_kind(talking, checks, news, given, says):
    took = talk_tools.Took()
    result, failed = await talk_tools.answer(talking, "look", given, took)
    line = talk_lines.called(str(uuid.uuid4()), "look", result, failed, took)
    assert (line.tool, line.says) == ("look", says)


async def test_a_look_line_keeps_the_goal_or_the_task_it_was_held_to(talking, checks):
    took = talk_tools.Took()
    await talk_tools.answer(talking, "look", {"kind": "checks", "of": "Fix the test"}, took)
    assert took.found == talk_tools.Found("task", "t-2", "Fix the test")


def test_the_model_is_told_that_issues_of_no_named_goal_are_of_the_goals_started_last():
    [schema] = [one for one in talk_tools.schemas() if one["name"] == "look"]
    assert f"those of the {things_more.GOALS} goals that started last" in schema["description"]


def test_the_model_is_told_of_each_row_of_the_table_as_it_stands(checks, monkeypatch):
    def told() -> dict:
        [schema] = [one for one in talk_tools.schemas() if one["name"] == "look"]
        return schema["input_schema"]["properties"]

    assert told()["kind"]["enum"] == list(things.ROWS) and "parcel" not in told()["kind"]["enum"]
    assert "`checks`: checks, CI" in told()["kind"]["description"]
    assert "`task` takes running, done" in told()["which"]["description"]
    monkeypatch.setitem(things.ROWS, "parcel", things.Row("parcel", ("parcel", "box"), checks))
    assert "parcel" in told()["kind"]["enum"] and "`parcel`: parcel, box" in told()["kind"]["description"]


def test_what_to_say_after_a_look_is_to_see_the_first_and_hear_of_each():
    thing = {"name": "Checks 1", "task": "Fix the test", "goal": "Export button", "page": "task.spend"}
    answer = {"things": [thing, thing, {"goal": "Export button"}, {"name": "x"}], "more": False}
    assert talk_tools.said_next(talk_tools.Session(None), "look", answer, False) == [
        "Show me",
        "Tell me about Fix the test",
        "Tell me about Export button",
        "What needs me?",
    ]
    assert talk_tools.said_next(talk_tools.Session(None), "look", {"things": []}, False) == ["What needs me?"]
