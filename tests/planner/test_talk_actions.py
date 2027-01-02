# Created by Muxxy in run t-72d47537e0f4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a spoken call does to a route: `ask` calls a found question route as the person and makes the answer fit to
say, and the checks `do` shares with it refuse as they always did."""

import asyncio
import json
from dataclasses import replace

import pytest

from meta_harness import ai, remote
from meta_harness import work as works
from meta_harness.config import ai_models, catalog
from meta_harness.health import decisions, selection
from meta_harness.planner import talk_actions, talk_catalog, talk_tools

from .test_health_routes_spoken import _entries

GOALS = {
    "id": "GET /v1/goals",
    "method": "GET",
    "path": "/v1/goals",
    "says": "Lists the goals.",
    "phrases": ["list goals"],
    "takes": {"status": {"kind": "choice"}},
    "changes": False,
}
BUDGET = {
    "id": "GET /v1/goals/{goal_id}/budget",
    "method": "GET",
    "path": "/v1/goals/{goal_id}/budget",
    "says": "Says the budget of a goal.",
    "phrases": ["goal budget"],
    "takes": {"goal_id": {"kind": "goal"}},
    "changes": False,
}
SYSADMIN = {**GOALS, "id": "GET /v1/health", "path": "/v1/health", "says": "Health.", "admin": True}
PAUSE = {**GOALS, "id": "POST /v1/goals/{goal_id}/pause", "method": "POST", "changes": True}
CHECK = {**PAUSE, "id": "POST /v1/check", "question": True, "path": "/v1/check", "takes": {}}
ANA = works.Work.as_user("ana@example.test", role="user")


class Service:
    """A service's client: it keeps each call and answers with what it was given."""

    def __init__(self, answer: object = None, fails: Exception | None = None) -> None:
        self.answer, self.fails, self.calls = answer, fails, []

    def call(self, work, method, path, query=None, body=None):
        self.calls.append((work, method, path, query))
        if self.fails:
            raise self.fails
        return self.answer


def _session(service: Service, *entries: dict, found: bool = True) -> talk_tools.Session:
    catalog = talk_catalog.Catalog({"planner": lambda: {"hash": "h", "entries": list(entries)}})
    catalog.refresh()
    session = talk_tools.Session(None, catalog=catalog, services={"planner": service})
    if found:
        session.found = {one["id"] for one in entries}
    return session


def _ask(session: talk_tools.Session, **given: object) -> tuple[dict, bool, talk_tools.Took]:
    took = talk_tools.Took()
    result, failed = asyncio.run(talk_actions.ask(session, ANA, given, took))
    return result, failed, took


def test_a_found_question_is_called_as_the_person_and_goals_come_back_short():
    rows = [
        {"id": f"g-{n}", "title": f"Goal {n}", "status": "active", "branch": "feat/x", "statement": "s",
         "standing": {"state": "moving", "reason": "it runs"}}
        for n in range(10)
    ]  # fmt: skip
    service = Service({"goals": rows, "total": 10, "offset": 0, "limit": 50})
    result, failed, took = _ask(_session(service, GOALS), id="GET /v1/goals")
    assert not failed
    assert service.calls == [(ANA, "GET", "/v1/goals", None)]
    assert result["goals"][0] == {"title": "Goal 0", "status": "active", "standing": "moving", "why": "it runs"}
    assert len(result["goals"]) == 8
    assert result["goals_more"] == 2
    assert took.label == "Lists the goals."


def test_the_goal_fills_the_path_and_other_inputs_go_in_the_query(monkeypatch: pytest.MonkeyPatch):
    async def meant(session, given, kind):
        return {"id": "g-7", "title": "Export"}, None

    monkeypatch.setattr(talk_tools, "meant", meant)
    both = {**BUDGET, "takes": {**BUDGET["takes"], "status": {"kind": "words"}}}
    service = Service({"max_usd": "5"})
    result, failed, took = _ask(_session(service, both), id=BUDGET["id"], goal="Export", status="open")
    assert not failed
    assert service.calls == [(ANA, "GET", "/v1/goals/g-7/budget", {"status": "open"})]
    assert took.found == talk_tools.Found("goal", "g-7", "Export")


def test_an_answer_holds_no_ids_or_links_and_long_text_is_cut_and_marked():
    answer = {
        "id": "t-1", "goal_id": "g-1", "pr_url": "https://x.test/1", "head_branch": "feat/a", "commit_sha": "abc",
        "work_dir": "/tmp/x", "title": "Fine", "note": "word. " * 200,
        "tasks": [{"id": "t-2", "title": str(n)} for n in range(12)],
    }  # fmt: skip
    result, _, _ = _ask(_session(Service(answer), GOALS), id="GET /v1/goals")
    assert set(result) == {"title", "note", "tasks", "tasks_more", "cut"}
    assert result["tasks"][0] == {"title": "0"} and len(result["tasks"]) == 8
    assert result["tasks_more"] == 4
    assert len(result["note"]) <= talk_actions.STRING_MOST
    assert result["cut"] is True


def test_a_whole_answer_over_the_limit_is_cut_and_marked():
    wide = {f"k{n}": "x" * 250 for n in range(60)}
    result, _, _ = _ask(_session(Service(wide), GOALS), id="GET /v1/goals")
    assert result["cut"] is True
    assert len(result["answer"]) == talk_actions.ANSWER_MOST


def test_a_short_answer_is_not_marked_cut():
    assert _ask(_session(Service({"a": 1}), GOALS), id="GET /v1/goals")[0] == {"a": 1}


def test_the_model_of_every_job_and_each_one_to_replace_are_told_whole(model_catalog: catalog.Catalog):
    """The AI models page's state is over the limit, and the cut would leave out half the jobs and every offer."""
    old, voice = "claude:claude-haiku-4-5", "openai-realtime:gpt-realtime-2.1"
    for name in (old, voice):
        model_catalog.models[name] = replace(model_catalog.models[name], status="deprecated", sunset_date="2999-01-01")
    state = ai_models.state(ai_models.seed(), {}, model_catalog, {})
    assert len(state["places"]) > talk_tools.MOST and len(json.dumps(state)) > talk_actions.ANSWER_MOST
    entry = {**GOALS, "id": "GET /v1/config/ai-models", "path": "/v1/config/ai-models", "takes": {}}

    result, failed, _ = _ask(_session(Service({"version": 3, "state": state}), entry), id=entry["id"])

    assert not failed and "cut" not in result
    assert list(result["models"]) == [place["name"] for place in state["places"]]
    assert result["models"]["Plan a goal"] == ["claude-opus-5-5", "gpt-6-sol"]
    going = [row for row in result["offers"] if row["standing"]]
    assert going == [
        {"model": "claude-haiku-4-5", "to": "claude-haiku-5-5", "standing": "deprecated", "sunset_date": "2999-01-01"},
        {"model": "gpt-realtime-2.1", "to": None, "standing": "deprecated", "sunset_date": "2999-01-01"},
    ]


