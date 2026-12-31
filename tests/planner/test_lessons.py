"""Rules Muxxy learns about a repo and writes into its AGENTS.md (planner/lessons.py, docs/technical-design.md, "Repository guidance")."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import ai, code_hosts, db, migrations, work
from meta_harness.config import skills
from meta_harness.planner import lessons, lessons_api, repo_rules
from meta_harness.planner import store as planner_store
from meta_harness.run_service import guidance

NOW = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)


@pytest.fixture
def database():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001 - no Postgres: these tests skip
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def repo(database) -> Iterator[str]:
    """A repo of the test's own. Its rules go at the end, since the check of kept rules reads every repo there is."""
    name = f"o/r-{uuid.uuid4().hex[:8]}"
    yield name
    with db.connect(autocommit=True) as conn:
        for table in ("repo_rule", "repo_guidance"):
            conn.execute(f"DELETE FROM planner.{table} WHERE repo = %s", (name,))


@pytest.fixture
def goal_id(database, repo) -> str:
    with db.connect(autocommit=True) as conn:
        made = planner_store.create(conn, "dave", planner_store.NewGoal(statement="x", repos=[repo], label=None))
    return made["id"]


class Events:
    """The event service's read: by type and by task, as the real one filters."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    def read(self, position: int, limit: int, **filters: str) -> dict:
        types = filters["event_type"].split(",")
        found = [
            e
            for e in self.events
            if e["position"] > position
            and e["event_type"] in types
            and filters.get("task_id", e["task_id"]) == e["task_id"]
        ]
        return {"events": found[:limit]}


def _rounds(task_id: str, start: int, *bodies: str, outcome: str = "fixed") -> list[dict]:
    """A task's review rounds, one finding each, every finding judged by the next round."""
    made: list[dict] = []
    for n, body in enumerate(bodies, 1):
        at = start + 10 * n
        made += [
            {
                "position": at,
                "task_id": task_id,
                "event_type": "review_submitted",
                "payload": {"verdict": "changes", "findings": [{"path": "src/a.py", "body": body}]},
            },
            {
                "position": at + 1,
                "task_id": task_id,
                "event_type": "pull_request_reviewed",
                "payload": {"round": n, "verdict": "changes"},
            },
            {
                "position": at + 2,
                "task_id": task_id,
                "event_type": "finding_resolved",
                "payload": {"round": n, "finding": 1, "outcome": outcome, "judged_in": n + 1},
            },
        ]
    return made


class NoHost:
    """A code host with no checks to read."""

    async def check_runs(self, repo: str, sha: str) -> list:
        return []

    async def failed_job_log(self, repo: str, run_id: int, check: str) -> str:
        return ""


class Tasks:
    def __init__(self, tasks: dict[str, dict]) -> None:
        self.tasks = tasks

    def get(self, task_id: str) -> dict:
        return self.tasks.get(task_id, {})


class Model:
    """The lessons model: answers in turn, keeping each prompt it was sent and who paid."""

    def __init__(self, *answers: dict) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.payers: list[Any] = []

    async def __call__(self, asking: work.Work, system: str, prompt: str, schema: dict) -> dict:
        self.prompts.append(prompt.text)
        self.payers.append(asking)
        return self.answers.pop(0)


def _rules(repo: str, origin: str = "learned") -> list[tuple]:
    with db.connect() as conn:
        return conn.execute(
            "SELECT text, status, events, tasks, proposed_task FROM planner.repo_rule WHERE repo = %s AND origin = %s "
            "ORDER BY id",
            (repo, origin),
        ).fetchall()


def _set_status(repo: str, status: str, proposed_task: str | None = None) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.repo_rule SET status = %s, proposed_task = %s WHERE repo = %s",
            (status, proposed_task, repo),
        )


@pytest.mark.db
async def test_a_rule_seen_in_three_events_across_two_tasks_waits_for_the_next_coding_run(repo, goal_id):
    lessons.seen(repo, "", "")
    events = Events(_rounds("t-1", 0, "unformatted") + _rounds("t-2", 100, "run ruff", "format"))
    tasks = Tasks({t: {"repo": repo, "goal_id": goal_id} for t in ("t-1", "t-2")})
    model = Model({"supports": [], "new": [{"text": "Run `ruff format` before finishing.", "items": [1, 2, 3, 9]}]})

    await lessons.learn(events, tasks, NoHost(), model, now=NOW)

    assert _rules(repo) == [("Run `ruff format` before finishing.", "rule", 3, ["t-1", "t-2"], None)]
    assert "unformatted" in model.prompts[0], "the evidence is sent as data"
    waiting = [r["text"] for r in lessons.seen(repo, "b1", "# Rules")]
    standard = {words for _, words in skills.standard_rules()}
    assert [text for text in waiting if text not in standard] == ["Run `ruff format` before finishing."]
    # Learned once a day: a second pass the same day reads nothing.
    await lessons.learn(events, tasks, NoHost(), Model(), now=NOW + timedelta(hours=1))


