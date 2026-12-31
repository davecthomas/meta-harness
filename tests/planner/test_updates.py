"""The planner's updates on a goal: written from its records when its state changes, and only then.

The planner's API runs against Postgres with fakes for the tracker, the Task API and the event service. The
model is a fake writer, or a mock HTTP Gateway: no model is called.
"""

from types import SimpleNamespace
from datetime import UTC, datetime
import logging
import asyncio
import time
import inspect
import json

import httpx
import pytest

from meta_harness import ai, problems, prompts, remote, retrying, spend, work
from fastapi.testclient import TestClient

from meta_harness import said as plain_words
from meta_harness import db
from meta_harness.config import kinds
from meta_harness.costs import call_source, model_source
from meta_harness.events.types import CHANGES
from meta_harness.planner import issue_standing, planning, store, updates
from meta_harness.planner.service import create_app

from costs.test_costs import Events as CostEvents
from . import document_reviews
from .document_reviews import ASKS, BLOCKS, CLEAN
from .test_document_improve import _fix_task, _in_a_file, _merged, host  # noqa: F401
from .test_goal_changes_waiting import OFF, python_clock_off
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


class Writer:
    """Writes what it is told to, and keeps what it was given."""

    def __init__(self):
        self.calls: list[tuple[dict, dict | None]] = []
        # The goal each update's model call says it is for.
        self.about: list[str] = []
        self.fail: str | None = None

    async def __call__(self, found: dict, before: dict | None) -> updates.Written:
        if self.fail:
            raise updates.UpdateError(self.fail)
        self.calls.append((found, before))
        self.about.append(work.current().goal_id)
        return updates.Written(
            headline=f"Update {len(self.calls)}",
            body="The plan is being drafted.",
            needs_you=[{"what": "Approve the plan.", "ref": ""}],
            next="Tasks start once you approve.",
            model="claude:test-model",
            usd_cost="0.0021",
            request_id="a" * 32,
        )


@pytest.fixture
def world():
    events, tracker, tasks, writer = Events(), WritingTracker(), FakeTasks(), Writer()
    app = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        update_writer=writer,
    )
    with TestClient(app) as client:
        yield client, events, tasks, writer


@pytest.fixture
def at_once(monkeypatch):
    """No wait between two updates of a goal: below the Advanced setting's range, so set on the settings read."""
    real = updates.settings
    monkeypatch.setattr(updates, "settings", lambda: {**real(), "min_seconds": 0})


def _write(goal: dict, tasks, events, writer, **more) -> dict | None:
    return asyncio.run(updates.write(goal, tasks, events, writer, **more))


def _goal(client, goal_id: str) -> dict:
    return client.get(f"/v1/goals/{goal_id}", headers=OPERATOR).json()


def _row(goal_id: str) -> dict:
    """The goal's row as the store reads it, as a pass gives it to updates.write (updates.goals)."""
    with db.connect() as conn:
        return store.get(conn, goal_id)


def _found(**issue) -> dict:
    one = {
        "ref": "github:o/r#1",
        "state": "open",
        "task": "running",
        "pull_request": None,
        "held": None,
        "refused": None,
        "waiting_on_operator_for": None,
        "task_reason": "attempt 1",
        **issue,
    }
    return {
        "goal": {"status": "active", "stage": "build", "stops_after": "build", "spent_usd": "1.00"},
        "plan": None,
        "issues": [one],
    }


def test_the_digest_changes_when_the_goal_moves_and_not_when_it_only_spends():
    before = updates.digest(_found())
    spent = _found(task_reason="attempt 2")
    spent["goal"]["spent_usd"] = "4.00"

    assert updates.digest(spent) == before, "spend and a reason's wording are no news"
    assert updates.digest(_found(task="awaiting_review")) != before
    assert updates.digest(_found(pull_request="https://github.com/o/r/pull/9")) != before
    assert updates.digest(_found(held="large")) != before
    assert updates.digest({**_found(), "goal": {"status": "met"}}) != before


@pytest.mark.parametrize("by", [OFF, -OFF], ids=["ahead", "behind"])
@pytest.mark.parametrize("wait", [0, 30])
def test_the_wait_between_two_updates_is_counted_by_the_database_clock(world, monkeypatch, by, wait):
    """Whichever way Python's clock is off the database's, an update just written holds the next one back for
    min_seconds, and no wait holds none back."""
    client, events, tasks, writer = world
    python_clock_off(monkeypatch, by, updates)
    real = updates.settings
    monkeypatch.setattr(updates, "settings", lambda: {**real(), "min_seconds": wait})
    goal = _feature(client)
    assert _write(goal, tasks, events, writer)["needs_you"] == [], "an update that asks something waits for no one"

    _planned(client, events, tasks, goal, [draft("store")])
    second = _write(_goal(client, goal["id"]), tasks, events, writer)

    assert (second is not None) == (wait == 0)


def test_an_update_is_written_once_for_a_state_and_again_when_the_goal_moves(world, at_once):
    client, events, tasks, writer = world
    goal = _feature(client)

    first = _write(goal, tasks, events, writer)

    assert (first["number"], first["headline"], first["needs_you"], first["plan_version"]) == (
        1,
        "Update 1",
        [],
        None,
    ), "a plan still being drafted cannot be approved, so nothing about it is asked"
    found, before = writer.calls[0]
    assert before is None and found["goal"]["status"] == "planning" and found["plan"]["planning_task"] == "queued"
    [written] = [p for t, p in events.events if t == "goal_update_written"]
    assert {k: written[k] for k in ("goal_id", "number", "model", "usd_cost", "request_id")} == {
        "goal_id": goal["id"],
        "number": 1,
        "model": "claude:test-model",
        "usd_cost": "0.0021",
        "request_id": "a" * 32,
    }
    assert _write(goal, tasks, events, writer) is None, "nothing moved: nothing is written, and nothing spent"
    assert len(writer.calls) == 1

    _planned(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])
    second = _write(_goal(client, goal["id"]), tasks, events, writer)

    assert (second["number"], second["plan_version"]) == (2, 1), "an update keeps the plan version it is about"
    assert second["needs_you"] == [
        {"what": "Approve the plan.", "ref": "", "action": "approve_plan", "task_id": "", "pr_url": ""}
    ], "a need with no action of its own gets the one the goal's state supports"
    found, before = writer.calls[1]
    assert before["headline"] == "Update 1", "the writer is given its last update, to say what changed"
    assert (found["plan"]["version"], found["plan"]["new_tasks"], found["plan"]["approved"]) == (1, 2, False)
    shown = client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()
    assert [u["number"] for u in shown["updates"]] == [2, 1] and shown["enabled"] is True and shown["error"] is None
    assert shown["plan"] == {"version": 1, "replanning": False}, "the page holds the update against the plan now"


def test_an_updates_words_go_through_the_writing_pass_before_a_person_reads_them(world, at_once, monkeypatch):
    from meta_harness.run_service import writing

    client, events, tasks, writer = world
    goal = _feature(client)
    seen: list[str] = []

    async def check_all(texts, transport=None, **how):
        seen.extend(texts)
        plain = "The plan is ready."
        return [
            writing.Outcome(
                text=plain, before=t, findings=1, rewritten=True, kept=True, model="claude:w", usd_cost="0.001"
            )
            if t == "The plan is being drafted."
            else writing.Outcome(text=t)
            for t in texts
        ]

    monkeypatch.setattr(writing, "check_all", check_all)
    saved = _write(goal, tasks, events, writer)

    assert saved["body"] == "The plan is ready." and saved["headline"] == "Update 1"
    assert {"Update 1", "The plan is being drafted.", "Tasks start once you approve."} <= set(seen)
    assert all(need["what"] in seen for need in saved["needs_you"])
    [event] = [e for e in events.events if e[0] == "goal_update_written"]
    passed = event[1]["writing"]
    assert (passed["kind"], passed["rewritten"], passed["kept"], passed["usd_cost"]) == ("update", 1, 1, "0.001")
    assert passed["changes"] == [{"before": "The plan is being drafted.", "after": "The plan is ready."}]


