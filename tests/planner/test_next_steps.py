"""A goal's next steps: written from its records, kept until they change, and each one click from a new goal."""

import asyncio
import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, prompts
from meta_harness.planner import narratives, next_steps, planning, store

from .test_narratives import counted, set_status
from .test_planner import OPERATOR, REPO, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature
from meta_harness import spend, work

STEPS = [
    {
        "title": "Make the header logo readable",
        "why": "The plan listed the logo's size as a gap.",
        "statement": "Size the header's logo so its name reads. Done when the letters are 16 pixels or taller.",
        "repos": [REPO],
        "done": "The header's letters measure 16 pixels or taller on a phone.",
    },
    {
        "title": "Rename the text the services write",
        "why": "The specification left pull request text out of scope.",
        "statement": "Rename the product in the text written to pull requests. Done when a test finds no old name.",
        "repos": [REPO],
        "done": "A test of the pull request text finds no old name.",
    },
]


class Writer:
    """Stands in for the model: answers with `steps`, and keeps each prompt it was given."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.steps = STEPS
        self.fails = False
        # Set, the model answers only once it is: a test holds a write there.
        self.held: threading.Event | None = None

    async def __call__(self, system: str, prompt: str):
        if self.held is not None:
            assert await asyncio.to_thread(self.held.wait, 5), "the write was held too long"
        if self.fails:
            raise next_steps.NextStepsError("the HTTP Gateway is unreachable")
        self.calls.append((system, prompt.text))
        return [dict(step) for step in self.steps], "engine:cheap", "0.003"


@pytest.fixture
def world(monkeypatch):
    from meta_harness.planner.service import create_app

    real = planning.settings
    monkeypatch.setattr(planning, "settings", lambda: {**real(), "narratives": {"max_usd": "1.00"}})
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.narrative_spend")
    events, tasks, writer = Events(), FakeTasks(), Writer()
    app = create_app(
        events,
        WritingTracker(),
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        next_steps_writer=writer,
    )
    with TestClient(app) as client:
        yield client, events, tasks, writer


def facts_of(prompt: str) -> dict:
    """The facts a writing was given, from its prompt (config/prompts/goal-facts.txt)."""
    return json.loads(prompt.split("--- facts ---", 1)[1].split("--- end of facts ---", 1)[0])


def _read(client, goal_id: str, query: str = "") -> dict:
    """The read once nothing is being written: steps are written in the background, and a page reads again."""
    for _ in range(200):
        response = client.get(f"/v1/goals/{goal_id}/next-steps{query}", headers=OPERATOR)
        if response.status_code != 200 or not response.json()["writing"]:
            return response
        time.sleep(0.02)
    raise AssertionError("the next steps were still being written")


def test_next_steps_are_written_once_from_the_goals_facts_and_read_from_storage_after(world):
    client, events, tasks, writer = world
    goal = _feature(client, max_usd="40")

    # Asked without writing, as a running goal's page does: nothing is written, and nothing spent.
    quiet = client.get(f"/v1/goals/{goal['id']}/next-steps?write=false", headers=OPERATOR).json()
    assert (quiet["steps"], quiet["writing"], writer.calls) == ([], False, [])

    first = client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR).json()
    assert first["writing"] is True and first["steps"] == [], "the read does not wait for the model"
    shown = _read(client, goal["id"]).json()

    assert [(s["title"], s["goal"]) for s in shown["steps"]] == [(s["title"], None) for s in STEPS]
    assert all(s["id"] == next_steps.step_id(s["statement"]) and s["why"] for s in shown["steps"])
    assert (shown["budget_usd"], shown["started"], shown["continues"]) == ("40.00", [], None)
    system, prompt = writer.calls[0]
    assert "what you would do next if you were carrying" in system.text and "Add exports" in prompt
    assert '"started": []' in prompt
    written = [e[1] for e in events.events if e[0] == "next_steps_written"]
    assert written == [
        {
            "goal_id": goal["id"],
            "digest": written[0]["digest"],
            "steps": 2,
            "model": "engine:cheap",
            "usd_cost": "0.003",
        }
    ]
    # Read again with nothing changed: from storage.
    assert _read(client, goal["id"]).json()["steps"] == shown["steps"] and len(writer.calls) == 1


def test_one_click_starts_a_planned_goal_with_the_first_goals_settings_and_twice_makes_one(world):
    client, events, tasks, writer = world
    goal = _feature(client, max_usd="40", auto_merge=True, strict_issues=True)
    [step, other] = _read(client, goal["id"]).json()["steps"]

    made = client.post(f"/v1/goals/{goal['id']}/next-steps/{step['id']}/goal", headers=OPERATOR)

    assert made.status_code == 201 and made.json()["already"] is False
    new = client.get(f"/v1/goals/{made.json()['goal_id']}", headers=OPERATOR).json()
    assert (new["statement"], new["title"]) == (STEPS[0]["statement"], STEPS[0]["title"])
    assert (new["status"], new["modality"], new["repos"]) == ("planning", "feature", goal["repos"])
    assert (Decimal(new["max_usd"]), new["auto_merge"], new["strict_issues"]) == (Decimal(40), True, True)
    assert new["plan_task_id"], "it is planned first: nothing runs before its plan is approved"
    assert new["label"] != goal["label"], "its tasks carry a label of its own"

    again = client.post(f"/v1/goals/{goal['id']}/next-steps/{step['id']}/goal", headers=OPERATOR)
    assert again.json() == {"goal_id": new["id"], "already": True}

    # The step shows its goal, the new goal says what it continues, and the next writing is told of it.
    shown = _read(client, goal["id"]).json()
    assert shown["started"] == [
        {
            "id": new["id"],
            "title": STEPS[0]["title"],
            "status": "planning",
            # Where it stands, as every goal answer says it (goal_types.stage_and_ending).
            "started_at": None,
            "stage": "plan",
            "ending": None,
        }
    ]
    assert STEPS[0]["title"] in writer.calls[-1][1] and len(writer.calls) == 2
    assert [s["goal"] and s["goal"]["id"] for s in shown["steps"]] == [new["id"], None]
    continued = client.get(f"/v1/goals/{new['id']}/next-steps?write=false", headers=OPERATOR).json()
    assert continued["continues"] == {"id": goal["id"], "title": goal["title"] or goal["statement"]}

    gone = client.post(f"/v1/goals/{goal['id']}/next-steps/nosuchstep00/goal", headers=OPERATOR)
    assert gone.status_code == 409 and "Reload the page" in gone.json()["detail"]
    assert other["goal"] is None


def test_a_goal_with_no_budget_hands_on_a_limit_never_none(world):
    client, events, tasks, writer = world
    goal = _feature(client)
    [step, _] = _read(client, goal["id"]).json()["steps"]
    assert _read(client, goal["id"]).json()["budget_usd"] == "100.00"

    made = client.post(f"/v1/goals/{goal['id']}/next-steps/{step['id']}/goal", headers=OPERATOR).json()

    new = client.get(f"/v1/goals/{made['goal_id']}", headers=OPERATOR).json()
    assert Decimal(new["max_usd"]) == next_steps.DEFAULT_BUDGET_USD


def test_steps_that_cannot_be_written_say_why_and_what_to_do(world, monkeypatch):
    client, events, tasks, writer = world
    goal = _feature(client)
    writer.fails = True

    client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR)
    refused = _read(client, goal["id"])

    # No steps, and why: the rest of the read still shows (test_whats_left.py). The error is in the log: a person
    # reads what happened and what to do.
    assert refused.status_code == 200
    assert (refused.json()["steps"], refused.json()["stale"]) == ([], False)
    assert refused.json()["why"] == "they couldn't be written just now. Open this again in a minute"
    # The writing's event, which names no steps, told the goal's page to read that.
    [told] = [event for event in events.stored.values() if event["event_type"] == "next_steps_written"]
    assert told["tags"] == {"goal_id": goal["id"]}
    assert (told["payload"]["steps"], told["payload"]["model"], told["payload"]["usd_cost"]) == (0, "", "0")
    # A read again at once is told the same, and starts no second write.
    writer.fails = False
    again = client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR)
    assert (again.json()["why"], again.json()["writing"]) == (refused.json()["why"], False)

    # Past the day's limit, which narratives and next steps share, the reason names the setting.
    spend.record(work.Work.for_deployment("a test"), "narratives", "5")
    over = client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR)
    assert over.status_code == 200
    assert "A sysadmin can raise Daily cap on narratives and What's left suggestions" in over.json()["why"]
    # The console links the field for a sysadmin.
    assert over.json()["fix_field"] == "narratives_max_usd"
    assert writer.calls == []


async def test_the_model_is_asked_with_a_schema_its_provider_takes_and_no_more_steps_are_kept(monkeypatch):
    """The first deployed call was refused: "For 'array' type, property 'maxItems' is not supported"."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw-key")

    def keys(node) -> set[str]:
        if isinstance(node, dict):
            return set(node) | {k for v in node.values() for k in keys(v)}
        return {k for v in node for k in keys(v)} if isinstance(node, list) else set()

    assert not keys(next_steps.SCHEMA) & {"maxItems", "minItems", "minLength", "maxLength", "pattern"}
    sent = []
    five = [
        {
            "title": f"Step {n}",
            "why": "A gap the plan listed.",
            "statement": f"Do thing {n}.",
            "repos": [f" {REPO} ", ""],
            "done": f"Thing {n} works.",
        }
        for n in range(5)
    ]

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"steps": five}, "finish_reason": "complete", "usd_cost": "0.002"})

    async def as_written(text, where):
        return text

    monkeypatch.setattr(next_steps.outbound, "prepare", as_written)

    facts = prompts.render("goal-facts", facts="{}")
    steps, model, cost = await next_steps.write(
        next_steps.system("build", "build"), facts, httpx.MockTransport(gateway)
    )

    assert [s["title"] for s in steps] == ["Step 0", "Step 1", "Step 2"] and cost == "0.002"
    assert steps[0] == {
        "title": "Step 0",
        "why": "A gap the plan listed.",
        "statement": "Do thing 0.",
        "repos": [REPO],
        "done": "Thing 0 works.",
    }
    assert (
        sent[0]["response_schema"] == next_steps.SCHEMA
        and f"at most {next_steps.MAX_STEPS}" in sent[0]["system_prompt"]
    )