@pytest.mark.db
async def test_one_tasks_quirk_stays_a_candidate_and_new_evidence_counts_under_it(repo, goal_id):
    lessons.seen(repo, "", "")
    tasks = Tasks({t: {"repo": repo, "goal_id": goal_id} for t in ("t-1", "t-2")})
    first = Model({"supports": [], "new": [{"text": "Keep routes thin.", "items": [1]}]})
    second_items = Events(_rounds("t-2", 0, "fat route", "fat again") + _rounds("t-1", 100, "x"))
    await lessons.learn(
        Events(_rounds("t-1", 0, "fat route") + _rounds("t-2", 100, "y")), tasks, NoHost(), first, now=NOW
    )
    assert _rules(repo)[0][1:3] == ("candidate", 1)

    second = Model({"supports": [{"id": _ids(repo)[0], "items": [1, 2]}], "new": []})
    await lessons.learn(second_items, tasks, NoHost(), second, now=NOW + timedelta(days=2))

    assert _rules(repo)[0][1:4] == ("rule", 3, ["t-1", "t-2"])


def _ids(repo: str) -> list[int]:
    with db.connect() as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT id FROM planner.repo_rule WHERE repo = %s AND origin = 'learned' ORDER BY id", (repo,)
            )
        ]


@pytest.mark.db
async def test_a_removed_rule_is_never_learned_again(repo, goal_id):
    lessons.seen(repo, "", "")
    with db.connect(autocommit=True) as conn:
        conn.execute("INSERT INTO planner.repo_rule (repo, text, status) VALUES (%s, 'Use tabs.', 'removed')", (repo,))
    tasks = Tasks({t: {"repo": repo, "goal_id": goal_id} for t in ("t-1", "t-2")})
    model = Model({"supports": [], "new": [{"text": "use tabs.", "items": [1, 2]}]})
    await lessons.learn(
        Events(_rounds("t-1", 0, "tabs") + _rounds("t-2", 100, "tabs")), tasks, NoHost(), model, now=NOW
    )

    assert _rules(repo) == [("Use tabs.", "removed", 0, [], None)]
    assert "Use tabs." in model.prompts[0].split("Removed by a person")[1], "the model is told it was removed"


class LongModel(Model):
    """A model whose answer runs past its length limit when the prompt lists more than `most` evidence items."""

    def __init__(self, most: int, *answers: dict) -> None:
        super().__init__(*answers)
        self.most = most
        self.listed: list[int] = []

    async def __call__(self, asking: work.Work, system: str, prompt: str, schema: dict) -> dict:
        self.listed.append(prompt.text.count('"item":'))
        if self.listed[-1] > self.most:
            raise ai.AiError("The model did not finish (length).", finish="length")
        return await super().__call__(asking, system, prompt, schema)


def _learned_at(repo: str) -> datetime | None:
    with db.connect() as conn:
        return conn.execute("SELECT learned_at FROM planner.repo_guidance WHERE repo = %s", (repo,)).fetchone()[0]


@pytest.mark.db
async def test_an_answer_cut_at_its_length_limit_is_asked_again_with_the_newest_half_of_the_evidence(repo, goal_id):
    lessons.seen(repo, "", "")
    # The two tasks' events overlap in time, so the newest half holds the end of each task's findings.
    events = Events(_rounds("t-1", 0, *[f"a{n}" for n in range(30)]) + _rounds("t-2", 5, *[f"b{n}" for n in range(30)]))
    tasks = Tasks({t: {"repo": repo, "goal_id": goal_id} for t in ("t-1", "t-2")})
    model = LongModel(30, {"supports": [], "new": [{"text": "Keep functions short.", "items": [1, 2]}]})

    await lessons.learn(events, tasks, NoHost(), model, now=NOW)

    assert model.listed == [60, 30]
    sent = model.prompts[0]
    assert all(f'a{n}"' in sent and f'b{n}"' in sent for n in range(15, 30)), "the newest half is sent"
    assert not any(f'a{n}"' in sent or f'b{n}"' in sent for n in range(15)), "the oldest half is left out"
    assert [r[:2] for r in _rules(repo)] == [("Keep functions short.", "candidate")]
    assert _learned_at(repo) == NOW


