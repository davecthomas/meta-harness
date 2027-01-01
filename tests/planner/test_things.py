"""The table of kinds a conversation looks things up in (planner/things.py): what each kind of work finds, newest first
and finished or not, and the card a goal's, a plan's and a task's answer carries."""

from __future__ import annotations

import dataclasses

import jsonschema
import pytest
import talk_lists

from meta_harness import display, said
from meta_harness.events import types
from meta_harness.planner import goal_types, membership, review_run, talk_tools, things, things_work, updates

PULL = "https://github.com/acme/web/pull/{}"
GOALS = [
    {"id": "g-1", "title": "Speed up the build", "status": "active", "type": "issues",
     "created_at": "2026-12-01T10:00:00+00:00", "started_at": "2026-12-02T10:00:00+00:00",
     "standing": {"said": {"text": "It is running. Its second task is next."}}},
    {"id": "g-2", "title": "Export button", "status": "met", "type": "spec",
     "created_at": "2026-12-03T10:00:00+00:00", "started_at": "2026-12-04T10:00:00+00:00",
     "standing": {"said": {"text": "It is met."}}},
    {"id": "g-3", "title": "Write a guide", "status": "planning", "type": "spec",
     "created_at": "2026-12-03T12:00:00+00:00", "started_at": None, "standing": None},
]  # fmt: skip


def _task(n: int, status: str, changed: str, **also: object) -> dict:
    return {"id": f"t-{n}", "title": f"Task {n}", "status": status, "goal_id": "g-2", "pr_url": None, "repo": "acme/web",
            "created_at": "2026-12-01T00:00:00+00:00", "updated_at": "2026-12-31T00:00:00+00:00",
            "status_changed_at": changed, **also}  # fmt: skip


# The task updated last is not the one whose status changed last.
TASKS = [
    _task(1, "running", "2026-12-05T10:00:00+00:00", pr_url=PULL.format(1)),
    _task(2, "closed", "2026-12-07T22:57:00+00:00", pr_url=PULL.format(2)),
    _task(3, "failed", "2026-12-06T10:00:00+00:00", updated_at="2026-12-31T09:00:00+00:00"),
]
SMOKE = _task(9, "closed", "2026-12-30T00:00:00+00:00", task_type="smoke", goal_id=None)
LINT_STOPPED = {"name": "Lint", "stop": "time_limit", "reason": "", "limit_seconds": 600}


class Tasks:
    """The Task API client, as a finder reads it."""

    def __init__(self, rows: list[dict] = TASKS) -> None:
        self.rows = [*rows, SMOKE]

    def list(self, statuses: object, goal_id: str | None, limit: object) -> list[dict]:
        return [dict(row) for row in self.rows if not goal_id or row["goal_id"] == goal_id]

    def newest(self, limit: int, goal_id: str | None = None, stage: str | None = None) -> dict:
        return talk_lists.newest_tasks(self.rows, limit, goal_id, stage)

    def get(self, task_id: str) -> dict:
        return next(dict(row) for row in self.rows if row["id"] == task_id)

    def of_ids(self, ids: list[str]) -> list[dict]:
        return [dict(row) for row in self.rows if row["id"] in ids]


class Events:
    """The event service as `things_events.newest` reads it: each event meets its type's schema, and a read gives the
    last ones before a position."""

    def __init__(self, *told: tuple) -> None:
        self.all, self.reads = [], 0
        for position, (kind, of, at, payload) in enumerate(told, start=1):
            version = max(version for name, version in types.by_key() if name == kind)
            jsonschema.validate(payload, types.by_key()[(kind, version)].json_schema)
            self.all.append({"position": position, "event_type": kind, "task_id": of if of.startswith("t-") else None,
                             "run_id": None, "time_utc": f"2026-12-{at}:00+00:00", "payload": payload})  # fmt: skip

    def read(self, from_position: int, limit: int, *, before_position: int, event_type: str, **held: str) -> dict:
        self.reads += 1
        goal_of = {row["id"]: row["goal_id"] for row in [*TASKS, SMOKE]}
        fits = [
            event
            for event in self.all
            if event["position"] < before_position
            and event["event_type"] in event_type.split(",")
            and held.get("task_id") in (None, event["task_id"])
            and held.get("goal_id") in (None, event["payload"].get("goal_id"), goal_of.get(event["task_id"]))
        ]
        return {"events": fits[-limit:]}


