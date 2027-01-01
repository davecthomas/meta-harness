"""The runs behind one issue of a goal, as its page reads them (planner/lanes.py, GET /v1/goals/{id}/lanes)."""

from collections.abc import Callable, Iterator
from typing import Any, cast

import psycopg
import pytest
from fastapi.testclient import TestClient

from meta_harness import said
from meta_harness.planner import plans, store
from meta_harness.planner.service import create_app

from .test_plan_runs import Story
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, WritingTracker, _decided, planned, untracked  # noqa: F401

# Fixtures come from the files they are imported from, so a test's parameter shares their name.
# ruff: noqa: F811
pytestmark = pytest.mark.db
QUEUED, ENDED = "2026-12-01T09:00:00+00:00", "2026-12-01T09:30:00+00:00"


class Served(Story):
    """A goal with its tasks, asked over the API."""

    def __init__(self, conn: psycopg.Connection, client: TestClient, tasks: FakeTasks) -> None:
        super().__init__(conn)
        self.client, self.tasks = client, tasks

    def task(self, task_id: str, ref: str = "", kind: str = "", status: str = "closed", **fields: Any) -> None:
        """The Task API has this task for the goal: a planning run or a review, or with an issue's ref its build."""
        self.tasks.tasks[task_id] = {
            "id": task_id, "goal_id": self.goal, "external_ref": ref or f"plan:{task_id}", "kind": kind,
            "task_type": "coding" if ref and not kind else "plan", "status": status,
            "created_at": QUEUED, "status_changed_at": ENDED, **fields,
        }  # fmt: skip

    def holds(self, name: str, task_id: str | None = None, state: str = "open") -> None:
        store.save_link(self.conn, self.ref(name), self.goal, REPO, state, [], task_id, title=f"Issue {name} now")

    def leaves_out(self, name: str, reason: str) -> None:
        """A plan that leaves the issue out is approved."""
        items = [plans.clean_item({"ref": self.ref(name), "decision": "leave_out", "reason": reason})]
        plans.save(self.conn, self.goal, [], [], "planned", "muxxy", task_id="leaves-out", items=items)
        self.approve()
        store.plan_leave_out(self.conn, self.goal, self.ref(name), REPO)

    def ask(self, params: dict[str, str], who: dict[str, str] = OPERATOR, goal: str = "") -> Any:
        return self.client.get(f"/v1/goals/{goal or self.goal}/lanes", params=params, headers=who)

    def board(self) -> dict[str, Any]:
        """The goal's issues and its own tasks, as its Board reads them."""
        found = self.client.get(f"/v1/goals/{self.goal}/issues", headers=OPERATOR)
        assert found.status_code == 200, found.text
        return found.json()

    def answer(self, **params: str) -> dict[str, Any]:
        found = self.ask(params)
        assert found.status_code == 200, found.text
        return found.json()