@pytest.mark.db
async def test_each_call_is_paid_by_the_goal_whose_tasks_gave_most_of_what_it_sends(repo, goal_id):
    """Four findings of one goal's task, then two of another owner's goal. The whole batch is mostly the first goal's,
    and its newest half, which the second call sends, is mostly the second's."""
    with db.connect(autocommit=True) as conn:
        made = planner_store.create(conn, "erin", planner_store.NewGoal(statement="y", repos=[repo], label=None))
    other = made["id"]
    lessons.seen(repo, "", "")
    events = Events(_rounds("t-1", 0, "a0", "a1", "a2", "a3") + _rounds("t-2", 100, "b0", "b1"))
    tasks = Tasks({"t-1": {"repo": repo, "goal_id": goal_id}, "t-2": {"repo": repo, "goal_id": other}})
    asked: list[tuple[work.Work, int]] = []

    async def model(asking: work.Work, system: Any, prompt: Any, schema: dict) -> dict:
        asked.append((asking, prompt.text.count('"item":')))
        if len(asked) == 1:
            raise ai.AiError("The model did not finish (length).", finish="length")
        return {"supports": [], "new": [{"text": "Keep functions short.", "items": [1, 2]}]}

    await lessons.learn(events, tasks, NoHost(), model, now=NOW)

    with db.connect() as conn:
        first, second = planner_store.get(conn, goal_id), planner_store.get(conn, other)
        credited = conn.execute(
            "SELECT goal_id FROM planner.repo_rule WHERE repo = %s AND origin = 'learned'", (repo,)
        ).fetchall()
    assert first["created_by"] != second["created_by"], "the two goals have different owners"
    assert asked == [(work.Work.for_goal(first), 6), (work.Work.for_goal(second), 3)]
    assert credited == [(other,)], "the rule is the goal's that paid for the call that found it"


def test_evidence_shared_evenly_is_paid_by_the_goal_with_the_newest_of_it():
    """Two goals that gave as much evidence each: the same one pays every time, the one whose evidence is newest."""
    items = [{"goal_id": g} for g in ("g-a", "g-b", "g-b", "g-a")]

    assert lessons.payer(items) == "g-a"
    assert lessons.payer(list(reversed(items[:-1]))) == "g-b"
    assert lessons.payer([{"goal_id": "g-a"}, {"goal_id": "g-b"}, {"goal_id": "g-b"}]) == "g-b"
    assert lessons.payer([]) == ""


@pytest.mark.db
async def test_an_answer_cut_twice_waits_a_day_before_the_next_try(repo, goal_id):
    lessons.seen(repo, "", "")
    events = Events(_rounds("t-1", 0, "a", "b") + _rounds("t-2", 100, "c", "d"))
    tasks = Tasks({t: {"repo": repo, "goal_id": goal_id} for t in ("t-1", "t-2")})
    model = LongModel(0)

    await lessons.learn(events, tasks, NoHost(), model, now=NOW)

    assert model.listed == [4, 2]
    assert _learned_at(repo) == NOW, "the next hourly pass does not send the same evidence again"
    await lessons.learn(events, tasks, NoHost(), model, now=NOW + timedelta(hours=1))
    assert model.listed == [4, 2]


@pytest.mark.db
@pytest.mark.parametrize("cuts", [0, 1], ids=["on the first call", "on the call after a cut answer"])
async def test_a_failed_call_that_was_not_cut_at_its_length_limit_is_tried_again_next_pass(repo, goal_id, cuts):
    lessons.seen(repo, "", "")
    events = Events(_rounds("t-1", 0, "a") + _rounds("t-2", 100, "b"))
    tasks = Tasks({t: {"repo": repo, "goal_id": goal_id} for t in ("t-1", "t-2")})
    calls: list[str] = []

    async def refused(asking: work.Work, system: str, prompt: Any, schema: dict) -> dict:
        calls.append(prompt.text)
        if len(calls) <= cuts:
            raise ai.AiError("The model did not finish (length).", finish="length")
        raise ai.AiError("The HTTP Gateway did not answer, so the model was not asked.")

    await lessons.learn(events, tasks, NoHost(), refused, now=NOW)

    assert len(calls) == cuts + 1
    assert _learned_at(repo) is None


def test_the_learn_schema_bounds_the_answer_in_words_its_provider_takes():
    """The provider refuses maxItems (planner/next_steps.py), so the bounds are in the descriptions."""

    def keys(node: Any) -> set[str]:
        if isinstance(node, dict):
            return set(node) | {k for v in node.values() for k in keys(v)}
        return {k for v in node for k in keys(v)} if isinstance(node, list) else set()

    assert not keys(lessons.LEARN_SCHEMA) & {"maxItems", "minItems", "minLength", "maxLength", "pattern"}
    new = lessons.LEARN_SCHEMA["properties"]["new"]
    assert f"at most {lessons.MAX_NEW}" in new["description"]
    assert f"at most {lessons.MAX_CITED}" in new["items"]["properties"]["items"]["description"]