def _checks(n: int, at: str, sha: str, state: str, **also: object) -> tuple:
    return "pull_request_checks", f"t-{n}", at, {"head_sha": sha, "state": state, "failed": [], "round": 1, **also}


def _pull(kind: str, n: int, at: str, **also: object) -> tuple:
    also = {"head_sha": "a"} | also if kind != "pull_request_created" else also
    return kind, f"t-{n}", at, {"pr_url": PULL.format(n), **also}


def _review(n: int, at: str, round_no: int, verdict: str, findings: int = 0) -> tuple:
    return "pull_request_reviewed", f"t-{n}", at, {
        "round": round_no, "verdict": verdict, "reviewer": "r", "head_sha": "a", "findings": findings}  # fmt: skip


def _goal_review(noun: str, at: str, goal: str, version: int | str, round_no: int = 1) -> tuple:
    return f"{noun}_review_finished", "", at, {
        "goal_id": goal, "version": version, "round": round_no, "state": "done", "findings": 0, "blocking": 0}  # fmt: skip


def _update(at: str, goal: str, number: int) -> tuple:
    return "goal_update_written", "", at, {"goal_id": goal, "number": number, "model": "m", "usd_cost": "0"}


TOLD = (
    ("plan_saved", "", "03T10:00", {"goal_id": "g-2", "version": 1, "source": "planned", "drafts": 2}),
    ("plan_saved", "", "03T11:00", {"goal_id": "g-2", "version": 2, "source": "edited", "drafts": 3}),
    ("plan_approved", "", "04T10:00", {"goal_id": "g-2", "version": 2, "issues": []}),
    ("plan_saved", "", "05T10:00", {"goal_id": "g-1", "version": 1, "source": "planned", "drafts": 1}),
    _pull("pull_request_created", 2, "06T10:00", created_at="2026-12-06T10:00:00+00:00"),
    _checks(2, "06T10:10", "a1", "failed", failed=["Lint"]),
    _review(2, "06T10:20", 1, "changes", 2),
    _checks(2, "06T10:30", "b2", "passed"),
    _review(2, "06T10:40", 2, "clean"),
    _pull("pull_request_created", 1, "06T11:00", created_at="2026-12-06T11:00:00+00:00"),
    _pull("pull_request_merged", 2, "07T22:00", repo="acme/web"),
    ("merge_checks", "t-2", "07T22:50", {"merge_sha": "m1", "state": "passed", "deploy_check": "Deploy", "live": True}),
    # It went live while another check still ran, so its checks have no outcome yet.
    ("merge_checks", "t-1", "07T23:10", {"merge_sha": "m2", "state": "pending", "deploy_check": "D", "live": True}),
    _goal_review("plan", "03T10:30", "g-2", 1),
    _goal_review("plan", "05T10:30", "g-1", 1),
    _goal_review("document", "01T10:30", "g-1", "v1"),
    _goal_review("document", "03T10:30", "g-2", "v1", 2),
    _update("04T09:00", "g-1", 1),
    _update("04T10:00", "g-2", 1),
    _update("05T10:00", "g-2", 2),
)
ISSUES = {
    "g-1": [{"ref": "jira:VL-1", "title": "Cache the build", "says": "Running now.", "task_id": "t-1",
             "changed_at": "2026-12-05T10:00:00+00:00"}],
    "g-2": [{"ref": "jira:VL-2", "title": "Add the button", "says": "Done.", "task_id": "t-2",
             "changed_at": "2026-12-07T22:57:00+00:00"},
            {"ref": "jira:VL-3", "title": "", "says": "Not picked up.", "task_id": None,
             "changed_at": "2026-12-03T10:00:00+00:00"}],
}  # fmt: skip
RUNS = {
    "t-2": [
        {"attempt": 1, "run_id": "r-1", "decision": "next_candidate", "why": "Its sandbox stopped.",
         "ended_at": "2026-12-06T09:00:00+00:00"},
        {"attempt": 2, "run_id": "r-2", "decision": "finished", "why": None, "ended_at": "2026-12-06T09:59:00+00:00"},
    ],
    "t-3": [{"attempt": 1, "run_id": "r-3", "decision": "final", "why": None, "ended_at": "2026-12-06T08:00:00+00:00"}],
}  # fmt: skip


async def _issues(goal_id: str) -> dict:
    return {"issues": [dict(row) for row in ISSUES.get(goal_id, [])]}


