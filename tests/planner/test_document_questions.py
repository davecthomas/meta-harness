"""A document's open question, asked with a button for each answer and answered by its owner, or by Muxxy on a YOLO goal
(planner/document_questions.py), from the review that asks it to the pull request that writes the answer in."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import ai, said
from meta_harness.planner import (
    document_fix,
    document_flow,
    document_improve,
    document_questions,
    document_review,
    goal_types,
    review_run,
    stage_deps,
    stages,
    updates,
)

from . import document_reviews
from .document_reviews import ASKS, BLOCKS, SPEC
from .document_reviews import goal as _goal
from .document_reviews import needs as _needs
from .document_reviews import read as _read
from .document_reviews import reviews as _reviews
from .test_document_improve import (  # noqa: F401
    FIXED,
    PR,
    _fix_task,
    _in_a_file,
    _merged,
    _plan_prompt,
    _read_goal,
    _statuses,
    host,
    yolo_offered,
)
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import world  # noqa: F401
from .test_review_run import writer  # noqa: F401

pytestmark = pytest.mark.db

LINES = {
    "purpose": "Exports let people take their records with them.",
    "problem": "Nobody can tell who is allowed to export.",
    "fix": "Choose who may export.",
}
OWNERS = {"answer": "Only the data's owner", "changes": "The document names one role.", "keeps": True}
ADMINS = {"answer": "Admins too", "changes": "The document adds a role", "keeps": False}
WHY = "Nobody but its owner can take a record away."


def _asked(options: list[dict] | None = None, best: int | None = None, blocking: bool = True, **more: Any) -> dict:
    """A review's finding that asks who may export, with these answers and the best one's place."""
    offers = {"options": options, **({"recommended": best} if best else {})} if options else {}
    return {**ASKS["findings"][0], "blocking": blocking, **offers, **more}


def _review(*findings: dict, **more: Any) -> dict:
    return {"verdict": "changes", "summary": "It asks.", "findings": list(findings), **more}


# A review that asks one question that blocks, whose best answer is its second and keeps what the document promises.
ONE = _review({**_asked([ADMINS, OWNERS], 2, recommended_why=WHY), **LINES})


def _waits(world, host, review: dict = ONE, **fields: Any) -> dict:  # noqa: F811
    """A goal whose document's review ended with this, waiting on its owner."""
    client, events, _, tasks = world
    goal = _goal(client, **fields)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, review)
    return goal


def _answer(client, goal: dict, **body: Any):
    return client.post(
        f"/v1/goals/{goal['id']}/document-review/answers", json={"finding": "d1-1", **body}, headers=OPERATOR
    )


def _given(goal: dict, finding: str = "d1-1") -> dict | None:
    """The answer the finding holds."""
    [held] = [f for f in review_run.findings_of(document_review.rows(goal["id"])) if f["id"] == finding]
    return held.get("answer")


def _told(events, goal: dict) -> list[dict]:
    """Each answer an event tells of the goal."""
    return [p for name, p in events.events if name == "document_question_answered" and p["goal_id"] == goal["id"]]


def _fix(goal: dict) -> document_fix.Fix:
    """The goal's newest fix, which it has."""
    fix = document_fix.newest(goal["id"])
    assert fix is not None
    return fix


def _who(goal: dict) -> str:
    """Who answered the goal's question."""
    return (_given(goal) or {})["who"]


def _by(answer: dict | None) -> tuple:
    return tuple((answer or {}).get(k) for k in ("option", "words", "by", "who", "round"))


# How the question is drawn.


def _stored(**more: Any) -> dict:
    [finding] = document_review.DOCUMENT.parse(ONE, 1)
    return {**finding, **more}


def test_a_question_has_the_plans_shape_with_a_button_for_each_answer_the_best_first_and_why():
    question = document_questions.question(_stored(), "standard")
    best = {"action": "choose_answer", "label": OWNERS["answer"], "option": 2, "changes": OWNERS["changes"]}

    assert question == {
        "key": "document:d1-1",
        "kind": "document",
        "says": f"{LINES['problem']} {LINES['fix']}",
        "finding": "d1-1",
        "links": [],
        "buttons": [
            {**best, "recommended": True, "why": WHY},
            {"action": "choose_answer", "label": ADMINS["answer"], "option": 1, "changes": ADMINS["changes"]},
            {"action": "write_answer", "label": "Something else"},
        ],
        "send": "Send the answer",
        "note": said.answer_note("standard"),
    }