def test_the_evidence_is_what_was_judged_fixed_dismissed_repaired_or_said():
    history = (
        _rounds("t-1", 0, "use the logger")
        + _rounds("t-2", 100, "never mind", outcome="not_fixed")
        + _rounds("t-3", 200, "rename it")
        + [
            {
                "position": 250,
                "task_id": "t-3",
                "event_type": "finding_dismissed",
                "payload": {"round": 1, "finding": 1, "reason": "we like the name"},
            },
            {
                "position": 300,
                "task_id": "t-4",
                "event_type": "pull_request_checks",
                "payload": {"state": "failed", "failed": ["lint"]},
            },
            {"position": 301, "task_id": "t-4", "event_type": "pull_request_checks", "payload": {"state": "passed"}},
            {
                "position": 400,
                "task_id": "t-5",
                "event_type": "operator_message",
                "payload": {"text": "keep the old API"},
            },
        ]
    )
    found = lessons._evidence(Events(history), NOW)
    assert [(i["task_id"], i["kind"].split(":")[0], i["text"]) for i in found] == [
        ("t-1", "a review finding the next round judged fixed", "src/a.py: use the logger"),
        ("t-3", "a review finding a person dismissed", "src/a.py: rename it (why: we like the name)"),
        ("t-4", "a check that failed, then passed after a fix run", "lint"),
        ("t-5", "a person's message to the running task", "keep the old API"),
    ]


def test_the_evidence_is_in_the_order_of_its_events_across_tasks():
    """A task whose first event is oldest can hold the newest evidence, so the items follow the events' order
    and a cut that keeps the end keeps the newest."""
    history = sorted(_rounds("t-1", 0, "old", "newest") + _rounds("t-2", 3, "middle"), key=lambda e: e["position"])
    found = lessons._evidence(Events(history), NOW)
    assert [(i["task_id"], i["text"]) for i in found] == [
        ("t-1", "src/a.py: old"),
        ("t-2", "src/a.py: middle"),
        ("t-1", "src/a.py: newest"),
    ]


def test_a_check_that_stopped_then_passed_is_no_repaired_check():
    """A check GitHub stopped, at its time limit or by a cancel, that passed when it ran again was never fixed by a
    fix run: it teaches no rule. A failure beside such a stop still does."""
    stopped = {"state": "stopped", "failed": [], "stopped": [{"name": "web", "stop": "time_limit"}]}
    history = [
        {"position": 1, "task_id": "t-1", "event_type": "pull_request_checks", "payload": stopped},
        {"position": 2, "task_id": "t-1", "event_type": "pull_request_checks", "payload": {"state": "passed"}},
        {
            "position": 3,
            "task_id": "t-2",
            "event_type": "pull_request_checks",
            "payload": {**stopped, "state": "failed", "failed": ["lint"]},
        },
        {"position": 4, "task_id": "t-2", "event_type": "pull_request_checks", "payload": {"state": "passed"}},
    ]
    found = lessons._evidence(Events(history), NOW)
    assert [(i["task_id"], i["text"]) for i in found] == [("t-2", "lint")]


@pytest.mark.db
def test_a_waiting_rule_is_proposed_with_one_task_only(repo):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status) VALUES (%s, 'Run make check.', 'rule')", (repo,)
        )
    waiting = lessons.seen(repo, "b1", "# Rules")
    taken = lessons.take(repo, "t-9", [r["id"] for r in waiting])
    assert [r["text"] for r in taken if r["origin"] == "learned"] == ["Run make check."]
    assert lessons.take(repo, "t-10", [r["id"] for r in waiting]) == [], "another task does not take it too"
    assert (_rules(repo)[0][1], _rules(repo)[0][4]) == ("proposed", "t-9")
    assert lessons.seen(repo, "b1", "# Rules") == []