def _source(*told: tuple, tasks: Tasks | None = None, zone: str = "UTC") -> talk_tools.Session:
    reads = talk_tools.Reads(
        goals=lambda: [dict(goal) for goal in GOALS if goal["status"] != "met"],
        goal=lambda goal_id: next(dict(goal) for goal in GOALS if goal["id"] == goal_id),
        plan=lambda goal_id: {},
        search=lambda text: {},
        goal_page=talk_lists.goal_page(GOALS),
        attempts=lambda task_id: RUNS.get(task_id, []),
        issues=_issues,
    )
    return talk_tools.Session(tasks or Tasks(), events=Events(*told), reads=reads, zone=zone)


@pytest.fixture
def saved(monkeypatch) -> None:
    """The stored reviews and updates that the events of TOLD name, as their owners' modules read them."""

    def review(subject: review_run.Subject, goal_id: str, *, version: int | str) -> dict:
        return {"says": f"The {subject.noun} review found nothing."}

    def latest(goal_id: str, limit: int) -> list[dict]:
        told = [(at, each["number"]) for kind, _, at, each in TOLD
                if kind == "goal_update_written" and each["goal_id"] == goal_id]  # fmt: skip
        rows = [{"number": n, "headline": "It moves.", "created_at": f"2026-12-{at}:00+00:00"} for at, n in told]
        return rows[::-1][:limit]

    monkeypatch.setattr(review_run, "current", review)
    monkeypatch.setattr(updates, "latest", latest)


@pytest.mark.usefixtures("saved")
@pytest.mark.parametrize(
    ("kind", "names"),
    [
        # Export button is met, and no reader sees the smoke task the deploy made.
        ("goal", ["Export button", "Write a guide", "Speed up the build"]),
        ("task", ["Task 2", "Task 3", "Task 1"]),
        ("plan", ["Version 1 of the plan of Speed up the build", "Version 2 of the plan of Export button",
                  "Version 1 of the plan of Export button"]),
        ("run", ["Attempt 2 of Task 2", "Attempt 1 of Task 2", "Attempt 1 of Task 3"]),
        ("pull_request", ["PR acme/web#2 of Task 2", "PR acme/web#1 of Task 1"]),
        ("checks", ["Checks after the merge of Task 2", "Checks of Task 2", "Checks of Task 2"]),
        ("review", ["Review 2 of Task 2", "Review 1 of Task 2"]),
        ("issue", ["VL-2: Add the button", "VL-1: Cache the build", "VL-3"]),
        ("plan_review", ["Review of plan version 1 for Speed up the build", "Review of plan version 1 for Export button"]),
        ("document_review", ["Document review 2 for Export button", "Document review 1 for Speed up the build"]),
        ("update", ["Update 2 on Export button", "Update 1 on Export button", "Update 1 on Speed up the build"]),
        ("deploy", ["Task 1", "Task 2"]),
    ],
)  # fmt: skip
async def test_look_gives_the_newest_of_a_kind_first_with_finished_ones_among_them(kind, names):
    found = await things.look(_source(*TOLD), kind, most=8)
    assert [one["name"] for one in found["things"]] == names
    assert all(one["says"].endswith(".") and one["when"] for one in found["things"])
    # A name alone is said, and never an id, which a person cannot use.
    assert not any(marker in str(found["things"]) for marker in ("g-1", "g-2", "t-1", "t-2", "r-1", "github.com"))


@pytest.mark.parametrize(
    ("kind", "which", "names"),
    [
        ("goal", "open", ["Write a guide", "Speed up the build"]),
        ("goal", "ended", ["Export button"]),
        ("goal", "spec", ["Export button", "Write a guide"]),
        ("task", "stopped", ["Task 3"]),
        ("task", "done", ["Task 2"]),
        ("pull_request", "opened", ["PR acme/web#1 of Task 1"]),
        ("pull_request", "merged", ["PR acme/web#2 of Task 2"]),
        ("pull_request", "closed", []),
    ],
)
async def test_a_kind_is_narrowed_by_each_word_its_row_names(kind, which, names):
    assert which in things.ROWS[kind].narrows
    found = await things.look(_source(*TOLD), kind, which=which, most=8)
    assert [one["name"] for one in found["things"]] == names


async def test_a_search_held_to_one_goal_or_task_gives_its_own_alone(monkeypatch):
    source = _source(*TOLD)
    assert [one["name"] for one in await things_work.goals(source, task="t-1", most=8)] == ["Export button"]
    assert await things_work.goals(source, goal="g-2", which="open", most=8) == []
    assert [one["name"] for one in await things_work.tasks(source, task="t-3", most=8)] == ["Task 3"]
    assert await things_work.tasks(source, task="t-3", which="done", most=8) == []
    # A task whose issue left the goal is passed over, and the next one is given in its place.
    monkeypatch.setattr(membership, "gone", lambda tasks: {"t-2"})
    assert [one["name"] for one in await things_work.tasks(source, goal="g-2", most=1)] == ["Task 3"]