@pytest.mark.parametrize(
    ("given", "marks"),
    [
        ({"recommended": 2}, [{"recommended": True}, {}]),
        ({"recommended": 2, "recommended_why": "Then renew_one stays whole."}, [{"recommended": True}, {}]),
        ({"recommended_why": WHY}, [{}, {}]),
        ({}, [{}, {}]),
    ],
    ids=["no reason", "a reason that names code", "a reason and no best answer", "neither"],
)
def test_a_question_marks_the_best_answer_alone_and_gives_a_reason_only_in_plain_words(given: dict, marks: list):
    [finding] = document_review.DOCUMENT.parse(_review(_asked([ADMINS, OWNERS], **given)), 1)

    *answers, _ = document_questions.question(finding, "standard")["buttons"]

    assert [{k: v for k, v in one.items() if k in ("recommended", "why")} for one in answers] == marks


def test_a_question_from_before_answers_were_offered_has_the_typed_answer_alone_and_the_reviewers_words():
    [finding] = document_review.DOCUMENT.parse(ASKS, 1)

    question = document_questions.question(finding, "standard")

    assert question["buttons"] == [{"action": "write_answer", "label": "Answer it"}]
    assert question["says"] == "It never says who may export. Who may export it?"


@pytest.mark.parametrize(
    ("autonomy", "merges"), [("standard", False), ("assist", False), ("full", True), ("yolo", True)]
)
def test_a_question_says_who_merges_as_the_reviews_buttons_do(autonomy: str, merges: bool):
    note = document_questions.question(_stored(), autonomy)["note"]
    improve = said.review_buttons(1, 1, autonomy, "file", True, True)["improve"]

    assert ("once you merge it" in note, "merges it" in note) == (not merges, merges)
    assert ("waits for you to merge" in improve) != merges


# What the goal asks.


def test_a_goal_whose_review_asks_a_question_that_blocks_asks_it_with_its_answers(world, host):  # noqa: F811
    client, *_ = world
    second = _asked(body="[quality] Name the format. Question: CSV or JSON?")
    goal = _waits(world, host, _review(*ONE["findings"], second))

    [need] = _needs(client, goal)

    assert (need["action"], need["asks"]) == ("answer_document", "Answer the document's question")
    assert need["question"] == document_questions.question(
        document_review.rows(goal["id"])[0]["findings"][0], "standard"
    )
    assert need["what"] == f"{LINES['problem']} {LINES['fix']} The review asks 1 more question."
    assert need["key"] == f"answer_document:{goal['id']}:document:d1-1"
    assert set(need["buttons"]) == {"review", "accept"} and not need["improve"], "nothing to fix until it is answered"
    standing = _read(client, goal)["standing"]
    assert (standing["state"], standing["reason"], standing["ask"]) == ("needs_you", *said.stage("review", "asks"))
    refused = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)
    assert refused.status_code == 409 and refused.json()["detail"] == said.NOTHING_TO_IMPROVE


def test_an_update_tells_the_question_and_that_its_owner_can_answer_it(world, host):  # noqa: F811
    goal = _waits(world, host)

    outcome = updates.document_outcome(_read_goal(goal))

    assert outcome is not None and outcome["question"] == f"{LINES['problem']} {LINES['fix']}"
    assert outcome["owner_can_press"] == ["answer", "review", "accept"] and outcome["questions"] is True


def test_a_review_whose_questions_do_not_block_asks_none(world, host):  # noqa: F811
    client, *_ = world
    advice = _asked([ADMINS, OWNERS], 2, blocking=False)
    goal = _waits(world, host, _review(BLOCKS["findings"][0], advice), stop="review")

    [need] = _needs(client, goal)

    assert need["action"] == "review_document" and "question" not in need
    assert "applies the finding," in need["buttons"]["improve"], "a fix writes no question without an answer"


# A person's answer.


