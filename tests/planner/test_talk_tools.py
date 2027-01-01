"""What Muxxy can find out in a conversation about goals, plans and tasks: each tool answers from the planner's
own reads, names nothing by an id, asks which when a name fits several, and offers what to say next."""

import dataclasses

import pytest
import talk_lists

from meta_harness import display, errors, said
from meta_harness import work as works
from meta_harness.planner import talk_actions, talk_catalog, talk_tools, things_work

from .test_things import Events

GOALS = [
    {"id": "g-1", "title": "Speed up the build", "status": "planning", "max_usd": 50, "cost_usd": "4.20",
     "standing": {"state": "yours", "reason": "its plan waits for you"}},
    {"id": "g-2", "title": "Export button", "status": "active", "max_usd": None, "cost_usd": "0",
     "standing": {"state": "moving", "reason": ""}},
    {"id": "g-3", "title": "Export endpoint", "status": "paused", "max_usd": 20, "cost_usd": None, "standing": None},
]  # fmt: skip
TASKS = [
    {
        "id": "t-1",
        "goal_id": "g-2",
        "title": "Add the button",
        "status": "ready",
        "pr_url": "https://example.test/pr/1",
        "max_usd": "20",
        "said": {"text": "Its pull request passed review."},
    },
    {"id": "t-2", "goal_id": "g-2", "title": "Fix the test", "status": "running", "pr_url": None},
    {"id": "t-3", "goal_id": "g-2", "title": "Write the docs", "status": "queued", "pr_url": None},
]
NEEDS = [
    {"key": "approve_plan:g-1", "goal_id": "g-1", "task_id": "", "goal": "Speed up the build", "title": "The plan",
     "what": "The plan is ready.", "asks": "Approve the plan"},
    {"key": "merge:t-1", "goal_id": "g-2", "task_id": "t-1", "goal": "Export button", "title": "Add the button",
     "what": "It passed review.", "asks": "Merge"},
]  # fmt: skip
PLAN = {
    "plan": {"drafts": [{"title": "Cache the dependencies"}, {"title": "Split the test job"}]},
    "glance": {"may_spend_usd": "30.00", "budget_usd": "50", "open_questions": 1},
    "decision": {"says": "The plan is ready.", "buttons": [{"action": "approve_plan", "label": "Approve the plan"}]},
    "review": {
        "findings": [
            {"says": "Task 2 names no test.", "status": "open"},
            {"says": "Task 1 was too large.", "status": "fixed"},
            {"says": "`e2e.py` is in no task.", "problem": "Nobody tests it.", "plain_ok": True, "status": "open"},
        ]
    },
}


class Tasks:
    """The Task API client, as the tools read it."""

    def list(self, status: object, goal_id: str, limit: object) -> list[dict]:
        return [task for task in TASKS if task["goal_id"] == goal_id]

    def newest(self, limit: int, goal_id: str | None = None, stage: str | None = None) -> dict:
        return talk_lists.newest_tasks(TASKS, limit, goal_id, stage)

    def get(self, task_id: str) -> dict:
        return next(task for task in TASKS if task["id"] == task_id)

    def call(self, work: object, method: str, path: str) -> dict:
        assert (method, path) == ("GET", "/v1/tasks/t-1/spend")
        return {"totals": {"usd": "1.25", "all_usd": "1.30"}}


def _search(text: str) -> dict:
    fits = lambda rows: [row for row in rows if text.casefold() in row["title"].casefold()]  # noqa: E731
    return {"goals": fits(GOALS), "tasks": fits(TASKS)}


@pytest.fixture
def session(monkeypatch) -> talk_tools.Session:
    monkeypatch.setattr(talk_tools.needs_list, "gather", lambda tasks, events: [dict(need) for need in NEEDS])
    reads = talk_tools.Reads(
        goals=lambda: [dict(goal) for goal in GOALS],
        goal=lambda goal_id: dict(next(goal for goal in GOALS if goal["id"] == goal_id)),
        plan=lambda goal_id: (
            PLAN if goal_id == "g-1" else {"plan": None, "decision": {"says": "This goal has no plan."}}
        ),
        search=_search,
    )
    return talk_tools.Session(Tasks(), reads=reads)


def _no_id(answer: object) -> bool:
    """Whether an answer holds no goal's or task's id, which Muxxy must never say."""
    return not any(marker in str(answer) for marker in ("g-1", "g-2", "g-3", "t-1", "t-2", "t-3", "example.test"))