def test_what_a_goal_left_for_later_is_where_next_steps_come_from_and_a_new_prompt_writes_them_again(
    world, monkeypatch
):
    """The rebrand goal met its specification, which left the old name on GitHub and Jira and the new web
    addresses for later. The first prompt read "out of scope" as nothing to suggest, and wrote none."""
    told = next_steps.system("build", "build").text
    assert "Each of the plan's gaps is a next step" in told and "out of scope" in told
    client, events, tasks, writer = world
    goal = _feature(client)
    _read(client, goal["id"])
    assert len(writer.calls) == 1

    first = next_steps.system("build", "build")
    monkeypatch.setattr(
        next_steps, "system", lambda stage, stop: replace(first, text=first.text + " A change.", digest="changed")
    )
    monkeypatch.setattr(next_steps, "_prompt_key", lambda stage, stop: "changed")
    client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR)
    _read(client, goal["id"])

    # Once for each prompt, however the reads fall: a read that gathered its facts while the writing ended
    # used to start the same writing again, and pay for it.
    assert len(writer.calls) == 2 and writer.calls[1][0].text.endswith("A change.")


def test_a_follow_on_goal_names_the_goal_it_continues_and_its_planning_reads_that_goals_record(world):
    client, events, tasks, writer = world
    goal = _feature(client, max_usd="40")
    tasks.tasks["t-merged"] = {
        "id": "t-merged",
        "external_ref": "m",
        "goal_id": goal["id"],
        # Canceled, then merged by hand: the pull request's events say it merged, as the goal's issues do.
        "status": "canceled",
        "pr_url": "https://github.com/o/r/pull/7",
    }
    events.emit("pull_request_merged", {"pr_url": "https://github.com/o/r/pull/7"}, task_id="t-merged")
    tasks.tasks["t-open"] = {
        "id": "t-open",
        "external_ref": "o",
        "goal_id": goal["id"],
        "status": "ready",
        "pr_url": "https://github.com/o/r/pull/8",
    }

    made = client.post(
        "/v1/goals",
        json={
            "statement": "Follow on from it: read every 30 minutes.",
            "repos": goal["repos"],
            "modality": "feature",
            "follows": goal["id"],
        },
        headers=OPERATOR,
    )

    assert made.status_code == 200 or made.status_code == 201, made.text
    new = made.json()
    shown = client.get(f"/v1/goals/{new['id']}/next-steps?write=false", headers=OPERATOR).json()
    assert shown["continues"] == {"id": goal["id"], "title": store.goal_title(goal["title"], goal["statement"])}
    ask = next(t for t in tasks.tasks.values() if t.get("goal_id") == new["id"])["description"]
    assert "follows on from an earlier goal" in ask
    assert "https://github.com/o/r/pull/7" in ask and "pull/8" not in ask

    missing = client.post(
        "/v1/goals",
        json={"statement": "x", "repos": goal["repos"], "modality": "feature", "follows": "nosuchgoal"},
        headers=OPERATOR,
    )
    assert missing.status_code == 404


