"""What Muxxy can find out in a conversation about goals, plans and tasks: each tool answers from the planner's
own reads, names nothing by an id, asks which when a name fits several, and offers what to say next."""

import pytest

from meta_harness import errors, said
from meta_harness.planner import talk_tools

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
    )
    monkeypatch.setattr(Tasks, "list", lambda self, status, goal_id, limit: [dict(t) for t in tasks])
    monkeypatch.setattr(Tasks, "get", lambda self, task_id: next(dict(t) for t in tasks if t["id"] == task_id))


DATED = [
    {"id": "g-a", "title": "Old and begun", "status": "active", "created_at": "2025-01-01", "started_at": "2025-03-01"},
    {"id": "g-b", "title": "Newly begun", "status": "active", "created_at": "2025-02-01", "started_at": "2025-04-01"},
    {"id": "g-c", "title": "Just made", "status": "planning", "created_at": "2025-05-01", "started_at": None},
    {"id": "g-d", "title": "Done one", "status": "canceled", "created_at": "2025-06-01", "started_at": "2025-06-02"},
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("most recent started", "Newly begun"),
        ("most recent created", "Just made"),
        ("most recent", "Newly begun"),
        ("Most Recent", "Newly begun"),
    ],
)
async def test_most_recent_finds_the_persons_open_goal_by_when_it_started_or_was_made(
    session, monkeypatch, name, title
):
    _dated(session, monkeypatch, DATED)
    assert (await talk_tools.goal(session, {"name": name}))["title"] == title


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


async def test_most_recent_task_reads_the_persons_open_tasks(session, monkeypatch):
    tasks = [
        {"id": "t-a", "title": "Early", "status": "running", "created_at": "2025-01-01", "work_began_at": "2025-02-01"},
        {"id": "t-b", "title": "Late", "status": "running", "created_at": "2025-03-01", "work_began_at": "2025-02-05"},
        {"id": "t-e", "title": "First run", "status": "running", "created_at": "2025-02-20", "work_began_at": None, "updated_at": "2025-02-21"},
        {"id": "t-c", "title": "Queued", "status": "queued", "created_at": "2025-04-01", "work_began_at": None},
        {"id": "t-d", "title": "Over", "status": "canceled", "created_at": "2025-05-01", "work_began_at": "2025-05-02"},
    ]  # fmt: skip
    _dated(session, monkeypatch, [], tasks)
    assert (await talk_tools.task(session, {"name": "most recent started"}))["title"] == "First run"
    assert (await talk_tools.task(session, {"name": "most recent created"}))["title"] == "Queued"


async def test_goals_marks_a_system_health_goal(session):
    session.reads = talk_tools.Reads(
        lambda: [GOALS[0], GOALS[1] | {"audience": "sysadmin"}], session.reads.goal, session.reads.plan, _search
    )
    listed = (await talk_tools.goals(session, {}))["goals"]
    assert "system_health" not in listed[0] and listed[1]["system_health"] is True