async def test_goals_lists_the_open_goals_by_title_with_where_each_stands(session):
    answer = await talk_tools.goals(session, {})
    assert answer == {
        "count": 3,
        "goals": [
            {"title": "Speed up the build", "status": "planning", "standing": "yours", "why": "its plan waits for you"},
            {"title": "Export button", "status": "active", "standing": "moving", "why": ""},
            {"title": "Export endpoint", "status": "paused", "standing": "", "why": ""},
        ],
        "more": 0,
    }
    assert talk_tools.said_next(talk_tools.Session(None), "goals", answer, False) == [
        "Tell me about Speed up the build",
        "Tell me about Export button",
        "Tell me about Export endpoint",
        "What needs me?",
    ]


async def test_a_long_list_of_goals_is_cut_and_says_how_many_more(session):
    many = [{"id": f"g-{n}", "title": f"Goal {n}", "status": "active"} for n in range(11)]
    session.reads = talk_tools.Reads(lambda: many, session.reads.goal, session.reads.plan, session.reads.search)
    answer = await talk_tools.goals(session, {})
    assert (answer["count"], len(answer["goals"]), answer["more"]) == (11, talk_tools.MOST, 3)
    assert len(talk_tools.said_next(talk_tools.Session(None), "goals", answer, False)) == talk_tools.SUGGESTED


async def test_goal_says_where_it_stands_its_tasks_its_cost_and_what_it_needs(session):
    answer = await talk_tools.goal(session, {"name": "export button"})
    assert answer == {
        "title": "Export button",
        "status": "active",
        "standing": "moving",
        "why": "",
        "tasks": {"review": 1, "running": 1, "queued": 1},
        "cost_usd": "0",
        "budget_usd": None,
        "needs_count": 1,
        # What it needs comes from the needs list, never from the goal's own fields.
        "needs": [{"key": "merge:t-1", "goal": "Export button", "about": "Add the button", "says": "It passed review.", "can": "Merge"}],
        # What its page shows beside that: its newest tasks. The conversation has no list of pages to name one from.
        "parts": [{"kind": "task", "count": 3, "newest": [
            {"name": "Add the button", "says": "Add the button reached the merge step."},
            {"name": "Fix the test", "says": "Fix the test is running."},
            {"name": "Write the docs", "says": "Write the docs is waiting to start."},
        ]}],
    }  # fmt: skip
    assert _no_id({k: v for k, v in answer.items() if k != "needs"})
    assert talk_tools.said_next(talk_tools.Session(None), "goal", answer, False) == [
        "Merge",
        "What is in its plan?",
        "What needs me?",
    ]
    # The conversation is on that goal now: the plan asked for with no name is its plan.
    assert await talk_tools.plan(session, {}) == {"plan": None, "says": "This goal has no plan."}


async def test_a_name_that_fits_two_asks_which_and_one_that_fits_none_says_so(session):
    answer = await talk_tools.goal(session, {"name": "export"})
    assert answer == {"found": 2, "which": ["Export button", "Export endpoint"]}
    # The person is offered the titles to say.
    assert talk_tools.said_next(talk_tools.Session(None), "goal", answer, False) == ["Export button", "Export endpoint"]
    # A whole title is that goal, though another title holds it too.
    GOALS.append({"id": "g-4", "title": "Export", "status": "active"})
    try:
        assert (await talk_tools.goal(session, {"name": "Export"}))["title"] == "Export"
    finally:
        GOALS.pop()
    # A canceled goal that shares a title with an open one is not the one meant.
    GOALS.append({"id": "g-5", "title": "Speed up the build", "status": "canceled"})
    try:
        assert (await talk_tools.goal(session, {"name": "speed up the build"}))["status"] == "planning"
    finally:
        GOALS.pop()
    none = await talk_tools.goal(session, {"name": "billing"})
    assert none["found"] == 0 and "another way" in none["tell"]
    session.on()
    nothing_open = await talk_tools.task(session, {})
    assert nothing_open["found"] == 0 and "which task" in nothing_open["tell"]