@pytest.mark.overlapping
def test_a_read_that_looked_at_storage_while_steps_were_written_starts_no_second_writing(world, monkeypatch):
    """As narratives do (narratives.Writing): steps that were saved while a read went on are not written again."""
    client, events, _, writer = world
    goal = _feature(client)
    looked, ended = threading.Event(), threading.Event()
    real_stored, real_emit = next_steps.stored, events.emit
    reads: list[dict | None] = []

    def stored(goal_id: str) -> dict | None:
        kept = real_stored(goal_id)
        reads.append(kept)
        if len(reads) == 2:
            # The second read has looked at storage: the first read's writing saves and ends before it goes on.
            looked.set()
            assert ended.wait(5), "the writing did not end"
        return kept

    def emit(event_type: str, payload: dict | None = None, **fields) -> str:
        event_id = real_emit(event_type, payload, **fields)
        if event_type == "next_steps_written":
            ended.set()
        return event_id

    monkeypatch.setattr(next_steps, "stored", stored)
    monkeypatch.setattr(events, "emit", emit)
    writer.held = looked

    first = client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR)
    during = client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR)

    assert (first.json()["writing"], during.status_code) == (True, 200)
    assert len(_read(client, goal["id"]).json()["steps"]) == 2 and len(writer.calls) == 1, "written once"