def test_an_id_find_did_not_return_is_refused_and_nothing_is_called():
    service = Service([])
    result, failed, took = _ask(_session(service, GOALS, found=False), id="GET /v1/goals")
    assert failed and result == {"error": talk_actions.NOT_FOUND}
    assert took.refused == talk_actions.WHY_NOT_FOUND
    assert service.calls == []


@pytest.mark.parametrize("entry", [PAUSE, CHECK])
def test_a_change_is_not_a_question(entry: dict):
    service = Service({})
    result, failed, _ = _ask(_session(service, entry), id=entry["id"])
    assert (failed, service.calls) == (entry is PAUSE, [] if entry is PAUSE else service.calls)
    if entry is PAUSE:
        assert result == {"error": talk_actions.NOT_A_QUESTION}
    else:
        assert service.calls  # a POST marked as a question is one


def test_an_input_the_entry_does_not_take_is_refused_before_any_call():
    service = Service([])
    result, failed, took = _ask(_session(service, GOALS), id="GET /v1/goals", colour="red")
    assert failed and "colour" in result["error"]
    assert took.refused == talk_actions.WHY_INPUT
    assert service.calls == []


def test_a_sysadmins_route_called_by_someone_else_answers_with_its_reason():
    body = json.dumps({"detail": "Only a sysadmin can read this. Ask one."})
    refusal = remote.Refused("planner", "GET /v1/health", 403, "Only a sysadmin can read this. Ask one.", body)
    service = Service(fails=refusal)
    result, failed, took = _ask(_session(service, SYSADMIN), id="GET /v1/health")
    assert failed and result == {"error": "Only a sysadmin can read this. Ask one."}
    assert took.refused == result["error"]
    assert len(service.calls) == 1


def test_a_question_with_no_answer_says_it_could_not_be_read():
    service = Service(fails=remote.Unreachable("planner", "GET /v1/goals"))
    result, failed, took = _ask(_session(service, GOALS), id="GET /v1/goals")
    assert failed and result == {"error": "That could not be read."}
    assert took.failed == talk_actions.NOT_READ


def test_each_entry_remembers_its_service_and_a_page_is_no_question():
    catalog = talk_catalog.Catalog({"tasks": lambda: {"hash": "h", "entries": [GOALS]}})
    catalog.refresh()
    catalog.set_pages("c", [{"id": "page:x", "kind": "page"}])
    assert [one["service"] for one in catalog.entries("c")] == ["tasks", "page"]
    session = talk_tools.Session(None, catalog=catalog, services={"page": Service()}, found={"page:x"})
    session.conversation = "c"
    result, failed, _ = _ask(session, id="page:x")
    assert failed and result == {"error": talk_actions.NOT_A_QUESTION}


@pytest.mark.parametrize(
    ("value", "kept"),
    [(5, 5.0), (0.005, 0.01), (0, None), (-1, None), (True, None), ("5", None), (float("inf"), None)],
)
def test_an_amount_is_above_zero(value: object, kept: float | None):
    assert talk_actions.amount(value) == kept


@pytest.mark.parametrize(("value", "kept"), [(" hi ", "hi"), ("   ", None), (3, None), ("x" * 3000, "x" * 2000)])
def test_words_are_not_empty_and_at_most_2000_characters(value: object, kept: str | None):
    assert talk_actions.words(value) == kept


# `do`: a found change, made as the person, asked first unless it runs at once.
CANCEL = {
    "id": "POST /v1/goals/{goal_id}/cancel",
    "method": "POST",
    "path": "/v1/goals/{goal_id}/cancel",
    "says": "Cancels the goal.",
    "phrases": ["cancel {goal}"],
    "takes": {"goal_id": {"kind": "goal"}, "close_issues": {"kind": "switch"}},
    "changes": True,
}
STOP = {**PAUSE, "at_once": True, "path": "/v1/goals/{goal_id}/pause", "takes": {"goal_id": {"kind": "goal"}}}
DRAFT = {
    "id": "POST /v1/goals",
    "method": "POST",
    "path": "/v1/goals",
    "says": "Creates a goal.",
    "phrases": ["create a goal"],
    "takes": {"statement": {"kind": "words"}},
    "changes": True,
}
RAISE = {
    **DRAFT,
    "id": "POST /v1/budget",
    "path": "/v1/budget",
    "says": "Sets the budget.",
    "takes": {"max_usd": {"kind": "amount"}},
    "at_once": True,
}
EXPORT = {"id": "g-7", "title": "Export"}


class Writes(Service):
    """A service that keeps the body of each call too."""

    def call(self, work, method, path, query=None, body=None):
        self.bodies = [*getattr(self, "bodies", []), body]
        return super().call(work, method, path, query, body)


class Screen:
    """The console's side: each frame the planner sent it."""

    def __init__(self) -> None:
        self.frames: list[tuple[str, dict]] = []
        self.console = talk_actions.Console(self.send)

    async def send(self, kind: str, **fields: object) -> None:
        self.frames.append((kind, fields))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.frames]


@pytest.fixture(autouse=True)
def standing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the goal or the task stands, and what needs the person, are read by the tools' own tests."""

    async def now(session, given):
        return {"title": "Export", "status": "active"}

    async def next_need(session):
        return {"count": 0, "need": None}

    monkeypatch.setattr(talk_tools, "goal", now)
    monkeypatch.setattr(talk_tools, "task", now)
    monkeypatch.setattr(talk_tools, "first_need", next_need)


@pytest.fixture
def goal_is_export(monkeypatch: pytest.MonkeyPatch) -> None:
    async def meant(session, given, kind):
        return {"id": "g-7", "title": "Export"}, None

    monkeypatch.setattr(talk_tools, "meant", meant)


def _do(session: talk_tools.Session, screen: Screen, **given: object) -> tuple[dict, bool, talk_tools.Took]:
    took = talk_tools.Took()
    result, failed = asyncio.run(talk_actions.do(session, screen.console, ANA, given, took))
    return result, failed, took


def test_a_change_that_does_not_run_at_once_is_stored_and_asked_then_made_on_a_clear_yes(goal_is_export):
    service, screen = Writes({"ok": True}), Screen()
    session = _session(service, CANCEL)
    screen.console.speaks("Cancel the most recent goal")
    result, failed, took = _do(session, screen, id=CANCEL["id"], goal="most recent")
    assert not failed and service.calls == []
    question = result["ask"]
    assert (question["does"], question["about"]) == ("Cancels the goal.", "Export")
    assert "body" not in json.dumps(result)
    assert screen.frames[0] == (
        "ask",
        {
            "id": question["id"],
            "command": CANCEL["id"],
            "says": "Cancels the goal.",
            "about": "Export",
            "given": {"goal": "Export"},
        },
    )
    # The second call sends the question's id and no inputs. The stored call runs on a clear yes.
    screen.console.speaks("Yes")
    done, failed, took = _do(session, screen, id=question["id"])
    assert not failed and done["ran"] == "Cancels the goal." and done["about"] == "Export"
    assert service.calls == [(ANA, "POST", "/v1/goals/g-7/cancel", None)] and service.bodies == [{}]
    assert [kind for kind, _ in screen.frames] == ["ask", "answered", "changed"]
    assert screen.frames[-1] == ("changed", {"goal": "g-7", "task": ""})
    assert took.found == talk_tools.Found("goal", "g-7", "Export")


