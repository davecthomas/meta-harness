"""Narrative summaries: one stored for each goal and reader, written again only when the goal changes."""

import asyncio
import threading
import time
from decimal import Decimal


import pytest
from fastapi.testclient import TestClient

from meta_harness import db, outbound
from meta_harness.costs import model_source
from meta_harness.planner import narratives, store

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _goal, _label, _no_title, migrated, registry  # noqa: F401
from meta_harness import spend, work

import advanced_values

PERSONAS = {
    "product": {"label": "Product", "reader": "A product manager. They care about what users get."},
    "developer": {"label": "Developer", "reader": "A developer. They care about what changed in the code."},
}


class Writer:
    """Stands in for the model: each call it was asked for, answered with a line naming the reader."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        # The goal each call's work names, which the call's cost is counted on.
        self.about: list[str] = []
        self.fails = False
        # Why a call fails, after the model was paid for its answer.
        self.why: Exception = narratives.NarrativeError("the HTTP Gateway is unreachable")
        # Set, the model answers only once it is: a test holds a write there.
        self.held: threading.Event | None = None

    async def __call__(self, system, prompt, reader):
        if self.held is not None:
            assert await asyncio.to_thread(self.held.wait, 5), "the write was held too long"
        if self.fails:
            spend.record(work.current(), narratives.SPEND, "0.003", "engine:cheap")
            raise self.why
        self.calls.append((system.text, prompt.text, reader.text))
        self.about.append(work.current().goal_id)
        who = "product" if "product manager" in reader.text else "developer"
        return f"A narrative for {who}, number {len(self.calls)}.", "engine:cheap", "0.002"


@pytest.fixture
def world(monkeypatch):
    from meta_harness.planner.service import create_app

    advanced_values.given(monkeypatch, narratives_max_usd="1.00", narrative_readers=PERSONAS)
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.narrative, planner.narrative_spend")
    events, tasks, writer = Events(), FakeTasks(), Writer()
    app = create_app(
        events,
        FakeTracker(),
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        narrative_writer=writer,
    )
    with TestClient(app) as client:
        yield client, events, tasks, writer


def _settled(client, path: str, persona: str):
    """The read once nothing is being written: a narrative is written in the background, and a page reads
    again until it is there."""
    for _ in range(200):
        answer = client.get(path, params={"persona": persona}, headers=OPERATOR)
        if answer.status_code != 200 or not answer.json()["writing"]:
            return answer
        time.sleep(0.01)
    raise AssertionError("the narrative was still being written")


def _written(events: Events) -> list[dict]:
    """The `narrative_written` events the event service kept."""
    return [event for event in events.stored.values() if event["event_type"] == "narrative_written"]


def _read(client, goal_id: str, persona: str):
    return _settled(client, f"/v1/goals/{goal_id}/narrative", persona)


def test_a_goals_narrative_is_written_once_for_each_reader_and_read_from_storage_after(world):
    client, events, tasks, writer = world
    goal = _goal(client, _label())

    assert [p["id"] for p in client.get("/v1/overview/personas", headers=OPERATOR).json()["personas"]] == [
        "product",
        "developer",
    ]
    first = _read(client, goal["id"], "product").json()
    assert (first["text"], first["label"], first["stale"]) == ("A narrative for product, number 1.", "Product", False)
    system, prompt, reader = writer.calls[0]
    assert "Write only what the facts say" in system
    # The reader goes after the writing rules, the last thing the model reads: it says what to leave out
    # (narratives.write, test_plain_words).
    assert reader == "The reader, whom everything above serves: A product manager. They care about what users get."
    assert "--- facts ---" in prompt and '"statement": "Fix bugs"' in prompt

    # Opening the page again spends nothing: the stored narrative is served while the goal stands still.
    again = _read(client, goal["id"], "product").json()
    assert again["text"] == first["text"] and again["written_at"] == first["written_at"] and len(writer.calls) == 1

    # Another reader gets their own, written from the same facts and shaped toward them.
    other = _read(client, goal["id"], "developer").json()
    assert other["text"] == "A narrative for developer, number 2." and len(writer.calls) == 2
    assert [e[1]["persona"] for e in events.events if e[0] == "narrative_written"] == ["product", "developer"]


def test_a_narrative_is_written_again_only_when_the_goal_has_changed(world):
    client, _, tasks, writer = world
    goal = _goal(client, _label())
    _read(client, goal["id"], "product")

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (goal["id"],))
    moved = _read(client, goal["id"], "product").json()

    assert moved["text"] == "A narrative for product, number 2." and len(writer.calls) == 2
    assert _read(client, goal["id"], "product").json()["text"] == moved["text"] and len(writer.calls) == 2


@pytest.fixture
def clock(monkeypatch):
    """The clock a failed write's age is told by, which only the test moves on."""
    now = [1000.0]
    monkeypatch.setattr(narratives, "_now", lambda: now[0])
    return now