def test_a_plain_language_rewrite_is_recorded_though_no_scanner_ran(world, at_once, monkeypatch):
    from meta_harness.run_service import writing

    client, events, tasks, writer = world
    goal = _feature(client)

    async def check_all(texts, transport=None, **how):
        return [
            writing.Outcome(
                text="We're drafting the plan.",
                before=t,
                rewritten=True,
                kept=True,
                model="claude:w",
                usd_cost="0.001",
                skill="speak-simply",
            )
            if t == "The plan is being drafted."
            else writing.Outcome(text=t)
            for t in texts
        ]

    monkeypatch.setattr(writing, "check_all", check_all)
    saved = _write(goal, tasks, events, writer)

    assert saved["body"] == "We're drafting the plan."
    [event] = [e for e in events.events if e[0] == "goal_update_written"]
    passed = event[1]["writing"]
    assert (passed["findings"], passed["rewritten"], passed["skills"]) == (0, 1, ["speak-simply"])


def test_a_text_the_writing_pass_empties_keeps_the_models_words_and_the_update_is_saved_once(
    world, at_once, monkeypatch, caplog
):
    from meta_harness.run_service import writing

    client, events, tasks, writer = world
    goal = _feature(client)

    async def check_all(texts, transport=None, **how):
        return [
            writing.Outcome(text="", before=t, kept=True, emptied=True)
            if t == "Tasks start once you approve."
            else writing.Outcome(
                text="The plan is ready.", before=t, findings=1, rewritten=True, kept=True, usd_cost="0.001"
            )
            if t == "The plan is being drafted."
            else writing.Outcome(text=t)
            for t in texts
        ]

    monkeypatch.setattr(writing, "check_all", check_all)
    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        saved = _write(goal, tasks, events, writer)

    assert saved["number"] == 1 and saved["next"] == "Tasks start once you approve.", "kept as the model wrote it"
    assert saved["body"] == "The plan is ready.", "the other texts keep their rewrites"
    withheld = [r for r in caplog.records if "as the model wrote it" in r.getMessage()]
    assert len(withheld) == 1 and withheld[0].problem == "work"
    [event] = [p for t, p in events.events if t == "goal_update_written"]
    assert event["writing"]["changes"] == [{"before": "The plan is being drafted.", "after": "The plan is ready."}]

    assert _write(goal, tasks, events, writer) is None, "the same state is not written again"
    assert len(writer.calls) == 1


def test_a_credential_redacted_from_a_text_the_writing_pass_empties_stays_out(world, at_once, monkeypatch):
    from meta_harness.outbound import credentials
    from meta_harness.run_service import writing

    client, events, tasks, writer = world
    goal = _feature(client)
    token = "ghp_" + "a1B2" * 9

    async def leaky(found: dict, before: dict | None) -> updates.Written:
        written = await writer(found, before)
        written.next = f"Use {token} to start."
        return written

    async def check_all(texts, transport=None, **how):
        return [
            writing.Outcome(text="", before=t, kept=True, emptied=True)
            if "[redacted]" in t
            else writing.Outcome(text=t)
            for t in texts
        ]

    monkeypatch.setattr(credentials, "enabled", lambda: True)
    monkeypatch.setattr(writing, "check_all", check_all)
    saved = _write(goal, tasks, events, leaky)

    assert saved["next"] == "Use [redacted] to start.", "the redacted words, never the credential"
    assert token not in str(updates.latest(goal["id"]))


def test_a_redaction_that_blocks_still_stops_the_update(world, at_once, monkeypatch):
    from meta_harness.outbound import credentials

    client, events, tasks, writer = world
    goal = _feature(client)

    def broken(text):
        raise RuntimeError("the scanner is gone")

    monkeypatch.setattr(credentials, "enabled", lambda: True)
    monkeypatch.setattr(credentials, "redact", broken)

    with pytest.raises(updates.UpdateError, match="redact"):
        _write(goal, tasks, events, writer)
    assert updates.latest(goal["id"]) == [], "nothing unredacted reaches the page"


def test_two_updates_keep_their_distance_and_a_goal_has_only_its_share(world, monkeypatch):
    client, events, tasks, writer = world
    goal = _feature(client)
    assert _write(goal, tasks, events, writer)["number"] == 1
    _planned(client, events, tasks, goal, [draft("store")])
    moved = _goal(client, goal["id"])

    def asks(needs: str) -> None:
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal_update SET needs_you = %s::jsonb WHERE goal_id = %s", (needs, goal["id"]))

    asks("[]")
    assert _write(moved, tasks, events, writer) is None, "the last update is seconds old: the next pass writes it"

    # One that asked something of the operator does not wait: the goal moved, so what it asked may be done.
    asks('[{"what": "Approve the plan.", "ref": ""}]')
    assert _write(moved, tasks, events, writer)["number"] == 2

    shipped = planning.settings()
    monkeypatch.setattr(planning, "settings", lambda: {**shipped, "updates": {"max_per_goal": 3}})
    asked = client.post(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR)
    assert asked.status_code == 200 and asked.json()["update"]["number"] == 3, "one asked for is written at once"
    refused = client.post(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR)
    # A setting a person raises, so the answer is a 409 that says where, never a 502 from another system.
    assert refused.status_code == 409 and "Raise Most updates a goal may have" in refused.json()["detail"]
    assert len(writer.calls) == 3


def test_an_update_the_pass_writes_is_a_call_for_its_goal(world):
    client, _, _, writer = world
    goals = [_feature(client), _feature(client)]
    client.portal.call(client.app.state.update_goals, [_row(goal["id"]) for goal in goals])
    assert writer.about == [goal["id"] for goal in goals]


def test_an_update_that_cannot_be_written_says_so_with_what_to_do_and_keeps_the_last(world):
    client, events, tasks, writer = world
    goal = _feature(client)
    _write(goal, tasks, events, writer)
    writer.fail = "the HTTP Gateway answered 503: busy"

    refused = client.post(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR)

    assert refused.status_code == 502
    assert refused.json()["detail"] == "the update could not be written: the HTTP Gateway answered 503: busy. Ask again"
    assert [u["number"] for u in client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()["updates"]] == [
        1
    ]


def test_updates_turned_off_write_nothing_and_asking_says_where_to_turn_them_on(world, monkeypatch):
    client, events, tasks, writer = world
    goal = _feature(client)
    shipped = planning.settings()
    monkeypatch.setattr(planning, "settings", lambda: {**shipped, "updates": {"enabled": False}})

    assert _write(goal, tasks, events, writer) is None and writer.calls == []
    refused = client.post(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR)
    assert refused.status_code == 409 and "Configuration, Planning" in refused.json()["detail"]
    assert client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()["enabled"] is False