@pytest.mark.parametrize(
    ("body", "kept", "written"),
    [
        ({"option": 2}, (2, ""), "Only the data's owner. The document names one role."),
        ({"option": 1}, (1, ""), "Admins too. The document adds a role."),
        ({"words": "  Anyone who is signed in  "}, (None, "Anyone who is signed in"), "Anyone who is signed in"),
    ],
    ids=["the best", "another", "their own words"],
)
def test_an_answer_is_kept_and_its_fix_starts_at_once_with_the_answer_in_its_prompt(
    world,  # noqa: F811
    host,  # noqa: F811
    body: dict,
    kept: tuple,
    written: str,
):
    client, events, tracker, tasks = world
    goal = _waits(world, host)
    assert not tracker.created

    answered = _answer(client, goal, **body)

    assert answered.status_code == 200, answered.text
    who = _who(goal)
    assert _by(_given(goal)) == (*kept, "person", who, 1) and who != review_run.PLANNER
    assert answered.json()["review"]["findings"][0]["answered"] == f"Answered: {written}"
    assert set(answered.json()) == {"review", "story"}, "what the review's own read returns"
    expected = {"goal_id": goal["id"], "finding_id": "d1-1", "option": kept[0], "answered_by": "person"}
    assert _told(events, goal) == [expected], "no text"
    moved = _read(client, goal)
    assert (moved["status"], moved["stage"]) == ("reviewing", "improve"), "the turn ran, with no pass between"
    assert len(tracker.created) == 1 and _fix(goal).asked_by == who
    assert f"Question: Who may export it?\n  Answer: {written}\n" in _fix_task(tasks, goal)["description"]
    assert _needs(client, goal) == []


# The first review's question as a later review says it again: in plain lines, with two answers that are not the first
# review's.
MEMBERS = {"answer": "Every member", "changes": "The document names every member.", "keeps": True}
NOBODY = {"answer": "Nobody yet", "changes": "The export waits for a later release.", "keeps": False}
SAID_AGAIN = {
    **_asked([MEMBERS, NOBODY], 1),
    **LINES,
    "body": "[completeness] Still open from d1-1. The new text names no role. Question: Which role may export it?",
}


@pytest.mark.parametrize("again", [(), (SAID_AGAIN,)], ids=["in `previous` alone", "with other answers"])
def test_an_answered_questions_fix_leaves_it_revised_and_the_next_review_is_the_answerers(
    world,  # noqa: F811
    host,  # noqa: F811
    monkeypatch,
    again: tuple,
):
    client, events, _, tasks = world
    monkeypatch.setattr(goal_types, "round_limit", lambda: 1)
    goal = _waits(world, host)
    _answer(client, goal, option=2)
    who = _who(goal)

    _merged(client, tasks, host, goal)

    assert _statuses(goal) == {"d1-1": review_run.REVISED}
    first, second = document_review.rows(goal["id"])
    assert (first["asked_by"], second["asked_by"]) == ("", who), "past the limit of one: this one is not Muxxy's own"
    still = _review(*again, previous=[{"id": "d1-1", "fixed": False}])
    document_reviews.ends(client, events, tasks, goal, still)
    [need] = _needs(client, goal)
    assert need["action"] == "answer_document" and _given(goal) is None, "it did not settle it: asked again"
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200