async def test_plan_gives_its_tasks_figures_what_it_asks_and_its_open_findings(session):
    answer = await talk_tools.plan(session, {"name": "Speed up the build"})
    assert answer == {
        "task_count": 2,
        "tasks": ["Cache the dependencies", "Split the test job"],
        "may_spend_usd": "30.00",
        "budget_usd": "50",
        "open_questions": 1,
        "says": "The plan is ready.",
        "can": ["Approve the plan"],
        "open_findings": 2,
        "findings": ["Task 2 names no test.", "Nobody tests it."],
        "parts": [],
    }
    assert session.goal == "g-1"


async def test_plan_of_a_goal_before_its_plan_stage_gives_its_steps(session):
    steps = [
        {"stage": "review", "state": "working", "stop": False},
        {"stage": "improve", "state": "next", "stop": True},
    ]
    says = "Review is under way. The goal stops after Improve."
    session.reads = talk_tools.Reads(
        goals=session.reads.goals,
        goal=session.reads.goal,
        plan=lambda goal_id: {"plan": None, "decision": {"says": says, "steps": steps}},
        search=session.reads.search,
    )
    assert await talk_tools.plan(session, {"name": "Speed up the build"}) == {
        "plan": None,
        "says": says,
        "steps": steps,
    }


async def test_task_says_where_it_stands_and_what_it_needs_and_puts_the_conversation_on_it(session):
    answer = await talk_tools.task(session, {"name": "add the button"})
    assert answer == {
        "title": "Add the button",
        "stage": "review",
        "status": "ready",
        "why": "Its pull request passed review.",
        "has_pull_request": True,
        "cost_usd": "1.25",
        "needs_count": 1,
        "needs": [{"key": "merge:t-1", "goal": "Export button", "about": "Add the button", "says": "It passed review.", "can": "Merge"}],
        # Nothing is recorded of its runs, its pull request, its checks or its reviews.
        "parts": [],
    }  # fmt: skip
    assert (session.goal, session.task) == ("g-2", "t-1")
    # "This goal" after a task is the task's goal.
    assert (await talk_tools.goal(session, {}))["title"] == "Export button"


HOLD, NEXT_UP, PANEL, OWN = (
    {"text": text} for text in ("Its goal is paused.", "It starts next.", "I sent it back.", "It failed.")
)


@pytest.mark.parametrize(
    ("row", "why"),
    [
        ({"held": {"said": HOLD}, "starts": None, "said": OWN}, "Its goal is paused."),
        ({"held": None, "starts": NEXT_UP, "said": OWN}, "It starts next."),
        ({"standing": {"panel": {"said": PANEL}}, "said": OWN}, "I sent it back."),
        ({"standing": {"panel": {"said": {**PANEL, "text": ""}}}, "said": OWN}, "It failed."),
        ({"held": None, "standing": None, "said": None}, ""),
    ],
    ids=["held", "next to start", "the Task Manager's", "its own", "none"],
)
async def test_task_says_why_it_waits_in_the_sentence_its_row_serves(session, monkeypatch, row, why):
    monkeypatch.setattr(Tasks, "get", lambda self, task_id: {**TASKS[1], **row})
    assert (await talk_tools.task(session, {"name": "Fix the test"}))["why"] == why


async def test_a_tasks_cost_is_left_out_when_it_is_hidden_or_cannot_be_read(session, monkeypatch, caplog):
    # A row served with no spend limit is one whose spend the person may not see, so nothing is read.
    assert (await talk_tools.task(session, {"name": "Fix the test"}))["cost_usd"] is None and not caplog.records

    def broken(self: Tasks, work: object, method: str, path: str) -> dict:
        raise RuntimeError("the event service went away")

    monkeypatch.setattr(Tasks, "call", broken)
    answer, failed = await talk_tools.answer(session, "task", {"name": "Add the button"})
    assert not failed and (answer["title"], answer["cost_usd"]) == ("Add the button", None)
    assert "what a task cost pass failed" in caplog.text


async def test_a_need_puts_the_conversation_on_what_it_is_about(session):
    first = await talk_tools.needs(session, {})
    assert first["need"]["key"] == "approve_plan:g-1" and (session.goal, session.task) == ("g-1", "")
    # "Tell me more" is the goal the need was about.
    assert (await talk_tools.goal(session, {}))["title"] == "Speed up the build"
    await talk_tools.needs(session, {"after": "approve_plan:g-1"})
    assert (await talk_tools.task(session, {}))["title"] == "Add the button"
    assert talk_tools.said_next(talk_tools.Session(None), "needs", first, False) == [
        "Approve the plan",
        "Tell me more",
        "Next",
    ]
    assert talk_tools.said_next(talk_tools.Session(None), "needs", {"count": 0, "need": None}, False) == [
        "How are my goals doing?"
    ]