def test_a_goal_that_only_planned_gets_an_update_after_its_approval_and_a_paused_one_does_not(world, at_once):
    """2026-12-08: a plan-only goal pauses at approval, and its page kept the update that asked for approval."""
    client, events, tasks, writer = world
    planned, paused = _feature(client, stops_after="plan"), _feature(client)
    _write(planned, tasks, events, writer)
    _planned(client, events, tasks, planned, [draft("store")])
    assert client.post(f"/v1/goals/{planned['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.post(f"/v1/goals/{paused['id']}/pause", headers=OPERATOR).status_code == 200

    covered = {goal["id"] for goal in updates.goals()}

    assert planned["id"] in covered and paused["id"] not in covered
    after = _write(_row(planned["id"]), tasks, events, writer)
    assert after is not None and writer.calls[-1][0]["plan"]["only_planned"] is True


def test_a_pass_covers_open_goals_and_a_closed_one_only_for_its_last_word(world, at_once):
    client, events, tasks, writer = world
    quiet, told = _feature(client), _feature(client)
    _write(told, tasks, events, writer)
    for goal in (quiet, told):
        assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200

    listed = updates.goals()
    covered = {goal["id"] for goal in listed}
    # A goal as the pass reads it, straight from the database, makes facts a model call can carry.
    json.dumps([updates.facts(goal, [], [], None) for goal in listed])

    assert told["id"] in covered, "a goal the planner spoke of gets a last update when it closes"
    assert quiet["id"] not in covered
    last = _write(_goal(client, told["id"]), tasks, events, writer)
    assert last["number"] == 2 and writer.calls[-1][0]["goal"]["status"] == "canceled"


async def test_the_model_call_is_one_structured_request_on_the_configured_model(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    seen, ids = [], []
    answer = {
        "headline": "Two of three tasks are done.",
        "body": "The API task merged.",
        "needs_you": [],
        "next": "The UI task starts.",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        ids.append(request.headers[ai.REQUEST_ID])
        return httpx.Response(200, json={"data": answer, "finish_reason": "complete", "usd_cost": "0.0031"})

    written = await updates.write_update(
        _found(), {"headline": "h", "body": "b", "needs_you": [], "next": ""}, httpx.MockTransport(handler)
    )

    assert (written.headline, written.next, written.usd_cost) == (
        "Two of three tasks are done.",
        "The UI task starts.",
        "0.0031",
    )
    assert written.request_id == ids[0], "its event names the call beside its cost"
    config = updates.settings()
    assert f"{seen[0]['engine']}:{seen[0]['model']}" == config["model"] == written.model
    assert seen[0]["max_response_tokens"] == config["max_response_tokens"]
    assert "--- your last update ---" in seen[0]["prompt"] and '"task": "running"' in seen[0]["prompt"]

    with pytest.raises(updates.UpdateError, match="answered 400"):
        await updates.write_update(_found(), None, httpx.MockTransport(lambda r: httpx.Response(400, text="no")))


def test_the_update_settings_are_checked_and_fall_back_to_goal_draftings_model(monkeypatch):
    shipped = planning.settings()
    assert kinds.check_planning(shipped, None) == []

    def reasons(**changed) -> list[str]:
        return kinds.check_planning({**shipped, "updates": {**shipped["updates"], **changed}}, None)

    assert reasons(enabled="no")[0].startswith("updates.enabled must be true or false")
    assert reasons(model="haiku")[0].startswith("updates.model must be <engine>:<model>")
    assert reasons(max_per_goal=0)[0].startswith("updates.max_per_goal must be a whole number above 0")
    assert reasons(min_seconds=1.5)[0].startswith("updates.min_seconds must be a whole number")
    assert reasons(min_seconds=0) == [], "moved to the Advanced settings, which hold its range: here only its type"
    assert kinds.check_planning({k: v for k, v in shipped.items() if k != "updates"}, None) == []

    monkeypatch.setattr(planning, "settings", lambda: {k: v for k, v in shipped.items() if k != "updates"})
    from meta_harness.planner import drafting

    drafter = drafting.settings()
    assert (
        updates.settings()["model"] == f"{drafter['engine']}:{drafter['model']}"
        and updates.settings()["enabled"] is True
    )


def test_the_facts_say_where_each_task_stands_and_whether_it_waits_on_the_operator():
    link = {"state": "open", "held_reason": None, "refused_reason": None}
    reviewing = updates.stage(link, {"status": "running", "pr_url": "https://github.com/o/r/pull/9"}, False)

    assert "its own review" in reviewing and reviewing.endswith("Nothing is needed from the operator yet")
    assert updates.stage(link, {"status": "running"}, False).startswith("an agent is writing the change")
    assert updates.stage(link, {"status": "ready"}, False).endswith("It waits on the operator to merge it")
    assert updates.stage(link, {"status": "ready"}, True).endswith("Nothing is needed from the operator")
    # One no model could review is a person's to merge, even in a goal that merges by itself.
    unreviewed = {"status": "ready", "status_reason": "the pull request has no reviewer: none is set"}
    for auto_merge in (False, True):
        said = updates.stage(link, unreviewed, auto_merge)
        assert said == "no model could review its pull request. It waits on the operator to review and merge it"
    assert (
        updates.stage(link, {"status": "running", "waiting_on": "an answer"}, False)
        == "waits on the operator: an answer"
    )
    for_a_sandbox = updates.stage(link, {"status": "running", "waiting_on": "sandbox"}, False)
    assert for_a_sandbox.endswith("when a task sandbox is free. Nothing is needed from the operator")
    # An issue with no task: what moves it next (issue_standing.of), and whether that is a person.
    goal, held = {"id": "g-1", "status": "active"}, {**link, "ref": "mh:i-1", "held_reason": "large"}
    asked = updates.stage(held, None, False, issue_standing.of(goal, {**held, "held_kind": "size"}))
    assert asked.startswith("not started: This issue is too large") and asked.endswith("It waits on the operator")
    next_up = updates.stage(link, None, False, issue_standing.of(goal, {**link, "ref": "mh:i-1"}))
    assert next_up == "not started: Muxxy starts this issue next. Nothing is needed from the operator"
    assert updates.stage({**link, "state": "closed"}, {"status": "closed"}, False) == "done: its issue is closed"
    assert "never for something a fact says needs nothing from them" in prompts.source("goal-update")


def test_every_need_gets_an_action_the_goals_records_support():
    links = [
        {"ref": "mh:i-1", "task_id": "t-1"},
        {"ref": "mh:i-2", "task_id": "t-2"},
        {"ref": "mh:i-3", "task_id": None},
    ]
    tasks = [
        {"id": "t-1", "status": "ready", "pr_url": "https://github.com/o/r/pull/1"},
        {"id": "t-2", "status": "running", "pr_url": None},
    ]
    active, planning = {"status": "active"}, {"status": "planning"}

    def one(goal: dict, **need) -> dict:
        [resolved] = updates.actionable([{"what": "Do it.", "ref": "", **need}], goal, links, tasks)
        return resolved

    merge = one(active, ref="mh:i-1", action="merge")
    assert (merge["action"], merge["task_id"], merge["pr_url"]) == ("merge", "t-1", "https://github.com/o/r/pull/1")
    assert one(active, ref="mh:i-2", action="merge")["action"] == "open_task", "no pull request to merge"
    assert one(active, ref="mh:i-3", action="open_task")["action"] == "open_issue", "no task yet"
    assert one(active, action="approve_plan")["action"] == "open_issue", "no plan waits on this goal"
    assert one(planning, action="")["action"] == "approve_plan"
    assert one({"status": "budget_exhausted"}, action="nonsense")["action"] == "raise_budget"
    assert one(active, ref="mh:i-1", action="review")["action"] == "merge", "a pull request ready to merge is merged"
    assert all(n["action"] in updates.ACTIONS for n in [merge])


def test_a_tasks_or_issues_own_state_picks_the_buttons_whatever_the_model_wrote():
    links = [
        {"ref": "mh:i-1", "task_id": "t-1"},
        {"ref": "mh:i-2", "task_id": "t-2"},
        {"ref": "mh:i-3", "task_id": None, "held_reason": "it is large: 4 areas", "held_kind": "size"},
        {
            "ref": "mh:i-4",
            "task_id": None,
            "held_reason": "the plan split it into 3 smaller tasks, which run in its place",
        },
        {"ref": "mh:i-5", "task_id": "t-5"},
    ]
    tasks = [
        {"id": "t-1", "status": "review_unresolved", "pr_url": "https://github.com/o/r/pull/1"},
        {"id": "t-2", "status": "failed", "pr_url": None},
        {"id": "t-5", "status": "ready", "pr_url": "https://github.com/o/r/pull/5"},
    ]

    def action(ref: str, wanted: str) -> str:
        [need] = updates.actionable(
            [{"what": "Look.", "ref": ref, "action": wanted}], {"status": "active"}, links, tasks
        )
        return need["action"]

    # A review no fix settled is settled on the spot, not just opened.
    assert action("mh:i-1", "review") == "settle_review"
    assert action("mh:i-2", "open_task") == "retry"
    assert action("mh:i-3", "open_issue") == "split_or_run"
    assert action("mh:i-4", "open_issue") == "open_issue", "already split: nothing left to choose"
    assert action("mh:i-5", "review") == "merge"


def test_what_was_unstuck_since_the_last_update_is_a_fact_told_not_asked():
    tasks = [{"id": "t-1", "name": "Skill import", "title": "Import a skill", "status": "queued", "pr_url": None}]
    links = [{"ref": "mh:i-1", "task_id": "t-1", "state": "open", "title": "Import a skill"}]
    unstuck = [
        {
            "task_id": "t-1",
            "ref": None,
            "because": "it failed on its own account",
            "did": "ran it again on the complex tier, with a stronger model",
            "outcome": "started",
            "next": "if it fails again, I will ask you",
        },
        {
            "task_id": None,
            "ref": "jira:VL-9",
            "because": "too large",
            "did": "split it into 3 smaller issues",
            "outcome": "done",
            "next": "they run in its place",
        },
    ]
    found = updates.facts({"status": "active"}, links, tasks, None, None, unstuck)
    assert [(u["task"], u["did"]) for u in found["unstuck"]] == [
        ("Skill import", "ran it again on the complex tier, with a stronger model"),
        ("jira:VL-9", "split it into 3 smaller issues"),
    ]
    assert updates.digest(found) != updates.digest(updates.facts({"status": "active"}, links, tasks, None)), (
        "something unstuck is news: the next update says it"
    )
    assert "unstick" in prompts.source("goal-update") and "not something to do" in prompts.source("goal-update")


def test_an_update_may_say_a_goal_is_done_only_when_none_of_its_issues_is_open():
    done = updates.Written(headline="All tasks merged, goal done.", body="The goal is complete.")
    left = updates.Written(headline="One task left.", body="The last one failed and waits on you.")

    assert updates.untrue(done, {"goal": {"done": True, "open_issues": 0}}) is None
    assert updates.untrue(left, {"goal": {"open_issues": 1}}) is None
    assert "1 of its issues is open" in (updates.untrue(done, {"goal": {"open_issues": 1}}) or "")
    for claim in ("The goal is complete.", "All seven replacement tasks are now in.", "All issues are done."):
        assert updates.untrue(updates.Written(headline="News", body=claim), {"goal": {"open_issues": 2}})


def _one_open(monkeypatch) -> None:
    """The goal has an issue open, whatever the tracker says."""
    real = updates.facts

    def one_open(*args, **more):
        found = real(*args, **more)
        found["goal"]["open_issues"] = 1
        return found

    monkeypatch.setattr(updates, "facts", one_open)


def _gateway(monkeypatch, drafts: list[tuple[str, str, str]], rewrites: list[httpx.Response]) -> list[dict]:
    """A gateway that answers each ask for an update with the next draft (its headline, body and cost), and each rewrite
    the writing pass asks for with the next of `rewrites`, or with a failure. Returns the asks for an update, as they
    are sent."""
    asks: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        if "headline" not in sent["response_schema"]["properties"]:
            return rewrites.pop(0) if rewrites else httpx.Response(400, json={"error": "bad_request"})
        asks.append(sent)
        headline, body, usd = drafts.pop(0)
        data = {"headline": headline, "body": body, "needs_you": [], "next": ""}
        return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_total": usd})

    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    monkeypatch.setattr(remote, "_Upgrades", lambda proxy=None: httpx.MockTransport(answer))
    return asks


def _written(goal: dict, tasks, events) -> dict:
    """The goal's next update, written by the model behind the gateway."""
    with work.Work.for_deployment("a test").on(goal["id"]).run():
        saved = asyncio.run(updates.write(goal, tasks, events, asked=True))
    assert saved
    return saved


DONE = "All tasks merged, goal done."


@pytest.mark.parametrize(
    ("headline", "body", "wrong"),
    [
        (DONE, "The goal is complete.", "It says the goal is done while 1 of its issues is open."),
        ("News.", "", "no body"),
    ],
    ids=["says done", "empty"],
)
def test_an_update_that_may_not_be_posted_is_asked_for_again(world, at_once, monkeypatch, headline, body, wrong):
    client, events, tasks, _ = world
    goal = _feature(client)
    _one_open(monkeypatch)
    asks = _gateway(monkeypatch, [(headline, body, "0.03"), ("One task left.", "It waits on you.", "0.02")], [])

    saved = _written(goal, tasks, events)

    assert (saved["headline"], saved["usd_cost"]) == ("One task left.", "0.05")
    assert len(asks) == 2 and wrong not in asks[0]["prompt"] and wrong in asks[1]["prompt"]


def test_an_update_is_written_from_the_facts_when_the_model_insists_and_the_fault_is_muxxys(
    world, at_once, monkeypatch, caplog
):
    client, events, tasks, _ = world
    goal = _feature(client)
    _one_open(monkeypatch)
    asks = _gateway(monkeypatch, [(DONE, "The goal is complete.", "0.01")] * ai.ASKS, [])

    with caplog.at_level(logging.WARNING):
        saved = _written(goal, tasks, events)

    assert (saved["headline"], saved["usd_cost"], len(asks)) == ("1 issue still open.", "0.03", ai.ASKS)
    [line] = [r for r in caplog.records if "The update is written from the facts instead" in r.getMessage()]
    assert problems.mark(line) == "defect"


@pytest.fixture
def costs_of_an_update(world, at_once, monkeypatch):
    """Writes an update of a goal that has an issue open, through a gateway that answers from two lists: the drafts,
    each with its cost, and what becomes of each rewrite the writing pass asks for. Answers what the Costs page then
    shows, each cost's kind and activity with its dollars, once every source has been harvested twice."""
    client, events, tasks, _ = world
    goal = _feature(client)

    async def no_wait(seconds: float) -> None:
        return None

    _one_open(monkeypatch)
    monkeypatch.setattr(retrying, "_async_sleep", no_wait)
    monkeypatch.setattr(spend, "ledger", spend.Ledger())

    def write(drafts: list[tuple[str, str, str]], rewrites: list[httpx.Response]) -> list[tuple[str, str, str]]:
        _gateway(monkeypatch, drafts, rewrites)
        since, sent = datetime.now(UTC), len(events.events)
        _written(goal, tasks, events)
        assert not drafts and not rewrites, "every answer was asked for"
        log = CostEvents()
        for event_type, payload, *_ in events.events[sent:]:
            log.add(event_type, payload, time_utc=datetime.now(UTC).isoformat())
        assert [event["event_type"] for event in log.events] == ["goal_update_written"]
        with db.connect(autocommit=True) as conn:
            for table in ("daily_cost", "harvest", "counted_event"):
                conn.execute(f"DELETE FROM costs.{table}")
            for _ in range(2):
                model_source.harvest(conn, log, lambda _: None, lambda _: None, since=since)
                call_source.harvest(conn, since, lambda _: None, lambda _: None)
            return conn.execute(
                "SELECT item, activity, usd::text FROM costs.daily_cost WHERE goal_id = %s ORDER BY item", (goal["id"],)
            ).fetchall()

    return write


def test_an_update_asked_for_twice_costs_both_asks_once(costs_of_an_update):
    """The event holds what both asks cost, and each ask has a row of its own: the page counts neither twice."""
    wrong, right = DONE, "One task left."
    shown = costs_of_an_update([(wrong, "It waits on you.", "0.03"), (right, "It waits on you.", "0.02")], [])
    assert shown == [("planning", "report", "0.050000")]


def test_a_failed_rewrite_of_an_update_is_a_writing_cost(costs_of_an_update):
    slop = "This is a pivotal testament to the robust landscape, and it underscores a seamless tapestry."
    failed = [httpx.Response(400, json={"error": "bad_request", "usd_total": "0.004"}) for _ in range(2)]
    shown = costs_of_an_update([("One task left.", slop, "0.02")], failed)
    assert shown == [("planning", "report", "0.020000"), ("writing", "clean_up", "0.008000")]


def test_the_facts_count_a_split_issues_parts_and_not_the_split_issue():
    """The count of open issues is the Board's (board.counts): a split issue whose parts run in its place is not one,
    so an update written from the facts says the count of the issues it names."""
    links = [
        {
            "ref": "jira:ABC-1",
            "title": "Whole",
            "state": "open",
            "task_id": None,
            "split_into": ["jira:ABC-2", "jira:ABC-3"],
        },
        {"ref": "jira:ABC-2", "title": "Part one", "state": "open", "task_id": "t-2"},
        {"ref": "jira:ABC-3", "title": "Part two", "state": "closed", "task_id": None},
    ]
    found = updates.facts({"status": "active"}, links, [{"id": "t-2", "status": "failed"}], None)
    assert found["goal"]["open_issues"] == 1
    assert updates.from_facts(found).headline == "1 issue still open."


def test_an_update_from_the_facts_names_each_open_issue_and_where_it_stands():
    found = {
        "goal": {"open_issues": 1},
        "issues": [
            {
                "ref": "jira:ABC-1",
                "title": "Describe the change",
                "state": "open",
                "replaced_by": None,
                "where_it_stands": "its pull request is open, and Muxxy is running its checks",
            },
            {
                "ref": "jira:ABC-2",
                "title": "Done part",
                "state": "closed",
                "replaced_by": None,
                "where_it_stands": "done: its issue is closed",
            },
        ],
    }

    plain = updates.from_facts(found, "claude:m", "0.01")

    assert plain.headline == "1 issue still open."
    assert plain.body == "Describe the change: its pull request is open, and Muxxy is running its checks."
    assert (plain.model, plain.usd_cost, plain.needs_you) == ("claude:m", "0.01", [])
    assert updates.untrue(plain, found) is None


def test_a_plan_that_cannot_be_approved_is_never_offered_for_approval():
    """A sentence asking to split two tasks carried an Approve button."""
    stuck = {"version": 1, "invalid": ["the task api is too large for one pull request"]}
    need = {"what": "Decide whether to split the two large tasks or draft a new plan.", "ref": ""}

    def actions(goal: dict, plan: dict | None, action: str) -> list[str]:
        found = updates.actionable([{**need, "action": action}], goal, [], [], None, plan)
        return [n["action"] for n in found]

    waiting = {"status": "planning", "plan_task_id": None}
    assert actions(waiting, stuck, "approve_plan") == ["fix_plan"]
    assert actions(waiting, stuck, "open_issue") == ["fix_plan"], "about no issue, so about the plan"
    assert actions(waiting, {"version": 2, "invalid": []}, "approve_plan") == ["approve_plan"]
    # The planner is resizing the plan itself: the version the need speaks of is being replaced.
    resizing = {"status": "planning", "plan_task_id": "t-9"}
    assert actions(resizing, stuck, "approve_plan") == []
    assert actions(resizing, stuck, "raise_budget") == ["raise_budget"], "a need about something else stays"


def test_the_facts_say_when_the_planner_is_writing_a_new_plan_version_itself():
    plan = {"version": 1, "invalid": ["the task api is too large"], "drafts": [], "summary": "", "gaps": []}
    goal = {"id": "g-1", "status": "planning", "planned": True, "plan_task_id": "t-9"}

    assert updates.facts(goal, [], [{"id": "t-9", "status": "running"}], plan)["plan"]["replanning"] is True
    assert updates.facts({**goal, "plan_task_id": None}, [], [], plan)["plan"]["replanning"] is False
    assert updates.facts(goal, [], [], None)["plan"]["replanning"] is False, "the first plan is drafted, not replaced"
    assert "ask the operator nothing about the plan" in prompts.source("goal-update")


def test_an_update_read_across_the_plans_save_never_says_the_planner_is_still_writing_it(world, at_once):
    """An update reads the goal, then its plan. The save clears the goal's planning task in the same commit as the
    plan, and it can land between the two reads: the update then said the planner was still writing a plan that
    was saved and waiting for approval, and left out the approval it waited for."""
    client, events, tasks, writer = world
    read_before = _feature(client)
    assert read_before["plan_task_id"], "read while its planning task runs"
    _planned(client, events, tasks, read_before, [draft("store")])

    written = _write(read_before, tasks, events, writer)

    found, _ = writer.calls[-1]
    assert (found["plan"]["version"], found["plan"]["replanning"], found["plan"]["planning_task"]) == (1, False, None)
    assert [need["action"] for need in written["needs_you"]] == ["approve_plan"]
    assert updates.plan_standing(read_before) == {"version": 1, "replanning": False}, "the page holds it the same way"


def test_a_new_plan_version_brings_a_new_update_and_the_page_is_told_where_the_plan_stands(world, at_once):
    """The panel described version 1 after version 2 had replaced it."""
    client, events, tasks, writer = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])
    first = _write(_goal(client, goal["id"]), tasks, events, writer)

    edited = client.put(f"/v1/goals/{goal['id']}/plan", json={"drafts": [draft("store")]}, headers=OPERATOR)
    assert edited.status_code == 200, edited.text
    shown = client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()
    assert (shown["stale"], shown["plan"]) == (True, {"version": 2, "replanning": False}), (
        "until the next update is written, the page can tell this one is about a plan since replaced"
    )

    # The page's read found the update out of date, so the planner writes the new one at once.
    for _ in range(50):
        second = client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()["updates"][0]
        if second["plan_version"] == 2:
            break

    assert (first["plan_version"], second["plan_version"]) == (1, 2), "a new version is news by itself"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "planning"


def test_a_page_is_told_when_the_goal_moved_since_its_update_and_the_new_one_is_written_at_once(world, at_once):
    client, events, tasks, writer = world
    goal = _feature(client)
    _write(goal, tasks, events, writer)
    at = f"/v1/goals/{goal['id']}/updates"
    current = client.get(at, headers=OPERATOR).json()
    assert current["stale"] is False and len(writer.calls) == 1, "nothing moved: the update is how things stand"

    # The plan arrives: the update on the page still says it is being drafted.
    _planned(client, events, tasks, goal, [draft("store")])
    moved = client.get(at, headers=OPERATOR).json()

    assert moved["stale"] is True, "the page holds the old words back"
    # The planner writes the new update now, without waiting for its next pass, and the page is in step again.
    for _ in range(50):
        if len(writer.calls) == 2:
            break
        client.get("/v1/goals", headers=OPERATOR)
    assert len(writer.calls) == 2
    # The writer has answered; the update is saved a moment after, by the same background write. Reading the
    # page between the two found the old words still held back, and failed this test one run in many.
    for _ in range(50):
        after = client.get(at, headers=OPERATOR).json()
        if after["stale"] is False:
            break
        time.sleep(0.05)
    # A read that finds the old words asks for a new update, so one read in that moment can add a third: what
    # matters is that the page ends in step, on an update newer than the first.
    assert after["stale"] is False and after["updates"][0]["number"] >= 2


def test_a_goal_that_has_had_its_updates_is_not_asked_for_one_on_every_read_of_its_page(
    world, at_once, monkeypatch, caplog
):
    """2026-12-02: each read of a capped goal's page tried a new update and logged the same refusal every 15s."""
    client, events, tasks, writer = world
    goal = _feature(client)
    _write(goal, tasks, events, writer)
    shipped = updates.settings
    monkeypatch.setattr(updates, "settings", lambda: {**shipped(), "max_per_goal": 1})
    at = f"/v1/goals/{goal['id']}/updates"
    _planned(client, events, tasks, goal, [draft("store")])
    refused = "could not be written after the goal moved"
    with caplog.at_level(logging.ERROR, logger="meta_harness.planner"):
        for _ in range(50):
            if client.get(at, headers=OPERATOR).json().get("capped"):
                break
            time.sleep(0.02)
        for _ in range(5):
            client.get(at, headers=OPERATOR)
            time.sleep(0.02)
    tries = [r for r in caplog.records if refused in r.getMessage()]
    assert not tries, "a goal at its limit is not tried at all, on any read of the page"
    assert len(writer.calls) == 1, "and no model is asked for an update the goal may not have"
    # The page is told the goal has had all its updates, with the sentence that says so and where to raise it.
    shown = client.get(at, headers=OPERATOR).json()
    assert shown["capped"] is True
    assert shown["says"]["capped"]["text"].startswith("This goal has had its 1 updates, so I write no more for it.")
    assert set(shown["says"]) == set(plain_words.UPDATES)


def test_a_goal_at_its_update_limit_is_logged_as_a_setting_to_change_not_an_error(world, at_once, monkeypatch, caplog):
    """Production logged one goal's limit as an error 60 times in a week, and Muxxy Health listed it as a high
    defect. The limit is a setting a person raises: a warning marked setup, so Health offers the setting."""
    client, events, tasks, writer = world
    goal = _feature(client)
    _write(goal, tasks, events, writer)
    shipped = updates.settings
    monkeypatch.setattr(updates, "settings", lambda: {**shipped(), "max_per_goal": 1})
    # Past the check that skips a capped goal, as a goal reaching its limit between the check and the write does.
    monkeypatch.setattr(updates, "at_cap", lambda goal_id: False)
    at = f"/v1/goals/{goal['id']}/updates"
    _planned(client, events, tasks, goal, [draft("store")])
    said = "its update was not written after the goal moved"
    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        for _ in range(100):
            client.get(at, headers=OPERATOR)
            if any(said in r.getMessage() for r in caplog.records):
                break
            time.sleep(0.02)
    limit = [r for r in caplog.records if said in r.getMessage()]
    assert limit and all(r.levelno == logging.WARNING and r.problem == "setup" for r in limit)
    assert "Raise Most updates a goal may have" in limit[0].getMessage()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR and goal["id"] in r.getMessage()]