def test_cancel_and_close_its_issues_sends_close_issues_true(goal_is_export):
    service, screen = Writes({}), Screen()
    session = _session(service, CANCEL)
    screen.console.speaks("Cancel it and close its issues")
    question = _do(session, screen, id=CANCEL["id"], goal="most recent", close_issues=True)[0]["ask"]
    screen.console.speaks("Yes")
    _do(session, screen, id=question["id"])
    assert service.bodies == [{"close_issues": True}]


def test_a_no_leaves_the_change_and_an_unclear_answer_asks_again(goal_is_export):
    service, screen = Writes({}), Screen()
    session = _session(service, CANCEL)
    screen.console.speaks("Cancel it")
    question = _do(session, screen, id=CANCEL["id"], goal="x")[0]["ask"]
    screen.console.speaks("Maybe?")
    again, failed, _ = _do(session, screen, id=question["id"])
    assert again["ask"]["id"] == question["id"] and again["tell"] == talk_actions.NOT_CLEAR and not failed
    screen.console.speaks("No")
    result, _, took = _do(session, screen, id=question["id"])
    assert result == {"tell": talk_actions.SAID_NO} and took.refused == talk_actions.WHY_NO
    assert service.calls == []


def test_a_second_call_that_repeats_changed_inputs_runs_nothing(goal_is_export):
    service, screen = Writes({}), Screen()
    session = _session(service, DRAFT)
    screen.console.speaks("Create a goal to speed up the build")
    question = _do(session, screen, id=DRAFT["id"], statement="Speed up the build")[0]["ask"]
    screen.console.speaks("Yes")
    result, failed, took = _do(session, screen, id=question["id"], statement="Something else entirely")
    assert failed and result == {"error": talk_actions.CHANGED}
    assert took.refused == talk_actions.WHY_CHANGED and service.calls == []
    # The question stands, and the same yes still runs the stored body.
    _do(session, screen, id=question["id"])
    assert service.bodies == [{"statement": "Speed up the build"}]


def test_a_second_entry_call_with_a_changed_description_asks_anew_and_runs_nothing():
    service, screen = Writes({}), Screen()
    session = _session(service, DRAFT)
    screen.console.speaks("Create a goal")
    first = _do(session, screen, id=DRAFT["id"], statement="One")[0]["ask"]
    screen.console.speaks("Yes")
    second = _do(session, screen, id=DRAFT["id"], statement="Two")[0]["ask"]
    assert second["id"] != first["id"] and service.calls == []


def test_the_body_stored_on_a_question_is_whole():
    service, screen = Writes({}), Screen()
    session = _session(service, DRAFT)
    long = "word " * 380
    screen.console.speaks("Create it")
    question = _do(session, screen, id=DRAFT["id"], statement=long)[0]["ask"]
    # What Muxxy is told to read back is cut, and the stored body is not.
    assert len(question["statement"]) <= talk_actions.SAYS_MOST
    screen.console.speaks("Yes")
    _do(session, screen, id=question["id"])
    assert service.bodies == [{"statement": long.strip()}]


def test_an_at_once_change_runs_at_once_and_a_second_is_refused_before_the_person_speaks(goal_is_export):
    service, screen = Writes({"ok": True}), Screen()
    session = _session(service, STOP)
    screen.console.speaks("Pause the export goal")
    result, failed, _ = _do(session, screen, id=STOP["id"], goal="Export")
    assert not failed and result["ran"] == "Lists the goals." and service.calls[0][2] == "/v1/goals/g-7/pause"
    assert screen.kinds() == ["changed"]
    again, failed, took = _do(session, screen, id=STOP["id"], goal="Export")
    assert failed and again == {"error": talk_actions.NOT_ASKED} and took.refused == talk_actions.WHY_NOT_ASKED
    assert len(service.calls) == 1


def test_a_person_whose_access_changed_since_the_talk_opened_changes_nothing(goal_is_export):
    service, screen = Writes({"ok": True}), Screen()

    async def allowed() -> bool:
        return False

    screen.console.allowed = allowed
    screen.console.speaks("Pause the export goal")
    result, failed, took = _do(_session(service, STOP), screen, id=STOP["id"], goal="Export")
    assert failed and result == {"error": talk_actions.WHY_NOT_ALLOWED}
    assert took.refused == talk_actions.WHY_NOT_ALLOWED
    assert service.calls == [] and screen.kinds() == []


@pytest.mark.parametrize(
    ("entry", "method", "loose"),
    [(STOP, "DELETE", False), (STOP, "POST", True)],
    ids=["a DELETE", "found by words"],
)
def test_a_delete_and_a_weak_match_ask_first_even_when_the_entry_runs_at_once(goal_is_export, entry, method, loose):
    service, screen = Writes({}), Screen()
    session = _session(service, {**entry, "method": method})
    if loose:
        session.by_words.add(entry["id"])
    screen.console.speaks("Pause it")
    result, _, _ = _do(session, screen, id=entry["id"], goal="Export")
    assert "ask" in result and service.calls == [] and screen.kinds() == ["ask"]


def test_an_at_once_change_given_an_amount_or_words_asks_first():
    service, screen = Writes({}), Screen()
    session = _session(service, RAISE)
    screen.console.speaks("Set the budget to ten dollars")
    result, _, took = _do(session, screen, id=RAISE["id"], max_usd=10)
    assert result["ask"]["max_usd"] == "10" and service.calls == [] and took.carried == ("amount",)


ENDS = {
    **RAISE,
    "takes": {
        "action": {
            "kind": "choice",
            "choices": [{"words": ["raise"], "value": "raise"}, {"words": ["end"], "value": "end"}],
        },
        "max_usd": {"kind": "amount"},
    },
    "asks_first": {"action": ["end"]},
}


@pytest.mark.parametrize(
    ("given", "asks"),
    [({"action": "end"}, True), ({"action": "raise"}, False), ({"action": "raise", "max_usd": 10}, True)],
    ids=["a listed value", "another value", "another value with an amount"],
)
def test_an_at_once_entry_asks_first_for_a_listed_value_only(given: dict, asks: bool):
    service, screen = Writes({}), Screen()
    session = _session(service, ENDS)
    screen.console.speaks("Budget")
    result, _, _ = _do(session, screen, id=ENDS["id"], **given)
    assert ("ask" in result) is asks and bool(service.calls) is not asks