@pytest.mark.db
async def test_the_file_decides_kept_and_removed(repo, goal_id):
    with db.connect(autocommit=True) as conn:
        for text in ("Run make check.", "Never edit VERSION."):
            conn.execute(
                "INSERT INTO planner.repo_rule (repo, text, status, proposed_task, goal_id) "
                "VALUES (%s, %s, 'proposed', 't-9', %s)",
                (repo, text, goal_id),
            )
    merged_at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    tasks = Tasks({"t-9": {"status": "closed", "updated_at": merged_at}})
    lessons.seen(repo, "b2", "- Always run `make check` first.")
    ids = _ids(repo)
    asked: list[str] = []

    async def model(asking: work.Work, system: str, prompt: str, schema: dict) -> dict:
        # The pass checks every repo in the database; this test's file is the one that says a rule.
        asked.append(prompt.text)
        return {"said": [ids[0]] if "Always run `make check` first." in prompt.text else []}

    await lessons.check_kept(tasks, model)

    assert [r[:2] for r in _rules(repo)] == [("Run make check.", "kept"), ("Never edit VERSION.", "rule")]
    ours = [prompt for prompt in asked if "Always run `make check` first." in prompt]
    assert len(ours) == 1
    await lessons.check_kept(tasks, model)
    assert len([prompt for prompt in asked if "Always run `make check` first." in prompt]) == 1, "unchanged: no call"


def _add_rules(repo: str, goal_id: str, rules: list[tuple[str, str]]) -> dict[str, int]:
    """Adds (text, status) rules, a proposed one with task t-9, and returns each one's id by its text."""
    with db.connect(autocommit=True) as conn:
        for text, status in rules:
            conn.execute(
                "INSERT INTO planner.repo_rule (repo, text, status, proposed_task, goal_id) VALUES (%s, %s, %s, %s, %s)",
                (repo, text, status, "t-9" if status == "proposed" else None, goal_id),
            )
        rows = conn.execute("SELECT text, id FROM planner.repo_rule WHERE repo = %s", (repo,)).fetchall()
    return dict(rows)


class CutModel:
    """The keep-rules model for one repo's file: an answer about more than `fits` rules is cut at its length limit.
    Prompts about other repos' files are answered with no rule said."""

    def __init__(self, marker: str, rules: dict[str, int], said: set[str], fits: int) -> None:
        self.marker, self.rules, self.said, self.fits = marker, rules, said, fits
        self.asked: list[list[str]] = []

    async def __call__(self, asking: work.Work, system: str, prompt: Any, schema: dict) -> dict:
        if self.marker not in prompt.text:
            return {"said": []}
        listed = [text for text in self.rules if f'"rule": "{text}"' in prompt.text]
        self.asked.append(listed)
        if len(listed) > self.fits:
            raise ai.AiError("The model did not finish (length).", finish="length")
        return {"said": [self.rules[text] for text in listed if text in self.said]}


@pytest.mark.db
async def test_an_answer_cut_at_its_length_limit_is_asked_again_in_two_halves(repo, goal_id):
    ids = _add_rules(
        repo,
        goal_id,
        [(t, "kept") for t in ("Run make check.", "Never edit VERSION.", "Use uv.", "Write docstrings.", "Be brief.")],
    )
    marker = f"# The rules of {repo}"
    lessons.seen(repo, "b2", f"{marker}\n- Be brief.\n- Always run `make check` first.\n- Install with uv.")
    model = CutModel(marker, ids, said={"Run make check.", "Use uv."}, fits=2)

    await lessons.check_kept(Tasks({}), model)

    assert [len(listed) for listed in model.asked] == [4, 2, 2], "the rule said word for word is not asked about"
    assert [r[:2] for r in _rules(repo)] == [
        ("Run make check.", "kept"),
        ("Never edit VERSION.", "removed"),
        ("Use uv.", "kept"),
        ("Write docstrings.", "removed"),
        ("Be brief.", "kept"),
    ]


@pytest.mark.db
async def test_rules_a_cut_answer_left_unjudged_stay_as_they_are_and_wait_a_day(repo, goal_id):
    ids = _add_rules(
        repo,
        goal_id,
        [
            ("Run make check.", "kept"),
            ("Never edit VERSION.", "kept"),
            ("Use uv.", "proposed"),
            ("Write docstrings.", "proposed"),
            ("Be brief.", "proposed"),
        ],
    )
    merged_at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    tasks = Tasks({"t-9": {"status": "closed", "updated_at": merged_at}})
    marker = f"# The rules of {repo}"
    lessons.seen(repo, "b2", f"{marker}\n- Be brief.")
    model = CutModel(marker, ids, said=set(), fits=0)

    await lessons.check_kept(tasks, model)

    assert [len(listed) for listed in model.asked] == [4, 2, 2]
    assert [r[:2] for r in _rules(repo)] == [
        ("Run make check.", "kept"),
        ("Never edit VERSION.", "kept"),
        ("Use uv.", "proposed"),
        ("Write docstrings.", "proposed"),
        ("Be brief.", "kept"),
    ], "the rule said word for word is kept, and no unjudged rule is removed or sent back to wait"
    assert _misses(repo) == [0] * 5

    await lessons.check_kept(tasks, model)
    assert len(model.asked) == 3, "the same file: the unjudged rules wait a day"

    lessons.seen(repo, "b3", f"{marker}\n- Be brief.\n")
    await lessons.check_kept(tasks, model)
    assert model.asked[3] == ["Run make check.", "Never edit VERSION.", "Use uv.", "Write docstrings."], (
        "a changed file is checked again at once"
    )