def test_next_steps_written_again_for_facts_they_had_before_record_their_event_and_their_cost(world):
    """Only a goal's latest next steps are kept, so facts that go A, then B, then back to A are written three
    times, and each model call is paid for. The third write's event had the first one's id, so the event service
    dropped it, and its cost was never counted."""
    client, events, _, writer = world
    goal = _feature(client)

    for status in ("met", "canceled", "met"):
        set_status(goal["id"], status)
        assert _read(client, goal["id"]).json()["steps"]

    written = [e["payload"] for e in events.stored.values() if e["event_type"] == "next_steps_written"]
    assert len(writer.calls) == 3 and len(written) == 3, "each write is recorded"
    assert written[0]["digest"] == written[2]["digest"] != written[1]["digest"]
    assert counted(events, goal["id"]) == Decimal("0.009"), "the goal's cost counts all three"


def test_a_step_keeps_the_goals_repos_it_names_and_its_done_and_one_stored_before_them_is_served_as_it_was(world):
    client, events, tasks, writer = world
    other = "davecthomas/ai-api-unified"
    goal = _feature(client, repos=[REPO, other])
    writer.steps = [{**STEPS[0], "repos": [other.upper(), "someone/else", REPO]}]

    [step] = _read(client, goal["id"]).json()["steps"]

    # Only the goal's repos, as the goal spells them: the model is told them, and one the goal lacks is dropped.
    assert (step["repos"], step["done"]) == ([other, REPO], STEPS[0]["done"])
    assert step["id"] == next_steps.step_id(STEPS[0]["statement"]), "the id still comes from the statement"
    assert facts_of(writer.calls[0][1])["goal"]["repos"] == [REPO, other]

    # A step written before steps had repos and done is served as it was stored.
    before = {key: STEPS[1][key] for key in ("title", "why", "statement")}
    before["id"] = next_steps.step_id(before["statement"])
    next_steps._save(goal["id"], "before", [before], "engine:cheap", "0.001")
    served = client.get(f"/v1/goals/{goal['id']}/next-steps?write=false", headers=OPERATOR).json()["steps"]
    assert served == [{**before, "goal": None}]


def test_the_prompt_renders_with_its_values_and_the_merged_values_agree():
    """A prompt's values never change once merged (tests/prompt_values.json): the release before fills it during a
    deploy."""
    told = next_steps.system("review", "review")

    assert f"at most {next_steps.MAX_STEPS} next steps" in told.text and "$" not in told.text
    assert narratives.voiced().text in told.text
    shipped = json.loads((Path(__file__).parents[1] / "prompt_values.json").read_text(encoding="utf-8"))
    assert shipped["next-steps"] == sorted(prompts.needs("next-steps")) == ["max_steps", "voice"]
    assert shipped["next-steps-v2"] == sorted(prompts.needs("next-steps-v2")) == ["max_steps", "stage", "stop", "voice"]
    assert "in its review stage and stops after its review stage" in told.text


def test_the_next_steps_prompt_gets_the_goals_stage_and_stop(world):
    """A new goal is in its plan stage and stops after its build, and the prompt it writes under says so."""
    client, events, tasks, writer = world
    goal = _feature(client)
    _read(client, goal["id"])

    told = writer.calls[0][0].text
    assert "in its plan stage and stops after its build stage" in told and "$" not in told
    assert next_steps._prompt_key("plan", "build") != next_steps._prompt_key("review", "review")