def test_several_of_a_kind_are_said_in_the_plural():
    assert [row.many for row in things.ROWS.values()][:7] == [
        "goals", "plans", "tasks", "runs", "pull requests", "checks", "reviews of a pull request"]  # fmt: skip


def test_a_goal_is_narrowed_by_every_type_there_is():
    assert {each.name for each in goal_types.TYPES} < set(things.ROWS["goal"].narrows)


async def test_a_goal_is_said_by_when_it_started_and_where_it_stands():
    says = {one["name"]: one["says"] for one in await things_work.goals(_source(), most=8)}
    assert says == {
        "Speed up the build": "Speed up the build started. It is running.",
        "Export button": "Export button started. It is met.",
        "Write a guide": "Goal created: Write a guide.",
    }


@pytest.mark.parametrize(
    ("row", "says"),
    [
        ({"status": "queued", "pr_url": None}, "Task 1 is waiting to start."),
        ({"status": "running", "pr_url": None}, "Task 1 is running."),
        ({"status": "running"}, "Task 1 is in review."),
        ({"status": "ready"}, "Task 1 reached the merge step."),
        ({"status": "closed"}, "Task 1 finished."),
        ({"status": "failed"}, "Task 1 failed."),
        ({"status": "canceled"}, "Task 1 was canceled."),
    ],
)
def test_a_task_is_said_by_where_it_stands(row, says):
    assert things_work.task_thing(TASKS[0] | row)["says"] == says


async def test_a_pull_request_opened_and_then_merged_is_given_once_as_merged():
    pulls = await things_work.pull_requests(_source(*TOLD), task="t-2", most=8)
    assert [(one["name"], one["says"], one["state"]) for one in pulls] == [
        ("PR acme/web#2", "PR acme/web#2 merged.", "merged")
    ]
    # The planner can record the opening after the merge. The time it gives for it still comes first.
    late = (TOLD[10], _pull("pull_request_created", 2, "08T10:00", created_at="2026-12-06T10:00:00+00:00"))
    assert [one["state"] for one in await things_work.pull_requests(_source(*late), task="t-2", most=8)] == ["merged"]


@pytest.mark.parametrize(
    ("told", "says"),
    [
        (_checks(1, "08T10:00", "c", "passed"), ["The checks of its pull request passed."]),
        (_checks(1, "08T10:00", "c", "failed", failed=["Lint"]),
         [said.first(said.happened("fixing_checks", {"checks": ["Lint"]}))]),
        (_checks(1, "08T10:00", "c", "stopped", stopped=[LINT_STOPPED]), ["Lint stopped at its 10-minute time limit."]),
        (_checks(1, "08T10:00", "c", "none"), []),
        (_checks(1, "08T10:00", "c", "replaced"), []),
        (("merge_checks", "t-1", "08T10:00", {"merge_sha": "m", "state": "pending", "failed": ["Deploy"]}), []),
        (("merge_checks", "t-1", "08T10:00", {"merge_sha": "m", "state": "failed", "failed": ["Deploy"]}),
         ["Checks failed on the default branch: Deploy."]),
        # A merge commit's stopped checks are recorded beside a state that says the rest passed.
        (("merge_checks", "t-1", "08T10:00", {"merge_sha": "m", "state": "passed", "stopped": [LINT_STOPPED]}),
         ["Lint stopped at its 10-minute time limit."]),
    ],
    ids=["passed", "failed", "stopped", "no checks", "replaced", "pending", "failed after the merge",
         "stopped after the merge"],
)  # fmt: skip
async def test_checks_are_said_by_their_outcome_and_a_record_of_none_is_skipped(told, says):
    assert [one["says"] for one in await things_work.checks(_source(told), task="t-1", most=8)] == says


async def test_the_checks_of_one_commit_are_one_thing_said_as_they_ended_last():
    again = (_checks(1, "08T10:00", "c", "failed", failed=["Lint"]), _checks(1, "08T11:00", "c", "passed"))
    found = await things_work.checks(_source(*again), task="t-1", most=8)
    assert [one["says"] for one in found] == ["The checks of its pull request passed."]