def test_a_review_past_the_limit_follows_a_persons_answer_alone(world, host, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    monkeypatch.setattr(goal_types, "round_limit", lambda: 1)
    goal = _waits(world, host, BLOCKS)

    _merged(client, tasks, host, goal)

    assert len(_reviews(tasks, goal)) == 1, "a fix with no answer of theirs in it starts no review of theirs"
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200


def test_an_answer_on_a_document_that_changed_since_is_kept_for_the_fix_after_its_review(world, host, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    monkeypatch.setattr(goal_types, "round_limit", lambda: 1)
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.turn(client)
    _in_a_file(goal, host, FIXED)
    document_reviews.ends(client, events, tasks, goal, ONE)
    [need] = _needs(client, goal)
    assert need["action"] == "answer_document", "the limit is reached, and only its author can answer"

    _answer(client, goal, option=2)

    who = _who(goal)
    assert document_review.rows(goal["id"])[-1]["asked_by"] == who, "the document as it is now is read first"
    assert not tracker.created and _needs(client, goal) == []
    document_reviews.ends(client, events, tasks, goal, _review(previous=[{"id": "d1-1", "fixed": False}]))
    assert len(tracker.created) == 1 and "Answer: Only the data's owner." in _fix_task(tasks, goal)["description"]
    assert _fix(goal).asked_by == who
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200


@pytest.mark.parametrize(
    ("asked", "body", "words"),
    [
        (_asked(), {"words": "Anyone who is signed in"}, "Anyone who is signed in"),
        (_asked([ADMINS, OWNERS], 1), {"option": 2}, "Only the data's owner. The document names one role."),
    ],
    ids=["their own words", "the second answer"],
)
def test_an_answer_is_kept_when_the_review_after_it_asks_the_question_again_in_other_words(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
    asked: dict,
    body: dict,
    words: str,
):
    """2026-12-28: two reviews had run, each with a fix that merged, so no review had read the newest document and one
    question was open. Its owner answered it, the review that followed said it again with two answers, and the goal
    asked them again."""
    client, events, tracker, tasks = world
    goal = _waits(world, host, _review(asked, BLOCKS["findings"][0]), autonomy="yolo")
    _merged(client, tasks, host, goal)
    second = {**BLOCKS["findings"][0], "body": "[quality] Name the format. Fix: The format is CSV."}
    settled = [{"id": "d1-1", "fixed": False}, {"id": "d1-2", "fixed": True}]
    document_reviews.ends(client, events, tasks, goal, _review(second, previous=settled))
    _merged(client, tasks, host, goal, FIXED + "\nThe format is CSV.\n")
    assert len(document_review.rows(goal["id"])) == len(tracker.created) == 2
    [need] = _needs(client, goal)
    assert (need["action"], need["question"]["finding"]) == ("answer_document", "d1-1")

    assert _answer(client, goal, **body).status_code == 200

    who = _who(goal)
    assert document_review.rows(goal["id"])[-1]["state"] == "running" and _needs(client, goal) == []
    standing = _read(client, goal)["standing"]
    assert (standing["reason"], standing["ask"]) == said.stage("review", "again"), "its last fix did merge"

    document_reviews.ends(client, events, tasks, goal, _review(SAID_AGAIN, previous=[{"id": "d1-1", "fixed": False}]))

    given = _given(goal)
    assert (given["option"], given["by"], given["who"], given["round"]) == (body.get("option"), "person", who, 2)
    assert _needs(client, goal) == [], "nobody is asked what they answered"
    assert _read(client, goal)["stage"] == "improve" and len(tracker.created) == 3
    assert _fix(goal).round == 3 and _fix(goal).asked_by == who
    told = _fix_task(tasks, goal)["description"]
    assert f"Question: Who may export it?\n  Answer: {words}\n" in told, "the question in the words they answered"
    assert "Which role may export it?" not in told, "their answer is never read against the later wording"
    page = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert page["findings"][0]["answered"] == f"Answered: {words}"
    _merged(client, tasks, host, goal, FIXED + "\nThe format is CSV. Its reader is named.\n")
    assert _statuses(goal)["d1-1"] == review_run.REVISED
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200


def test_an_answer_on_a_goal_that_stops_after_its_review_moves_its_stop_on_to_improve(world, host):  # noqa: F811
    client, *_ = world
    goal = _waits(world, host, stop="review")

    _answer(client, goal, option=2)

    moved = _read(client, goal)
    assert (moved["stage"], moved["stop"]) == ("improve", "improve")


def test_each_answer_starts_its_fix_and_the_other_questions_wait_for_the_next_review(world, host):  # noqa: F811
    client, events, _, tasks = world
    second = _asked(body="[quality] Name the format. Question: CSV or JSON?")
    goal = _waits(world, host, _review(*ONE["findings"], second))

    _answer(client, goal, option=2)

    fix = _fix_task(tasks, goal)
    assert "Question: CSV or JSON?\n" in fix["description"] and fix["description"].count("Answer: ") == 1
    busy = _answer(client, goal, finding="d1-2", words="CSV")
    assert busy.status_code == 409 and busy.json()["detail"] == said.FIX_RUNNING
    _merged(client, tasks, host, goal)
    assert _statuses(goal) == {"d1-1": review_run.REVISED, "d1-2": review_run.OPEN}


def _runs_again(client, goal: dict) -> None:
    assert client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).status_code == 200


@pytest.mark.parametrize(
    ("body", "status", "says"),
    [
        ({}, 422, said.ANSWER_ONE),
        ({"option": 1, "words": "CSV"}, 422, said.ANSWER_ONE),
        ({"words": "   "}, 422, said.ANSWER_ONE),
        ({"option": 3}, 422, said.no_such_option(3, 2)),
        ({"option": 0}, 422, said.no_such_option(0, 2)),
        ({"finding": "d1-2", "option": 1}, 409, said.QUESTION_SETTLED),
        ({"finding": "d9-9", "option": 1}, 404, said.NO_SUCH_QUESTION),
    ],
    ids=["neither", "both", "no words", "an option past the last", "option 0", "a finding with a fix", "no finding"],
)
def test_an_answer_that_cannot_be_taken_says_what_to_send(world, host, body: dict, status: int, says: str):  # noqa: F811
    client, events, tracker, _ = world
    advice = {**BLOCKS["findings"][0], "blocking": False}
    goal = _waits(world, host, _review(*ONE["findings"], advice), stop="review")

    refused = _answer(client, goal, **body)

    assert (refused.status_code, refused.json()["detail"]) == (status, says)
    assert _given(goal) is None and not _told(events, goal) and not tracker.created


def test_an_answer_by_number_to_a_question_that_offers_none_asks_for_words(world, host):  # noqa: F811
    client, *_ = world
    goal = _waits(world, host, ASKS)
    assert _answer(client, goal, option=1).json()["detail"] == said.no_such_option(1, 0)
    assert _answer(client, goal, words="Only its owner").status_code == 200


def test_an_answer_is_taken_only_while_its_review_waits(world, host):  # noqa: F811
    client, events, _, tasks = world
    goal = _waits(world, host)
    _runs_again(client, goal)
    running = _answer(client, goal, option=2)
    assert running.status_code == 409 and running.json()["detail"] == said.DOCUMENT_REVIEW_RUNNING
    document_reviews.ends(client, events, tasks, goal, _review(previous=[{"id": "d1-1", "fixed": False}]))

    assert _answer(client, goal, option=2).status_code == 200
    _fix_task(tasks, goal).update(status="canceled", status_reason="its pull request closed")
    document_reviews.turn(client)
    ended = _answer(client, goal, option=1)
    assert ended.status_code == 409 and ended.json()["detail"] == said.ANSWER_AFTER_FIX

    assert client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR).status_code == 200
    over = _answer(client, goal, option=1)
    assert over.status_code == 409 and over.json()["detail"] == said.NOT_REVIEWING
    assert "Who may export it? Answered: Only the data's owner. The document names one role." in _plan_prompt(
        tasks, goal
    ), "the plan of a document accepted without its fix holds the answer"


