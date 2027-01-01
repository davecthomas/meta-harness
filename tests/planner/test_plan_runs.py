"""Which planning runs planned an issue (plans.runs_of), from the versions, reviews and links a goal leaves behind."""

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from meta_harness import db
from meta_harness.planner import plans, store, suggestions

from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import REPO
from .test_suggestions import OPEN, Assessor, _end, _planned, _start, draft, waiting, world  # noqa: F401

# Fixtures come from the files they are imported from, so a test's parameter shares their name.
# ruff: noqa: F811
pytestmark = pytest.mark.db


class Story:
    """One goal whose plans are saved as planning saves them. An issue and a run go by a short name."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self.mark = uuid.uuid4().hex[:8]
        self.goal = self._goal()

    def _goal(self) -> str:
        new = store.NewGoal(statement="Work.", repos=[REPO], label=f"mh:{uuid.uuid4().hex}")
        return store.create(self.conn, "ana", new)["id"]

    def ref(self, name: str) -> str:
        return f"github:{REPO}-{self.mark}#{ord(name)}"

    def _issues(self, names: str) -> list[dict[str, Any]]:
        return [{"ref": self.ref(n), "repo": REPO, "title": f"Issue {n}"} for n in names.split()]

    def begins(self, run: str, given: str = "") -> None:
        """A planning run starts, given these issues."""
        plans.set_plan_task(self.conn, self.goal, run, self._issues(given))

    def run(self, run: str, given: str = "", decides: str = "", source: str = "planned") -> None:
        """A planning run given these issues ends and saves its version, which also decides on the others."""
        items = [{"ref": self.ref(n), "decision": "keep", "reason": "Ready."} for n in f"{given} {decides}".split()]
        issues = self._issues(given)
        plans.save(self.conn, self.goal, [], [], source, "muxxy", task_id=run or None, items=items, issues=issues)
        plans.set_plan_task(self.conn, self.goal, None)

    def edit(self, given: str = "") -> None:
        """A person edits the plan."""
        self.run("", given, source=plans.EDITED)

    def approve(self, creates: str = "", tracked: bool = True) -> None:
        """The newest version is approved, and becomes these new issues."""
        newest = plans.latest(self.conn, self.goal)
        assert newest is not None
        version = newest["version"]
        for name in creates.split():
            plans.record_created(self.conn, self.goal, version, f"draft-{ord(name)}", self.ref(name))
        plans.set_tracked(self.conn, self.goal, version, tracked)

    def review(self, run: str | None) -> None:
        """The newest version is reviewed, or reviewed again. None: the review could not start."""
        self.conn.execute(
            "INSERT INTO planner.plan_review (goal_id, version, round, task_id, reviewer, state) "
            "VALUES (%s, (SELECT max(version) FROM planner.plan WHERE goal_id = %s), 1, %s, 'harness:x/y:z', 'done') "
            "ON CONFLICT (goal_id, version) DO UPDATE SET task_id = EXCLUDED.task_id",
            (self.goal, self.goal, run),
        )

    def split(self, name: str, into: str) -> None:
        """The goal splits an issue it holds into these parts, which it then holds."""
        for each in [name, *into.split()]:
            store.save_link(self.conn, self.ref(each), self.goal, REPO, "open", [], title=f"Issue {each}")
        store.record_split(self.conn, self.ref(name), [self.ref(part) for part in into.split()], "split into parts")

    def moves(self, name: str) -> None:
        """This goal ends, and a new one, which the story goes on with, takes the issue."""
        store.save_link(self.conn, self.ref(name), self.goal, REPO, "open", [], title=f"Issue {name}")
        self.conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE id = %s", (self.goal,))
        self.goal = self._goal()
        store.add_refs(self.conn, self.goal, [(self.ref(name), REPO)])

    def runs_of(self, name: str) -> str:
        return " ".join(run.task_id for run in plans.runs_of(self.conn, self.goal, self.ref(name)))


def _continued(s: Story) -> None:
    s.run("first", "a b")
    s.review("its-review")
    s.run("goes-on", "a b")
    s.run("resizes", "a b")
    s.edit("a b")
    s.run("revises", "a b")
    s.review("last-review")


def _planned_again(s: Story) -> None:
    s.run("first", "a b")
    s.approve()
    s.run("again", "a", decides="b")
    s.approve()


def _third_run_creates(s: Story, tracked: bool) -> None:
    s.run("approved-before", "a")
    s.approve("x", tracked)
    s.run("first", "b")
    s.run("second", "b")
    s.run("third", "b")
    s.approve("n", tracked)
    s.run("later", "c", decides="n")


def _edit_creates(s: Story) -> None:
    s.run("first")
    s.review("its-review")
    s.edit()
    s.review("review-of-the-edit")
    s.approve("n")


def _split_part(s: Story) -> None:
    s.run("plans-the-whole", "a b")
    s.approve()
    s.split("a", "p q")
    s.split("p", "r")
    s.run("plans-the-part", "p")


def _moved(s: Story) -> None:
    s.run("in-the-goal-before", "a")
    s.approve()
    s.moves("a")
    s.run("in-this-goal", "a")


def _watched(s: Story) -> None:
    plans.save_approved_empty(s.conn, s.goal, plans.WATCHING, "ana")
    s.run("first", "a")
    s.approve("n")


def _waits_and_begins(s: Story) -> None:
    s.run("first", "a b")
    s.begins("under-way", "b c")


def _reviewed_again(s: Story) -> None:
    s.run("first", "a")
    s.review("older-review")
    s.review("newer-review")
    s.run("second", "a")
    s.review(None)


@pytest.mark.parametrize(
    ("story", "expected"),
    [
        pytest.param(lambda s: s.run("only", "a"), {"a": "only", "b": ""}, id="one run, its plan waiting for approval"),
        pytest.param(_continued, {"a": "first its-review goes-on resizes revises last-review"}, id="many runs"),
        pytest.param(_planned_again, {"a": "first again", "b": "first"}, id="planned again after a build"),
        pytest.param(
            lambda s: _third_run_creates(s, True),
            {"n": "first second third", "x": "approved-before", "b": "first second third", "c": "later"},
            id="created by a plan's third run, in the goal's tracker",
        ),
        pytest.param(
            lambda s: _third_run_creates(s, False),
            {"n": "first second third", "x": "approved-before"},
            id="created by a plan's third run, in Muxxy's own tracker",
        ),
        pytest.param(_edit_creates, {"n": "first its-review review-of-the-edit"}, id="created by an edited version"),
        pytest.param(
            _split_part,
            {"a": "plans-the-whole", "p": "plans-the-whole plans-the-part", "q": "plans-the-whole",
             "r": "plans-the-whole plans-the-part", "b": "plans-the-whole"},
            id="a part of a split, and a part of that part",
        ),
        pytest.param(_moved, {"a": "in-this-goal"}, id="moved to another goal"),
        pytest.param(_watched, {"a": "first", "n": "first"}, id="a goal that began with a plan no run wrote"),
        pytest.param(_waits_and_begins, {"a": "first", "b": "first under-way", "c": "under-way"}, id="under way"),
        pytest.param(_reviewed_again, {"a": "first newer-review second"}, id="the newest review of a version only"),
    ],
)  # fmt: skip
def test_an_issue_has_each_run_that_planned_it_oldest_first(
    conn: psycopg.Connection, real_plans: None, story: Callable[[Story], None], expected: dict[str, str]
) -> None:
    told = Story(conn)
    story(told)

    assert {name: told.runs_of(name) for name in expected} == expected


def test_a_run_says_what_it_was_given_what_its_plan_became_and_which_version_it_wrote(
    conn: psycopg.Connection, real_plans: None
) -> None:
    """Every issue of the goal is answered from one read of its records (plans.runs)."""
    s = Story(conn)
    s.run("first", "a b")
    s.review("its-review")
    s.edit("a")
    s.approve("n")
    s.begins("under-way", "a")

    found = plans.runs(conn, s.goal)

    given = {s.ref("a"): "Issue a", s.ref("b"): "Issue b"}
    assert [(r.task_id, r.kind, r.version, r.given, r.created, r.plan_of) for r in found] == [
        ("first", "plan", 1, given, (s.ref("n"),), "first"),
        ("its-review", "plan_review", 1, given, (s.ref("n"),), "first"),
        ("under-way", "plan", None, {s.ref("a"): "Issue a"}, (), "under-way"),
    ]
    assert [r.task_id for r in plans.of_issue(found, s.ref("a"))] == ["first", "its-review", "under-way"]


def test_a_suggested_fixs_run_counts_once_its_fix_is_applied(world, waiting, monkeypatch) -> None:
    client, events, tasks = world
    goal, plan = _planned(client, events, tasks)
    fix = _start(goal, plan, tasks, events, Assessor())
    assert fix is not None

    def runs() -> list[str]:
        with db.connect(autocommit=True) as conn:
            return [run.task_id for run in plans.runs(conn, goal["id"])]

    [first] = runs()
    _end(events, tasks, fix, [draft("api", ("store",))], [OPEN])
    drafted = asyncio.run(suggestions.collect(goal, tasks, events))
    assert drafted is not None and drafted["status"] == "open"
    assert runs() == [first], "a fix nobody has applied is no version of the plan"

    accepted = client.post(f"/v1/goals/{goal['id']}/suggestion/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    assert runs() == [first, fix["id"]]