@pytest.mark.parametrize("value", [0, -3, "lots"])
def test_an_amount_that_is_not_above_zero_is_refused_before_any_call(value: object):
    service, screen = Writes({}), Screen()
    session = _session(service, RAISE)
    screen.console.speaks("Set the budget")
    result, failed, took = _do(session, screen, id=RAISE["id"], max_usd=value)
    assert failed and took.refused == talk_actions.WHY_INPUT and service.calls == [] and screen.frames == []
    # What the person said is not spent on a call that was refused.
    assert screen.console.spoke


def test_an_id_find_did_not_return_and_a_question_entry_are_refused_by_do(goal_is_export):
    service, screen = Writes({}), Screen()
    screen.console.speaks("Go")
    result, failed, took = _do(_session(service, STOP, found=False), screen, id=STOP["id"])
    assert failed and result == {"error": talk_actions.NOT_FOUND} and took.refused == talk_actions.WHY_NOT_FOUND
    result, failed, took = _do(_session(service, GOALS), screen, id=GOALS["id"])
    assert failed and result == {"error": talk_actions.NOT_A_CHANGE} and took.refused == talk_actions.WHY_NOT_A_CHANGE
    assert service.calls == []


def test_a_choice_not_on_the_list_is_refused_and_a_word_of_one_is_sent_by_its_value():
    pick = {
        **DRAFT,
        "takes": {"autonomy": {"kind": "choice", "choices": [{"words": ["careful"], "value": "assertive"}]}},
    }
    service, screen = Writes({}), Screen()
    session = _session(service, {**pick, "at_once": True})
    screen.console.speaks("Go")
    result, failed, _ = _do(session, screen, id=pick["id"], autonomy="reckless")
    assert failed and service.calls == []
    _do(session, screen, id=pick["id"], autonomy="Careful")
    assert service.bodies == [{"autonomy": "assertive"}]


def test_a_route_that_refuses_gives_its_reason(goal_is_export):
    body = json.dumps({"detail": "That goal has ended. Start a new one."})
    refusal = remote.Refused("planner", "POST x", 409, "That goal has ended. Start a new one.", body)
    service, screen = Writes(fails=refusal), Screen()
    screen.console.speaks("Pause it")
    result, failed, took = _do(_session(service, STOP), screen, id=STOP["id"], goal="Export")
    assert failed and result == {"error": "That goal has ended. Start a new one."}
    assert took.refused == result["error"] and screen.frames == []


@pytest.mark.parametrize("fails", [remote.Unreachable("planner", "POST x"), TimeoutError()])
def test_a_change_with_no_answer_tells_muxxy_it_may_have_been_saved(goal_is_export, fails: Exception):
    service, screen = Writes(fails=fails), Screen()
    screen.console.speaks("Pause it")
    result, failed, took = _do(_session(service, STOP), screen, id=STOP["id"], goal="Export")
    assert failed and result == {"error": talk_actions.CHECK_FIRST} and "check it before" in result["error"]
    assert took.failed == talk_actions.WHY_NO_ANSWER
    # The page is told to read again, since the change may have been made.
    assert screen.frames == [("changed", {"goal": "g-7", "task": ""})]


def test_pause_the_export_goal_runs_at_once_through_the_pause_entry_found_by_meaning(
    goal_is_export, monkeypatch: pytest.MonkeyPatch
):
    async def embed(work, job, model, texts, **_):
        return [[float("pause" in text.lower()), float("goal" in text.lower())] for text in texts]

    monkeypatch.setattr(ai, "embed", embed)
    monkeypatch.setattr(talk_catalog, "model", lambda: "fake:m")
    monkeypatch.setattr(talk_catalog, "settings", lambda: talk_catalog.Settings(cutoff=0.5, most=2))
    pause = {**STOP, "phrases": ["pause {goal}"]}
    service, screen = Writes({}), Screen()
    session = _session(service, pause, found=False)
    with ANA.run():
        found = asyncio.run(talk_tools.find(session, {"what": "pause the export goal"}))
    assert found["matches"][0]["id"] == pause["id"] and pause["id"] not in session.by_words
    screen.console.speaks("Pause the export goal")
    result, failed, _ = _do(session, screen, id=pause["id"], goal="Export")
    assert not failed and result["ran"] and service.calls[0][2] == "/v1/goals/g-7/pause"