def test_where_an_issue_stands_follows_its_tasks_stage():
    """2026-12-09 a merged task's update said its pull request was open, and the Board showed it Running."""
    link = {"state": "open"}
    pr = "https://github.com/o/r/pull/7"
    assert updates.stage(link, {"status": "running"}, False).startswith("an agent is writing the change")
    assert updates.stage(link, {"status": "running", "pr_url": pr}, False).startswith("its pull request is open")
    merged = {"status": "running", "pr_url": pr, "reason_kind": "merge_checks_waiting"}
    assert updates.stage(link, merged, False).startswith("its pull request merged")
    assert updates.stage(link, {"status": "taken_over"}, False).startswith("a person took over")
    assert updates.stage(link, {"status": "ready", "pr_url": pr}, True).startswith("its pull request passed review")


_LEAVES_ONE = {
    "version": 1,
    "issues": [
        {"ref": "jira:ABC-1", "title": "Build it"},
        {"ref": "jira:ABC-3", "title": "Polish the docs"},
    ],
    "items": [
        {"ref": "jira:ABC-1", "decision": "keep", "reason": "In scope."},
        {
            "ref": "jira:ABC-3",
            "decision": "leave_out",
            "reason": "The docs are another goal.",
            "depends_on": ["jira:ABC-1"],
        },
    ],
}


