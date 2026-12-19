"""One review run for every review the planner starts (review_run.py), shown with a stand-in subject."""

import ast
import asyncio
from decimal import Decimal
import inspect
import logging
from typing import Any

import pytest
from psycopg.rows import dict_row

from meta_harness import db, outbound
from meta_harness.planner import plan_review, planning_spend, review_run

from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import _feature
from .test_planning import world  # noqa: F401
from .test_plan_review import _goal

FIRST, SECOND = "harness:r/openai-responses:m", "harness:r/gemini:m"


class Notes:
    """A stand-in subject: a goal's notes, numbered as they are written. Its reviews are kept in a table with the
    review run's columns (the plan review's), and its findings read as the reviewer wrote them."""

    noun = "note"
    skill = plan_review.SKILL
    table = "plan_review"
    ref = "note-review"
    started, finished = "note_review_started", "note_review_finished"
    no_reviewer = "no reviewer is set for notes. Add one to the notes' reviewers"
    written_fields = ("says",)
    reviews_again = True

    def __init__(self, reviewers: tuple[str, ...] = (FIRST, SECOND)) -> None:
        self.named = list(reviewers)

    def rows(self, goal_id: str) -> list[dict]:
        with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {review_run.COLUMNS} FROM planner.plan_review WHERE goal_id = %s ORDER BY version", (goal_id,)
            )
            return [review_run.as_read(r) for r in cur.fetchall()]

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        return found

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


@pytest.fixture
def loud(monkeypatch) -> None:
    """A writing pass that upper-cases what it is given, so a test sees which texts went through it."""

    async def prepare(text: str, where: Any) -> str:
        return text.upper()

    monkeypatch.setattr(outbound, "prepare", prepare)


def _start(notes: Notes, goal: dict, item: dict, tasks, events, asked_by: str | None = None) -> dict | None:
    return asyncio.run(review_run.start(notes, goal, item, tasks, events, asked_by))


def _ends(notes: Notes, goal: dict, task: dict, tasks, events, review: dict | None, status: str = "closed"):
    """The review's run ends, having recorded this, and the review run collects it. Returns what it collected
    and each review the subject's step was given."""
    if review is not None:
        events.emit("review_submitted", review, task_id=task["id"])
    task["status"] = status
    stepped: list[dict] = []

    async def step(collected: dict) -> None:
        stepped.append(collected)

    return asyncio.run(review_run.collect(notes, goal, tasks, events, step)), stepped


def _last(events) -> dict:
    """The event recorded last, with who it is recorded as."""
    return max(events.stored.values(), key=lambda e: e["position"])


def _goal_of(client) -> dict:
    return _goal(client, _feature(client, autonomy="ask"))


def test_a_version_of_any_subject_gets_one_read_only_task_that_pins_its_reviewers_in_order(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)

    task = _start(notes, goal, {"version": 1, "text": "Ship exports."}, tasks, events)

    assert task["external_ref"] == f"note-review:{goal['id']}:1" and task["task_type"] == "plan"
    assert task["pin"] == f"{FIRST},{SECOND}" and task["max_usd"] == "3.50"
    assert task["title"] == "Review the notes: Add exports" and task["goal_id"] == goal["id"]
    assert task["repo"] == goal["repos"][0] and task["acceptance_checks"] == []
    assert task["description"].startswith(review_run.skill_text(notes)), "the locked skill's text, in its prompt"
    assert "Ship exports.\nwhat the notes are about" in task["description"]
    [row] = notes.rows(goal["id"])
    assert (row["version"], row["round"], row["state"], row["reviewer"]) == (1, 1, "running", FIRST)
    assert events.events[-1] == (
        "note_review_started",
        {"goal_id": goal["id"], "version": 1, "round": 1, "task_id": task["id"], "reviewer": FIRST},
    )
    assert _start(notes, goal, {"version": 1, "text": "Ship exports."}, tasks, events) is None, "reviewed once"