def test_an_entry_found_by_words_is_remembered_as_a_weak_match(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(talk_catalog, "model", lambda: "")
    session = _session(Writes(), {**STOP, "phrases": ["pause {goal}"]}, found=False)
    with ANA.run():
        asyncio.run(talk_tools.find(session, {"what": "pause goal"}))
    assert session.by_words == {STOP["id"]}


PLAN_PAGE = {
    "id": "page:plan",
    "kind": "page",
    "says": "Shows a goal's plan.",
    "phrases": ["show the plan"],
    "address": "/goals/:goal?tab=plan",
    "may_open": True,
}


class Opens(Screen):
    """A console that answers each `open` frame with `answer`, or says nothing when it is None."""

    def __init__(self, answer: dict | None) -> None:
        super().__init__()
        self.answer = answer

    async def send(self, kind: str, **fields: object) -> None:
        await super().send(kind, **fields)
        if kind == "open" and self.answer is not None:
            talk_actions.answered(self.console, {"type": "opened", "id": fields["id"], **self.answer})


def _open(session: talk_tools.Session, screen: Screen, **given: object) -> tuple[dict, bool, talk_tools.Took]:
    took = talk_tools.Took()
    result, failed = asyncio.run(talk_actions.open_page(session, screen.console, given, took))
    return result, failed, took


def test_open_sends_the_pages_address_with_the_goal_filled_in_and_says_it_opened(goal_is_export):
    screen = Opens({"ok": True})
    result, failed, took = _open(_session(Service(), PLAN_PAGE), screen, id=PLAN_PAGE["id"], goal="Export")
    assert not failed and result == {"opened": PLAN_PAGE["says"], "about": "Export"}
    [(kind, sent)] = screen.frames
    assert kind == "open" and sent["address"] == "/goals/g-7?tab=plan"


@pytest.mark.parametrize("answer", [{"ok": False}, None])
def test_open_tells_muxxy_when_the_console_did_not_open_the_page(
    goal_is_export, monkeypatch: pytest.MonkeyPatch, answer: dict | None
):
    monkeypatch.setattr(talk_actions, "OPENED_WITHIN", 0.01)
    result, failed, took = _open(_session(Service(), PLAN_PAGE), Opens(answer), id=PLAN_PAGE["id"], goal="Export")
    expected = talk_actions.NOT_OPENED if answer else talk_actions.NO_OPENED_WORD
    assert failed and result == {"error": expected} and (took.refused or took.failed)


def test_an_id_find_did_not_return_and_an_entry_that_is_no_page_are_refused_by_open(goal_is_export):
    screen = Opens({"ok": True})
    result, failed, took = _open(_session(Service(), PLAN_PAGE, found=False), screen, id=PLAN_PAGE["id"])
    assert failed and result == {"error": talk_actions.NOT_FOUND} and took.refused == talk_actions.WHY_NOT_FOUND
    result, failed, took = _open(_session(Service(), GOALS), screen, id=GOALS["id"])
    assert failed and result == {"error": talk_actions.NOT_A_PAGE} and took.refused == talk_actions.WHY_NOT_A_PAGE
    assert screen.frames == []


def _refused(status: int, **body: object) -> remote.Refused:
    """What the client raises for a route's failed answer, as the errors family words it (errors.body)."""
    return remote.Refused("planner", "POST /v1/goals", status, str(body["detail"]), json.dumps(body))


CREATE = {**DRAFT, "at_once": True, "takes": {}}
NEW_GOAL_PAGE = {
    **PLAN_PAGE,
    "id": "page:/goals/new",
    "says": "The form for creating a goal.",
    "address": talk_actions.NEW_GOAL_PAGE,
}
YOURS = _refused(422, detail="No repo fits. Pick your repos.", kind="yours", error="YoursToFix")
SETTING = _refused(409, detail="GitHub is not set up. Set it up.", kind="setting", error="SettingError")
TOO_LONG = _refused(422, detail=[{"loc": ["body", "title"], "msg": "Use 80 characters or fewer", "type": "x"}])
OUTSIDE = _refused(502, detail="GitHub did not answer. Try again.", kind="outside", error="OutsideError")


@pytest.mark.parametrize(
    ("fails", "why"),
    [
        (YOURS, "No repo fits. Pick your repos."),
        (SETTING, "GitHub is not set up. Set it up."),
        (TOO_LONG, "title: Use 80 characters or fewer"),
    ],
)
def test_a_goal_not_created_for_a_reason_the_person_can_fix_opens_new_goal(fails: remote.Refused, why: str):
    screen = Opens({"ok": True})
    screen.console.speaks("Create a goal")
    result, failed, took = _do(_session(Writes(fails=fails), CREATE, NEW_GOAL_PAGE), screen, id=CREATE["id"])
    assert failed and result == {"error": why, "tell": talk_actions.NEW_GOAL_OPEN} and took.refused == why
    [(kind, sent)] = screen.frames
    assert kind == "open" and sent["address"] == "/goals/new"


@pytest.mark.parametrize("answer", [{"ok": False}, None])
def test_a_goal_not_created_says_so_when_new_goal_did_not_open(monkeypatch: pytest.MonkeyPatch, answer: dict | None):
    monkeypatch.setattr(talk_actions, "OPENED_WITHIN", 0.01)
    screen = Opens(answer)
    screen.console.speaks("Create a goal")
    result, failed, took = _do(_session(Writes(fails=YOURS), CREATE, NEW_GOAL_PAGE), screen, id=CREATE["id"])
    assert failed and result["tell"] == talk_actions.NEW_GOAL_NOT_OPEN and took.refused == result["error"]


@pytest.mark.parametrize(
    ("fails", "entries"),
    [
        # Another system failed: the form could not create it either.
        (OUTSIDE, (CREATE, NEW_GOAL_PAGE)),
        # A console that lists no New goal page, as one from before it did.
        (YOURS, (CREATE, PLAN_PAGE)),
        # A change that creates no goal.
        (YOURS, ({**CREATE, "path": "/v1/budget"}, NEW_GOAL_PAGE)),
    ],
)
def test_new_goal_stays_shut_when_it_would_not_help(fails: remote.Refused, entries: tuple[dict, ...]):
    screen = Opens({"ok": True})
    screen.console.speaks("Go")
    result, failed, _ = _do(_session(Writes(fails=fails), *entries), screen, id=CREATE["id"])
    assert failed and list(result) == ["error"] and screen.frames == []


# Inputs: each is filled from what the person said and checked by its kind before any call.
class Reads(Writes):
    """A service that answers a read by its path, and notes each call's path and body."""

    def __init__(self, answers: dict[str, object]) -> None:
        super().__init__({})
        self.answers = answers

    def call(self, work, method, path, query=None, body=None):
        if method == "GET" and path in self.answers:
            return self.answers[path]
        return super().call(work, method, path, query, body)


REPOS = {"repos": [{"name": "acme/web"}, {"name": "acme/api"}, {"name": "other/api"}]}
SPECS = {"files": [{"path": "docs/specs/voice-everywhere.md"}, {"path": "docs/specs/voice-find.md"}]}
HEALTH = {
    "problems": [
        {"signature": "sig-77", "summary": "A task is stuck in review.", "message": "task stuck"},
        {"signature": "sig-78", "summary": "The queue is slow.", "message": "slow queue"},
    ],
    "quiet": [],
}
PULLS = {
    "id": "GET /v1/repos/{owner}/{name}/pulls",
    "method": "GET",
    "path": "/v1/repos/{owner}/{name}/pulls",
    "says": "Lists pull requests.",
    "phrases": ["list pulls"],
    "takes": {"repo": {"kind": "repo"}},
    "changes": False,
}
FILE_IT = {
    **DRAFT,
    "id": "POST /v1/sysadmin/health/{signature}/file",
    "path": "/v1/sysadmin/health/{signature}/file",
    "takes": {"signature": {"kind": "words"}},
    "at_once": True,
}
NEW_GOAL = {
    **DRAFT,
    "at_once": True,
    "takes": {
        "repos": {"kind": "repos"},
        "spec.path": {"kind": "spec"},
        "refs": {"kind": "issues"},
        "spec.ref": {"kind": "issues"},
        "tracker": {"kind": "choice", "choices": [{"words": ["jira"], "value": "jira"}]},
        "watch": {"kind": "switch"},
        "count": {"kind": "number"},
        "autonomy": {
            "kind": "choice",
            "choices": [{"words": ["chill", "ask"], "value": "ask"}, {"words": ["yolo"], "value": "yolo"}],
        },
    },
}
READS = {
    "/v1/repos": REPOS,
    "/v1/repos/acme/web/spec-files": SPECS,
    "/v1/sysadmin/health": HEALTH,
}


def _go(entry: dict, service: Service, **given: object) -> tuple[dict, bool]:
    screen = Screen()
    screen.console.speaks("Go")
    result, failed, _ = _do(_session(service, entry), screen, id=entry["id"], **given)
    return result, failed


def test_owner_and_name_are_filled_from_one_repo_said_by_the_part_after_the_owner():
    service = Reads(READS)
    result, failed, _ = _ask(_session(service, PULLS), id=PULLS["id"], repo="web")
    assert not failed
    assert service.calls[-1] == (ANA, "GET", "/v1/repos/acme/web/pulls", None)


def test_a_repo_name_that_fits_several_is_asked_about_and_nothing_is_called():
    service = Reads(READS)
    result, failed, _ = _ask(_session(service, PULLS), id=PULLS["id"], repo="api")
    assert not failed and result["found"] == 2 and result["which"] == ["acme/api", "other/api"]
    assert [call[2] for call in service.calls] == ["/v1/repos"] or service.calls == []
    assert not any(call[1] == "GET" and call[2].endswith("/pulls") for call in service.calls)


def test_a_repo_that_is_not_the_persons_is_not_found():
    result, failed, _ = _ask(_session(Reads(READS), PULLS), id=PULLS["id"], repo="nowhere")
    assert not failed and result["found"] == 0


def test_a_problems_signature_comes_from_the_health_list_not_the_title_said():
    service = Reads(READS)
    result, failed = _go(FILE_IT, service, signature="the stuck task problem")
    assert not failed
    assert service.calls[-1][2] == "/v1/sysadmin/health/sig-77/file"
    assert "stuck" not in service.calls[-1][2]
    assert service.bodies == [{}]


def test_a_problem_that_matches_none_is_refused_before_any_change():
    service = Reads(READS)
    result, failed = _go(FILE_IT, service, signature="unknown thing")
    assert not failed and result["found"] == 0
    assert not any(call[1] == "POST" for call in service.calls)


def test_a_title_that_fits_two_problems_is_refused_with_both_titles_and_nothing_is_posted():
    both = {
        "problems": [
            {"signature": "sig-1", "summary": "The queue is slow at night.", "message": "slow night"},
            {"signature": "sig-2", "summary": "The queue is full at noon.", "message": "full noon"},
        ],
        "quiet": [],
    }
    service = Reads({**READS, "/v1/sysadmin/health": both})
    result, failed = _go(FILE_IT, service, signature="the queue problem")
    assert not failed and result["found"] == 2
    assert result["which"] == ["The queue is slow at night.", "The queue is full at noon."]
    assert not any(call[1] == "POST" for call in service.calls)


HEALTH_PATH = "/v1/sysadmin/health"
MEMBER = {
    "generation": decisions.GENERATION,
    "key": "planner:queue",
    "episode": "71e8a57c-f3bf-452a-93bb-46d666a11d02",
    "revision": 2,
}
OTHER = {**MEMBER, "key": "tasks:queue", "episode": "eaf91357-fcaf-47e7-b93b-e586cd4764cd", "revision": 4}
QUEUE = {**HEALTH["problems"][1], "freshness": "active", "selection": [MEMBER], "buttons": ["file_issue"]}


@pytest.mark.parametrize(
    ("method", "action", "button", "given", "expected"),
    [
        ("POST", "file", "file_issue", {}, {}),
        ("POST", "send", "send", {}, {}),
        (
            "POST",
            "dismiss",
            "dismiss",
            {"held_for": "a day", "reason": "Checking"},
            {"held_for": "day", "reason": "Checking"},
        ),
        ("POST", "undismiss", "undismiss", {}, {}),
        ("PUT", "kind", "kind", {"kind": "setup"}, {"kind": "setup"}),
    ],
)
def test_spoken_health_changes_confirm_the_card_and_send_only_its_original_selection(
    method: str, action: str, button: str, given: dict, expected: dict
) -> None:
    entry = _entries()[method, f"{HEALTH_PATH}/{{signature}}/{action}"]
    card = {**QUEUE, "buttons": [button], "selection": [MEMBER.copy()]}
    service, screen = Reads({HEALTH_PATH: {"problems": [card]}}), Screen()
    session = _session(service, entry)
    screen.console.speaks("Change the queue problem")
    result, failed, _ = _do(session, screen, id=entry["id"], signature="queue", **given)
    assert not failed and not service.calls
    question = result["ask"]
    assert question["problem"] == QUEUE["summary"]
    assert screen.frames[0][1]["given"] == {"problem": QUEUE["summary"], **expected}
    assert "selection" not in question and "selection" not in entry["takes"]
    card["selection"][0]["revision"] += 1
    screen.console.speaks("Yes")
    done, failed, _ = _do(session, screen, id=question["id"])
    assert not failed and done["ran"] == entry["says"]
    assert service.calls == [(ANA, method, f"{HEALTH_PATH}/sig-78/{action}", None)]
    assert service.bodies == [{**expected, "selection": [MEMBER]}]


def test_a_group_confirmation_keeps_every_member_in_order_even_when_the_group_changes() -> None:
    entry = _entries()["POST", f"{HEALTH_PATH}/{{signature}}/undismiss"]
    card = {**QUEUE, "buttons": ["undismiss"], "cause": {"title": "Missing access"}, "selection": [MEMBER, OTHER]}
    service, screen = Reads({HEALTH_PATH: {"quiet": [card]}}), Screen()
    session = _session(service, entry)
    screen.console.speaks("Undo the dismissal for missing access")
    question = _do(session, screen, id=entry["id"], signature="missing access")[0]["ask"]
    assert question["problem"] == "Missing access"
    card["selection"].pop()
    service.fails = _refused(409, detail=selection.CHANGED)
    screen.console.speaks("Yes")
    result, failed, _ = _do(session, screen, id=question["id"])
    assert failed and result == {"error": selection.CHANGED}
    assert service.bodies == [{"selection": [MEMBER, OTHER]}]
    assert screen.kinds() == ["ask", "answered"]


def test_a_slowdown_offers_each_route_by_name_and_never_picks_the_first_for_the_group() -> None:
    second = {**QUEUE, "summary": "The other queue is slow.", "signature": "sig-79", "selection": [OTHER]}
    group = {**QUEUE, "buttons": [], "selection": [], "routes": [QUEUE, second]}
    service, screen = Reads({HEALTH_PATH: {"problems": [group]}}), Screen()
    session = _session(service, FILE_IT)
    screen.console.speaks("File the queue problem")
    result, failed, _ = _do(session, screen, id=FILE_IT["id"], signature="queue")
    assert not failed and result["which"] == [QUEUE["summary"], second["summary"]]
    assert not service.calls and not screen.frames
    screen.console.speaks("The other queue")
    question = _do(session, screen, id=FILE_IT["id"], signature="other queue")[0]["ask"]
    screen.console.speaks("Yes")
    _do(session, screen, id=question["id"])
    assert service.calls == [(ANA, "POST", f"{HEALTH_PATH}/sig-79/file", None)]
    assert service.bodies == [{"selection": [OTHER]}]


@pytest.mark.parametrize("supplied", [[OTHER], None])
def test_the_model_cannot_supply_a_selection_before_or_after_confirmation(supplied: object) -> None:
    service, screen = Reads({HEALTH_PATH: {"problems": [QUEUE]}}), Screen()
    session = _session(service, FILE_IT)
    screen.console.speaks("File the queue problem")
    _, failed, took = _do(session, screen, id=FILE_IT["id"], signature="queue", selection=supplied)
    assert failed and took.refused == talk_actions.WHY_INPUT and not screen.frames
    question = _do(session, screen, id=FILE_IT["id"], signature="queue")[0]["ask"]
    screen.console.speaks("Yes")
    _, failed, took = _do(session, screen, id=question["id"], selection=supplied)
    assert failed and took.refused == talk_actions.WHY_CHANGED and not service.calls


@pytest.mark.parametrize("change", [{"selection": []}, {"selection": [{"key": "partial"}]}, {"buttons": ["open_logs"]}])
def test_an_incomplete_or_unavailable_health_action_cannot_run_as_a_legacy_call(change: dict) -> None:
    service = Reads({HEALTH_PATH: {"problems": [{**QUEUE, **change}]}})
    result, failed = _go(FILE_IT, service, signature="queue")
    assert failed and result == {"error": selection.CHANGED} and not service.calls


def test_a_spoken_health_list_keeps_the_selection_out_of_the_models_answer() -> None:
    entry = _entries()["GET", HEALTH_PATH]
    result, failed, _ = _ask(_session(Service({"problems": [QUEUE]}), entry), id=entry["id"])
    assert not failed and "selection" not in result["problems"][0]


def test_a_spec_said_by_its_words_finds_its_file_and_a_name_fitting_two_asks_which():
    service = Reads(READS)
    _go(NEW_GOAL, service, repos=["web"], **{"spec.path": "voice everywhere"})
    assert service.bodies[-1] == {
        "repos": ["acme/web"],
        "spec": {"path": "docs/specs/voice-everywhere.md", "source": "file", "repo": "acme/web"},
    }
    service = Reads(READS)
    result, failed = _go(NEW_GOAL, service, repos=["web"], **{"spec.path": "voice"})
    assert not failed and result["found"] == 2
    assert not any(call[1] == "POST" for call in service.calls)


def test_a_spec_needs_one_named_repo():
    result, failed = _go(NEW_GOAL, Reads(READS), **{"spec.path": "voice everywhere"})
    assert failed and "repo" in result["error"]


def test_an_issue_key_is_given_the_prefix_of_the_goals_tracker_or_the_one_the_call_names(goal_is_export):
    service = Reads({**READS, "/v1/goals/g-7": {"tracker": "jira"}})
    takes = {"goal_id": {"kind": "goal"}, "refs": {"kind": "issues"}}
    add = {**CANCEL, "takes": takes, "at_once": True}
    screen = Screen()
    screen.console.speaks("Add it")
    _do(_session(service, add), screen, id=add["id"], goal="Export", refs=["VL-1523"])
    assert service.bodies[-1] == {"refs": ["jira:VL-1523"]}
    service = Reads(READS)
    _go(NEW_GOAL, service, tracker="Jira", refs="vl-9")
    assert service.bodies[-1] == {"tracker": "jira", "refs": ["jira:VL-9"]}


def test_a_number_with_its_repo_is_a_ref_and_a_single_ref_stays_one():
    service = Reads(READS)
    _go(NEW_GOAL, service, repos=["web"], refs=["#12", "acme/api#3"], **{"spec.ref": "VL-1400"})
    body = service.bodies[-1]
    assert body["refs"] == ["github:acme/web#12", "github:acme/api#3"] and body["spec"] == {
        "ref": "github:VL-1400",
        "source": "issue",
    }


def test_a_number_with_no_repo_and_a_word_that_is_no_key_are_refused():
    for refs in (["12"], ["soon"]):
        service = Reads(READS)
        result, failed = _go(NEW_GOAL, service, refs=refs)
        assert failed and not any(call[1] == "POST" for call in service.calls)


def test_yolo_becomes_its_value_and_a_choice_not_on_the_list_is_refused_before_any_call():
    service = Reads(READS)
    _go(NEW_GOAL, service, autonomy="YOLO")
    assert service.bodies[-1] == {"autonomy": "yolo"}
    service = Reads(READS)
    result, failed = _go(NEW_GOAL, service, autonomy="reckless")
    assert failed and service.calls == []


@pytest.mark.parametrize(
    ("name", "value", "kept"),
    [("count", "12", 12), ("count", 2.5, 2.5), ("count", True, None), ("count", "many", None)]
    + [("watch", "Yes", True), ("watch", "off", False), ("watch", "maybe", None), ("watch", 1, None)],
)
def test_a_number_and_a_switch_are_checked_by_their_kind(name: str, value: object, kept: object):
    service = Reads(READS)
    result, failed = _go(NEW_GOAL, service, **{name: value})
    if kept is None:
        assert failed and service.calls == []
    else:
        assert service.bodies[-1] == {name: kept}


def test_round_and_finding_are_whole_numbers_from_the_number_said():
    dismiss = {
        **DRAFT,
        "id": "POST /v1/tasks/{task_id}/reviews/{round_no}/findings/{finding}/dismiss",
        "path": "/v1/reviews/{round_no}/findings/{finding}/dismiss",
        "takes": {"round_no": {"kind": "number"}, "finding": {"kind": "number"}},
        "at_once": True,
    }
    service = Reads(READS)
    _go(dismiss, service, round_no="2", finding=3)
    assert service.calls[-1][2] == "/v1/reviews/2/findings/3/dismiss"
    result, failed = _go(dismiss, Reads(READS), round_no=1.5, finding=3)
    assert failed


def test_a_person_is_found_by_email_or_first_name_in_the_users_list():
    users = {"users": [{"email": "bo@acme.test", "first_name": "Bo"}, {"email": "cy@acme.test", "first_name": "Cy"}]}
    invite = {**DRAFT, "id": "POST /v1/admin/users/{email}/x", "path": "/v1/admin/users/{email}/x"}
    invite = {**invite, "takes": {"email": {"kind": "words"}}, "at_once": True}
    for said in ("Cy", "cy@acme.test"):
        service = Reads({"/v1/admin/users": users})
        _go(invite, service, email=said)
        assert service.calls[-1][2] == "/v1/admin/users/cy%40acme.test/x"


def test_a_statement_the_draft_route_wrote_is_stored_whole_up_to_4000_characters():
    service, screen = Writes({}), Screen()
    session = _session(service, DRAFT)
    drafted = "word " * 799 + "end."
    talk_actions.note_draft(session, drafted)
    screen.console.speaks("Create it")
    question = _do(session, screen, id=DRAFT["id"], statement=drafted)[0]["ask"]
    screen.console.speaks("Yes")
    _do(session, screen, id=question["id"])
    assert len(drafted) > talk_actions.WORDS_MOST and service.bodies == [{"statement": drafted}]
    # What the person says is still cut at 2000.
    assert len(talk_actions.words(drafted + drafted, talk_actions.DRAFT_MOST) or "") == talk_actions.DRAFT_MOST


def test_a_statement_the_draft_route_wrote_reaches_the_goal_whole_through_ask_then_do():
    drafted = "word " * 799 + "end."
    draft_from_spec = {
        **DRAFT,
        "id": "POST /v1/goals/draft-from-spec",
        "path": talk_actions.DRAFT_PATH,
        "says": "Drafts a goal.",
        "takes": {},
        "changes": False,
        "question": True,
    }
    service, screen = Writes({"title": "T", "statement": drafted}), Screen()
    session = _session(service, draft_from_spec, DRAFT)
    result, failed, _ = _ask(session, id=draft_from_spec["id"])
    assert not failed and result["statement"] == drafted.strip()
    screen.console.speaks("Create it")
    question = _do(session, screen, id=DRAFT["id"], statement=result["statement"])[0]["ask"]
    screen.console.speaks("Yes")
    _do(session, screen, id=question["id"])
    assert service.bodies[-1] == {"statement": drafted.strip()}


async def _make(session: talk_tools.Session, screen: Screen, **given: object) -> dict:
    return (await talk_actions.do(session, screen.console, ANA, given, talk_tools.Took()))[0]


def _says(screen: Screen, words: str) -> None:
    """The person says something, and its words come in a moment later."""
    screen.console.speaks()
    screen.console.hears(words)


async def test_a_question_the_person_passed_by_or_that_another_change_replaced_leaves_the_screen(goal_is_export):
    screen, cancel = Screen(), {"id": CANCEL["id"], "goal": "Export"}
    session = _session(Writes({}), CANCEL)
    screen.console.speaks("Cancel it")
    first = (await _make(session, screen, **cancel))["ask"]["id"]
    # Muxxy's own turn ends with the question asked: it stands until the person has spoken.
    await talk_actions.passed_by(screen.console)
    assert screen.kinds() == ["ask"]
    # The person says no, and the model's turn ends with nothing done.
    screen.console.spoke = True
    await talk_actions.passed_by(screen.console)
    assert screen.frames[-1] == ("answered", {"id": first}) and screen.console.asked is None
    # A question that another change follows is over too.
    screen.console.speaks("Cancel it")
    second = (await _make(session, screen, **cancel))["ask"]["id"]
    screen.console.speaks("Cancel it again")
    third = (await _make(session, screen, **cancel))["ask"]["id"]
    assert [(kind, fields["id"]) for kind, fields in screen.frames[-3:]] == [
        ("ask", second),
        ("answered", second),
        ("ask", third),
    ]


async def test_a_question_is_made_on_nothing_but_a_clear_yes_whatever_the_model_calls(goal_is_export, monkeypatch):
    service, screen = Writes({}), Screen()
    session = _session(service, CANCEL)
    _says(screen, "Cancel it.")
    question = (await _make(session, screen, id=CANCEL["id"], goal="Export"))["ask"]["id"]
    # A noise, words that answer nothing and a yes that holds back: it is asked again, and the question stands.
    for words in ("", "What does it change?", "Yes, but wait for the checks."):
        _says(screen, words)
        result = await _make(session, screen, id=question)
        assert result["tell"] == talk_actions.NOT_CLEAR and result["ask"]["id"] == question
        assert talk_tools.said_next(session, "do", result, False) == ["Yes", "No"]
    # Words that never come are no yes either.
    monkeypatch.setattr(talk_actions, "WORDS_WITHIN", 0.01)
    screen.console.speaks()
    assert (await _make(session, screen, id=question))["tell"] == talk_actions.NOT_CLEAR
    assert screen.kinds() == ["ask"] and service.calls == []
    # A no ends the question, and the same call after it is asked afresh.
    _says(screen, "No")
    assert await _make(session, screen, id=question) == {"tell": talk_actions.SAID_NO}
    assert screen.kinds() == ["ask", "answered"] and screen.console.asked is None
    _says(screen, "Yes")
    assert "ask" in await _make(session, screen, id=CANCEL["id"], goal="Export") and service.calls == []


async def test_a_yes_whose_words_come_after_the_call_still_makes_the_change(goal_is_export):
    screen = Screen()
    session = _session(Writes({}), CANCEL)
    screen.console.speaks()
    question = (await _make(session, screen, id=CANCEL["id"], goal="Export"))["ask"]["id"]
    # The words of what they said first come late, and are no answer to the question.
    screen.console.hears("Yes, cancel it.")
    screen.console.speaks()
    call = asyncio.ensure_future(_make(session, screen, id=question))
    await asyncio.sleep(0.01)
    assert screen.kinds() == ["ask"]
    screen.console.hears("Yeah, go ahead.")
    assert (await call)["ran"] == "Cancels the goal."


async def test_words_said_before_a_question_never_answer_it_however_late_they_come(goal_is_export, monkeypatch):
    screen = Screen()
    session = _session(Writes({}), CANCEL)
    screen.console.speaks()
    question = (await _make(session, screen, id=CANCEL["id"], goal="Export"))["ask"]["id"]
    # They have already said no when the words of the request come in.
    screen.console.speaks()
    screen.console.hears("Yes, cancel it.")
    screen.console.hears("No.")
    assert await _make(session, screen, id=question) == {"tell": talk_actions.SAID_NO}
    # A noise whose words never came does not take the place of a later answer.
    monkeypatch.setattr(talk_actions, "WORDS_WITHIN", 0.05)
    screen.console.speaks()
    question = (await _make(session, screen, id=CANCEL["id"], goal="Export"))["ask"]["id"]
    await asyncio.sleep(0.06)
    _says(screen, "Yes.")
    assert (await _make(session, screen, id=question))["ran"]


async def test_a_press_of_yes_counts_at_once_though_a_request_still_waits_for_its_words(goal_is_export):
    screen = Screen()
    session = _session(Writes({}), CANCEL)
    screen.console.speaks()
    question = (await _make(session, screen, id=CANCEL["id"], goal="Export"))["ask"]["id"]
    screen.console.speaks("Yes")
    assert (await _make(session, screen, id=question))["ran"]


async def test_two_calls_made_at_once_make_one_change(goal_is_export):
    service, screen = Writes({}), Screen()
    session = _session(service, STOP)
    _says(screen, "Pause it.")
    made = await asyncio.gather(*(_make(session, screen, id=STOP["id"], goal="Export") for _ in range(2)))
    assert screen.kinds() == ["changed"] and len(service.calls) == 1
    assert sorted("ran" in one for one in made) == [False, True]


def test_what_the_person_can_do_leads_the_things_to_say_after_an_answer():
    need = {"count": 2, "position": 1, "need": {"key": "approve_plan:g-1", "can": "Approve the plan"}}
    plan = {"task_count": 2, "can": ["Approve the plan", "Plan again"]}
    session = talk_tools.Session(None)
    assert talk_tools.said_next(session, "needs", need, False) == ["Approve the plan", "Tell me more", "Next"]
    assert talk_tools.said_next(session, "plan", plan, False) == [
        "Approve the plan",
        "Plan again",
        "What needs me?",
        "How are my goals doing?",
    ]
    goal = {"title": "Export button", "needs": [{"key": "merge:t-1", "can": "Merge"}]}
    assert talk_tools.said_next(session, "goal", goal, False) == ["Merge", "What is in its plan?", "What needs me?"]
