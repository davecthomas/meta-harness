"""One review run for every review the planner starts (review_run.py). The shared tests run over each subject `run`
gives: a stand-in, Notes, and the plan (plan_review.PLAN)."""

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import inspect
import logging
import re
import threading
from typing import Any
import uuid

import pytest
from psycopg.rows import dict_row

from meta_harness import db, outbound
from meta_harness.events import store as event_store
from meta_harness.events import types as event_types
from meta_harness.planner import plan_review, planning, planning_spend, review_run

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
    ref = "note-review"
    started, finished = "note_review_started", "note_review_finished"
    no_reviewer = "no reviewer is set for notes. Add one to the notes' reviewers"
    written_fields: tuple[str, ...] = ("says",)
    reviews_again = True
    restarts = "Review again on the notes' page"

    def __init__(self, since: int = 0) -> None:
        self.named = [FIRST, SECOND]
        self.since = since

    def rows(self, goal_id: str) -> list[dict]:
        with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {review_run.COLUMNS} FROM planner.plan_review WHERE goal_id = %s ORDER BY version", (goal_id,)
            )
            return [review_run.as_read(r) for r in cur.fetchall()]

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        return [r for r in found if r["version"] >= self.since]

    def version(self, item: dict) -> Any:
        return item["version"]

    def saved_at(self, item: dict) -> str:
        return str(item.get("saved_at") or "")

    def may_review(self, goal: dict, item: dict, asked_by: str | None) -> bool:
        return bool(item.get("text"))

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any] | None) -> bool:
        return len(found) < 2

    def reviewers(self, config: dict[str, Any]) -> list[str]:
        return self.named

    def limit(self, config: dict[str, Any]) -> Any:
        return "3.50"

    def title(self, goal: dict) -> str:
        return f"Review the notes: {goal['statement']}"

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
                "status": review_run.OPEN,
            }
            for n, raw in enumerate(review.get("findings") or [], start=1)
        ]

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
    return review_run.register(Notes())


@pytest.fixture
def loud(monkeypatch) -> None:
    """A writing pass that upper-cases what it is given, so a test sees which texts went through it."""

    async def prepare(text: str, where: Any) -> str:
        return text.upper()

    monkeypatch.setattr(outbound, "prepare", prepare)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Run:
    """One subject's review run in a test: the subject, a goal whose versions it may review, how to make a version
    (item) and one it may not review (unreviewable), and the world."""

    def __init__(self, subject: Any, goal: dict, parts: tuple, **made: Any) -> None:
        self.subject, self.goal = subject, goal
        self.client, self.events, _, self.tasks = parts
        self.log = CheckedEvents(self.events)
        self.item, self.unreviewable, self.mark = made["item"], made["unreviewable"], made["mark"]
        self.name_reviewers = made["name_reviewers"]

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
        return self.subject.rows(self.goal["id"])

    def id(self, round_no: int, n: int) -> str:
        """The id the subject gives the nth finding of a round."""
        return f"{self.mark}{round_no}-{n}"

    def ref(self, version: int, asked: bool = False) -> str:
        return f"{self.subject.ref}{'-asked' if asked else ''}:{self.goal['id']}:{version}"

    def last(self) -> dict:
        """The event recorded last, with who it is recorded as."""
        return max(self.events.stored.values(), key=lambda e: e["position"])


@pytest.fixture(params=["notes", "plan"])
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
            item=lambda v: {"version": v, "text": "Notes.", "saved_at": _now()},
            unreviewable=lambda v: {"version": v, "text": ""},
            mark="n",
            name_reviewers=notes_by,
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
    )


def test_a_version_gets_one_read_only_task_that_pins_its_reviewers_in_order(run):
    task = run.start(1)

    assert task["external_ref"] == run.ref(1) and task["task_type"] == "plan"
    assert task["pin"] == f"{FIRST},{SECOND}"
    assert task["max_usd"] == str(run.subject.limit(planning.settings()))
    assert task["title"] == run.subject.title(run.goal) and task["goal_id"] == run.goal["id"]
    assert task["repo"] == run.goal["repos"][0] and task["acceptance_checks"] == []
    assert review_run.skill_text(run.subject) in task["description"], "the locked skill's text, in its prompt"
    [row] = run.rows()
    assert (row["version"], row["round"], row["state"], row["reviewer"]) == (1, 1, "running", FIRST)
    assert run.events.events[-1] == (
        run.subject.started,
        {"goal_id": run.goal["id"], "version": 1, "round": 1, "task_id": task["id"], "reviewer": FIRST},
    )
    assert run.last()["actor"] == "planner"
    assert run.start(1) is None, "reviewed once"