def test_a_narrative_that_cannot_be_written_now_is_served_as_stored_and_says_so(world, clock):
    client, _, _, writer = world
    goal = _goal(client, _label())
    writer.fails = True

    none = _read(client, goal["id"], "product")
    assert none.status_code == 503 and "there is no narrative to show yet" in none.json()["detail"]
    assert none.json()["detail"].endswith("Open this again in a minute"), "the refusal says what to do"

    # A minute on, a read writes it again.
    writer.fails = False
    clock[0] += narratives.FAILED_FOR_S
    kept = _read(client, goal["id"], "product").json()
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (goal["id"],))
    writer.fails = True
    older = _read(client, goal["id"], "product").json()
    assert older["text"] == kept["text"] and older["stale"] is True and "couldn't be written just now" in older["why"]


@pytest.mark.parametrize("why", [narratives.NarrativeError("no answer"), outbound.Blocked("still not plain")])
def test_a_write_that_fails_tells_the_page_to_read_again_once_its_reason_is_kept(world, clock, monkeypatch, why):
    """A write that failed recorded no event, so the page read every few seconds to learn why. Its event comes once the
    reason is kept, so the read it brings finds the reason, and it holds what the failed call cost."""
    client, events, _, writer = world
    goal = _goal(client, _label())
    order: list[str] = []
    keep, emit = narratives.Failed.keep, events.emit

    def kept(failed: narratives.Failed, *args: str) -> None:
        order.append("reason")
        keep(failed, *args)

    def emitted(event_type: str, payload: dict | None = None, **fields) -> str:
        order.append(event_type)
        return emit(event_type, payload, **fields)

    monkeypatch.setattr(narratives.Failed, "keep", kept)
    monkeypatch.setattr(events, "emit", emitted)
    writer.fails, writer.why = True, why

    assert _read(client, goal["id"], "product").status_code == 503

    assert order[-2:] == ["reason", "narrative_written"]
    [told] = _written(events)
    assert told["tags"] == {"goal_id": goal["id"]}, "the goal's page hears it"
    assert (told["payload"]["model"], told["payload"]["usd_cost"]) == ("engine:cheap", "0.003")

    # The next writes are for the same facts: each has an event of its own, which the event service keeps.
    clock[0] += narratives.FAILED_FOR_S
    assert _read(client, goal["id"], "product").status_code == 503
    writer.fails = False
    clock[0] += narratives.FAILED_FOR_S
    assert _read(client, goal["id"], "product").status_code == 200
    assert len(_written(events)) == 3