def test_an_answer_is_recorded_while_no_turn_of_its_goal_runs_and_the_turn_starts_after(world, host, monkeypatch):  # noqa: F811
    """A turn that files the fix as the answer lands would leave the answer out of the fix and mark it applied."""
    client, events, tracker, tasks = world
    goal = _waits(world, host)
    order: list[str] = []

    @asynccontextmanager
    async def held(goal_id: str) -> AsyncIterator[None]:
        order.append(f"holds {goal_id}")
        yield
        order.append("lets go")

    async def turn(of: dict) -> None:
        order.append(f"turn of {of['id']}")

    async def unused(*_: Any) -> dict:
        raise AssertionError("an answer needs neither a plan nor the goal's row")

    record = document_questions.answer
    monkeypatch.setattr(document_questions, "answer", lambda *given: (order.append("records"), record(*given)))
    deps = stage_deps.Deps(
        tasks, events, lambda _: tracker, lambda goal_id, _="": _read_goal({"id": goal_id}), unused, unused, held, turn
    )
    app = FastAPI()
    document_flow.register(app, lambda: "dave", deps)
    with TestClient(app) as alone:
        assert _answer(alone, goal, option=2).status_code == 200

    assert order == [f"holds {goal['id']}", "records", "lets go", f"turn of {goal['id']}"]
    # The turn here did nothing, so the answer would start its fix in a later test's turn: a canceled goal does not.
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200


