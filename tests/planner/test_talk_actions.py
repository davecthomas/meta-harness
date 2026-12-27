# Created by Muxxy in run t-72d47537e0f4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a spoken call does to a route: `ask` calls a found question route as the person and makes the answer fit to
say, and the checks `run` shares with it refuse as they always did."""

import asyncio
import json

import pytest

from meta_harness import remote
from meta_harness import work as works
from meta_harness.planner import talk_actions, talk_catalog, talk_tools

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