def test_the_facts_of_a_goal_that_ended_say_which_issue_its_plan_left_out_and_why():
    links = [{"ref": "jira:ABC-1", "title": "Build it", "state": "closed", "task_id": None}]
    found = updates.facts({"status": "met"}, links, [], _LEAVES_ONE)

    assert found["left_out_of_plan"] == [
        {"title": "Polish the docs", "why": "The docs are another goal.", "waits_on": ["jira:ABC-1"]}
    ]
    assert "left_out_of_plan" not in updates.facts({"status": "met"}, links, [], None)
    assert updates.digest(found) != updates.digest({**found, "left_out_of_plan": []})
    plain = updates.from_facts(found)
    assert "Polish the docs" in plain.body and "The docs are another goal" in plain.body


def test_a_goals_last_update_carries_what_its_plan_left_out(world, at_once, monkeypatch):
    from meta_harness.planner import plans

    client, events, tasks, writer = world
    goal = _feature(client)
    monkeypatch.setattr(plans, "latest", lambda *_: {**_LEAVES_ONE, "source": "drafted", "created_by": "planner"})
    _write(_goal(client, goal["id"]), tasks, events, writer, asked=True)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'met' WHERE id = %s", (goal["id"],))
    _write(_goal(client, goal["id"]), tasks, events, writer, asked=True)

    last_facts = writer.calls[-1][0]
    assert last_facts["goal"]["status"] == "met"
    assert [(i["title"], i["why"]) for i in last_facts["left_out_of_plan"]] == [
        ("Polish the docs", "The docs are another goal.")
    ]