@pytest.fixture
def s(conn: psycopg.Connection, real_plans: None) -> Iterator[Served]:
    tasks, tracker = FakeTasks(), WritingTracker()
    app = create_app(
        cast(Any, Events()), cast(Any, tracker), cast(Any, tasks), operator_keys={"op-key": "dave"}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield Served(conn, client, tasks)


def _ids(answer: dict[str, Any]) -> list[str]:
    return [run["task_id"] for run in answer["runs"]]


def test_an_issue_answers_with_its_runs_its_build_and_why_the_goal_no_longer_has_it(s: Served) -> None:
    s.task("first")
    s.task("its-review", kind="plan_review", ref="plan-review:g:1")
    s.task("again", status="running")
    s.task("build", ref=s.ref("a"))
    s.run("first", "a")
    s.review("its-review")
    s.approve("n")
    s.holds("a", task_id="build")
    s.begins("again", "a")

    answer = s.answer(issue=s.ref("a"))

    given = [{"ref": s.ref("a"), "title": "Issue a now", "task_id": "build"}]
    created = [{"ref": s.ref("n"), "title": None, "task_id": None}]
    first = {"version": 1, "started_at": QUEUED, "ended_at": ENDED, "given": given, "created": created}
    assert answer == {
        "issue": {"ref": s.ref("a"), "title": "Issue a now"},
        "task_id": "build",
        "runs": [
            {"task_id": "first", "kind": "plan", **first},
            {"task_id": "its-review", "kind": "plan_review", **first},
            {"task_id": "again", "kind": "plan", "version": None, "started_at": QUEUED, "ended_at": None,
             "given": given, "created": []},
        ],
        "left": None,
    }  # fmt: skip
    # A person may write the ref with no tracker, as the trackers' own pages do.
    assert s.answer(issue=s.ref("a").removeprefix("github:")) == answer


def test_a_run_given_one_issue_answers_as_that_issue_though_its_plan_split_it(s: Served) -> None:
    s.task("plans-it")
    s.task("older-review", kind="plan_review", ref="plan-review:g:1")
    s.run("plans-it", "a")
    s.review("newer-review")
    s.approve("p q")
    s.split("a", "p q")
    s.run("plans-a-part", "p")

    whole = s.answer(issue=s.ref("a"))

    assert whole["issue"]["ref"] == s.ref("a") and _ids(whole) == ["plans-it", "newer-review"]
    assert [issue["ref"] for issue in whole["runs"][0]["created"]] == [s.ref("p"), s.ref("q")]
    # A review answers as the run it reviewed, and so does one that a later review of the version replaced.
    for run in ("plans-it", "newer-review", "older-review"):
        assert s.answer(run=run) == whole, run
    assert s.answer(run="plans-a-part") == s.answer(issue=s.ref("p"))


def test_a_run_given_several_issues_or_none_answers_with_itself_and_the_review_of_its_plan(s: Served) -> None:
    s.run("several", "a b")
    s.review("its-review")
    s.run("none")
    s.approve("n")
    s.begins("under-way")
    s.task("fix-nobody-applied")
    s.holds("n", task_id="build")

    several = s.answer(run="several")

    assert list(several) == ["runs"] and _ids(several) == ["several", "its-review"]
    assert [issue["title"] for issue in several["runs"][0]["given"]] == ["Issue a", "Issue b"]
    assert s.answer(run="its-review") == several
    none = s.answer(run="none")
    assert _ids(none) == ["none"] and none["runs"][0]["given"] == []
    assert none["runs"][0]["created"] == [{"ref": s.ref("n"), "title": "Issue n now", "task_id": "build"}]
    for run in ("under-way", "fix-nobody-applied"):
        alone = s.answer(run=run)
        assert _ids(alone) == [run] and alone["runs"][0]["version"] is None, run


def _removed(s: Served) -> None:
    s.run("first", "a")
    s.approve()
    s.holds("a")
    store.plan_keep(s.conn, s.goal, s.ref("a"), REPO, [])
    store.drop_ref(s.conn, s.goal, s.ref("a"))


def _left_out_then_removed(s: Served) -> None:
    s.leaves_out("a", "Already done: the page has it.")
    store.add_refs(s.conn, s.goal, [(s.ref("a"), REPO)])
    store.drop_ref(s.conn, s.goal, s.ref("a"))


def _taken_by_another_goal(s: Served) -> None:
    """The other goal builds the issue, which is not this goal's to show."""
    first = s.goal
    s.run("first", "a")
    s.moves("a")
    s.holds("a", task_id="build-of-the-other-goal")
    s.goal = first


def _left_out_then_taken(s: Served) -> None:
    first = s.goal
    s.leaves_out("a", "In another repo: the footer is drawn there.")
    s.goal = s._goal()
    store.add_refs(s.conn, s.goal, [(s.ref("a"), REPO)])
    s.goal = first


@pytest.mark.parametrize(
    ("story", "left"),
    [
        pytest.param(lambda s: s.holds("a"), None, id="held, with no run yet"),
        pytest.param(lambda s: s.holds("a", state="closed"), None, id="closed in its tracker"),
        pytest.param(lambda s: s.begins("under-way", "a"), None, id="given to a run, with no link yet"),
        pytest.param(_removed, said.LEFT_GOAL, id="removed by a person"),
        pytest.param(
            lambda s: s.leaves_out("a", "Same work as VL-12, which changes the same page."),
            "Same work as VL-12, which changes the same page.",
            id="left out by the plan",
        ),
        pytest.param(lambda s: s.leaves_out("a", ""), said.LEFT_GOAL, id="left out with no reason"),
        pytest.param(_left_out_then_removed, said.LEFT_GOAL, id="left out, added back and removed"),
        pytest.param(_taken_by_another_goal, said.LEFT_GOAL, id="taken by another goal"),
        pytest.param(
            _left_out_then_taken, "In another repo: the footer is drawn there.", id="left out, then another goal's"
        ),
    ],
)
def test_the_answer_says_why_the_goal_no_longer_has_an_issue(
    s: Served, story: Callable[[Served], None], left: str | None
) -> None:
    story(s)

    answer = s.answer(issue=s.ref("a"))

    assert (answer["left"], answer["task_id"]) == (left, None)


def test_an_issue_whose_link_lost_its_task_has_the_build_its_goal_made_for_it(s: Served) -> None:
    """Plan again takes a failed task off its issue's link, and the Task API keeps one task for each issue. Its page and
    its card on the Board name the same build (membership.builds)."""
    s.task("failed-build", ref=s.ref("a"), status="failed")
    s.holds("a")

    assert s.answer(issue=s.ref("a"))["task_id"] == "failed-build"
    [card] = s.board()["issues"]
    assert (card["task_id"], card["opens"]["task_id"]) == (None, "failed-build")


def test_only_the_goals_own_issues_and_planning_runs_are_found(s: Served) -> None:
    theirs = s.goal
    s.run("their-run", "a")
    s.holds("a")
    s.task("their-fix")
    s.goal = s._goal()
    s.run("run", "b")
    s.holds("b", task_id="build")
    s.task("build", ref=s.ref("b"))
    s.task("document-review", ref="document-review:g:1", kind="document_review")

    for params in (
        {"issue": s.ref("a")},
        {"issue": "nothing"},
        {"run": "their-run"},
        {"run": "their-fix"},
        {"run": "build"},
        {"run": "document-review"},
        {"run": "nothing"},
    ):
        assert s.ask(params).status_code == 404, params
    assert s.ask({"run": "their-run"}, goal=theirs).status_code == 200
    assert s.ask({"issue": s.ref("a")}, goal="g-nothing").status_code == 404


def test_only_a_reader_of_the_goal_is_answered(s: Served) -> None:
    s.holds("a")

    def user(name: str) -> dict[str, str]:
        return {"Authorization": "Bearer svc", "X-MH-Actor": name, "X-MH-Role": "user"}

    assert s.ask({"issue": s.ref("a")}, user("ana")).status_code == 200, "her own goal"
    refused = s.ask({"issue": s.ref("a")}, user("pat"))
    assert refused.status_code == 404
    # As any other read of the goal refuses, before anything is read of its tasks and issues.
    assert refused.json() == s.client.get(f"/v1/goals/{s.goal}/issues", headers=user("pat")).json()


@pytest.mark.parametrize("params", [{}, {"issue": "VL-1", "run": "t-1"}])
def test_the_request_names_an_issue_or_a_run(s: Served, params: dict[str, str]) -> None:
    refused = s.ask(params)

    assert refused.status_code == 422 and "Give issue or run, and only one of the two." in refused.text


@pytest.mark.parametrize("track", [True, False])
def test_an_approved_plan_answers_for_every_issue_it_decided_on_and_created(planned, track: bool) -> None:
    """The records a real approval leaves, with the new issues in the goal's tracker and in Muxxy's own."""
    client, events, github, tasks, _ = planned
    goal, plan, (keep, big, dup) = _decided(client, events, tasks, github, track=track)
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    builds = {t["external_ref"]: t["id"] for t in tasks.tasks.values() if t["task_type"] != "plan"}
    [run] = [t["id"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]

    def ask(**params: str) -> dict[str, Any]:
        return client.get(f"/v1/goals/{goal['id']}/lanes", params=params, headers=OPERATOR).json()

    [served] = ask(run=run)["runs"]
    assert [(i["title"], i["task_id"]) for i in served["given"]] == [
        ("Keep me", builds[keep]), ("Too big", None), ("Duplicate", None),
    ]  # fmt: skip
    store_ref, api_ref = plan["created"]["store"], plan["created"]["api"]
    assert {i["ref"]: i["task_id"] for i in served["created"]} == {ref: builds[ref] for ref in (store_ref, api_ref)}
    for ref, build, left in (
        (keep, builds[keep], None), (big, None, None), (dup, None, "Same as the first."), (api_ref, builds[api_ref], None),
    ):  # fmt: skip
        answer = ask(issue=ref)
        assert (answer["task_id"], answer["left"], answer["runs"]) == (build, left, [served]), ref