async def test_a_goal_the_person_may_not_see_is_answered_as_an_error_in_plain_words(session):
    class NotFound(errors.YoursToFix):
        answers_with = 404

    def hidden(goal_id: str) -> dict:
        raise NotFound("There is no goal g-9 in planner.goal.", "Check its name.")

    session.reads = talk_tools.Reads(session.reads.goals, hidden, session.reads.plan, session.reads.search)
    session.on(goal="g-9")
    answer, failed = await talk_tools.answer(session, "goal", {})
    # The model is told what an API's caller would read, never the error's class or a traceback.
    assert failed and answer == {"error": said.scrub_detail("There is no goal g-9 in planner.goal. Check its name.")}
    assert "NotFound" not in answer["error"] and "Check its name." in answer["error"]
    assert talk_tools.said_next(talk_tools.Session(None), "goal", answer, True) == ["What needs me?"]
    assert talk_tools.said_next(talk_tools.Session(None), "no such tool", {}, False) == ["What needs me?"]


async def test_a_conversation_with_no_reads_says_so_as_a_fault(session):
    session.reads = None
    answer, failed = await talk_tools.answer(session, "goals", {})
    assert failed and "sysadmin" in answer["error"]


def test_every_tool_is_declared_to_the_model_and_offers_at_most_four_things_to_say():
    names = ["needs", "goals", "goal", "plan", "task", "look", "page", "find"]
    assert [tool.name for tool in talk_tools.TOOLS] == names
    for tool in talk_tools.TOOLS:
        assert set(tool.schema) == {"name", "description", "input_schema"}
        assert all(spec["type"] == "string" for spec in tool.schema["input_schema"]["properties"].values())
        assert 0 < len(tool.say({})) <= talk_tools.SUGGESTED


def _dated(session, monkeypatch, goals, tasks=()):
    """The person's own lists, as the goal list and the task list serve them."""
    session.reads = talk_tools.Reads(
        lambda: [dict(g) for g in goals],
        lambda goal_id: next(dict(g) for g in goals if g["id"] == goal_id),
        session.reads.plan,
        _search,
        goal_page=talk_lists.goal_page(goals),
    )
    monkeypatch.setattr(Tasks, "list", lambda self, status, goal_id, limit: [dict(t) for t in tasks])
    monkeypatch.setattr(Tasks, "newest", lambda self, limit, **held: talk_lists.newest_tasks(tasks, limit, **held))
    monkeypatch.setattr(Tasks, "get", lambda self, task_id: next(dict(t) for t in tasks if t["id"] == task_id))


def _at(day: str) -> str:
    return f"2025-{day}T12:00:00+00:00"


DATED = [
    {"id": "g-a", "title": "Old and begun", "status": "active", "created_at": _at("01-01"), "started_at": _at("03-01")},
    {"id": "g-b", "title": "Newly begun", "status": "active", "created_at": _at("02-01"), "started_at": _at("04-01")},
    {"id": "g-c", "title": "Just made", "status": "planning", "created_at": _at("05-15"), "started_at": None},
    {"id": "g-d", "title": "Done one", "status": "canceled", "created_at": _at("05-01"), "started_at": _at("06-02")},
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("most recent started", "Done one"),
        ("most recent created", "Just made"),
        ("most recent", "Done one"),
        ("Most Recent", "Done one"),
    ],
)
async def test_most_recent_finds_the_persons_newest_goal_finished_or_not(session, monkeypatch, name, title):
    _dated(session, monkeypatch, DATED)
    assert (await talk_tools.goal(session, {"name": name}))["title"] == title


async def test_the_goal_that_started_last_is_found_behind_a_page_of_newer_ones_that_have_not(session, monkeypatch):
    monkeypatch.setattr(things_work, "GOALS_PER_READ", 2)
    unstarted = [DATED[2] | {"id": f"g-{n}", "created_at": _at(f"07-0{n}")} for n in range(1, 5)]
    _dated(session, monkeypatch, [*DATED, *unstarted])
    assert (await talk_tools.goal(session, {"name": "most recent started"}))["title"] == "Done one"
    _dated(session, monkeypatch, unstarted)
    assert (await talk_tools.goal(session, {"name": "most recent started"}))["found"] == 0