def test_an_answer_after_a_fix_its_goal_left_runs_that_reviews_fix_again(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    both = _review(BLOCKS["findings"][0], ONE["findings"][0])
    goal = _waits(world, host, both)
    assert len(tracker.created) == 1, "the finding with a fix starts it, and the question waits"
    _fix_task(tasks, goal).update(status="canceled", status_reason="its pull request closed")
    document_reviews.turn(client)
    del host["files"]["docs/exports.md"]
    unread = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)
    assert unread.status_code == 409 and _read(client, goal)["stage"] == "review", "the fix is left, and no review ran"
    host["files"]["docs/exports.md"] = SPEC
    assert _fix(goal).state == document_fix.LEFT

    assert _answer(client, goal, finding="d1-2", option=2).status_code == 200

    [fix] = document_fix.rows(goal["id"])
    assert fix.state == document_fix.RUNNING, "one fix for one review, run again with the answer"
    assert "Answer: Only the data's owner." in _fix_task(tasks, goal)["description"]


# The answers Muxxy writes for a question whose reviewer offered none.

WRITTEN = [
    {"answer": "Only its owner", "changes": "The document names one role."},
    {"answer": "Anyone signed in", "changes": "The document names no role."},
]


def _writes(writer: AsyncMock, options: list[dict] | None) -> None:  # noqa: F811
    """The writer gives the question's lines and these answers, or none."""
    writer.side_effect = None
    writer.return_value = ai.Answer(data={**LINES, "options": options}, model="claude:m", usd="0.002", raw={})


def _pressed(need: dict) -> list[tuple]:
    """What each button of the need's question says, what it changes, and whether it is marked as the best."""
    return [(b["label"], b.get("changes"), "recommended" in b) for b in need["question"]["buttons"]]


# Each written answer as a button of its own, none marked, and the one that opens the field.
OFFERED = [(one["answer"], one["changes"], False) for one in WRITTEN] + [("Something else", None, False)]


@pytest.mark.parametrize("autonomy", ["standard", "yolo"])
def test_a_question_whose_reviewer_offered_no_answers_gets_written_ones_that_wait_on_its_owner(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
    writer,  # noqa: F811
    autonomy: str,
):
    client, events, tracker, tasks = world
    _writes(writer, WRITTEN)
    goal = _waits(world, host, ASKS, autonomy=autonomy)

    [need] = _needs(client, goal)

    writer.assert_awaited_once()
    assert need["action"] == "answer_document" and _pressed(need) == OFFERED
    assert not tracker.created and not _told(events, goal), "Muxxy never picks an answer it wrote itself"
    assert _answer(client, goal, option=2).status_code == 200
    assert "Answer: Anyone signed in. The document names no role." in _fix_task(tasks, goal)["description"]


def test_a_suggestion_that_asks_a_question_gets_no_written_answers(world, host, writer):  # noqa: F811
    """Only a question that blocks is asked of its owner (stages.Review.asks). Answers for another would be paid for
    and shown on no button."""
    client, *_ = world
    _writes(writer, WRITTEN)

    goal = _waits(world, host, _review(_asked(blocking=False)))

    [finding] = document_review.rows(goal["id"])[0]["findings"]
    assert "options" not in finding, "no answers are written for it"
    assert LINES.items() <= finding.items(), "its plain lines are written all the same"


def test_written_answers_that_break_a_rule_leave_the_question_its_field(world, host, writer):  # noqa: F811
    client, *_ = world
    _writes(writer, [*WRITTEN, {"answer": "Call renew_one", "changes": "The export runs."}])
    goal = _waits(world, host, ASKS)

    [need] = _needs(client, goal)

    assert _pressed(need) == [("Answer it", None, False)]
    assert need["question"]["says"] == f"{LINES['problem']} {LINES['fix']}", "its lines are kept"


# How a later review says that the question is still open: by its id, as a finding with no new words, or with some.
STILL = {
    "in `previous`": {"previous": [{"id": "d1-1", "fixed": False}]},
    "as a finding": {"findings": [{"path": "docs/exports.md", "body": "Still open from d1-1."}]},
    "with new words": {"findings": [{"path": "docs/exports.md", "body": "Still open from d1-1. Nor who may read it."}]},
}