def test_a_refused_read_tried_again_at_once_says_why_again_and_starts_no_second_write(world, clock):
    """The console tries a refused read again at once. A reason told to the first try only went to it unseen, and
    the try after it started another model call: a page that read on a pace while a write was under way called the
    model every few seconds. The reason holds for a minute, for every read of the same facts."""
    client, _, _, writer = world
    goal = _goal(client, _label())
    writer.fails = True
    refused = _read(client, goal["id"], "product")
    assert refused.status_code == 503

    writer.fails = False
    again = client.get(f"/v1/goals/{goal['id']}/narrative", params={"persona": "product"}, headers=OPERATOR)
    assert again.status_code == 503 and again.json()["detail"] == refused.json()["detail"], "no write started"

    clock[0] += narratives.FAILED_FOR_S - 1
    assert _read(client, goal["id"], "product").status_code == 503, "still within the minute"
    # The goal changed: its new facts are written at once, whatever failed before them.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (goal["id"],))
    assert _read(client, goal["id"], "product").json()["text"] == "A narrative for product, number 1."


def test_a_failed_writes_reason_holds_for_a_minute_for_the_facts_it_was_for(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(narratives, "_now", lambda: now[0])
    failed = narratives.Failed()
    failed.keep("g-1", "facts-1", "it couldn't be written just now")

    assert failed.why("g-1", "facts-1") == "it couldn't be written just now"
    assert failed.why("g-1", "facts-1") == "it couldn't be written just now", "told to every read, not once"
    assert failed.why("g-2", "facts-1") is None and failed.why("g-1", "facts-2") is None
    now[0] = narratives.FAILED_FOR_S
    assert failed.why("g-1", "facts-1") is None, "a minute on, the read writes again"

    failed.keep("g-1", "facts-1", "again")
    failed.clear("g-1")
    assert failed.why("g-1", "facts-1") is None


def test_narratives_stop_at_their_cost_for_the_day_and_an_unknown_reader_is_refused(world, monkeypatch):
    client, _, _, writer = world
    goal = _goal(client, _label())
    spend.record(work.Work.for_deployment("a test"), narratives.SPEND, "1.00")

    capped = _read(client, goal["id"], "product")

    assert capped.status_code == 503 and writer.calls == []
    assert "used today's $1.00 limit" in capped.json()["detail"]
    assert "A sysadmin can raise Daily cap on narratives and What's left suggestions" in capped.json()["detail"]
    # The console links the field beside the error for a sysadmin (errors.body).
    assert capped.json()["fix_field"] == "narratives_max_usd"
    assert "Try again in a minute" not in capped.json()["detail"], "the reason says when to look again"
    unknown = _read(client, goal["id"], "investor")
    assert unknown.status_code == 422 and "choose one of product, developer" in unknown.json()["detail"]


def test_the_overviews_summary_is_written_from_the_goals_narratives_and_kept_until_one_changes(world):
    client, _, _, writer = world
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = 'canceled' WHERE status = ANY(%s)", (list(store.OPEN_GOAL_STATUSES),)
        )
    first, second = _goal(client, _label()), _goal(client, _label())

    summary = _settled(client, "/v1/overview/narrative", "product").json()

    assert summary["goals"] == 2 and len(writer.calls) == 3, "each goal's narrative, then the one across them"
    assert {*writer.about[:2]} == {first["id"], second["id"]} and writer.about[2] == "", "each on its own goal"
    system, prompt, reader = writer.calls[-1]
    assert (
        "one summary across several goals" in system
        and "The reader, whom everything above serves: A product manager." in reader
    )
    assert "A narrative for product, number 1." in prompt and "A narrative for product, number 2." in prompt
    again = _settled(client, "/v1/overview/narrative", "product").json()
    assert again["text"] == summary["text"] and len(writer.calls) == 3, "nothing changed, so nothing is written"

    # A goal that leaves the running set changes what the summary covers, so it is written again, once.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (second["id"],))
    fewer = _settled(client, "/v1/overview/narrative", "product").json()
    assert fewer["goals"] == 1 and len(writer.calls) == 4
    assert first["id"] != second["id"]