def test_the_subject_decides_whether_a_version_may_be_reviewed_and_is_owed_one(run):
    assert run.start(None) is None
    assert run.start(run.unreviewable(1)) is None, "may_review said no"
    for version in (1, 2):
        task = run.start(version)
        run.ends(task, {"verdict": "clean", "summary": "", "findings": []})
    assert run.start(3) is None, "owed no third"

    asked = run.start(3, asked_by="dave")

    assert asked["external_ref"] == run.ref(3, asked=True), "a person's asking is theirs"
    assert run.rows()[-1]["round"] == 3
    assert run.last()["event_type"] == run.subject.started and run.last()["actor"] == "dave", "recorded as theirs"


def test_a_version_whose_review_could_not_start_is_reviewed_again_only_when_a_person_asks(run):
    item = run.item(1)

    assert review_run.not_started(run.subject, run.goal, item, "no reviewer could start", run.log) is True
    assert review_run.not_started(run.subject, run.goal, item, "again", run.log) is False, "it has a review"
    [row] = run.rows()
    assert (row["state"], row["task_id"], row["summary"]) == ("failed", None, "no reviewer could start")
    assert run.events.events[-1][0] == run.subject.finished and run.events.events[-1][1]["state"] == "failed"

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


def test_collect_records_the_findings_and_takes_the_subjects_step_with_them(run, loud):
    first = run.start(1)
    found = [{"blocking": True, "body": "The order is wrong."}, {"blocking": False, "body": "Say why."}]

    collected, stepped = run.ends(first, {"verdict": "changes", "summary": "Two problems.", "findings": found})

    assert collected["state"] == "done" and [f["id"] for f in collected["findings"]] == [run.id(1, 1), run.id(1, 2)]
    assert collected["findings"][0]["says"] == "The order is wrong.", "the next review reads the reviewer's own"
    assert collected["findings"][0]["shown_says"] == "THE ORDER IS WRONG.", "each written field, through the pass"
    assert review_run.served(collected["findings"][0])["says"] == "THE ORDER IS WRONG.", "a page shows the checked"
    assert collected["summary"] == "TWO PROBLEMS.", "the summary goes through the writing pass too"
    assert stepped == [collected], "the subject's step gets what was collected, once"
    assert run.rows()[0]["findings"] == collected["findings"]
    assert run.events.events[-1] == (
        run.subject.finished,
        {"goal_id": run.goal["id"], "version": 1, "round": 1, "state": "done", "findings": 2, "blocking": 1},
    )

    # The next version's review is round 2, shown the open findings, and says which it now finds fixed.
    second = run.start(2)
    assert run.id(1, 1) in second["description"] and run.id(1, 2) in second["description"]
    previous = [{"id": run.id(1, 1), "fixed": True}, {"id": run.id(1, 2), "fixed": False}]
    run.ends(second, {"verdict": "clean", "summary": "", "findings": [], "previous": previous})
    rows = run.rows()
    assert [f["status"] for f in rows[0]["findings"]] == ["fixed", "open"]
    assert (rows[1]["round"], rows[1]["state"]) == (2, "done")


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
        "version": 1,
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
    assert run.events.events[-1][0] == run.subject.finished and run.events.events[-1][1]["state"] == "canceled"
    assert run.last()["actor"] == "dave"
    assert review_run.cancel(run.subject, run.goal["id"], run.tasks, run.log, "dave", "again") is None


def test_settle_gives_each_named_finding_its_status(run):
    task = run.start(1)
    run.ends(task, {"summary": "", "findings": [{"body": "A."}, {"body": "B."}]})

    assert review_run.settle(run.subject, run.goal["id"], [run.id(1, 2)], review_run.DISMISSED) == 1
    assert review_run.settle(run.subject, run.goal["id"], [run.id(1, 2)], review_run.DISMISSED) == 0
    assert [f["status"] for f in run.rows()[0]["findings"]] == ["open", "dismissed"]


def test_standing_and_current_say_where_the_review_stands_and_what_it_found(run, loud):
    item = run.item(1)
    later = datetime.now(UTC) + timedelta(seconds=review_run.DUE_SECONDS + 1)
    assert review_run.standing(run.subject, run.goal, item) == review_run.DUE
    assert review_run.standing(run.subject, run.goal, item, later) == review_run.UNFINISHED, "it did not start"
    assert review_run.current(run.subject, run.goal["id"]) is None

    task = run.start(item)
    assert review_run.standing(run.subject, run.goal, item) == review_run.RUNNING
    run.ends(task, {"summary": "Two.", "findings": [{"body": "Wrong."}, {"blocking": False, "body": "Say why."}]})

    assert review_run.standing(run.subject, run.goal, item) == review_run.DONE
    review = review_run.current(run.subject, run.goal["id"])
    assert review is not None
    assert (review["reviewer"], review["model"], review["rounds"], review["state"]) == (FIRST, "m", 1, "done")
    assert review["counts"] == {"found": 2, "fixed": 0, "open": 1, "advice": 1, "dismissed": 0}
    assert review["findings"][0]["says"] == "WRONG." and "shown_says" not in review["findings"][0], "as served"
    assert [f["id"] for f in review_run.open_blocking(run.subject, run.goal["id"])] == [run.id(1, 1)]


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