async def test_most_recent_falls_back_to_created_and_never_finds_another_persons_goal(session, monkeypatch):
    unstarted = [g | {"started_at": None} for g in DATED]
    _dated(session, monkeypatch, unstarted)
    assert (await talk_tools.goal(session, {"name": "most recent"}))["title"] == "Just made"
    # Another person's newer goal is not in the person's list, so it is never found.
    _dated(session, monkeypatch, DATED[:2])
    assert (await talk_tools.goal(session, {"name": "most recent created"}))["title"] == "Newly begun"
    _dated(session, monkeypatch, [])
    none = await talk_tools.goal(session, {"name": "most recent"})
    assert none["found"] == 0


async def test_most_recent_started_and_created_read_the_persons_tasks_finished_ones_too(session, monkeypatch):
    tasks = [
        {"id": "t-a", "title": "Early", "status": "running", "created_at": _at("01-01"), "work_began_at": _at("02-01")},
        {"id": "t-b", "title": "Late", "status": "running", "created_at": _at("03-01"), "work_began_at": _at("02-05")},
        {"id": "t-e", "title": "First run", "status": "running", "created_at": _at("02-20"), "work_began_at": None, "updated_at": _at("02-21")},
        {"id": "t-c", "title": "Queued", "status": "queued", "created_at": _at("04-01"), "work_began_at": None},
        # A deploy's own task is in no list the person reads.
        {"id": "t-s", "title": "Smoke", "status": "closed", "created_at": _at("09-01"), "work_began_at": _at("09-01"), "task_type": "smoke"},
    ]  # fmt: skip
    _dated(session, monkeypatch, [], tasks)
    assert (await talk_tools.task(session, {"name": "most recent started"}))["title"] == "First run"
    assert (await talk_tools.task(session, {"name": "most recent created"}))["title"] == "Queued"
    over = {
        "id": "t-d",
        "title": "Over",
        "status": "canceled",
        "created_at": _at("05-01"),
        "work_began_at": _at("05-02"),
    }
    _dated(session, monkeypatch, [], [*tasks, over])
    assert (await talk_tools.task(session, {"name": "most recent started"}))["title"] == "Over"
    assert (await talk_tools.task(session, {"name": "most recent created"}))["title"] == "Over"
    # A task canceled while it was queued never started, though it was created after the one that merged.
    ended = [
        {"id": "t-1", "title": "Merged", "status": "closed", "created_at": _at("12-01"), "work_began_at": None, "pr_url": "https://example.test/pr/1"},
        {"id": "t-2", "title": "Never ran", "status": "canceled", "created_at": _at("12-02"), "work_began_at": None, "pr_url": None},
    ]  # fmt: skip
    _dated(session, monkeypatch, [], ended)
    assert (await talk_tools.task(session, {"name": "most recent started"}))["title"] == "Merged"
    assert (await talk_tools.task(session, {"name": "most recent created"}))["title"] == "Never ran"


# The one whose status changed last was neither made, begun nor updated last.
FINISHED = [
    {"id": "t-a", "title": "Merged last", "status": "closed", "created_at": _at("01-01"), "work_began_at": _at("01-02"),
     "updated_at": _at("06-02"), "status_changed_at": _at("06-02")},
    {"id": "t-b", "title": "Failed first", "status": "failed", "created_at": _at("03-01"), "work_began_at": _at("03-02"),
     "updated_at": _at("06-09"), "status_changed_at": _at("04-01")},
    {"id": "t-c", "title": "Canceled", "status": "canceled", "created_at": _at("02-01"), "work_began_at": None,
     "updated_at": _at("05-01"), "status_changed_at": _at("05-01")},
]  # fmt: skip
RETRY = {
    "id": "POST /v1/tasks/{task_id}/retry",
    "method": "POST",
    "path": "/v1/tasks/{task_id}/retry",
    "says": "Sends the task back to the queue to run again.",
    "phrases": ["retry the task"],
    "takes": {"task_id": {"kind": "task"}},
    "changes": True,
}
ANA = works.Work.as_user("ana@example.test", role="user")


