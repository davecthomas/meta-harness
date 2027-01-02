"""One review run for every review the planner starts (review_run.py). The shared tests run over each subject `run`
gives: a stand-in, Notes, the plan (plan_review.PLAN) and the document (document_review.DOCUMENT)."""

import ast
import asyncio
from datetime import UTC, datetime
from decimal import Decimal
import inspect
import logging
import re
import threading
from typing import Any
from unittest.mock import AsyncMock
import uuid

import pytest

from meta_harness import ai, db, outbound, overrides, owners, said, skill_chain
from meta_harness.config import store as config_store
from meta_harness.events import store as event_store
from meta_harness.events import types as event_types
from meta_harness.outbound import credentials
from meta_harness.planner import document_review, plan_review, planning, planning_spend, review_run, specs
from meta_harness.run_service.shared import DOCUMENT_REVIEW_TITLE
from meta_harness.work import Work

from . import document_reviews
from .test_planner import OPERATOR, Events, migrated, registry  # noqa: F401
from .test_planning import _feature, _planned, draft
from .test_planning import world  # noqa: F401
from .test_plan_review import _goal

FIRST, SECOND = "harness:r/openai-responses:m", "harness:r/gemini:m"


class Notes:
    """A stand-in subject: a goal's notes, numbered as they are written. Its reviews are kept in a table with the
    review run's columns (the plan review's), and its findings read as the reviewer wrote them. since: the first
    version of this run of reviews."""

    noun = "note"
    skill = plan_review.SKILL
    table = "plan_review"
    order: tuple[str, ...] = ("version",)
    ref = "note-review"
    kind = "plan_review"
    no_reviewer = "no reviewer is set for notes. Add one to the notes' reviewers"
    restarts = "Review again on the notes' page"

    def __init__(self, since: int = 0) -> None:
        self.named = [FIRST, SECOND]
        self.since = since

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        return [r for r in found if r["version"] >= self.since]

    def may_review(self, goal: dict, item: dict, asked_by: str | None, row: dict | None) -> bool:
        return bool(item.get("text"))

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any] | None) -> bool:
        return len(found) < 2

    def reviewers(self, goal: dict, config: dict[str, Any]) -> list[str]:
        return self.named

    def reads(self, goal: dict) -> Any:
        return "what the notes are about"

    def prompt(self, goal: dict, item: dict, read: Any, earlier: list[dict[str, Any]], skill: str) -> str:
        earlier_ids = " ".join(f["id"] for f in earlier)
        return f"{skill}\n\n{item['text']}\n{read}\nEarlier: {earlier_ids}"

    def parse(self, review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
        return [
            {
                "id": f"n{round_no}-{n}",
                "severity": review_run.BLOCKING if raw.get("blocking", True) else review_run.ADVICE,
                "says": str(raw.get("body") or ""),
                "change": "",
                "status": review_run.OPEN,
            }
            for n, raw in enumerate(review.get("findings") or [], start=1)
        ]

    def passages(self, goal_id: str, version: Any, findings: list[dict[str, Any]]) -> list[str]:
        return ["What the notes say there."] * len(findings)

    def extra(self, item: dict, person: str) -> dict[str, Any]:
        return {}

    def log_runaway(self, goal_id: str, why: str) -> None:
        logging.getLogger("tests.notes").error("goal %s: no notes review was started: %s", goal_id, why)

    def log_unread_task(self, goal_id: str, task_id: str, err: Exception) -> None:
        logging.getLogger("tests.notes").warning(
            "goal %s: could not read notes review task %s: %s", goal_id, task_id, err
        )


class CheckedEvents:
    """The event log as the event service keeps it: it refuses an event of a type nobody registered, or one its
    type's schema refuses (events/store.validate). The rest is the test's log."""

    def __init__(self, events: Events) -> None:
        self.events = events

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        event_store.validate(
            event_store.NewEvent(uuid.uuid4(), event_type, 1, datetime.now(UTC), "planner", payload=payload or {})
        )
        return self.events.emit(event_type, payload, **fields)

    def read(self, *args: Any, **filters: Any) -> dict:
        return self.events.read(*args, **filters)


@pytest.fixture
def registered(monkeypatch) -> Notes:
    """The stand-in, registered for this test only: its event types, beside the plan's and with their schemas, its
    reviews among what planning counts as its own, and the subjects the planner checks at startup."""
    schemas = {t.name: t.json_schema for t in event_types.REGISTRY}
    monkeypatch.setattr(
        event_types,
        "REGISTRY",
        [
            *event_types.REGISTRY,
            event_types.EventType("note_review_started", 1, schemas["plan_review_started"]),
            event_types.EventType("note_review_finished", 1, schemas["plan_review_finished"]),
        ],
    )
    monkeypatch.setattr(review_run, "SUBJECTS", dict(review_run.SUBJECTS))
    for name in ("_UNASKED", "REQUESTS"):
        monkeypatch.setattr(planning_spend, name, getattr(planning_spend, name))
    monkeypatch.setattr(planning_spend, "REVIEWS", set(planning_spend.REVIEWS))
    monkeypatch.setitem(said.REVIEW_LINES, "note", said.REVIEW_LINES["document"])
    return review_run.register(Notes())


@pytest.fixture
def loud(monkeypatch) -> None:
    """A writing pass that upper-cases what it is given, so a test sees which texts went through it."""

    async def prepare(text: str, where: Any) -> str:
        return text.upper()

    monkeypatch.setattr(outbound, "prepare", prepare)


PLAIN = {
    "purpose": "The notes say who does what, and when.",
    "problem": "Two people would start the same work.",
    "fix": "Say which one starts first.",
}


@pytest.fixture
def writer(monkeypatch) -> AsyncMock:
    """The model that writes a finding's plain lines, which answers PLAIN."""
    asked = AsyncMock(return_value=ai.Answer(data=dict(PLAIN), model="claude:m", usd="0.002", raw={}))
    monkeypatch.setattr(skill_chain, "ask", asked)
    return asked


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Run:
    """One subject's review run in a test: the subject, a goal whose versions it may review, the subject's version
    for each number (v), how to make a version (item) and one it may not review (unreviewable), whether a person's
    ask reviews a finished version again (again), and the world."""

    def __init__(self, subject: Any, goal: dict, parts: tuple, **made: Any) -> None:
        self.subject, self.goal = subject, goal
        self.client, self.events, _, self.tasks = parts
        self.log = CheckedEvents(self.events)
        self.v = made.get("v", lambda n: n)
        self.item, self.unreviewable, self.mark = made["item"], made["unreviewable"], made["mark"]
        self.name_reviewers, self.again = made["name_reviewers"], made["again"]

    def start(self, version: int | dict | None, asked_by: str | None = None) -> dict | None:
        item = self.item(version) if isinstance(version, int) else version
        return asyncio.run(review_run.start(self.subject, self.goal, item, self.tasks, self.log, asked_by))

    def ends(self, task: dict, review: dict | None, status: str = "closed") -> tuple[dict | None, list[dict]]:
        """The review's run ends, having recorded this, and the review run collects it. Returns what it collected
        and each review the subject's step was given."""
        if review is not None:
            self.events.emit("review_submitted", review, task_id=task["id"])
        task["status"] = status
        stepped: list[dict] = []

        async def step(collected: dict) -> None:
            stepped.append(collected)

        return asyncio.run(review_run.collect(self.subject, self.goal, self.tasks, self.log, step)), stepped

    def rows(self) -> list[dict]:
        return review_run.rows(self.subject, self.goal["id"])

    def id(self, round_no: int, n: int) -> str:
        """The id the subject gives the nth finding of a round."""
        return f"{self.mark}{round_no}-{n}"

    def ref(self, version: int, asked: bool = False) -> str:
        return f"{self.subject.ref}{'-asked' if asked else ''}:{self.goal['id']}:{self.v(version)}"

    def last(self) -> dict:
        """The event recorded last, with who it is recorded as."""
        return max(self.events.stored.values(), key=lambda e: e["position"])


@pytest.fixture(params=["notes", "plan", "document"])
def run(request, world, monkeypatch, registered) -> Run:  # noqa: F811
    """Each subject the shared tests run over."""
    client, events, _, tasks = world
    if request.param == "notes":

        def notes_by(names: list[str]) -> None:
            registered.named = names

        return Run(
            registered,
            _goal(client, _feature(client, autonomy="ask")),
            world,
            item=lambda v: {"version": v, "text": "Notes."},
            unreviewable=lambda v: {"version": v, "text": ""},
            mark="n",
            name_reviewers=notes_by,
            again=True,
        )
    if request.param == "document":

        def document_by(names: list[str]) -> None:
            monkeypatch.setattr(review_run, "policy_reviewers", lambda: list(names))

        document_by([FIRST, SECOND])
        goal = _goal(client, document_reviews.goal(client))
        # A spec goal's review of the document it was made from starts with it: these tests start their own.
        document_reviews.task_of(tasks, goal)["status"] = "canceled"
        with db.session(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.document_review WHERE goal_id = %s", (goal["id"],))
        events.events.clear()
        assert goal["status"] == "reviewing"
        version = lambda n: f"h{n}"  # noqa: E731
        text = {"name": "exports.md", "source": specs.UPLOAD, "read_from": "the upload"}
        return Run(
            document_review.DOCUMENT,
            goal,
            world,
            v=version,
            item=lambda n: {**text, "version": version(n), "text": "Notes."},
            unreviewable=lambda n: {**text, "version": version(n), "text": ""},
            mark="d",
            name_reviewers=document_by,
            again=True,
        )

    def plan_by(names: list[str]) -> None:
        monkeypatch.setattr(plan_review, "reviewers", lambda: list(names))

    plan_by([FIRST, SECOND])
    made = _feature(client, autonomy="ask", adversarial_review=True)
    plan = _planned(client, events, tasks, made, [draft("store")])["plan"]
    return Run(
        plan_review.PLAN,
        _goal(client, made),
        world,
        item=lambda v: {**plan, "version": v, "created_at": _now()},
        unreviewable=lambda v: {**plan, "version": v, "invalid": True},
        mark="r",
        name_reviewers=plan_by,
        again=False,
    )


def test_a_version_gets_one_read_only_task_that_pins_its_reviewers_in_order(run):
    task = run.start(1)

    assert task["external_ref"] == run.ref(1) and task["task_type"] == "plan"
    assert task["pin"] == f"{FIRST},{SECOND}"
    assert task["max_usd"] == str(review_run.spend_limit())
    assert task["title"] == review_run.title(run.subject, run.goal) and task["goal_id"] == run.goal["id"]
    assert task["repo"] == run.goal["repos"][0] and task["acceptance_checks"] == []
    assert review_run.skill_text(run.subject) in task["description"], "the locked skill's text, in its prompt"
    [row] = run.rows()
    assert (row["version"], row["round"], row["state"], row["reviewer"]) == (run.v(1), 1, "running", FIRST)
    item = run.item(1)
    assert {k: row[k] for k in run.subject.extra(item, "")} == run.subject.extra(item, ""), "its own columns"
    assert run.events.events[-1] == (
        review_run.started(run.subject),
        {"goal_id": run.goal["id"], "version": run.v(1), "round": 1, "task_id": task["id"], "reviewer": FIRST},
    )
    assert run.last()["actor"] == "planner"
    assert run.start(1) is None, "reviewed once"


def test_the_model_the_goals_owner_picked_for_reviews_goes_first_and_nobody_elses_does(run, monkeypatch):
    owner = owners.owner_of(run.goal)
    saved = {owner: {"job_models": {"reviews": [SECOND.partition("/")[2]]}}}
    monkeypatch.setattr(overrides, "of", lambda user: saved.get(user, {}))
    policy = {"review": {"reviewers": [FIRST, SECOND]}}
    real = config_store.current_document
    monkeypatch.setattr(config_store, "current_document", lambda kind: policy if kind == "task_policy" else real(kind))

    assert run.start(1)["pin"] == f"{SECOND},{FIRST}"

    [row] = run.rows()
    assert row["reviewer"] == SECOND, "the review records the one that runs first"
    run.goal = {**run.goal, "owner": "bo@example.com"}
    assert run.start(2)["pin"] == f"{FIRST},{SECOND}", "a goal of somebody else's keeps the sysadmin's order"


def test_the_subject_decides_whether_a_version_may_be_reviewed_and_is_owed_one(run):
    assert run.start(None) is None
    assert run.start(run.unreviewable(1)) is None, "may_review said no"
    for version in (1, 2):
        task = run.start(version)
        run.ends(task, {"verdict": "clean", "summary": "", "findings": []})
    assert run.start(3) is None, "owed no third"

    asked = run.start(3, asked_by="dave")

    assert asked["external_ref"] == run.ref(3, asked=True), "a person's asking is theirs"
    row = run.rows()[-1]
    assert row["round"] == 3
    extra = run.subject.extra(run.item(3), "dave")
    assert {k: row[k] for k in extra} == extra, "who asked, written with the row"
    assert run.last()["event_type"] == review_run.started(run.subject) and run.last()["actor"] == "dave"


def test_a_version_whose_review_could_not_start_is_reviewed_again_only_when_a_person_asks(run):
    item = run.item(1)

    assert review_run.not_started(run.subject, run.goal, item, "no reviewer could start", run.log) is True
    assert review_run.not_started(run.subject, run.goal, item, "again", run.log) is False, "it has a review"
    [row] = run.rows()
    assert (row["state"], row["task_id"], row["summary"]) == ("failed", None, "no reviewer could start")
    assert (
        run.events.events[-1][0] == review_run.finished(run.subject) and run.events.events[-1][1]["state"] == "failed"
    )
    assert review_run.standing(run.rows(), run.v(1)) == review_run.UNFINISHED

    assert run.start(item) is None
    task = run.start(item, asked_by="dave")
    assert task["external_ref"] == run.ref(1, asked=True)
    [row] = run.rows()
    assert (row["state"], row["round"], row["task_id"]) == ("running", 1, task["id"])


def test_an_unfinished_review_that_runs_again_keeps_its_round(run):
    first = run.start(1)
    run.ends(first, {"summary": "", "findings": []})
    assert review_run.not_started(run.subject, run.goal, run.item(2), "it could not start", run.log)
    # A third row would make a round counted anew the third.
    review_run.not_started(run.subject, run.goal, run.item(3), "nor this one", run.log)

    again = run.start(2, asked_by="dave")

    assert again is not None and run.rows()[1]["round"] == 2, "the round it had, not the next"


def test_with_no_reviewer_the_subject_says_what_to_do(run):
    run.name_reviewers([])

    with pytest.raises(review_run.ReviewError, match=re.escape(run.subject.no_reviewer)):
        run.start(1)


def test_collect_records_the_findings_and_takes_the_subjects_step_with_them(run, loud, writer):
    first = run.start(1)
    found = [{"blocking": True, "body": "The order is wrong."}, {"blocking": False, "body": "Say why."}]

    collected, stepped = run.ends(first, {"verdict": "changes", "summary": "Two problems.", "findings": found})

    assert collected["state"] == "done" and [f["id"] for f in collected["findings"]] == [run.id(1, 1), run.id(1, 2)]
    assert collected["findings"][0]["says"] == "The order is wrong.", "the next review reads the reviewer's own"
    assert not any(key.startswith("shown_") for f in collected["findings"] for key in f), "no pass over the evidence"
    [shown, _] = review_run.served(collected["findings"])
    assert shown["says"] == "The order is wrong.", "and so does a page"
    assert collected["summary"] == "TWO PROBLEMS.", "the summary goes through the writing pass"
    assert stepped == [collected], "the subject's step gets what was collected, once"
    assert run.rows()[0]["findings"] == collected["findings"]
    assert run.events.events[-1] == (
        review_run.finished(run.subject),
        {"goal_id": run.goal["id"], "version": run.v(1), "round": 1, "state": "done", "findings": 2, "blocking": 1},
    )

    # The next version's review is round 2, shown the open findings, and says which it now finds fixed.
    second = run.start(2)
    assert run.id(1, 1) in second["description"] and run.id(1, 2) in second["description"]
    previous = [{"id": run.id(1, 1), "fixed": True}, {"id": run.id(1, 2), "fixed": False}]
    run.ends(second, {"verdict": "clean", "summary": "", "findings": [], "previous": previous})
    rows = run.rows()
    assert [f["status"] for f in rows[0]["findings"]] == ["fixed", "open"]
    assert (rows[1]["round"], rows[1]["state"]) == (2, "done")


def test_each_new_finding_opens_with_plain_lines_written_once_for_the_goals_owner_from_its_evidence(run, writer):
    found = [{"body": "The order is wrong in `renew_one`."}, {"blocking": False, "body": "Say why."}]

    collected, _ = run.ends(run.start(1), {"summary": "", "findings": found})

    assert collected is not None and writer.await_count == 2, "one call for each finding, and none for its evidence"
    assert all(PLAIN.items() <= f.items() and f["plain_ok"] is True for f in run.rows()[0]["findings"])
    review = review_run.current(run.subject, run.goal["id"])
    assert review is not None
    assert {k: review["findings"][0][k] for k in PLAIN} == PLAIN and review["findings"][0]["plain_ok"] is True
    assert review["findings"][0]["says"] == found[0]["body"], "with the evidence whole"
    asked = [call.args for call in writer.await_args_list]
    assert all(work == Work.for_goal(run.goal) for work, *_ in asked)
    assert all(f"A reviewer read a {run.subject.noun} " in str(system) for _, _, _, system, *_ in asked)
    assert any(found[0]["body"] in str(prompt) for *_, prompt, _ in asked), "written from the evidence"


def test_a_problem_a_later_review_says_is_still_open_is_that_finding_and_adds_none(run):
    """2026-12-28: a document's second review recorded "Still open from d1-1." as a finding of its own, so the goal's
    page counted one problem twice."""
    first = run.start(1)
    run.ends(first, {"summary": "", "findings": [{"body": "The order is wrong."}, {"body": "It names no owner."}]})
    again = {"body": f"Still open from {run.id(1, 1)}. The order is wrong in step 2."}

    second = run.start(2)
    # Its word on the finding in `previous` is the other way, and the finding it recorded decides.
    previous = [{"id": run.id(1, 1), "fixed": True}, {"id": run.id(1, 2), "fixed": True}]
    found = {"verdict": "changes", "summary": "", "findings": [again, {"body": "New."}], "previous": previous}
    collected, stepped = run.ends(second, found)

    rows = run.rows()
    assert [(f["id"], f["status"]) for f in rows[0]["findings"]] == [(run.id(1, 1), "open"), (run.id(1, 2), "fixed")]
    assert [f["id"] for f in rows[1]["findings"]] == [run.id(2, 2)], "the second review adds the new one alone"
    assert rows[0]["findings"][0]["says"] == "The order is wrong in step 2.", "as the newest review puts it"
    assert [f["id"] for f in review_run.open_blocking(run.subject, run.goal["id"])] == [run.id(1, 1), run.id(2, 2)]
    ended = run.events.events[-1][1]
    assert (ended["findings"], ended["blocking"]) == (1, 1), "the event counts what this review was first to find"
    assert stepped == [collected]
    assert [f["id"] for f in collected["findings"]] == [run.id(2, 2), run.id(1, 1)], (
        "its step gets what it raised again"
    )

    # The id the second review gave it still names it, for a later review and for what settles it.
    third = run.start(3, asked_by="dave")
    run.ends(third, {"summary": "", "findings": [{"body": f"Still open from `{run.id(2, 1)}`: say it."}]})
    assert [f["id"] for f in review_run.open_blocking(run.subject, run.goal["id"])] == [run.id(1, 1), run.id(2, 2)]
    assert review_run.settle(run.subject, run.goal["id"], [run.id(3, 1)], review_run.DISMISSED) == 1
    assert [f["id"] for f in review_run.open_blocking(run.subject, run.goal["id"])] == [run.id(2, 2)]


def test_a_repeat_a_canceled_review_recorded_adds_none(run):
    first = run.start(1)
    run.ends(first, {"summary": "", "findings": [{"body": "The order is wrong."}]})
    second = run.start(2)
    again = {"summary": "", "findings": [{"body": f"Still open from {run.id(1, 1)}. Step 2 too."}]}
    run.events.emit("review_submitted", again, task_id=second["id"])

    row = review_run.cancel(run.subject, run.goal["id"], run.tasks, run.log, "dave", "edited")

    assert row is not None and row["findings"] == [] and run.events.events[-1][1]["findings"] == 0
    assert [f["says"] for f in review_run.findings_of(run.rows())] == ["Step 2 too."]

    # The review asked for again keeps the canceled one's round, so its first finding has the id the repeat had. The
    # id is then that finding's alone: a fix that settles it leaves the earlier one open.
    third = run.start(2, asked_by="dave")
    run.ends(third, {"summary": "", "findings": [{"body": "The limit is never checked."}]})
    earlier, new = review_run.findings_of(run.rows())
    assert (earlier["id"], new["id"], new["says"]) == (run.id(1, 1), run.id(2, 1), "The limit is never checked.")
    assert review_run.ids_of(earlier) == {run.id(1, 1)}

    assert review_run.settle(run.subject, run.goal["id"], [run.id(2, 1)], review_run.REVISED) == 1
    assert [f["status"] for f in review_run.findings_of(run.rows())] == [review_run.OPEN, review_run.REVISED]


def test_a_repeat_stored_before_the_rule_counts_once_and_never_opens_a_settled_finding(run):
    """The rows of 2026-12-28 hold the repeat as a finding of its own, and no one rewrites them."""
    first = run.start(1)
    run.ends(first, {"summary": "", "findings": [{"body": "The order is wrong."}]})
    second = run.start(2)
    run.ends(second, {"summary": "", "findings": [{"body": "Step 2 too."}]})
    goal_id = run.goal["id"]
    stored = {**run.rows()[1]["findings"][0], "says": f"Still open from {run.id(1, 1)}. Step 2 too."}
    review_run.write(run.subject, goal_id, run.v(2), findings=[stored])

    assert [f["id"] for f in review_run.open_blocking(run.subject, goal_id)] == [run.id(1, 1)]
    review = review_run.current(run.subject, goal_id)
    assert review is not None and review["counts"]["found"] == review["counts"]["open"] == 1

    review_run.settle(run.subject, goal_id, [run.id(1, 1)], review_run.REVISED)
    assert review_run.open_blocking(run.subject, goal_id) == [], "the stored repeat does not open it again"


@pytest.mark.parametrize(
    ("says", "repeats"),
    [
        ("Still open from d1-1. The route is not in Paths.", True),
        ("still open from `d1-1`: the route is not in Paths.", True),
        ("Still open from d1-1", True),
        ("Still open from d1-1 and d1-2. Neither is settled.", False),
        ("Still open from d4-9. No review found it.", False),
        ("The route is still open from d1-1.", False),
        ("d1-1 asked who may export. The new text says who, and not when.", False),
        ("Still open from the first review.", False),
    ],
)
def test_only_a_finding_that_opens_by_saying_an_earlier_one_is_still_open_repeats_it(says: str, repeats: bool) -> None:
    earlier = [{"id": f"d1-{n}", "says": f"Problem {n}.", "change": "", "status": "open"} for n in (1, 2)]
    later = {"id": "d2-1", "says": says, "change": "", "status": "open"}

    first, second = review_run.once([{"version": "a", "findings": earlier}, {"version": "b", "findings": [later]}])

    assert second["findings"] == ([] if repeats else [later])
    assert [review_run.ids_of(f) for f in first["findings"]] == [{"d1-1", "d2-1"} if repeats else {"d1-1"}, {"d1-2"}]


def test_what_a_repeat_leaves_out_stays_as_the_earlier_finding_said_it_and_a_dismissed_one_stays_dismissed() -> None:
    asked = {"id": "d1-1", "says": "Who?", "change": "A or B?", "asks": True, "line": 3, "status": "open"}
    dismissed = {**asked, "id": "d1-2", "status": "dismissed"}
    settles = {**asked, "id": "d1-3"}
    later = [
        {"id": "d2-1", "says": "Still open from d1-1.", "change": "", "asks": False, "line": 9, "status": "open"},
        {**asked, "id": "d2-2", "says": "Still open from d1-2. Who?", "line": 9},
        {"id": "d2-3", "says": "Still open from d1-3.", "change": "Say A.", "asks": False, "line": 9, "status": "open"},
    ]

    first, _ = review_run.once(
        [{"version": "a", "findings": [asked, dismissed, settles]}, {"version": "b", "findings": later}]
    )

    assert first["findings"][0] == {**asked, "repeats": ["d2-1"]}
    assert (first["findings"][1]["status"], first["findings"][1]["line"]) == ("dismissed", 9)
    # Only a new fix: the earlier finding's words stay, with that fix, about the version the later review read.
    settled = {"change": "Say A.", "asks": False, "line": 9, "repeats": ["d2-3"], "version": "b"}
    assert first["findings"][2] == {**settles, **settled}


LINES = {**PLAIN, "plain_ok": True}
CHOICES = {
    "options": [{"answer": "A", "changes": "One.", "keeps": True}, {"answer": "B", "changes": "Two.", "keeps": False}],
    "recommended": 1,
    "recommended_why": "Nobody loses a record.",
}
# The same answers, with the other one the best and why.
OTHER = {**CHOICES, "recommended": 2, "recommended_why": "It ships this week."}


@pytest.mark.parametrize(
    ("later", "kept"),
    [
        ({"plain_ok": False}, {**LINES, **CHOICES}),
        ({"problem": "It got worse.", "plain_ok": False}, {"problem": "It got worse.", "plain_ok": False, **CHOICES}),
        ({"options": CHOICES["options"][::-1]}, {**LINES, "options": CHOICES["options"][::-1]}),
        (OTHER, {**LINES, **OTHER}),
        # New evidence with no lines of its own: the earlier lines would say what the finding no longer does, so the
        # card opens on the evidence. The earlier answers stay only for the earlier question.
        ({"change": "Say A.", "asks": False}, {"change": "Say A.", "asks": False}),
        (
            {"says": "Still open from d1-1. It needs C now.", "change": "Use C.", "asks": False, "plain_ok": False},
            {"change": "Use C.", "asks": False, "plain_ok": False},
        ),
        (
            {"says": "Still open from d1-1. C is possible too.", "change": "A, B or C?", "asks": True},
            {"change": "A, B or C?"},
        ),
        ({"says": "Still open from d1-1. Step 2 too.", "plain_ok": False}, {"plain_ok": False, **CHOICES}),
        (
            {"says": "Still open from d1-1. Step 2 too.", **LINES, "problem": "Step 2 has it too."},
            {**LINES, "problem": "Step 2 has it too.", **CHOICES},
        ),
    ],
    ids=[
        "none of either",
        "its own lines",
        "its own answers",
        "its own best answer and why",
        "a fix, so no question",
        "a new fix and no lines",
        "a new question and no answers",
        "new words for the same question",
        "new words with their lines",
    ],
)
def test_a_repeats_lines_and_answers_are_the_later_reviews_and_the_earlier_ones_stay_only_while_they_fit(
    later: dict, kept: dict
) -> None:
    said = {"id": "d1-1", "says": "Who?", "change": "A or B?", "asks": True, "status": "open"}
    again = {"id": "d2-1", "says": "Still open from d1-1.", "change": "", "asks": False, "status": "open", **later}

    first, _ = review_run.once(
        [{"version": "a", "findings": [{**said, **LINES, **CHOICES}]}, {"version": "b", "findings": [again]}]
    )

    [finding] = first["findings"]
    together = (*review_run.LINES, *review_run.CHOICES, "change", "asks")
    assert {k: finding[k] for k in together if k in finding} == {"change": "A or B?", "asks": True, **kept}


def test_a_finding_that_only_says_an_earlier_one_is_still_open_asks_for_no_lines(run, writer):
    run.ends(run.start(1), {"summary": "", "findings": [{"body": "The order is wrong."}]})
    writer.reset_mock()

    run.ends(run.start(2), {"summary": "", "findings": [{"body": f"Still open from {run.id(1, 1)}."}]})

    writer.assert_not_awaited()
    [finding] = [f for row in run.rows() for f in row["findings"]]
    assert PLAIN.items() <= finding.items() and finding["repeats"] == [run.id(2, 1)]


@pytest.mark.parametrize("says", ["in `previous`", "as a finding", "in both"])
def test_an_earlier_finding_with_no_plain_lines_gets_them_once_a_later_review_says_it_is_still_open(
    run, writer, says: str
):
    """Its writer had not answered, or it is from before findings had lines. A later review brings no new words, so the
    lines come from the evidence the earlier one holds."""
    writer.side_effect = ai.AiError("The HTTP Gateway answered 503")
    evidence = "The order is wrong in step 4."
    run.ends(run.start(1), {"summary": "", "findings": [{"body": evidence}, {"body": "It names no owner."}]})
    assert not any(PLAIN.keys() & f.keys() for f in run.rows()[0]["findings"])
    writer.reset_mock(side_effect=True)

    previous = [{"id": run.id(1, 1), "fixed": False}, {"id": run.id(1, 2), "fixed": True}]
    again = [{"body": f"Still open from {run.id(1, 1)}."}]
    review = {"summary": "", "findings": again if says != "in `previous`" else []}
    collected, _ = run.ends(run.start(2), {**review, "previous": previous if says != "as a finding" else []})

    writer.assert_awaited_once()
    assert evidence in str(writer.await_args_list[-1].args[4]), "one call, from the earlier finding's evidence"
    first, second = run.rows()[0]["findings"]
    assert PLAIN.items() <= first.items() and first["plain_ok"] is True and first["says"] == evidence
    assert not PLAIN.keys() & second.keys(), "the later review said nothing of it, or that it is fixed"
    assert run.rows()[1]["findings"] == [] and collected is not None


def test_a_finding_keeps_every_sentence_the_reviewer_wrote(run):
    """2026-12-28: a question that named code with no code marks was left out whole, so the page showed no question.
    An operator's text leaves out such a sentence (said.checked), and a finding shows as its reviewer wrote it."""
    says = "The route is outside Paths. Should POST /v1/tasks take messages, or name its task_type?"
    assert said.checked(says) == "The route is outside Paths."

    collected, _ = run.ends(run.start(1), {"summary": "", "findings": [{"body": says}]})

    assert collected is not None and collected["findings"][0]["says"] == says
    shown = review_run.current(run.subject, run.goal["id"])
    assert shown is not None and shown["findings"][0]["says"] == says


def test_a_finding_stored_with_a_cut_down_checked_text_shows_the_reviewers_own_words_with_credentials_redacted(
    monkeypatch,
):
    """2026-12-28: the goal's page showed two of a finding's four sentences, since it read the checked text stored
    beside the reviewer's words."""
    token = "ghp_" + "a1B2" * 9
    says = (
        f"The `action` input takes four values. The test on line 66 sends {token}. It cannot pass both ways. Pick one."
    )
    cut = {"id": "d1-1", "says": says, "shown_says": "It cannot pass both ways.", "change": "Who?", "shown_change": ""}
    monkeypatch.setattr(credentials, "enabled", lambda: False)
    assert review_run.served([cut]) == [{"id": "d1-1", "says": says, "change": "Who?"}]

    monkeypatch.setattr(credentials, "enabled", lambda: True)
    now = {"id": "d2-1", "says": says, "change": "", "options": [{"answer": f"Drop {token}"}]}
    old, new = review_run.served([cut, now])
    assert old["says"] == new["says"] == says.replace(token, "[redacted]")
    assert new["options"] == [{"answer": "Drop [redacted]"}], "every text of it, an answer's too"
    assert cut["shown_says"] == "It cannot pass both ways.", "what is stored stays as it was"


def test_the_next_review_is_shown_only_the_findings_still_open_or_revised(run):
    first = run.start(1)
    run.ends(first, {"summary": "", "findings": [{"body": "A."}, {"body": "B."}, {"body": "C."}, {"body": "D."}]})
    goal_id = run.goal["id"]
    review_run.settle(run.subject, goal_id, [run.id(1, 2)], review_run.REVISED)
    review_run.settle(run.subject, goal_id, [run.id(1, 3)], review_run.FIXED)
    review_run.settle(run.subject, goal_id, [run.id(1, 4)], review_run.DISMISSED)

    second = run.start(2)

    shown = re.findall(rf"\b{run.mark}1-\d\b", second["description"])
    assert sorted(set(shown)) == [run.id(1, 1), run.id(1, 2)]


def test_a_run_that_recorded_nothing_is_never_a_clean_review_and_takes_no_step(run):
    task = run.start(1)

    assert asyncio.run(review_run.collect(run.subject, run.goal, run.tasks, run.log)) is None, "its run goes on"
    collected, stepped = run.ends(task, None, status="failed")

    assert collected is not None and collected["state"] == "failed" and stepped == []
    assert run.rows()[0]["state"] == "failed"
    assert run.events.events[-1][1] == {
        "goal_id": run.goal["id"],
        "version": run.v(1),
        "round": 1,
        "state": "failed",
        "findings": 0,
        "blocking": 0,
    }


def test_a_ready_task_has_ended_and_its_review_is_collected(run):
    """A run that ended waiting on a person (ready) recorded what it found."""
    task = run.start(1)

    collected, stepped = run.ends(task, {"summary": "", "findings": [{"body": "Wrong."}]}, status="ready")

    assert collected["state"] == "partial" and len(collected["findings"]) == 1 and stepped == [collected]


def test_cancel_ends_the_running_review_and_keeps_what_it_recorded(run):
    task = run.start(1)
    run.events.emit(
        "review_submitted", {"summary": "One problem.", "findings": [{"body": "Wrong."}]}, task_id=task["id"]
    )

    row = review_run.cancel(run.subject, run.goal["id"], run.tasks, run.log, "dave", "edited")

    assert row is not None
    assert run.tasks.tasks[task["id"]]["status"] == "canceled"
    assert row["state"] == "canceled" and row["summary"] == "One problem." and row["findings"][0]["id"] == run.id(1, 1)
    assert run.rows()[0]["state"] == "canceled"
    assert (
        run.events.events[-1][0] == review_run.finished(run.subject) and run.events.events[-1][1]["state"] == "canceled"
    )
    assert run.last()["actor"] == "dave"
    assert review_run.cancel(run.subject, run.goal["id"], run.tasks, run.log, "dave", "again") is None


def test_standing_current_and_groups_say_where_the_review_stands_and_what_it_found(run, loud):
    item = run.item(1)
    stands = lambda: review_run.standing(run.rows(), item["version"])  # noqa: E731
    assert stands() == review_run.NONE and review_run.standing([]) == review_run.NONE
    assert review_run.current(run.subject, run.goal["id"]) is None

    task = run.start(item)
    assert stands() == review_run.RUNNING
    run.ends(task, {"summary": "Two.", "findings": [{"body": "Wrong."}, {"blocking": False, "body": "Say why."}]})

    assert stands() == review_run.BLOCKED and review_run.standing(run.rows()) == review_run.BLOCKED, "the newest"
    review = review_run.current(run.subject, run.goal["id"])
    assert review is not None
    assert (review["reviewer"], review["model"], review["rounds"], review["state"]) == (FIRST, "m", 1, "done")
    assert review["counts"] == {"found": 2, "fixed": 0, "open": 1, "advice": 1, "dismissed": 0}
    assert review["groups"] == {"blocking": [run.id(1, 1)], "advice": [run.id(1, 2)], "fixed": [], "dismissed": []}
    assert review["findings"][0]["says"] == "Wrong." and review["summary"] == "TWO.", "as served"
    assert [f["id"] for f in review_run.open_blocking(run.subject, run.goal["id"])] == [run.id(1, 1)]

    assert review_run.settle(run.subject, run.goal["id"], [run.id(1, 1)], review_run.DISMISSED) == 1
    assert review_run.settle(run.subject, run.goal["id"], [run.id(1, 1)], review_run.DISMISSED) == 0, "it was already"
    review_run.settle(run.subject, run.goal["id"], [run.id(1, 2)], review_run.REVISED)
    assert stands() == review_run.PASSED, "nothing that blocks is open"
    review = review_run.current(run.subject, run.goal["id"])
    assert review is not None
    assert review["groups"] == {"blocking": [], "advice": [], "fixed": [run.id(1, 2)], "dismissed": [run.id(1, 1)]}
    assert review_run.open_blocking(run.subject, run.goal["id"]) == []


def test_the_planners_review_is_held_to_what_planning_may_spend_unasked_and_a_persons_is_not(run, monkeypatch):
    monkeypatch.setattr(
        planning_spend,
        "refusal",
        lambda goal, config, tasks, events, again: f"planning has spent $12. {again} starts the count again",
    )

    with pytest.raises(
        review_run.ReviewError, match=f"the {run.subject.noun} was not reviewed: planning has spent"
    ) as err:
        run.start(1)
    assert f"{run.subject.restarts} starts the count again" in str(err.value), "the subject's own button"
    assert run.rows() == []
    assert run.start(1, asked_by="dave") is not None, "a person's asking is theirs to pay for"


def test_planning_counts_what_a_review_the_planner_started_spent_and_not_what_a_persons_did(run):
    assert ("plan-review", "plan_review_started") in planning_spend.REVIEWS, "the plan registered its own"
    assert set(planning_spend.REQUESTS) == {
        "plan_requested",
        "plan_review_started",
        "document_review_started",
        "note_review_started",
    }
    spent = lambda: planning_spend.unasked(run.goal["id"], run.tasks, run.events)  # noqa: E731

    planners = run.start(1)
    run.events.emit("attempt_finished", {"spent_usd": "1.25"}, task_id=planners["id"])
    assert spent() == Decimal("1.25"), "the planner's own review is held to what planning may spend unasked"
    run.ends(planners, {"summary": "", "findings": []})

    persons = run.start(2, asked_by="dave")
    run.events.emit("attempt_finished", {"spent_usd": "2.00"}, task_id=persons["id"])
    assert spent() == 0, "a person's asking is theirs, and starts the count again"
    assert planning_spend.is_unasked(planners) and not planning_spend.is_unasked(persons), "by the ref alone too"


def test_a_prompt_that_leaves_out_the_skill_starts_no_review(run, monkeypatch):
    monkeypatch.setattr(run.subject, "prompt", lambda goal, item, read, earlier, skill: "Review this.")

    with pytest.raises(review_run.ReviewError, match=f"leaves out the {run.subject.skill} skill"):
        run.start(1)
    assert run.rows() == [] and not [t for t in run.tasks.tasks.values() if t["external_ref"] == run.ref(1)]


def _recorded_first(run: Run, task_id: str, state: str) -> None:
    """Another start of the version records its review first, between this start's check and its record."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            f"INSERT INTO planner.{run.subject.table} (goal_id, version, round, task_id, reviewer, state) "
            "VALUES (%s, %s, 1, %s, %s, %s)",
            (run.goal["id"], run.v(1), task_id, FIRST, state),
        )


@pytest.mark.parametrize("state", ["running", "done"])
def test_a_start_another_start_overtook_records_nothing_and_cancels_its_task(run, monkeypatch, state):
    reads = run.subject.reads
    monkeypatch.setattr(run.subject, "reads", lambda g: _recorded_first(run, "t-other", state) or reads(g))

    assert run.start(1) is None

    [made] = [t for t in run.tasks.tasks.values() if t["external_ref"] == run.ref(1)]
    assert made["status"] == "canceled", "its findings would go nowhere"
    assert review_run.started(run.subject) not in run.events.types()
    [row] = run.rows()
    assert (row["task_id"], row["state"]) == ("t-other", state), "the review recorded first is left as it is"


def test_a_start_that_was_given_the_running_reviews_own_task_leaves_it_running(run, monkeypatch):
    """The task service gives back the task an external ref already names: two starts of one review share it."""
    reads = run.subject.reads

    def first(g: dict) -> Any:
        task = run.tasks.create(external_ref=run.ref(1), goal_id=g["id"])
        _recorded_first(run, task["id"], "running")
        return reads(g)

    monkeypatch.setattr(run.subject, "reads", first)

    assert run.start(1) is None
    [made] = [t for t in run.tasks.tasks.values() if t["external_ref"] == run.ref(1)]
    assert made["status"] == "queued" and review_run.started(run.subject) not in run.events.types()


def test_a_person_has_a_finished_version_reviewed_again_only_where_the_subject_allows_it(run):
    first = run.start(1)
    found = [{"body": "The order is wrong."}, {"blocking": False, "body": "Say why."}]
    run.ends(first, {"summary": "Two.", "findings": found})
    review_run.settle(run.subject, run.goal["id"], [run.id(1, 2)], review_run.DISMISSED)
    before = run.rows()

    assert run.start(1) is None, "the planner reviews a version once"
    again = run.start(1, asked_by="dave")

    if not run.again:
        assert again is None and run.rows() == before, "the finished review is left as it is"
        return
    assert again["external_ref"] == f"{run.ref(1, asked=True)}:round-2:after-{first['id']}"
    shown = re.findall(rf"\b{run.mark}1-\d\b", again["description"])
    assert set(shown) == {run.id(1, 1)}, "shown its own open findings, not the dismissed"
    [row] = run.rows()
    assert (row["round"], row["state"], row["task_id"]) == (2, "running", again["id"])
    assert [f["id"] for f in row["findings"]] == [run.id(1, 1), run.id(1, 2)], "its earlier round's findings stay"
    assert run.events.events[-1][1]["round"] == 2 and run.last()["actor"] == "dave"

    previous = [{"id": run.id(1, 1), "fixed": True}]
    collected, stepped = run.ends(again, {"summary": "", "findings": [{"body": "New."}], "previous": previous})
    assert [(f["id"], f["status"]) for f in collected["findings"]] == [
        (run.id(1, 1), "fixed"),
        (run.id(1, 2), "dismissed"),
        (run.id(2, 1), "open"),
    ]
    assert run.rows()[0]["findings"] == collected["findings"] and stepped == [collected]
    assert run.events.events[-1][1] == {
        "goal_id": run.goal["id"],
        "version": run.v(1),
        "round": 2,
        "state": "done",
        "findings": 1,
        "blocking": 1,
    }, "the round's own findings"


def test_rounds_and_earlier_findings_are_this_run_of_reviews_own(world, registered):  # noqa: F811
    """A run of reviews starts again where the subject says (this_run): a review before it is no round of this
    one, and the reviewer's word on an earlier finding does not reach it."""
    client, events, _, tasks = world
    goal, log = _goal(client, _feature(client, autonomy="ask")), CheckedEvents(events)
    first = asyncio.run(review_run.start(registered, goal, {"version": 1, "text": "Notes."}, tasks, log))
    assert first is not None
    events.emit("review_submitted", {"summary": "", "findings": [{"body": "Old."}]}, task_id=first["id"])
    first["status"] = "closed"
    asyncio.run(review_run.collect(registered, goal, tasks, log))
    registered.since = 2

    second = asyncio.run(review_run.start(registered, goal, {"version": 2, "text": "Notes."}, tasks, log))
    assert second is not None
    assert review_run.rows(registered, goal["id"])[-1]["round"] == 1, (
        "counted over this run's reviews, not every review"
    )
    assert second["description"].endswith("Earlier: "), "the review before this run is not shown"
    previous = [{"id": "n1-1", "fixed": True}]
    events.emit("review_submitted", {"summary": "", "findings": [], "previous": previous}, task_id=second["id"])
    second["status"] = "closed"
    asyncio.run(review_run.collect(registered, goal, tasks, log))

    assert review_run.rows(registered, goal["id"])[0]["findings"][0]["status"] == "open", (
        "a row outside this run is left"
    )


ANSWERED = {"option": 1, "words": "", "by": "person", "who": "dave", "round": 1, "at": "2026-12-28T10:00:00+00:00"}


def _question(run, **more: Any) -> str:
    """The id of an open question of the subject's first review, stored as a review that asks one stores it."""
    run.ends(run.start(1), {"summary": "", "findings": [{"body": "It names no owner."}, {"body": "The order is off."}]})
    first, other = run.rows()[0]["findings"]
    question = {**first, "asks": True, "change": "A or B?", **CHOICES, **more}
    review_run.write(run.subject, run.goal["id"], run.v(1), findings=[question, other])
    return run.id(1, 1)


def test_an_answer_is_kept_on_its_question_and_the_first_one_stands(run):
    question, goal_id = _question(run), run.goal["id"]
    assert [f["id"] for f in review_run.asked(review_run.findings_of(run.rows()))] == [question]

    assert review_run.answer(run.subject, goal_id, question, ANSWERED)

    first, other = review_run.findings_of(run.rows())
    assert first["answer"] == ANSWERED and first["status"] == "open", "what applies it settles it"
    assert (review_run.asked([first]), review_run.answered([first])) == ([], [first])
    assert not review_run.answer(run.subject, goal_id, question, {**ANSWERED, "option": 2}), "it has an answer"
    assert not review_run.answer(run.subject, goal_id, other["id"], ANSWERED), "a finding with a fix asks nothing"
    assert not review_run.answer(run.subject, goal_id, run.id(9, 9), ANSWERED)
    assert review_run.findings_of(run.rows()) == [first, other]


@pytest.mark.parametrize("says", ["in `previous`", "as a finding", "as a finding `previous` calls fixed"])
@pytest.mark.parametrize("applied", [True, False])
def test_a_question_still_open_after_its_answer_was_written_in_is_asked_again(run, applied: bool, says: str):
    question, goal_id = _question(run), run.goal["id"]
    review_run.answer(run.subject, goal_id, question, ANSWERED)
    if applied:
        review_run.settle(run.subject, goal_id, [question], review_run.REVISED)

    previous = [] if says == "as a finding" else [{"id": question, "fixed": says.endswith("fixed")}]
    findings = [] if says == "in `previous`" else [{"body": f"Still open from {question}."}]
    run.ends(run.start(2, asked_by="dave"), {"summary": "", "findings": findings, "previous": previous})

    [held] = [f for f in review_run.findings_of(run.rows()) if f["id"] == question]
    assert held["status"] == "open"
    assert held.get("answer") == (None if applied else ANSWERED), "an answer no one has applied yet still stands"


@pytest.mark.parametrize(
    ("unclear", "offered"),
    [
        ({}, CHOICES),
        ({"option": None, "words": " "}, CHOICES),
        ({"option": 3, "words": ""}, CHOICES),
        ({"option": 0, "words": "A"}, CHOICES),
        (ANSWERED, {}),
    ],
    ids=["empty", "no words", "an option it does not offer", "option 0", "an option of a question that offers none"],
)
def test_a_record_that_gives_no_clear_answer_leaves_its_question_open(unclear: dict, offered: dict):
    question = {"id": "d1-1", "says": "Who?", "change": "A or B?", "asks": True, "status": "open", **offered}
    held = {**question, "answer": unclear}

    assert (review_run.asked([held]), review_run.answered([held])) == ([held], [])
    assert review_run.answered([{**question, "answer": {"option": None, "words": "B."}}]), "a clear one answers it"


TYPED = {**ANSWERED, "option": None, "words": "A."}
IN_WORDS = {**ANSWERED, "option": None, "words": "A. One."}


def _asked_again(given: dict, status: str = "open", **later: Any) -> dict:
    """An answered question of this status, as it reads once a later review said it is still open, with these fields."""
    asked = {"id": "d1-1", "says": "Who?", "change": "A or B?", "asks": True, "status": status, "answer": given}
    again = {"id": "d2-1", "says": "Still open from d1-1.", "change": "", "asks": False, "status": "open"}
    rows = [
        {"version": "a", "findings": [{**asked, **LINES, **CHOICES}]},
        {"version": "b", "findings": [again | later]},
    ]
    return review_run.once(rows)[0]["findings"][0]


# What a later review may bring with a question it says is still open, and whether its answers are the earlier ones.
RESTATED = [
    ({}, True),
    ({"says": "Still open from d1-1. Step 2 too."}, True),
    ({**LINES, "problem": "It got worse."}, True),
    ({"options": CHOICES["options"], "recommended": 2}, True),
    ({"options": CHOICES["options"][::-1], "recommended": 1}, False),
    ({"change": "C or D?", "asks": True, "options": [{"answer": "C", "changes": "Three.", "keeps": True}]}, True),
    ({"change": "A, B or C?", "asks": True}, True),
]


@pytest.mark.parametrize(
    ("later", "same_answers"),
    RESTATED,
    ids=["nothing", "words", "lines", "the best one", "its answers turned round", "another question", "no answers"],
)
def test_an_answer_no_fix_has_written_stays_whatever_a_later_review_brings(later: dict, same_answers: bool):
    """2026-12-28: a person answered a question, and the review that ran next said it again with answers to pick from.
    Their answer was dropped, and the goal asked them again."""
    typed, picked = _asked_again(TYPED, **later), _asked_again(ANSWERED, **later)

    assert typed["answer"] == TYPED
    # A number stays only while it names the answer the person picked. Else what they picked stays, in its words.
    assert picked["answer"] == (ANSWERED if same_answers else IN_WORDS)
    for held in (typed, picked):
        assert (review_run.asked([held]), review_run.answered([held])) == ([], [held])
        assert held["change"] == "A or B?", "the fix is told the question in the words they answered"
    assert review_run.answer_of(picked) == "A. One.", "what the fix writes is what they picked"


@pytest.mark.parametrize("given", [TYPED, ANSWERED], ids=["typed", "picked"])
@pytest.mark.parametrize("status", ["revised", "fixed", "dismissed"])
def test_an_answer_a_fix_wrote_goes_once_a_later_review_says_the_question_is_still_open(given: dict, status: str):
    for later, _ in RESTATED:
        held = _asked_again(given, status, **later)
        assert "answer" not in held and held["status"] == ("dismissed" if status == "dismissed" else "open")


# What a later review may bring in place of the question a person answered.
BROUGHT = [
    {"says": "Still open from d1-1. It needs B.", "change": "Say B.", "asks": False, "line": 9},
    {"says": "Still open from d1-1.", "change": "Not A, then?", "asks": True, "line": 9},
]


@pytest.mark.parametrize("given", [TYPED, ANSWERED], ids=["typed", "picked"])
@pytest.mark.parametrize("brought", BROUGHT, ids=["a fix", "the question the other way round"])
def test_a_fix_or_a_question_a_later_review_brings_never_takes_the_place_of_what_a_person_answered(
    given: dict, brought: dict
):
    """A fix the later review chose would overrule their answer. A question it asks another way would turn the answer
    round: "yes" to "block guests?" is "no" to "allow guests?", and the fix is told the question beside the answer."""
    held = _asked_again(given, **brought)

    assert held == {**_asked_again(given), "repeats": ["d2-1"]}, "the question stays as they answered it"
    written = _asked_again(given, "revised", **brought)
    assert (written["change"], written["asks"], "answer" in written) == (brought["change"], brought["asks"], False), (
        "once a fix wrote the answer in, the finding is what the later review said"
    )


def test_settling_a_finding_leaves_an_earlier_runs_finding_of_the_same_id(world, registered):  # noqa: F811
    """A plan's rounds, and so its ids, start again after an operator's edit."""
    client, events, _, tasks = world
    goal, log = _goal(client, _feature(client, autonomy="ask")), CheckedEvents(events)
    for version in (1, 2):
        registered.since = version
        task = asyncio.run(review_run.start(registered, goal, {"version": version, "text": "Notes."}, tasks, log))
        assert task is not None
        events.emit("review_submitted", {"summary": "", "findings": [{"body": "Wrong."}]}, task_id=task["id"])
        task["status"] = "closed"
        asyncio.run(review_run.collect(registered, goal, tasks, log))
    assert [f["id"] for f in review_run.findings_of(review_run.rows(registered, goal["id"]))] == ["n1-1", "n1-1"]

    assert review_run.settle(registered, goal["id"], ["n1-1"], review_run.REVISED) == 1

    assert [f["status"] for f in review_run.findings_of(review_run.rows(registered, goal["id"]))] == ["open", "revised"]


def test_the_event_log_refuses_a_subjects_events_until_its_types_are_registered():
    with pytest.raises(event_store.RejectedEvent, match="unknown event type `note_review_started`"):
        CheckedEvents(Events()).emit("note_review_started", {"goal_id": "g-1"})


# The modules a subject's own code lives in: the review run imports none of them.
SUBJECT_MODULES = {"plan_review", "plans", "specs"}


def _reads_subject(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "subject" for n in ast.walk(node))


def asks_which_subject(source: str) -> list[str]:
    """Where code asks which subject it has: it imports a subject's module or a name from one, checks a type, or
    compares something that reads `subject`. Each as `line: what`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names = {*(node.module or "").split("."), *(alias.name for alias in node.names)}
            if names & SUBJECT_MODULES:
                found.append(f"{node.lineno}: imports from a subject's module")
        elif isinstance(node, ast.Import):
            if {part for alias in node.names for part in alias.name.split(".")} & SUBJECT_MODULES:
                found.append(f"{node.lineno}: imports a subject's module")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("isinstance", "type"):
            found.append(f"{node.lineno}: checks a type")
        elif isinstance(node, ast.Compare) and any(map(_reads_subject, [node.left, *node.comparators])):
            found.append(f"{node.lineno}: compares the subject")
        elif isinstance(node, ast.Match) and _reads_subject(node.subject):
            found.append(f"{node.lineno}: matches on the subject")
    return found


def test_the_review_run_never_asks_which_subject_it_has():
    assert asks_which_subject(inspect.getsource(review_run)) == []


@pytest.mark.parametrize(
    "asking",
    [
        "from meta_harness.planner.plan_review import PLAN",
        "from meta_harness.planner import plan_review",
        "from .plan_review import Plan",
        "import meta_harness.planner.plan_review",
        "import meta_harness.planner.plans as plans",
        "def f(subject):\n    return isinstance(subject, Plan)",
        "def f(subject):\n    return type(subject).__name__",
        "def f(subject):\n    return subject.noun == 'plan'",
        "def f(subject):\n    return subject is PLAN",
        "def f(subject):\n    return 'plan' in subject.ref",
        "def f(subject, x):\n    return x != subject.table",
        "def f(subject):\n    match subject.noun:\n        case 'plan':\n            return 1",
    ],
)
def test_the_guard_finds_each_way_of_asking_which_subject(asking: str):
    assert asks_which_subject(asking), asking


@pytest.mark.parametrize("subject", [plan_review.PLAN, document_review.DOCUMENT], ids=["plan", "document"])
def test_each_subjects_log_lines_keep_their_file_and_words(caplog, subject):
    """System health knows a problem by its logger, file and words (problems.signature)."""
    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        subject.log_runaway("g-1", "too many runs")
        subject.log_unread_task("g-1", "t-1", RuntimeError("down"))

    noun, where = subject.noun, f"{subject.noun}_review.py"
    assert [(r.name, r.levelname, r.msg, r.pathname.rsplit("/", 1)[-1]) for r in caplog.records] == [
        ("meta_harness.planner", "ERROR", f"goal %s: no {noun} review was started: %s", where),
        ("meta_harness.planner", "WARNING", f"goal %s: could not read its {noun} review's task %s: %s", where),
    ]


def test_a_documents_review_task_is_titled_as_the_run_service_knows_it():
    """The run service tells a document's review by its title (run_service/shared.py DOCUMENT_REVIEW_TITLE)."""
    goal = {"title": "Data export", "statement": "Let users export their data"}

    assert review_run.title(document_review.DOCUMENT, goal) == f"{DOCUMENT_REVIEW_TITLE}Data export"


def test_startup_checks_the_skill_and_the_line_of_every_registered_subject(monkeypatch):
    assert review_run.SUBJECTS[plan_review.PLAN.ref] is plan_review.PLAN
    review_run.check_settings()
    lost = Notes()
    lost.skill = "no-such-skill"
    monkeypatch.setitem(review_run.SUBJECTS, lost.ref, lost)
    with pytest.raises(RuntimeError, match="no-such-skill"):
        review_run.check_settings()
    monkeypatch.setitem(review_run.SUBJECTS, lost.ref, Notes())
    with pytest.raises(RuntimeError, match="no line says what a note review found"):
        review_run.check_settings()
    monkeypatch.setattr(review_run, "SUBJECTS", {})
    with pytest.raises(RuntimeError, match="no review subject is registered"):
        review_run.check_settings()


def test_starting_the_plans_review_reads_the_planning_configuration_twice_off_the_loop(world, monkeypatch):  # noqa: F811
    """Once for the review (review_run._decide), and once in plan_review.reviewers, which tests replace whole."""
    client, events, _, tasks = world
    goal = _feature(client, autonomy="ask", adversarial_review=True)
    plan = _planned(client, events, tasks, goal, [draft("store")])["plan"]
    fresh = _goal(client, goal)
    read, settings = [], planning.settings
    monkeypatch.setattr(planning, "settings", lambda: read.append(threading.current_thread()) or settings())

    task = asyncio.run(review_run.start(plan_review.PLAN, fresh, plan, tasks, events))

    assert task is not None and len(read) == 2
    assert threading.main_thread() not in read, "never on the event loop"


def _review(state: str = "done", found: int = 0, **more: Any) -> dict:
    """A review as review_run.current serves it, for its one line (said.review_line)."""
    counts = {"found": found, "fixed": 0, "open": 0, "advice": 0, "dismissed": 0, **more.pop("counts", {})}
    findings = [{"id": f"r1-{n}"} for n in range(found)]
    return {
        "state": state,
        "started": True,
        "summary": "",
        "version": 2,
        "findings": findings,
        "counts": counts,
        **more,
    }


def test_a_plan_reviews_line_says_what_it_found_and_one_that_failed_is_never_read_as_clean():
    line = lambda *args, **more: said.review_line("plan", _review(*args, **more), 2)  # noqa: E731

    assert line("running") == "A second model is reviewing the plan now."
    assert line("failed") == "The plan review did not finish, so this plan has not been reviewed."
    assert line("canceled") == "The plan review did not finish, so this plan has not been reviewed."
    assert line() == "The plan review looked for problems and found none."
    assert line("partial", 1, counts={"open": 1}) == (
        "The plan review found 1 problem: 0 fixed, 1 open. It stopped before it finished."
    )
    assert line("done", 4, counts={"fixed": 2, "open": 1}) == "The plan review found 4 problems: 2 fixed, 1 open."
    why = "no reviewer is configured. Add one to the task policy"
    assert line("failed", started=False, summary=why) == f"The plan review did not start: {why}."
    assert line("failed", started=False, summary=f"{why}.  ") == f"The plan review did not start: {why}."


def test_a_canceled_plan_review_says_which_version_it_read_and_claims_no_count_its_cards_contradict():
    earlier = _review("canceled", 1, version=1)

    assert (
        said.review_line("plan", earlier, 2)
        == "The plan review was canceled. It recorded 1 problem in version 1 of the plan."
    )
    assert (
        said.review_line("plan", {**earlier, "version": 2}, 2) == "The plan review was canceled. It recorded 1 problem."
    )


def test_a_document_reviews_line_says_what_blocks_and_has_no_line_for_a_canceled_one():
    line = lambda *args, **more: said.review_line("document", _review(*args, **more))  # noqa: E731

    assert line("running") == "Muxxy is reviewing the document now."
    assert line("failed") == "The review did not finish."
    assert line("canceled", 2) == "The review did not finish.", "the plan's canceled line is the plan's"
    assert line() == "The review looked for problems and found none."
    assert line("done", 2, counts={"open": 1, "advice": 1}) == (
        "The review found 2 problems: 1 that blocks, 1 suggestion, 0 fixed."
    )
    assert line("done", 3, counts={"open": 2, "fixed": 1}) == (
        "The review found 3 problems: 2 that block, 0 suggestions, 1 fixed."
    )
    assert line("failed", started=False, summary="the document could not be read") == (
        "The review did not start: the document could not be read."
    )


def test_a_fixs_line_says_where_it_stands_and_nothing_once_it_ended():
    fix = {
        "state": "running",
        "repo": "o/r",
        "path": "docs/exports.md",
        "new": True,
        "pr_url": "https://github.com/o/r/pull/12",
    }

    assert said.fix_line(fix) == (
        "Muxxy fixed the document in a new file, docs/exports.md in o/r, and its pull request is open."
    )
    assert (
        said.fix_line({**fix, "new": False, "pr_url": None})
        == "Muxxy is fixing the document in docs/exports.md in o/r."
    )
    assert said.fix_line({**fix, "state": "filing", "new": False}) == (
        "Muxxy is filing the issue that fixes the document in docs/exports.md in o/r."
    )
    assert (
        said.fix_line({**fix, "state": "landed", "new": False})
        == "The fix of the document in docs/exports.md in o/r merged."
    )
    assert said.fix_line({**fix, "state": "ended"}) == ""