@pytest.mark.parametrize("says", STILL)
def test_review_again_gives_an_older_question_its_plain_lines_and_its_answers(world, host, writer, says: str):  # noqa: F811
    client, events, _, tasks = world
    writer.side_effect = ai.AiError("The HTTP Gateway answered 503")
    goal = _waits(world, host, ASKS)
    [need] = _needs(client, goal)
    assert _pressed(need) == [("Answer it", None, False)]
    writer.reset_mock()
    _writes(writer, WRITTEN)

    _runs_again(client, goal)
    document_reviews.ends(client, events, tasks, goal, {**_review(), **STILL[says]})

    writer.assert_awaited_once()
    assert "Question: Who may export it?" in str(writer.await_args_list[-1].args[4]), "from the earlier evidence"
    [need] = _needs(client, goal)
    assert _pressed(need) == OFFERED and need["question"]["finding"] == "d1-1"
    assert need["question"]["says"] == f"{LINES['problem']} {LINES['fix']}"


def test_a_question_with_an_answer_no_fix_has_written_gets_no_others(world, host, writer):  # noqa: F811
    """Other answers would ask its owner again what they already said (review_run._said_again)."""
    client, events, _, tasks = world
    writer.side_effect = ai.AiError("The HTTP Gateway answered 503")
    goal = _waits(world, host, ASKS)
    [row] = document_review.rows(goal["id"])
    given = {"option": None, "words": "Only its owner", "by": "person", "who": "dave", "round": 1, "at": "2026-12-28"}
    held = [{**f, "answer": given} for f in row["findings"]]
    review_run.write(document_review.DOCUMENT, goal["id"], row["version"], findings=held)
    _runs_again(client, goal)
    _writes(writer, WRITTEN)

    document_reviews.ends(client, events, tasks, goal, {**_review(), **STILL["in `previous`"]})

    [finding] = document_review.rows(goal["id"])[0]["findings"]
    assert finding["answer"] == given and "options" not in finding
    assert LINES.items() <= finding.items(), "its plain lines are written all the same"


# Muxxy's own answers, on a YOLO goal.


def test_on_a_yolo_goal_muxxy_answers_what_keeps_the_documents_promises_and_the_fix_writes_it(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
):
    client, events, tracker, tasks = world
    goal = _waits(world, host, autonomy="yolo")

    assert _by(_given(goal)) == (2, "", "muxxy", review_run.PLANNER, 1)
    told = {"goal_id": goal["id"], "finding_id": "d1-1", "option": 2, "answered_by": "muxxy"}
    assert _told(events, goal) == [told]
    fix = _fix_task(tasks, goal)
    assert "Answer: Only the data's owner. The document names one role." in fix["description"]
    assert _fix(goal).asked_by == "", "nobody asked for it"
    fix.update(pr_url=PR, status="running")
    document_reviews.turn(client)
    assert host["comments"] == [], "no question is left open"
    page = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    said_of = "Muxxy answered: Only the data's owner. The document names one role."
    assert page["findings"][0]["answered"] == f"{said_of} {WHY}", "with why it is the best"
    assert WHY not in fix["description"], "the document gets the answer, and the reason is the reviewer's"
    _merged(client, tasks, host, goal)
    assert _statuses(goal) == {"d1-1": review_run.REVISED}
    assert document_review.rows(goal["id"])[1]["asked_by"] == "", "Muxxy's own answer counts against the limit"


@pytest.mark.parametrize(
    "asked",
    [_asked([ADMINS, OWNERS], 1), _asked([ADMINS, OWNERS]), _asked()],
    ids=["the best answer cuts scope", "no best answer", "no answers offered"],
)
def test_on_a_yolo_goal_every_other_question_waits_on_its_owner(world, host, yolo_offered, asked: dict):  # noqa: F811
    client, events, tracker, _ = world
    goal = _waits(world, host, _review(asked), autonomy="yolo")

    [need] = _needs(client, goal)

    assert need["action"] == "answer_document" and not tracker.created and not _told(events, goal)


def test_on_a_yolo_goal_a_fix_starts_with_muxxys_answers_and_leaves_the_owners_question_open(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
):
    client, events, _, tasks = world
    goal = _waits(world, host, _review(*ONE["findings"], _asked([ADMINS, OWNERS], 1)), autonomy="yolo")

    assert [a["finding_id"] for a in _told(events, goal)] == ["d1-1"]
    _fix_task(tasks, goal).update(pr_url=PR, status="running")
    document_reviews.turn(client)
    [(_, _, body)] = host["comments"]
    assert said.QUESTIONS_LEFT in body and "- d1-2, line 3: Who may export it?" in body and "d1-1" not in body
    _merged(client, tasks, host, goal)
    assert _statuses(goal) == {"d1-1": review_run.REVISED, "d1-2": review_run.OPEN}
    document_reviews.ends(client, events, tasks, goal, _review(previous=[{"id": "d1-2", "fixed": False}]))
    [need] = _needs(client, goal)
    assert need["action"] == "answer_document" and need["question"]["finding"] == "d1-2"