def test_the_subject_decides_whether_a_version_may_be_reviewed_and_is_owed_one(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)

    assert _start(notes, goal, None, tasks, events) is None
    assert _start(notes, goal, {"version": 1, "text": ""}, tasks, events) is None, "may_review said no"
    for version in (1, 2):
        task = _start(notes, goal, {"version": version, "text": "Notes."}, tasks, events)
        _ends(notes, goal, task, tasks, events, {"verdict": "clean", "summary": "", "findings": []})
    assert _start(notes, goal, {"version": 3, "text": "Notes."}, tasks, events) is None, "owed no third"
    asked = _start(notes, goal, {"version": 3, "text": "Notes."}, tasks, events, asked_by="dave")
    assert asked["external_ref"] == f"note-review-asked:{goal['id']}:3", "a person's asking is theirs"
    assert notes.rows(goal["id"])[-1]["round"] == 3


def test_a_version_whose_review_could_not_start_is_reviewed_again_only_when_a_person_asks(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    item = {"version": 1, "text": "Notes."}

    assert review_run.not_started(notes, goal, item, "no reviewer could start", events) is True
    assert review_run.not_started(notes, goal, item, "again", events) is False, "the version has a review"
    [row] = notes.rows(goal["id"])
    assert (row["state"], row["task_id"], row["summary"]) == ("failed", None, "no reviewer could start")
    assert events.events[-1][0] == "note_review_finished" and events.events[-1][1]["state"] == "failed"

    assert _start(notes, goal, item, tasks, events) is None
    task = _start(notes, goal, item, tasks, events, asked_by="dave")
    assert task["external_ref"] == f"note-review-asked:{goal['id']}:1"
    [row] = notes.rows(goal["id"])
    assert (row["state"], row["round"], row["task_id"]) == ("running", 1, task["id"])


def test_with_no_reviewer_the_subject_says_what_to_do(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal_of(client)

    with pytest.raises(review_run.ReviewError, match="no reviewer is set for notes"):
        _start(Notes(reviewers=()), goal, {"version": 1, "text": "Notes."}, tasks, events)


def test_collect_records_the_subjects_findings_and_takes_its_step_with_them(world, loud):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    first = _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events)
    found = [{"blocking": True, "body": "The order is wrong."}, {"blocking": False, "body": "Say why."}]

    collected, stepped = _ends(
        notes, goal, first, tasks, events, {"verdict": "changes", "summary": "Two problems.", "findings": found}
    )

    assert collected["state"] == "done" and [f["id"] for f in collected["findings"]] == ["n1-1", "n1-2"]
    assert collected["findings"][0]["says"] == "The order is wrong.", "the next review reads the reviewer's own"
    assert collected["findings"][0]["shown_says"] == "THE ORDER IS WRONG.", "each written field, through the pass"
    assert review_run.served(collected["findings"][0])["says"] == "THE ORDER IS WRONG.", "a page shows the checked"
    assert collected["summary"] == "TWO PROBLEMS.", "the summary goes through the writing pass too"
    assert stepped == [collected], "the subject's step gets what was collected, once"
    assert notes.rows(goal["id"])[0]["findings"] == collected["findings"]
    assert events.events[-1] == (
        "note_review_finished",
        {"goal_id": goal["id"], "version": 1, "round": 1, "state": "done", "findings": 2, "blocking": 1},
    )

    # The next version's review is round 2, shown the open findings, and says which it now finds fixed.
    second = _start(notes, goal, {"version": 2, "text": "Notes, fixed."}, tasks, events)
    assert "Earlier: n1-1 n1-2" in second["description"]
    previous = [{"id": "n1-1", "fixed": True}, {"id": "n1-2", "fixed": False}]
    _ends(notes, goal, second, tasks, events, {"verdict": "clean", "summary": "", "findings": [], "previous": previous})
    rows = notes.rows(goal["id"])
    assert [f["status"] for f in rows[0]["findings"]] == ["fixed", "open"]
    assert (rows[1]["round"], rows[1]["state"]) == (2, "done")


def test_a_run_that_recorded_nothing_is_never_a_clean_review_and_takes_no_step(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    task = _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events)

    assert asyncio.run(review_run.collect(notes, goal, tasks, events)) is None, "its run has not ended"
    collected, stepped = _ends(notes, goal, task, tasks, events, None, status="failed")

    assert collected is not None and collected["state"] == "failed" and stepped == []
    assert notes.rows(goal["id"])[0]["state"] == "failed"
    assert events.events[-1][1] == {
        "goal_id": goal["id"],
        "version": 1,
        "round": 1,
        "state": "failed",
        "findings": 0,
        "blocking": 0,
    }


def test_cancel_ends_the_running_review_and_keeps_what_it_recorded(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    task = _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events)
    events.emit("review_submitted", {"summary": "One problem.", "findings": [{"body": "Wrong."}]}, task_id=task["id"])

    row = review_run.cancel(notes, goal["id"], tasks, events, "dave", "notes edited")

    assert tasks.tasks[task["id"]]["status"] == "canceled"
    assert row["state"] == "canceled" and row["summary"] == "One problem." and row["findings"][0]["id"] == "n1-1"
    assert notes.rows(goal["id"])[0]["state"] == "canceled"
    assert events.events[-1][0] == "note_review_finished" and events.events[-1][1]["state"] == "canceled"
    assert review_run.cancel(notes, goal["id"], tasks, events, "dave", "again") is None


def test_settle_gives_each_named_finding_its_status(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    task = _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events)
    _ends(notes, goal, task, tasks, events, {"summary": "", "findings": [{"body": "A."}, {"body": "B."}]})

    assert review_run.settle(notes, goal["id"], ["n1-2"], review_run.DISMISSED) == 1
    assert review_run.settle(notes, goal["id"], ["n1-2"], review_run.DISMISSED) == 0
    assert [f["status"] for f in notes.rows(goal["id"])[0]["findings"]] == ["open", "dismissed"]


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


def test_a_prompt_that_leaves_out_the_skill_starts_no_review(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    monkeypatch.setattr(notes, "prompt", lambda goal, item, read, earlier, skill: "Review this.")

    with pytest.raises(review_run.ReviewError, match="leaves out the adversarial-plan-review skill"):
        _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events)
    assert notes.rows(goal["id"]) == [] and not [
        t for t in tasks.tasks.values() if t.get("external_ref", "").startswith("note-review")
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
    import threading

    from meta_harness.planner import planning

    from .test_planning import _planned, draft

    client, events, _, tasks = world
    goal = _feature(client, autonomy="ask", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store")])
    plan = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["plan"]
    fresh = _goal(client, goal)
    read, settings = [], planning.settings
    monkeypatch.setattr(planning, "settings", lambda: read.append(threading.current_thread()) or settings())

    task = asyncio.run(review_run.start(plan_review.PLAN, fresh, plan, tasks, events))

    assert task is not None and len(read) == 2
    assert threading.main_thread() not in read, "never on the event loop"


def _recorded_first(goal_id: str, task_id: str, state: str) -> None:
    """Another start of the version records its review first, between this start's check and its record."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.plan_review (goal_id, version, round, task_id, reviewer, state) "
            "VALUES (%s, 1, 1, %s, %s, %s)",
            (goal_id, task_id, FIRST, state),
        )


@pytest.mark.parametrize("state", ["running", "done"])
def test_a_start_another_start_overtook_records_nothing_and_cancels_its_task(world, monkeypatch, state):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    monkeypatch.setattr(notes, "reads", lambda g: _recorded_first(g["id"], "t-other", state) or "read")

    assert _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events) is None

    [made] = [t for t in tasks.tasks.values() if t["external_ref"] == f"note-review:{goal['id']}:1"]
    assert made["status"] == "canceled", "its findings would go nowhere"
    assert "note_review_started" not in events.types()
    [row] = notes.rows(goal["id"])
    assert (row["task_id"], row["state"]) == ("t-other", state), "the review recorded first is left as it is"


def test_a_start_that_was_given_the_running_reviews_own_task_leaves_it_running(world, monkeypatch):  # noqa: F811
    """The task service gives back the task an external ref already names: two starts of one review share it."""
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)

    def first(g: dict) -> str:
        task = tasks.create(external_ref=f"note-review:{g['id']}:1", goal_id=g["id"])
        _recorded_first(g["id"], task["id"], "running")
        return "read"

    monkeypatch.setattr(notes, "reads", first)

    assert _start(notes, goal, {"version": 1, "text": "Notes."}, tasks, events) is None
    [made] = [t for t in tasks.tasks.values() if t["external_ref"] == f"note-review:{goal['id']}:1"]
    assert made["status"] == "queued" and "note_review_started" not in events.types()


def test_a_person_has_a_finished_version_reviewed_again_as_the_next_round_in_its_row(world):  # noqa: F811
    client, events, _, tasks = world
    notes, goal = Notes(), _goal_of(client)
    item = {"version": 1, "text": "Notes."}
    first = _start(notes, goal, item, tasks, events)
    found = [{"body": "The order is wrong."}, {"blocking": False, "body": "Say why."}]
    _ends(notes, goal, first, tasks, events, {"summary": "Two.", "findings": found})
    review_run.settle(notes, goal["id"], ["n1-2"], review_run.DISMISSED)

    assert _start(notes, goal, item, tasks, events) is None, "the planner reviews a version once"
    again = _start(notes, goal, item, tasks, events, asked_by="dave")

    assert again["external_ref"] == f"note-review-asked:{goal['id']}:1:round-2:after-{first['id']}"
    assert "Earlier: n1-1\n" in again["description"] + "\n", "shown its own open findings, not the dismissed"
    [row] = notes.rows(goal["id"])
    assert (row["round"], row["state"], row["task_id"]) == (2, "running", again["id"])
    assert [f["id"] for f in row["findings"]] == ["n1-1", "n1-2"], "its earlier round's findings stay"
    assert events.events[-1][1]["round"] == 2 and _last(events)["actor"] == "dave", "the person's"

    previous = [{"id": "n1-1", "fixed": True}]
    collected, stepped = _ends(
        notes, goal, again, tasks, events, {"summary": "", "findings": [{"body": "New."}], "previous": previous}
    )
    assert [(f["id"], f["status"]) for f in collected["findings"]] == [
        ("n1-1", "fixed"),
        ("n1-2", "dismissed"),
        ("n2-1", "open"),
    ]
    assert notes.rows(goal["id"])[0]["findings"] == collected["findings"] and stepped == [collected]
    assert events.events[-1][1] == {
        "goal_id": goal["id"],
        "version": 1,
        "round": 2,
        "state": "done",
        "findings": 1,
        "blocking": 1,
    }, "the round's own findings"


@pytest.fixture
def counted(monkeypatch) -> Notes:
    """The stand-in, registered as a review subject for this test only."""
    monkeypatch.setattr(review_run, "SUBJECTS", dict(review_run.SUBJECTS))
    for name in ("_UNASKED", "REQUESTS"):
        monkeypatch.setattr(planning_spend, name, getattr(planning_spend, name))
    monkeypatch.setattr(planning_spend, "REVIEWS", set(planning_spend.REVIEWS))
    return review_run.register(Notes())


def test_planning_counts_what_a_review_the_planner_started_spent_and_not_what_a_persons_did(world, counted):  # noqa: F811
    assert ("plan-review", "plan_review_started") in planning_spend.REVIEWS, "the plan registered its own"
    assert set(planning_spend.REQUESTS) == {"plan_requested", "plan_review_started", "note_review_started"}
    client, events, _, tasks = world
    goal = _goal_of(client)
    spent = lambda: planning_spend.unasked(goal["id"], tasks, events)  # noqa: E731

    planners = _start(counted, goal, {"version": 1, "text": "Notes."}, tasks, events)
    events.emit("attempt_finished", {"spent_usd": "1.25"}, task_id=planners["id"])
    assert spent() == Decimal("1.25"), "the planner's own review is held to what planning may spend unasked"
    _ends(counted, goal, planners, tasks, events, {"summary": "", "findings": []})

    persons = _start(counted, goal, {"version": 2, "text": "Notes."}, tasks, events, asked_by="dave")
    events.emit("attempt_finished", {"spent_usd": "2.00"}, task_id=persons["id"])
    assert spent() == 0, "a person's asking is theirs, and starts the count again"
    assert planning_spend.is_unasked(planners) and not planning_spend.is_unasked(persons), "by the ref alone too"