def _blocked(**more):
    """The outcome of a document review that blocks, as `document_outcome` reads it."""
    return {
        "round": 2,
        "blocking": 3,
        "questions": True,
        "fix": None,
        "why": "",
        "owner_can_press": ["review", "accept"],
        **more,
    }


def test_facts_of_a_document_goal_hold_the_reviews_outcome():
    goal = {"status": "reviewing", "stage": "review", "goal_type": "spec", "stops_after": "review"}
    found = updates.facts(goal, [], [], None, document=_blocked())

    assert found["goal"]["open_issues"] == 0
    assert found["document_review"]["blocking"] == 3 and found["document_review"]["questions"] is True
    assert "document_review" not in updates.facts(goal, [], [], None)


def test_the_digest_changes_with_the_reviews_outcome():
    base = {**_found(), "document_review": _blocked()}
    before = updates.digest(base)

    assert updates.digest(_found()) != before
    assert updates.digest({**base, "document_review": _blocked(blocking=2)}) != before
    assert updates.digest({**base, "document_review": _blocked(questions=False)}) != before
    assert updates.digest({**base, "document_review": _blocked(fix="merged")}) != before
    assert updates.digest({**base, "document_review": _blocked()}) == before


async def test_the_update_prompt_is_told_the_reviews_outcome(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        data = {"headline": "h", "body": "b", "needs_you": [], "next": ""}
        return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0.001"})

    found = {**_found(), "document_review": _blocked()}
    await updates.write_update(found, None, httpx.MockTransport(handler))

    assert '"blocking": 3' in seen[0]["prompt"] and '"questions": true' in seen[0]["prompt"]
    assert "not done while document_review.blocking is above zero" in seen[0]["system_prompt"]


def test_an_open_document_fix_says_where_to_merge_and_what_follows(monkeypatch):
    goal = {"id": "g-1", "status": "reviewing", "stage": "review", "goal_type": "spec", "stops_after": "review"}
    ask = {"action": updates.actions.REVIEW_DOCUMENT, "blocking": 1}
    open_fix = SimpleNamespace(state="running")
    monkeypatch.setattr(updates.stages, "asks", lambda _goal: [ask])
    monkeypatch.setattr(updates.document_review, "rows", lambda _id: [])
    monkeypatch.setattr(updates.document_fix, "newest", lambda _id: open_fix)

    found = updates.document_outcome(goal)

    assert found["fix"] == "open"
    assert found["merge_on"] == "goal page"
    assert found["then_review_again"] is True
    assert found["stops_after"] == updates.goal_types.stop_of(goal)
    assert "reviews the document again" in found["after_merge"]

    monkeypatch.setattr(updates.document_fix, "newest", lambda _id: SimpleNamespace(state=updates.document_fix.LANDED))
    assert "merge_on" not in updates.document_outcome(goal)


async def test_the_update_prompt_says_the_goals_stage_and_stop_and_names_a_page_and_a_finish_only_from_a_fact(
    monkeypatch,
):
    """write_update renders goal-update-v4, which forbids an invented page and an invented finish. A Document goal
    that stops after its review makes no plan, so its update is told where it stops."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        data = {"headline": "h", "body": "b", "needs_you": [], "next": ""}
        return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0.001"})

    goal = {"id": "g-1", "status": "paused", "goal_type": "spec", "stops_after": "review", "stage": "review"}
    await updates.write_update(updates.facts(goal, [], [], None), None, httpx.MockTransport(handler))

    told = seen[0]["system_prompt"]
    assert "in its review stage and stops after its review stage" in told
    assert "Then say nothing of a plan, issues or approval" in told
    assert "never name a page that no fact names" in told
    assert "only when goal.done is true: this holds for the body and for next" in told
    assert "the owner merges it on the goal's page" in told
    assert "Say where the goal stands from them" in told and "never that it is further on" in told
    assert "a goal with no open issue does not make it done" in told
    assert "$" not in told
    assert prompts.source("goal-update-v3") != prompts.source("goal-update-v4")
    assert "goal-update-v4" in inspect.getsource(updates.write_update)


# What two updates said on 2026-12-28 of a goal that was not done: its document's third review was running, then its
# last fix, then its plan was being written.
WHILE_REVIEWED = updates.Written(
    headline="Document accepted, goal done.",
    body="Both pull requests are merged. The document review passed and the goal is done.",
)
WHILE_FIXED = updates.Written(
    headline="One change left.",
    body="An agent is working on the final change to the document. When it finishes, the goal will be done.",
)
WHILE_PLANNED = updates.Written(
    headline="All three pull requests merged and the goal is done.", body="Nothing is left."
)


def _told_now(goal: dict, tasks, events) -> dict:
    """The facts an update of the goal is written from now."""
    return asyncio.run(updates._now(_row(goal["id"]), tasks, events))[-2]


@pytest.mark.db
def test_an_update_of_a_documents_goal_is_told_what_its_banner_says_at_every_step_and_never_says_it_is_done(
    world,
    host,  # noqa: F811
):
    client, events, tasks, _ = world
    goal = document_reviews.goal(client)
    _in_a_file(goal, host)
    told = []

    def step(says: str) -> dict:
        found = _told_now(goal, tasks, events)
        banner = _goal(client, goal["id"])["standing"]
        assert says in found["standing"]["says"]
        assert (found["standing"]["state"], found["standing"]["says"], found["standing"]["step"]) == (
            banner["state"],
            banner["said"]["text"].removesuffix(banner["ask"]).strip(),
            banner["ask"],
        )
        assert found["goal"]["done"] is False
        for claims in (WHILE_REVIEWED, WHILE_PLANNED):
            assert updates.untrue(claims, found)
        told.append(updates.digest(found))
        return found

    first = step("Muxxy is reviewing the document")
    assert first["goal"]["open_issues"] == 0, "no issue is open, and the goal is not done"
    assert first["standing"]["after"] == plain_words.AFTER_REVIEW["build"]

    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fixing = step("Muxxy is fixing the document in a pull request")
    assert fixing["standing"]["step"] == "Once it merges, Muxxy reviews the document again."
    assert fixing["standing"]["after"] == plain_words.AFTER_REVIEW["build"]
    assert "nearly done" in (updates.untrue(WHILE_FIXED, fixing) or "")

    _merged(client, tasks, host, goal)
    step("Muxxy is reviewing the document again, now that its fix has merged")

    settled = {**CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    assert document_reviews.ends(client, events, tasks, goal, settled)["status"] == "planning"
    planning_now = step("Muxxy is writing the plan")
    assert "after" not in planning_now["standing"], "the plan's own step says what comes after it"
    assert len(set(told)) == len(told), "each step is news, so the update is written again"


@pytest.mark.db
def test_an_update_never_says_a_goal_is_done_while_its_plan_is_written(world, at_once, host):  # noqa: F811
    """2026-12-28: a goal's document had passed its review, every fix of it had merged and its planning task ran. It had
    no issue open, and its update said it was done. Its five tasks were filed three minutes later."""
    client, events, tasks, _ = world
    goal = document_reviews.goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged(client, tasks, host, goal)
    document_reviews.ends(client, events, tasks, goal, {**CLEAN, "previous": [{"id": "d1-1", "fixed": True}]})
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE goal_id = %s", (goal["id"],))

    found = _told_now(goal, tasks, events)

    assert (found["goal"]["status"], found["goal"]["open_issues"], found["goal"]["done"]) == ("planning", 0, False)
    assert found["plan"]["planning_task"] == "queued" and [i["state"] for i in found["issues"]] == ["closed"]
    assert found["standing"]["says"] == "Muxxy is writing the plan."
    assert "says the goal is done, and the goal is not" in (updates.untrue(WHILE_PLANNED, found) or "")

    async def insists(found, before):
        raise ai.UnusableAnswer(str(updates.untrue(WHILE_PLANNED, found)), ai.Answer({}, "claude:m", "0", {}))

    assert _write(_row(goal["id"]), tasks, events, insists)["headline"] == "Muxxy is writing the plan."


@pytest.mark.db
def test_a_goal_that_goes_from_its_owners_answer_to_a_review_gets_a_new_update(world, at_once, host):  # noqa: F811
    client, events, tasks, writer = world
    goal = document_reviews.goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, {**BLOCKS, "findings": [*BLOCKS["findings"], *ASKS["findings"]]})
    _merged(client, tasks, host, goal)
    settled = [{"id": "d1-1", "fixed": True}, {"id": "d1-3", "fixed": False}]
    document_reviews.ends(client, events, tasks, goal, {**ASKS, "findings": [], "previous": settled})
    waiting = _told_now(goal, tasks, events)
    assert (waiting["standing"]["state"], waiting["document_review"]["questions"]) == ("needs_you", True)
    assert _write(_row(goal["id"]), tasks, events, writer) is not None
    assert _write(_row(goal["id"]), tasks, events, writer) is None, "nothing moved"

    assert client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).status_code == 200

    reviewing = _told_now(goal, tasks, events)
    assert reviewing["standing"]["state"] == "held" and "reviewing the document" in reviewing["standing"]["says"]
    assert updates.digest(reviewing) != updates.digest(waiting)
    without = [{k: v for k, v in found.items() if k != "document_review"} for found in (waiting, reviewing)]
    assert updates.digest(without[0]) != updates.digest(without[1]), "the standing alone is news"
    asked = len(writer.calls)
    assert client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).status_code == 200
    assert len(writer.calls) == asked + 1, "the page's next read has the update written again"
    assert "reviewing the document" in writer.calls[-1][0]["standing"]["says"]


def test_each_event_that_moves_a_documents_goal_has_its_page_read_the_update_again():
    """The page reads GET /v1/goals/{id}/updates again on a change of kind `goal`, and that read writes an update that is
    out of date."""
    for name in (
        "document_review_started",
        "document_review_finished",
        "document_review_accepted",
        "document_question_answered",
        "document_fix_filed",
        "document_fix_ended",
        "goal_stage_moved",
    ):
        assert "goal" in CHANGES[name], name


@pytest.mark.db
def test_an_update_that_insists_a_goal_under_review_is_done_is_written_from_its_standing(world, at_once, host):  # noqa: F811
    client, events, tasks, _ = world
    goal = document_reviews.goal(client, stop="review")

    async def insists(found, before):
        raise ai.UnusableAnswer(str(updates.untrue(WHILE_REVIEWED, found)), ai.Answer({}, "claude:m", "0", {}))

    saved = _write(_row(goal["id"]), tasks, events, insists)

    reason, ask = plain_words.stage("review", "works")
    assert saved["headline"] == f"{plain_words.capitalized(reason)}."
    assert saved["body"] == f"{ask} {plain_words.AFTER_REVIEW['review']}"


@pytest.mark.db
def test_an_update_is_about_its_owners_page_whoever_reads_the_goal(world, at_once, host):  # noqa: F811
    """An admin who opens another person's goal is asked nothing of it. Were their page's standing in the digest, the
    update would be out of date for one of the two readers at every read, and be written, and paid for, again."""
    client, events, tasks, writer = world
    goal = document_reviews.goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, ASKS)
    owner = _row(goal["id"])["owner"]
    assert _write(_row(goal["id"]), tasks, events, writer) is not None

    for reader, role in ((owner, "user"), ("someone@else.test", "admin")):
        with work.Work.from_request(reader, role, reading=True).run():
            assert asyncio.run(updates.stale(_row(goal["id"]), tasks, events)) is False, reader


@pytest.mark.parametrize("stage", ["review", "improve", "plan", "build"])
@pytest.mark.parametrize(
    "claim",
    [
        "The goal is done.",
        "Goal done.",
        "The goal's done.",
        "The goal\u2019s done.",
        "The goal is now complete.",
        "The goal has been completed.",
        "Once it merges, the goal is done.",
    ],
)
def test_no_update_says_a_goal_is_done_before_it_is_with_no_issue_open(claim: str, stage: str):
    found = {"goal": {"stage": stage, "done": False, "open_issues": 0}}
    written = updates.Written(headline="All three pull requests merged.", body=claim)

    assert "says the goal is done, and the goal is not" in (updates.untrue(written, found) or "")
    assert updates.untrue(written, {"goal": {**found["goal"], "done": True}}) is None


@pytest.mark.parametrize("stage", ["review", "improve"])
@pytest.mark.parametrize(
    "true",
    [
        "The goal finished its second document review.",
        "The goal is done with its review and goes on to its plan.",
        "The goal has met its spending limit.",
        "The goal is not done: its document is being reviewed.",
        "Once its plan is built, the goal will be done.",
        "The document's fix is done.",
        "The goal is nearly done with its review.",
    ],
)
def test_an_update_may_say_what_is_true_of_a_goal_that_is_not_done(true: str, stage: str):
    found = {"goal": {"stage": stage, "done": False, "open_issues": 0}}

    assert updates.untrue(updates.Written(headline="News", body=true, next=true), found) is None


@pytest.mark.parametrize("stage", ["review", "improve"])
@pytest.mark.parametrize(
    "written",
    [
        WHILE_FIXED,
        updates.Written(headline="News", body="It runs.", next="Once it merges, the goal will be complete."),
        updates.Written(headline="News", body="It runs.", next="Merging it finishes the goal."),
        updates.Written(headline="News", body="It runs.", next="Once it merges, the goal is done."),
    ],
    ids=["production", "next", "finishes", "is done"],
)
def test_no_update_says_a_goal_still_on_its_document_will_soon_be_done(written: updates.Written, stage: str):
    found = {"goal": {"stage": stage, "done": False, "open_issues": 0}}

    assert updates.untrue(written, found)
    assert updates.untrue(written, {"goal": {**found["goal"], "stage": "build", "open_issues": 1}}) is None


@pytest.mark.parametrize("stage", ["review", "improve"])
@pytest.mark.parametrize("where", ["headline", "body", "next"])
@pytest.mark.parametrize(
    "claim",
    [
        "The goal is nearly done.",
        "The goal is almost complete.",
        "The goal\u2019s almost finished.",
        "The goal is now all but done.",
    ],
)
def test_no_update_says_a_goal_still_on_its_document_is_nearly_done(claim: str, where: str, stage: str):
    found = {"goal": {"stage": stage, "done": False, "open_issues": 0}}
    written = updates.Written(**{"headline": "News", "body": "It runs.", where: claim})

    assert "nearly done while Muxxy still works on its document" in (updates.untrue(written, found) or "")
    assert updates.untrue(written, {"goal": {**found["goal"], "stage": "build", "open_issues": 1}}) is None


@pytest.mark.parametrize("stage", ["review", "improve", "plan", "build"])
@pytest.mark.parametrize("claim", ["The goal is done.", "Goal done.", "Nothing: the goal is complete."])
def test_what_comes_next_never_says_a_goal_is_done_before_it_is(claim: str, stage: str):
    """A plan still being written had an update that read "Next: The goal is done.": the rule read `next` only while
    the goal worked on its document."""
    found = {"goal": {"stage": stage, "done": False, "open_issues": 0}}
    written = updates.Written(headline="The plan is being written.", body="Muxxy is planning.", next=claim)

    assert "says the goal is done, and the goal is not" in (updates.untrue(written, found) or "")
    assert updates.untrue(written, {"goal": {**found["goal"], "done": True}}) is None


@pytest.mark.parametrize("stage", ["plan", "build"])
@pytest.mark.parametrize(
    "then",
    [
        "Once it merges, the goal is done.",
        "When the last task merges, the goal is complete.",
        "The goal is done as soon as its last pull request merges.",
    ],
)
def test_what_comes_next_may_say_what_ends_a_goal_past_its_document(then: str, stage: str):
    found = {"goal": {"stage": stage, "done": False, "open_issues": 1}}

    assert updates.untrue(updates.Written(headline="News", body="It runs.", next=then), found) is None
    assert updates.untrue(updates.Written(headline="News", body=then), found)


def test_a_rewrite_that_makes_an_update_say_its_goal_is_done_is_set_aside(world, at_once, monkeypatch, caplog):
    """The rule read the model's words, and the writing pass ran after it: a rewrite that cut "done with its review"
    to "done" was saved unread."""
    from meta_harness.run_service import writing

    client, events, tasks, _ = world
    goal = _feature(client)
    true = "The goal is done with its review."

    async def writes(found, before):
        return updates.Written(headline=true, body="The plan is being drafted.", next="Tasks start once you approve.")

    async def check_all(texts, transport=None, **how):
        cut = {"text": "The goal is done.", "rewritten": True, "kept": True, "model": "claude:w", "usd_cost": "0.001"}
        return [
            writing.Outcome(before=t, skill="speak-simply", **cut) if t == true else writing.Outcome(text=t)
            for t in texts
        ]

    monkeypatch.setattr(writing, "check_all", check_all)
    with caplog.at_level(logging.WARNING):
        saved = _write(goal, tasks, events, writes)

    assert saved["headline"] == true, "as it reached the writing pass"
    assert "an update's rewrite said its goal was done" in caplog.text
    [event] = [e for e in events.events if e[0] == "goal_update_written"]
    passed = event[1]["writing"]
    assert (passed["rewritten"], passed["kept"], passed["changes"]) == (1, 0, []), "the record counts no rewrite kept"
    assert "the rewrite said the goal was done" in passed["reasons"]


def test_a_fix_its_goal_left_is_not_told_as_open(monkeypatch):
    goal = {"id": "g-1", "status": "reviewing", "stage": "review", "goal_type": "spec", "stops_after": "review"}
    monkeypatch.setattr(updates.stages, "asks", lambda _: [{"action": updates.actions.REVIEW_DOCUMENT, "blocking": 1}])
    monkeypatch.setattr(updates.document_review, "rows", lambda _: [])
    monkeypatch.setattr(updates.document_fix, "newest", lambda _: SimpleNamespace(state=updates.document_fix.LEFT))

    found = updates.document_outcome(goal)

    assert found is not None and found["fix"] is None and "merge_on" not in found