def test_a_question_muxxys_answer_did_not_settle_waits_on_its_owner(world, host, yolo_offered):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _waits(world, host, autonomy="yolo")
    _merged(client, tasks, host, goal)

    document_reviews.ends(client, events, tasks, goal, _review(previous=[{"id": "d1-1", "fixed": False}]))

    assert len(tracker.created) == 1 and len(_told(events, goal)) == 1, "Muxxy never answers it a second time"
    [need] = _needs(client, goal)
    assert need["action"] == "answer_document"
    assert _answer(client, goal, option=1).status_code == 200
    assert len(tracker.created) == 2, "its owner's answer is a new fix"


def test_a_yolo_goal_that_stops_after_its_review_answers_nothing_until_its_owner_asks_for_the_fix(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
):
    client, events, _, tasks = world
    goal = _waits(world, host, autonomy="yolo", stop="review")

    [need] = _needs(client, goal)
    assert need["action"] == "review_document" and need["improve"], "Muxxy answers it once Improve is pressed"
    assert "applies the finding," in need["buttons"]["improve"]
    assert "It answers 1 open question itself, merges the pull request" in need["buttons"]["improve"]
    assert _told(events, goal) == []

    assert client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR).status_code == 200

    assert [a["answered_by"] for a in _told(events, goal)] == ["muxxy"]
    assert "Answer: Only the data's owner." in _fix_task(tasks, goal)["description"]


def test_a_yolo_goal_asks_nothing_between_its_reviews_end_and_the_fix_that_answers(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
    monkeypatch,
):
    async def not_yet(*_: object) -> None:
        return None

    with monkeypatch.context() as held:
        held.setattr(document_flow, "review_ended", not_yet)
        goal = _waits(world, host, autonomy="yolo")
        assert stages.asks(_read_goal(goal)) == [], "Muxxy answers it: its owner is not asked first"
    document_reviews.turn(world[0])
    assert document_fix.newest(goal["id"]) is not None


def test_a_fix_run_from_before_answers_were_recorded_leaves_its_questions_open_for_the_owner(
    world,  # noqa: F811
    host,  # noqa: F811
    yolo_offered,  # noqa: F811
    monkeypatch,
):
    """The release before had the run choose and name its choices in its summary, which nothing reads now."""
    client, events, tracker, tasks = world
    with monkeypatch.context() as before:
        before.setattr(document_questions, "answer_itself", lambda goal, events: None)
        goal = _waits(world, host, autonomy="yolo")
    fix = _fix_task(tasks, goal)
    summary = {"pr_url": PR, "fix_round": 0, "text": "d1-1: chose the owner"}
    events.emit("pull_request_summary", summary, task_id=fix["id"])

    _merged(client, tasks, host, goal)
    document_reviews.ends(client, events, tasks, goal, _review(previous=[{"id": "d1-1", "fixed": False}]))

    assert _statuses(goal) == {"d1-1": review_run.OPEN} and _given(goal) is None
    [need] = _needs(client, goal)
    assert need["action"] == "answer_document" and len(tracker.created) == 1


def test_a_merged_fix_leaves_a_question_with_no_clear_answer_open(world, host):  # noqa: F811
    """Only the answer a question holds settles it: its fix merged, and its record names no answer it offers."""
    client, events, _, tasks = world
    goal = _waits(world, host)
    _answer(client, goal, option=2)
    [row] = document_review.rows(goal["id"])
    unclear = [{**f, "answer": {**f["answer"], "option": 7}} for f in row["findings"]]
    review_run.write(document_review.DOCUMENT, goal["id"], row["version"], findings=unclear)

    _merged(client, tasks, host, goal)

    assert _statuses(goal) == {"d1-1": review_run.OPEN}


def test_the_fix_runs_instructions_have_it_write_answers_and_choose_none():
    skill = document_improve.skill_text()
    assert "With an `Answer:`, write that answer into the document" in skill
    assert "`Paths:` line does not list, add the file" in " ".join(skill.split())
    assert "You choose no answer" in skill and "YOLO" not in skill