def _misses(repo: str) -> list[int]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT misses FROM planner.repo_rule WHERE repo = %s AND origin = 'learned' ORDER BY id", (repo,)
        ).fetchall()
    return [r[0] for r in rows]


@pytest.mark.db
async def test_a_rule_a_merged_pull_request_lacks_waits_and_is_removed_at_the_second_miss(repo, goal_id):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status, proposed_task, goal_id) "
            "VALUES (%s, 'Run make check.', 'proposed', 't-9', %s)",
            (repo, goal_id),
        )
    merged_at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    tasks = Tasks(
        {"t-9": {"status": "closed", "updated_at": merged_at}, "t-10": {"status": "closed", "updated_at": merged_at}}
    )
    lessons.seen(repo, "b2", "# Rules")
    await lessons.check_kept(tasks, Model({"said": []}))
    assert _rules(repo)[0][1::3] == ("rule", None), "it waits for the next coding run"
    assert _misses(repo) == [1]
    waiting = [r["id"] for r in lessons.seen(repo, "b3", "# Rules") if r["id"] in _ids(repo)]
    assert lessons.take(repo, "t-10", waiting)[0]["text"] == "Run make check.", "the next run is asked again"
    lessons.seen(repo, "b4", "# Rules")
    await lessons.check_kept(tasks, Model({"said": []}))
    assert _rules(repo)[0][1] == "removed"
    assert _misses(repo) == [2]


@pytest.mark.db
async def test_a_rule_a_merged_pull_request_has_is_kept_and_its_misses_reset(repo, goal_id):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status, proposed_task, goal_id, misses) "
            "VALUES (%s, 'Run make check.', 'proposed', 't-9', %s, 1)",
            (repo, goal_id),
        )
    merged_at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    lessons.seen(repo, "b2", "- Run make check.")
    ids = _ids(repo)

    async def model(asking: work.Work, system: str, prompt: str, schema: dict) -> dict:
        return {"said": [ids[0]] if "- Run make check." in prompt.text else []}

    await lessons.check_kept(Tasks({"t-9": {"status": "closed", "updated_at": merged_at}}), model)
    assert _rules(repo)[0][1] == "kept"
    assert _misses(repo) == [0]


@pytest.mark.db
async def test_a_kept_rule_that_leaves_the_file_is_removed(repo, goal_id):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status, goal_id) VALUES (%s, 'Run make check.', 'kept', %s)",
            (repo, goal_id),
        )
    lessons.seen(repo, "b2", "# Rules")
    await lessons.check_kept(Tasks({}), Model({"said": []}))
    assert _rules(repo)[0][1] == "removed"


@pytest.mark.db
async def test_the_goal_of_the_task_that_added_the_standard_rules_pays_to_check_them(repo, goal_id):
    waiting = lessons.seen(repo, "b1", "", "t-9")
    lessons.take(repo, "t-9", [r["id"] for r in waiting])
    merged_at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    tasks = Tasks({"t-9": {"status": "closed", "updated_at": merged_at, "goal_id": goal_id}})
    lessons.seen(repo, "b2", f"# The rules of {repo}")
    payers: list[work.Work] = []

    async def model(asking: work.Work, system: str, prompt: str, schema: dict) -> dict:
        if f"# The rules of {repo}" not in prompt.text:
            return {"said": []}
        payers.append(asking)
        return {"said": [r["id"] for r in waiting]}

    await lessons.check_kept(tasks, model)
    lessons.seen(repo, "b3", f"# The rules of {repo}, changed")
    await lessons.check_kept(tasks, model)

    with db.connect() as conn:
        goal = planner_store.get(conn, goal_id)
    assert payers == [work.Work.for_goal(goal)] * 2, (
        "the merge's check and a later one, both paid by the goal of the task that added the rules"
    )


@pytest.mark.db
async def test_rules_wait_for_a_read_of_the_file_after_their_task_merged(repo, goal_id):
    lessons.seen(repo, "b1", "# Old")
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status, proposed_task, goal_id) "
            "VALUES (%s, 'Run make check.', 'proposed', 't-9', %s)",
            (repo, goal_id),
        )
    later = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    await lessons.check_kept(Tasks({"t-9": {"status": "closed", "updated_at": later}}), Model())
    assert _rules(repo)[0][1] == "proposed", "the copy was read before the merge, so nothing is judged"


