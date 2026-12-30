# Created by Muxxy in run t-9e03e7c23776:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The `find` tool: it matches a person's words to a spoken entry, by meaning or by words, held to what the person
may use. A fake embedding and fake services stand in, so no model is called."""

import asyncio

import pytest

from meta_harness import ai, errors
from meta_harness import work as works
from meta_harness.planner import talk_catalog, talk_lines, talk_tools

WORDS = ["pause", "goal", "export", "stop", "task", "budget", "plan", "review"]
PAUSE = {
    "id": "POST /v1/goals/{goal_id}/pause",
    "says": "Pauses a goal.",
    "phrases": ["pause {goal}", "hold {goal}", "stop {goal} for now"],
    "takes": {"name": {"kind": "goal"}},
    "at_once": False,
    "changes": True,
}
STOP = {
    **PAUSE,
    "id": "POST /v1/tasks/{task_id}/stop",
    "says": "Stops a task.",
    "phrases": ["stop {task}", "halt {task}"],
}
BUDGET = {
    "id": "PUT /v1/budget",
    "says": "Sets the deployment budget.",
    "phrases": ["set the budget", "change the budget"],
    "takes": {"amount": {"kind": "amount"}},
    "changes": True,
    "admin": True,
}


class Fake:
    """The embedding: a vector counts which of a few words a text holds."""

    def __init__(self) -> None:
        self.down = False

    async def __call__(self, work, job, model, texts, **_):
        if self.down:
            raise ai.AiError("The HTTP Gateway did not answer.")
        return [[float(w in t.lower()) for w in WORDS] for t in texts]


@pytest.fixture
def embedding(monkeypatch: pytest.MonkeyPatch) -> Fake:
    fake = Fake()
    monkeypatch.setattr(ai, "embed", fake)
    monkeypatch.setattr(talk_catalog, "model", lambda: "fake:m")
    monkeypatch.setattr(talk_catalog, "settings", lambda: talk_catalog.Settings(cutoff=0.5, most=2))
    return fake


def _session(*entries: dict) -> talk_tools.Session:
    catalog = talk_catalog.Catalog({"planner": lambda: {"hash": "h", "entries": list(entries)}})
    catalog.refresh()
    return talk_tools.Session(None, catalog=catalog)


def _find(session: talk_tools.Session, what: str, role: str = "user") -> dict:
    with works.Work.as_user("ana@example.test", role=role).run():
        return asyncio.run(talk_tools.find(session, {"what": what}))


def test_it_answers_with_each_matchs_id_kind_words_inputs_and_at_once(embedding: Fake):
    session = _session(PAUSE, STOP)
    found = _find(session, "pause this goal")
    assert found["matches"][0] == {
        "id": "POST /v1/goals/{goal_id}/pause",
        "kind": "change",
        "says": "Pauses a goal.",
        "takes": {"name": {"kind": "goal"}},
        "at_once": False,
    }
    assert session.found == {"POST /v1/goals/{goal_id}/pause"}


def test_a_question_entry_has_the_question_kind(embedding: Fake):
    asking = {**PAUSE, "id": "GET /v1/goals", "phrases": ["pause goal list"], "changes": False}
    assert _find(_session(asking), "pause goal")["matches"][0]["kind"] == "question"


def test_it_keeps_at_most_the_best_and_none_below_the_cutoff(embedding: Fake):
    near = {**PAUSE, "id": "near", "phrases": ["pause goal export"]}
    other = {**PAUSE, "id": "other", "phrases": ["pause goal review"]}
    far = {**PAUSE, "id": "far", "phrases": ["budget plan review"]}
    found = _find(_session(PAUSE, near, other, far), "pause goal export")
    ids = [each["id"] for each in found["matches"]]
    assert len(ids) == 2
    assert "far" not in ids
    assert _find(_session(far), "pause goal export") == {"found": 0}


def test_nothing_fitting_answers_found_zero(embedding: Fake):
    assert _find(_session(PAUSE), "budget plan review") == {"found": 0}


def test_a_sysadmins_entry_is_left_out_for_others_unless_it_fits_best(embedding: Fake):
    fits = _find(_session(PAUSE, BUDGET), "set the budget")
    assert fits["matches"] == [{"says": "Sets the deployment budget.", "only_sysadmin": True}]
    assert _find(_session(PAUSE, BUDGET), "pause goal")["matches"][0]["id"].endswith("/pause")
    assert all("only_sysadmin" not in each for each in _find(_session(PAUSE, BUDGET), "pause goal")["matches"])


def test_a_sysadmin_gets_the_entry_with_its_id(embedding: Fake):
    session = _session(PAUSE, BUDGET)
    found = _find(session, "set the budget", role="admin")
    assert found["matches"][0]["id"] == "PUT /v1/budget"
    assert "PUT /v1/budget" in session.found


def test_a_page_the_person_may_not_open_is_left_out_with_no_answer(embedding: Fake):
    session = _session(PAUSE)
    session.catalog.set_pages(session.conversation, [{"id": "page:budget", "kind": "page", "says": "The budget page.",
        "phrases": ["open the budget"], "may_open": False}])  # fmt: skip
    assert _find(session, "open the budget") == {"found": 0}


def test_pause_this_goal_matches_the_pause_phrase(embedding: Fake):
    assert _find(_session(PAUSE, STOP), "pause this goal")["matches"][0]["id"].endswith("/pause")


def test_with_embedding_failing_it_matches_by_words_and_says_so(embedding: Fake):
    embedding.down = True
    found = _find(_session(PAUSE, STOP), "pause the export goal")
    assert found["matches"][0]["id"].endswith("/pause")
    assert found["matches"][0]["by_words"] is True


def test_with_no_model_it_matches_by_words(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(talk_catalog, "model", lambda: "")
    assert _find(_session(PAUSE), "pause the export goal")["matches"][0]["by_words"] is True


def test_a_request_sharing_less_than_half_its_words_finds_nothing(embedding: Fake):
    embedding.down = True
    assert _find(_session(PAUSE, STOP), "please pause my export budget plan") == {"found": 0}


def test_an_embedding_that_is_refused_also_falls_back_to_words(embedding: Fake, monkeypatch: pytest.MonkeyPatch):
    async def refused(*args, **kwargs):
        raise errors.SettingError("No model.", "Choose one.")

    monkeypatch.setattr(ai, "embed", refused)
    assert _find(_session(PAUSE), "pause goal")["matches"][0]["by_words"] is True


def test_several_matches_are_offered_as_shortened_sentences(embedding: Fake):
    session = _session(PAUSE, STOP)
    answer = {"found": 2, "matches": [{"id": "a", "says": "Pauses a goal."}, {"id": "b", "says": "x" * 100}]}
    said = talk_tools.said_next(session, "find", answer, False)
    assert said[0] == "Pauses a goal." and len(said[1]) <= talk_tools.NAMED
    assert talk_tools.said_next(session, "find", {"found": 1, "matches": [{"says": "A."}]}, False) == [talk_tools.NEEDS]


def test_a_find_call_is_one_line_with_no_words():
    line = talk_lines.called("00000000-0000-0000-0000-000000000000", "find", {"found": 0}, False, talk_tools.Took())
    assert line.tool == "find" and line.ended == talk_lines.ANSWERED
    assert "pause" not in line.says