async def test_a_review_says_what_its_round_found():
    told = (_review(1, "08T10:00", 1, "changes", 1), _review(1, "08T11:00", 2, "changes", 3),
            _review(1, "08T12:00", 3, "changes"), _review(1, "08T13:00", 4, "clean"))  # fmt: skip
    assert [one["says"] for one in await things_work.reviews(_source(*told), task="t-1", most=8)] == [
        "Review 4 of its pull request found nothing to change.",
        "Review 3 of its pull request asked for changes.",
        "Review 2 of its pull request asked for 3 changes.",
        "Review 1 of its pull request asked for 1 change.",
    ]


async def test_a_plan_is_a_version_said_as_saved_or_approved():
    found = await things_work.plans(_source(*TOLD), most=8)
    assert [one["says"] for one in found] == [
        "Version 1 of the plan was saved.",
        "Plan approved for Export button.",
        "Version 1 of the plan was saved.",
    ]


async def test_the_plan_of_a_named_goal_gives_it_no_title_and_reads_no_goal_for_one():
    source = _source(*TOLD)

    def no_read(*given: object) -> dict:
        raise AssertionError("a goal was read for a title nobody is told")

    source.reads = dataclasses.replace(source.reads, goal=no_read, goals=no_read, goal_page=no_read)
    found = await things.look(source, "plan", goal="g-2", most=8)
    assert [(one["name"], one["says"], "goal" in one) for one in found["things"]] == [
        ("Version 2 of the plan", "Plan approved for this goal.", False),
        ("Version 1 of the plan", "Version 1 of the plan was saved.", False),
    ]


@pytest.mark.parametrize("decision", sorted(said.RUN_ENDED))
def test_a_run_says_how_it_ended_and_why_when_a_rule_knows(decision):
    assert said.run_ended(decision, None) == said.RUN_ENDED[decision]
    assert said.run_ended(decision, "its sandbox stopped") == f"{said.RUN_ENDED[decision]} Its sandbox stopped."


async def test_a_finder_reads_further_back_until_it_has_enough(monkeypatch):
    monkeypatch.setattr(things_work, "EVENTS_PER_READ", 2)
    newer = [_checks(1, f"08T10:{n:02}", "c", "failed", failed=["Lint"]) for n in range(6)]
    source = _source(_checks(1, "07T10:00", "b", "passed"), *newer)
    assert len(await things_work.checks(source, task="t-1", most=2)) == 2
    assert source.events.reads == 4


@pytest.mark.parametrize(
    ("which", "page"), [("", "EVENTS_PER_READ"), ("closed", "EVENTS_PER_NARROWED_READ")], ids=["any", "narrowed"]
)
async def test_a_search_stops_at_its_last_read_and_says_there_may_be_more(monkeypatch, which, page):
    monkeypatch.setattr(things_work, page, 1)
    monkeypatch.setattr(things_work, "READS_MOST", 3)
    # One pull request, recorded again and again, so a search for two never has enough.
    told = [
        _pull("pull_request_created", 1, f"08T10:{n:02}", created_at=f"2026-12-06T11:{n:02}:00+00:00") for n in range(6)
    ]
    source = _source(*told)
    found = await things.look(source, "pull_request", which=which, most=1)
    assert source.events.reads == 3
    assert len(found["things"]) == (0 if which else 1) and found["more"] is True
    # One read more than the history holds reaches its end, so the answer is whole.
    monkeypatch.setattr(things_work, "READS_MOST", 7)
    assert (await things.look(source, "pull_request", which=which, most=1))["more"] is False


async def test_a_card_gives_no_count_of_a_search_that_stopped_early(monkeypatch):
    monkeypatch.setattr(things_work, "EVENTS_PER_READ", 1)
    monkeypatch.setattr(things_work, "READS_MOST", 2)
    told = [_checks(1, "08T09:00", "a", "passed"), *(_checks(1, f"08T10:{n:02}", "b", "none") for n in range(2))]
    checks = _parts(await _card_of_task(_source(*told), 1))["checks"]
    # It passed over records of no outcome and never reached the one that has one, so it does not say there is none.
    assert checks["more"] is True and "count" not in checks and checks["newest"] == []


async def test_what_belongs_to_a_task_the_person_may_not_read_is_left_out():
    source = _source(*TOLD, tasks=Tasks([TASKS[0]]))
    assert [one["name"] for one in await things_work.pull_requests(source, most=8)] == ["PR acme/web#1 of Task 1"]
    assert await things_work.reviews(source, most=8) == []


def _parts(card: dict) -> dict:
    return {part["kind"]: part for part in card["parts"]}