@pytest.mark.db
async def test_a_task_that_ends_without_merging_gives_its_rules_back(repo):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status, proposed_task) VALUES (%s, 'x', 'proposed', 't-9')",
            (repo,),
        )
    lessons.seen(repo, "b1", "")
    await lessons.check_kept(Tasks({"t-9": {"status": "canceled"}}), Model())
    assert _rules(repo)[0][1::3] == ("rule", None)


@pytest.mark.db
def test_the_run_service_routes_see_and_take(repo):
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status) VALUES (%s, 'Run make check.', 'rule')", (repo,)
        )
    app = FastAPI()
    lessons_api.register(app, lambda: "the run service")
    client = TestClient(app)
    waiting = client.post("/v1/repo-guidance/seen", json={"repo": repo, "blob": "b", "text": "t"}).json()["rules"]
    taken = client.post("/v1/repo-guidance/take", json={"repo": repo, "task_id": "t-1", "ids": [waiting[0]["id"]]})
    assert taken.json()["rules"] == [{**waiting[0], "tasks": [], "origin": "learned"}]


RULE = "Keep every receipt for a year."


@pytest.mark.parametrize(
    ("file", "words", "says"),
    [
        ("# Rules\n\n- Keep every receipt for a year.\n", RULE, True),
        ("1. Keep every receipt\n   for a year.", RULE, True),
        ("Print once. Keep every receipt for a year. Then stop.", RULE, True),
        ("- Keep every receipt for a year.", "- Keep every receipt for a year.", True),
        ("- Never keep every receipt for a year.", RULE, False),
        ("- Do not: Keep every receipt for a year.", RULE, False),
        ("- Keep every receipt for a yearly audit.", "Keep every receipt for a year", False),
        ("- Keep every receipt for a year and a day.", "Keep every receipt for a year", False),
        ("- Keep every receipt for a year\n  and a day.", "Keep every receipt for a year", False),
        ("Never, for any reason,\nKeep every receipt for a year.", RULE, False),
        ("- Keep every receipt for a year\n- Print once.", "Keep every receipt for a year", True),
        ("- Keep every receipt for a year.", "Keep every receipt for a year", True),
        ("## Data\nKeep every receipt for a year.", RULE, True),
        ("- **Keep every receipt for a year.** Audits ask.", RULE, True),
        ("| Rule | Why |\n| Keep receipts | Audits |\n| Print once | Cost |", "| Keep receipts | Audits |", True),
        ("Print once.\n\n## Data\n\nPrint twice.", "## Data", True),
        ("- keep every receipt for a year.", RULE, False),
        ("", RULE, False),
        ("# Rules", "  ", False),
    ],
)
def test_the_file_says_a_rule_only_word_for_word_as_a_line_or_a_sentence_of_its_own(file, words, says):
    assert repo_rules.says(file, words) is says


def test_a_coding_run_is_asked_to_add_the_rules_and_list_them():
    rule = guidance.Rule("Run make check.")
    asked = guidance.write_ask(False, [rule])
    assert asked.startswith("--- rules to add to the repository's AGENTS.md ---")
    assert "- Run make check." in asked and "each with the tasks it came from" in asked
    both = guidance.write_ask(True, [rule])
    assert "Add a short AGENTS.md" in both and "- Run make check." in both
    assert both.count("--- end of the repository's guidance ---") == 1
    assert guidance.write_ask(True, []) == guidance.add()
    assert guidance.write_ask(False, []) == ""


def test_a_coding_run_is_asked_to_add_the_standard_rules_the_file_lacks():
    standard = guidance.Rule("Do the whole task and nothing more.", "standard")
    asked = guidance.write_ask(False, [guidance.Rule("Run make check.", tasks=("t-1",)), standard])

    assert "Muxxy's rules for design and scope" in asked and "- Do the whole task and nothing more." in asked
    assert "Leave out a rule the file's own rules contradict" in asked
    assert asked.index("Muxxy's rules") < asked.index("each with the tasks it came from") < asked.index("make check")
    new_file = guidance.write_ask(True, [standard])
    assert "Add a short AGENTS.md" in new_file and "- Do the whole task and nothing more." in new_file
    assert new_file.count("--- end of the repository's guidance ---") == 1


def test_the_settings_name_a_model():
    lessons.check_settings()