async def test_with_every_task_finished_most_recent_is_the_one_whose_status_changed_last(session, monkeypatch):
    _dated(session, monkeypatch, [], FINISHED)
    session.zone = "America/Chicago"
    answer = await talk_tools.task(session, {"name": "most recent"})
    assert (answer["title"], answer["stage"]) == ("Merged last", "done")
    assert answer["when"] == display.day_time(_at("06-02"), zone="America/Chicago")


async def test_a_retry_of_the_most_recent_is_asked_of_the_task_a_question_finds(session, monkeypatch):
    _dated(session, monkeypatch, [], FINISHED)
    sent: list[str] = []

    class Service:
        def call(self, work: object, method: str, path: str, query: object = None, body: object = None) -> dict:
            sent.append(path)
            return {}

    session.catalog = talk_catalog.Catalog({"tasks": lambda: {"hash": "h", "entries": [RETRY]}})
    session.catalog.refresh()
    session.found, session.services = {RETRY["id"]}, {"tasks": Service()}

    async def show(kind: str, **fields: object) -> None:
        """The console's side, which draws nothing here."""

    console = talk_actions.Console(show)
    console.speaks("Retry the most recent task")
    given = {"id": RETRY["id"], "task": "most recent"}
    question = (await talk_actions.do(session, console, ANA, given, talk_tools.Took()))[0]["ask"]
    assert question["about"] == (await talk_tools.task(session, {"name": "most recent"}))["title"] == "Merged last"
    console.speaks("Yes")
    await talk_actions.do(session, console, ANA, {"id": question["id"]}, talk_tools.Took())
    assert sent == ["/v1/tasks/t-a/retry"]


async def test_a_plan_of_picked_issues_alone_counts_them_as_its_tasks(session):
    picked = {
        "drafts": [],
        "issues": [{"ref": "acme/web#1", "title": "Cache the build"}, {"ref": "acme/web#2", "title": "Split the job"}],
        "items": [{"ref": "acme/web#1", "decision": "keep"}, {"ref": "acme/web#2", "decision": "keep"}],
    }
    session.reads = dataclasses.replace(session.reads, plan=lambda goal_id: {"plan": picked})
    answer = await talk_tools.plan(session, {"name": "Speed up the build"})
    assert (answer["task_count"], answer["tasks"]) == (2, ["Cache the build", "Split the job"])


@pytest.mark.parametrize("closed", [None, {"may_open": False}], ids=["not listed", "may not open"])
async def test_an_answer_names_only_a_page_the_person_may_open(session, closed):
    goal = {
        "id": "page:/goals/:goal",
        "kind": "page",
        "label": "A goal",
        "says": "One goal.",
        "address": "/goals/:goal",
    }
    task = {
        "id": "page:/tasks/:task",
        "kind": "page",
        "label": "A task",
        "says": "One task.",
        "address": "/tasks/:task",
    }
    session.catalog = talk_catalog.Catalog({})
    session.catalog.set_pages(session.conversation, [goal | {"may_open": True}, *([task | closed] if closed else [])])
    with ANA.run():
        answer = await talk_tools.goal(session, {"name": "Export button"})
    assert answer["page"] == goal["id"] and goal["id"] in session.found
    # The tasks are said, and the page they would open is not.
    assert [part["kind"] for part in answer["parts"]] == ["task"] and "page" not in answer["parts"][0]
    assert task["id"] not in session.found


@pytest.mark.parametrize(("events", "day"), [(1, "03"), (2, "04")], ids=["saved", "then approved"])
async def test_a_plan_says_when_it_was_last_saved_or_approved(session, events, day):
    told = (
        ("plan_saved", "", "03T10:00", {"goal_id": "g-1", "version": 1, "source": "planned", "drafts": 2}),
        ("plan_approved", "", "04T10:00", {"goal_id": "g-1", "version": 1, "issues": []}),
    )
    session.events, session.zone = Events(*told[:events]), "America/Chicago"
    answer = await talk_tools.plan(session, {"name": "Speed up the build"})
    assert answer["when"] == display.day_time(f"2026-12-{day}T10:00:00+00:00", zone="America/Chicago")


async def test_goals_marks_a_system_health_goal(session):
    session.reads = talk_tools.Reads(
        lambda: [GOALS[0], GOALS[1] | {"audience": "sysadmin"}], session.reads.goal, session.reads.plan, _search
    )
    listed = (await talk_tools.goals(session, {}))["goals"]
    assert "system_health" not in listed[0] and listed[1]["system_health"] is True