async def _card_of_task(source: talk_tools.Session, n: int, most: int = talk_tools.MOST) -> dict:
    return await things.card(source, "task", things_work.task_thing(source.tasks.get(f"t-{n}")), most=most)


async def test_a_tasks_card_has_when_it_changed_and_its_runs_pull_request_checks_and_reviews():
    card = await _card_of_task(_source(*TOLD), 2)
    assert card["when"] == display.day_time(TASKS[1]["status_changed_at"], zone="UTC")
    parts = _parts(card)
    assert list(parts) == ["run", "pull_request", "checks", "review"]
    assert {kind: part["count"] for kind, part in parts.items()} == {
        "run": 2, "pull_request": 1, "checks": 3, "review": 2}  # fmt: skip
    newest = {kind: part["newest"][0] for kind, part in parts.items()}
    assert (newest["run"]["name"], newest["run"]["says"]) == ("Attempt 2", "It finished the work.")
    assert newest["pull_request"]["says"] == "PR acme/web#2 merged."
    assert newest["checks"]["says"] == said.next_of("merged", {"found": "passed"})
    assert newest["review"]["says"] == "Review 2 of its pull request found nothing to change."
    assert {part["page"] for part in card["parts"]} == {"task.attempts", "task.changes", "task.checks", "task.reviews"}
    assert card["page"] == "page:/tasks/:task"


async def test_a_card_cut_short_says_there_are_more_and_gives_no_count():
    checks = _parts(await _card_of_task(_source(*TOLD), 2, most=2))["checks"]
    assert checks["more"] is True and "count" not in checks and len(checks["newest"]) == 2


async def test_a_part_with_nothing_is_left_out_and_one_that_cannot_be_read_says_so(monkeypatch):
    source = _source()
    assert (await _card_of_task(source, 1))["parts"] == []

    def broken(*given: object, **held: object) -> dict:
        raise RuntimeError("the event service went away")

    monkeypatch.setattr(source.events, "read", broken)
    card = await _card_of_task(source, 2)
    # The runs are read another way, so they are still said.
    assert [(part["kind"], part.get("unread", False)) for part in card["parts"]] == [
        ("run", False), ("pull_request", True), ("checks", True), ("review", True)]  # fmt: skip


async def test_a_cards_time_is_the_one_the_persons_clock_shows():
    moment = TASKS[1]["status_changed_at"]
    said_in = {
        zone: (await _card_of_task(_source(zone=zone), 2))["when"] for zone in ("America/Chicago", "Europe/Berlin")
    }
    assert said_in == {zone: display.day_time(moment, zone=zone) for zone in said_in}
    assert len(set(said_in.values())) == 2


async def test_a_goals_card_names_its_newest_tasks_finished_ones_too_and_no_more_than_the_most():
    many = [_task(n, "closed" if n % 2 else "running", f"2026-12-{n:02}T10:00:00+00:00") for n in range(10, 22)]
    source = _source(tasks=Tasks(many))
    part = _parts(await things.card(source, "goal", things_work.goal_thing(GOALS[1]), most=talk_tools.MOST))["task"]
    assert [one["name"] for one in part["newest"]] == [f"Task {n}" for n in range(21, 21 - talk_tools.MOST, -1)]
    assert part["newest"][0]["says"] == "Task 21 finished." and part["more"] is True


async def test_a_goals_card_counts_every_task_read_before_and_writes_out_only_the_most(monkeypatch):
    written: list[str] = []
    heard = things.heard

    def counted(of: things.Row, one: dict, zone: str = "") -> dict:
        written.append(one["name"])
        return heard(of, one, zone)

    monkeypatch.setattr(things, "heard", counted)
    known = [things_work.task_thing(_task(n, "closed", "2026-12-07T10:00:00+00:00")) for n in range(12)]
    goal = things_work.goal_thing(GOALS[1])
    part = _parts(await things.card(_source(), "goal", goal, most=3, known={"task": known}))["task"]
    assert part["count"] == 12 and [one["name"] for one in part["newest"]] == ["Task 0", "Task 1", "Task 2"]
    assert written == ["Task 0", "Task 1", "Task 2"]


async def test_every_page_of_the_work_is_one_id_and_each_part_is_a_kind():
    work = [things.ROWS[name] for name in ("goal", "plan", "task", "run", "pull_request", "checks", "review")]
    assert len({row.page for row in work}) == len(work)
    assert all(part in things.ROWS for row in work for part in row.parts)