def _recorded_first(goal_id: str, task_id: str, state: str) -> None:
    """Another start of the version records its review first, between this start's check and its record."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.plan_review (goal_id, version, round, task_id, reviewer, state) "
            "VALUES (%s, 1, 1, %s, %s, %s)",
            (goal_id, task_id, FIRST, state),
        )


@pytest.mark.parametrize("state", ["running", "done"])
def test_a_start_another_start_overtook_records_nothing_and_cancels_its_task(run, monkeypatch, state):
    reads = run.subject.reads
    monkeypatch.setattr(run.subject, "reads", lambda g: _recorded_first(g["id"], "t-other", state) or reads(g))

    assert run.start(1) is None

    [made] = [t for t in run.tasks.tasks.values() if t["external_ref"] == run.ref(1)]
    assert made["status"] == "canceled", "its findings would go nowhere"
    assert run.subject.started not in run.events.types()
    [row] = run.rows()
    assert (row["task_id"], row["state"]) == ("t-other", state), "the review recorded first is left as it is"


def test_a_start_that_was_given_the_running_reviews_own_task_leaves_it_running(run, monkeypatch):
    """The task service gives back the task an external ref already names: two starts of one review share it."""
    reads = run.subject.reads

    def first(g: dict) -> Any:
        task = run.tasks.create(external_ref=run.ref(1), goal_id=g["id"])
        _recorded_first(g["id"], task["id"], "running")
        return reads(g)

    monkeypatch.setattr(run.subject, "reads", first)

    assert run.start(1) is None
    [made] = [t for t in run.tasks.tasks.values() if t["external_ref"] == run.ref(1)]
    assert made["status"] == "queued" and run.subject.started not in run.events.types()


def test_a_person_has_a_finished_version_reviewed_again_only_when_the_subject_reviews_again(run):
    first = run.start(1)
    found = [{"body": "The order is wrong."}, {"blocking": False, "body": "Say why."}]
    run.ends(first, {"summary": "Two.", "findings": found})
    review_run.settle(run.subject, run.goal["id"], [run.id(1, 2)], review_run.DISMISSED)
    before = run.rows()

    assert run.start(1) is None, "the planner reviews a version once"
    again = run.start(1, asked_by="dave")

    if not run.subject.reviews_again:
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
        "version": 1,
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
    assert registered.rows(goal["id"])[-1]["round"] == 1, "counted over this run's reviews, not every review"
    assert second["description"].endswith("Earlier: "), "the review before this run is not shown"
    previous = [{"id": "n1-1", "fixed": True}]
    events.emit("review_submitted", {"summary": "", "findings": [], "previous": previous}, task_id=second["id"])
    second["status"] = "closed"
    asyncio.run(review_run.collect(registered, goal, tasks, log))

    assert registered.rows(goal["id"])[0]["findings"][0]["status"] == "open", "a row outside this run is left"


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


def test_the_plans_log_lines_keep_their_file_and_words(caplog):
    """System health knows a problem by its logger, file and words (problems.signature)."""
    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        plan_review.PLAN.log_runaway("g-1", "too many runs")
        plan_review.PLAN.log_unread_task("g-1", "t-1", RuntimeError("down"))

    assert [(r.name, r.levelname, r.msg, r.pathname.rsplit("/", 1)[-1]) for r in caplog.records] == [
        ("meta_harness.planner", "ERROR", "goal %s: no plan review was started: %s", "plan_review.py"),
        ("meta_harness.planner", "WARNING", "goal %s: could not read its plan review's task %s: %s", "plan_review.py"),
    ]


def test_startup_checks_the_skill_of_every_registered_subject(monkeypatch):
    assert review_run.SUBJECTS[plan_review.PLAN.ref] is plan_review.PLAN
    review_run.check_settings()
    lost = Notes()
    lost.skill = "no-such-skill"
    monkeypatch.setitem(review_run.SUBJECTS, lost.ref, lost)
    with pytest.raises(RuntimeError, match="no-such-skill"):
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