@pytest.mark.db
def test_a_repo_is_offered_each_standard_rule_once_and_the_taking_task_is_given_them_on_each_run(repo):
    standard = [words for _, words in skills.standard_rules()]

    waiting = lessons.seen(repo, "b1", "", "t-1")

    assert [r["text"] for r in waiting] == standard, "every standard rule waits, as rules.md says it"
    assert lessons.seen(repo, "b1", "", "t-1") == waiting, "a second coding run is offered the same rules, not copies"
    taken = lessons.take(repo, "t-1", [r["id"] for r in waiting])
    assert [(r["text"], r["origin"], r["tasks"]) for r in taken] == [(text, "standard", []) for text in standard]
    assert lessons.seen(repo, "b2", "", "t-2") == [], "another task is not given rules one task took"
    again = lessons.seen(repo, "b2", "", "t-1")
    assert again == waiting, "a later run of the taking task, which may start again from the base, is given them"
    assert lessons.take(repo, "t-1", [r["id"] for r in again]) == taken
    assert lessons.take(repo, "t-2", [r["id"] for r in again]) == [], "nor can another task take them"


@pytest.mark.db
def test_a_reworded_standard_rule_is_the_same_rule_and_one_a_person_took_out_never_comes_back(repo, monkeypatch):
    first = [("whole-task", "Do the whole task."), ("no-extras", "Add no extras."), ("dropped", "A rule dropped.")]
    monkeypatch.setattr(skills, "standard_rules", lambda: first)
    ids = {r["text"]: r["id"] for r in lessons.seen(repo, "b1", "")}
    lessons.take(repo, "t-1", [ids["Do the whole task."]])
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.repo_rule SET status = 'removed' WHERE id = %s", (ids["Do the whole task."],))
    reworded = [("whole-task", "Do the whole task, and nothing more."), ("no-extras", "Add nothing extra.")]
    monkeypatch.setattr(skills, "standard_rules", lambda: reworded)

    waiting = lessons.seen(repo, "b2", "")

    assert [r["text"] for r in waiting] == ["Add nothing extra."], (
        "a waiting rule takes its new words, a removed one stays removed, and one rules.md dropped is not offered"
    )
    assert _rules(repo, "standard")[0][:2] == ("Do the whole task.", "removed")


def test_the_rules_file_is_the_standard_rules():
    standard = skills.standard_rules()
    text = (skills.skills_dir() / skills.RULES_SKILL / skills.RULES_FILE).read_text(encoding="utf-8")
    keys, rules = [key for key, _ in standard], [words for _, words in standard]

    assert len(standard) == len(set(keys)) == len(set(rules)) == text.count("\n- "), "one rule per line, none twice"
    assert not any("<!--" in rule for rule in rules), "a rule's key is not part of its words"
    assert any("Never copy or extend a weak pattern" in rule for rule in rules)
    assert any("Do the whole task and nothing more" in rule for rule in rules)


@pytest.mark.parametrize(
    ("line", "said"),
    [("- Do the whole task.", "a rule with no key"), ("- One. <!-- a -->\n- Two. <!-- a -->", "names two rules")],
)
def test_a_rules_file_with_a_rule_that_has_no_key_or_shares_one_stops_the_planner(tmp_path, monkeypatch, line, said):
    (tmp_path / skills.RULES_SKILL).mkdir()
    (tmp_path / skills.RULES_SKILL / skills.RULES_FILE).write_text(f"# Rules\n\n{line}\n", encoding="utf-8")
    monkeypatch.setattr(skills, "skills_dir", lambda: tmp_path)

    with pytest.raises(RuntimeError, match=said):
        lessons.check_settings()


async def test_a_repaired_check_carries_the_end_of_its_failed_job_log(monkeypatch):
    class Host:
        async def check_runs(self, repo: str, sha: str) -> list:
            assert (repo, sha) == ("o/r", "abc")
            return [SimpleNamespace(name="lint", actions_run=42, ended=code_hosts.FAILED)]

        async def failed_job_log(self, repo: str, run_id: int, check: str) -> str:
            assert (run_id, check) == (42, "lint")
            return "setup\n" * 50 + "E501 line too long in src/a.py"

    monkeypatch.setattr(lessons.acting, "of_goal", lambda goal_id: "app")
    items = lessons._repaired_checks(
        "t-4",
        [
            {
                "event_type": "pull_request_checks",
                "payload": {"state": "failed", "head_sha": "abc", "failed": ["lint"]},
            },
            {"event_type": "pull_request_checks", "payload": {"state": "passed", "head_sha": "def"}},
        ],
    )
    with work.Work.for_deployment("a test").run():
        await lessons._with_logs(Host(), "o/r", "g-1", items, 60)
    assert "check" not in items[0]
    assert items[0]["text"].startswith("lint, whose log ended:\n")
    assert items[0]["text"].endswith("E501 line too long in src/a.py") and len(items[0]["text"]) < 100