def test_a_narratives_facts_read_across_the_plans_save_say_the_plan_is_written(monkeypatch):
    """A narrative and a goal's next steps are written from the goal, read before its plan. The plan's save clears
    the goal's planning task in the same commit, and it can land between the two reads: the facts then said the
    planner was still writing a plan that was saved and waiting for approval."""
    from contextlib import nullcontext

    from meta_harness.planner import plans, store
    from meta_harness.supervisor import ledger

    saved = {"version": 1, "task_id": "t-2", "invalid": [], "gaps": [], "drafts": [], "summary": ""}
    monkeypatch.setattr(db, "session", lambda *_, **__: nullcontext(None))
    monkeypatch.setattr(store, "links", lambda conn, goal_id: [])
    monkeypatch.setattr(plans, "latest", lambda conn, goal_id: saved)
    monkeypatch.setattr(ledger, "read", lambda *_: [])
    read_before = {"id": "g-1", "status": "planning", "planned": True, "plan_task_id": "t-2"}
    tasks = FakeTasks()

    found = narratives._goal_facts(read_before, tasks, Events())
    assert (found["plan"]["replanning"], found["plan"]["planning_task"]) == (False, None)
    writing = narratives._goal_facts({**read_before, "plan_task_id": "t-3"}, tasks, Events())
    assert writing["plan"]["replanning"] is True, "a run that started after the save still writes the next version"


def test_a_narratives_facts_include_the_issues_the_plan_left_out(monkeypatch):
    from contextlib import nullcontext

    from meta_harness.planner import plans, store
    from meta_harness.supervisor import ledger

    saved = {
        "version": 1,
        "task_id": "t-2",
        "invalid": [],
        "gaps": [],
        "drafts": [],
        "summary": "",
        "issues": [{"ref": "jira:ABC-3", "title": "Polish the docs"}],
        "items": [{"ref": "jira:ABC-3", "decision": "leave_out", "reason": "Another goal."}],
    }
    monkeypatch.setattr(db, "session", lambda *_, **__: nullcontext(None))
    monkeypatch.setattr(store, "links", lambda conn, goal_id: [])
    monkeypatch.setattr(plans, "latest", lambda conn, goal_id: saved)
    monkeypatch.setattr(ledger, "read", lambda *_: [])

    found = narratives._goal_facts({"id": "g-1", "status": "met", "planned": True}, FakeTasks(), Events())

    assert found["left_out_of_plan"] == [{"title": "Polish the docs", "why": "Another goal."}]


def test_the_planning_configurations_narratives_are_checked():
    assert narratives.check({"narratives": {"personas": PERSONAS}}) == []
    bad = narratives.check({"narratives": {"model": "nocolon", "max_usd": "lots", "personas": {"x": {"label": "X"}}}})
    assert len(bad) == 3 and "narratives.personas.x must have a label" in bad[2]
    # max_usd moved to the Advanced settings, which hold its range: the old key keeps only its type.
    assert narratives.check({"narratives": {"max_usd": "0"}}) == []


def test_a_configuration_that_names_no_reader_still_has_the_two_that_ship(monkeypatch):
    # As Advanced settings that leave Narrative readers out: the readers that ship.
    document = advanced_values.given(monkeypatch)
    document.pop("narrative_readers", None)

    assert narratives.personas() == [{"id": "product", "label": "Product"}, {"id": "developer", "label": "Developer"}]
    document["narrative_readers"] = {"exec": PERSONAS["product"]}
    assert [p["id"] for p in narratives.personas()] == ["exec"], "one that names its own gets only those"


def test_a_read_never_waits_for_the_model_and_says_a_narrative_is_being_written(world):
    client, _, _, writer = world
    goal = _goal(client, _label())

    first = client.get(f"/v1/goals/{goal['id']}/narrative", params={"persona": "product"}, headers=OPERATOR)

    assert first.status_code == 200 and first.json()["writing"] is True and first.json()["text"] == ""
    done = _read(client, goal["id"], "product").json()
    assert done["writing"] is False and done["text"] == "A narrative for product, number 1." and len(writer.calls) == 1

    # When the goal changes, the one stored is served, marked older, while the new one is written.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (goal["id"],))
    during = client.get(f"/v1/goals/{goal['id']}/narrative", params={"persona": "product"}, headers=OPERATOR).json()
    assert (during["writing"], during["stale"], during["text"]) == (True, True, done["text"])
    assert _read(client, goal["id"], "product").json()["text"] == "A narrative for product, number 2."


@pytest.mark.overlapping
def test_a_read_that_looked_at_storage_while_a_write_ran_starts_no_second_write(world, monkeypatch):
    """A read looks at storage, then at the write under way. A write that saved and ended between the two was
    taken for none at all, and the same narrative was written again: a second model call for the same facts."""
    client, events, _, writer = world
    goal = _goal(client, _label())
    looked, ended = threading.Event(), threading.Event()
    real_stored, real_emit = narratives.stored, events.emit
    reads: list[dict | None] = []

    def stored(scope: str, persona: str) -> dict | None:
        kept = real_stored(scope, persona)
        reads.append(kept)
        if len(reads) == 2:
            # The second read has looked at storage: the first read's write saves and ends before it goes on.
            looked.set()
            assert ended.wait(5), "the write did not end"
        return kept

    def emit(event_type: str, payload: dict | None = None, **fields) -> str:
        event_id = real_emit(event_type, payload, **fields)
        if event_type == "narrative_written":
            ended.set()
        return event_id

    monkeypatch.setattr(narratives, "stored", stored)
    monkeypatch.setattr(events, "emit", emit)
    writer.held = looked
    path = f"/v1/goals/{goal['id']}/narrative"

    first = client.get(path, params={"persona": "product"}, headers=OPERATOR).json()
    during = client.get(path, params={"persona": "product"}, headers=OPERATOR).json()

    assert (first["writing"], during["writing"], during["text"]) == (True, True, "")
    done = _read(client, goal["id"], "product").json()
    assert (done["text"], len(writer.calls)) == ("A narrative for product, number 1.", 1), "written once"


class Stored:
    """The events the event service stored, read back as the cost harvest reads them."""

    def __init__(self, events: Events) -> None:
        self.events = [
            {**event, "event_id": event_id, "time_utc": "2026-11-10T12:00:00+00:00"}
            for event_id, event in events.stored.items()
        ]

    def read(self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str):
        kinds = filters.get("event_type", "").split(",")
        found = [e for e in self.events if e["position"] > from_position and e["event_type"] in kinds]
        return {"events": found[:limit]}


def counted(events: Events, goal_id: str) -> Decimal:
    """What the cost harvest counts as the goal's narratives and next steps, from the events the event service
    stored. The harvest starts from the first event, as on a new deployment."""
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM costs.counted_event WHERE source = %s", (model_source.SOURCE,))
        conn.execute("DELETE FROM costs.harvest WHERE source = %s", (model_source.SOURCE,))
        model_source.harvest(conn, Stored(events), lambda _: None, lambda _: None)
        row = conn.execute(
            "SELECT coalesce(sum(usd), 0) FROM costs.daily_cost WHERE goal_id = %s AND item = %s",
            (goal_id, model_source.NARRATIVES),
        ).fetchone()
    return row[0]


def set_status(goal_id: str, status: str) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = %s WHERE id = %s", (status, goal_id))


def test_a_narrative_written_again_for_facts_it_had_before_records_its_event_and_its_cost(world):
    """Only the latest narrative is kept, so facts that go A, then B, then back to A are written three times,
    and each model call is paid for. The third write's event had the first one's id, so the event service
    dropped it, and its cost was never counted."""
    client, events, _, writer = world
    goal = _goal(client, _label())

    for status in ("active", "paused", "active"):
        set_status(goal["id"], status)
        assert _read(client, goal["id"], "product").json()["text"].endswith(f"number {len(writer.calls)}.")

    written = [e["payload"] for e in _written(events)]
    assert len(writer.calls) == 3 and len(written) == 3, "each write is recorded"
    assert written[0]["digest"] == written[2]["digest"] != written[1]["digest"]
    assert counted(events, goal["id"]) == Decimal("0.006"), "the goal's cost counts all three"
