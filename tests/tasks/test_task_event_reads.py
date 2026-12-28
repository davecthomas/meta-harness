"""The Task API reads a task's events only when its answer needs them, after its database block, and every page
of them where the whole history counts."""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest

from meta_harness import remote

from .test_task_service import CALLER_KEY, SERVICE_KEY, RecordedEvents, _as, _task, api, migrated  # noqa: F401

pytestmark = pytest.mark.db

# One page of the event service's answer.
PAGE = 5000


class PagedEvents(RecordedEvents):
    """Recorded events with positions, read as the event service answers: at most `limit` after from_position,
    or with before_position the last `limit` before it."""

    def emit(self, event_type, payload=None, **fields):
        fields.setdefault("position", len(self.events) + 1)
        return super().emit(event_type, payload, **fields)

    def read(self, from_position=0, limit=500, before_position=None, **filters):
        found = [e for e in super().read(0, 10**9, **filters)["events"] if e["position"] > from_position]
        if before_position is not None:
            return {"events": [e for e in found if e["position"] < before_position][-limit:]}
        return {"events": found[:limit]}


@pytest.fixture
def events() -> PagedEvents:
    return PagedEvents()


@pytest.fixture
def held(api) -> Iterator[list[int]]:  # noqa: F811
    """How many of the service's pool connections are out at a moment, counted as it takes and gives them back."""
    pool = api.app.state.pool
    taken = pool.connection
    out = [0]

    @contextmanager
    def counted(timeout: float | None = None) -> Iterator[psycopg.Connection]:
        with taken(timeout) as conn:
            out[0] += 1
            try:
                yield conn
            finally:
                out[0] -= 1

    pool.connection = counted
    yield out
    del pool.connection


def _running(api) -> dict:  # noqa: F811
    """A running task that waits for a pick between attempts 1 and 2."""
    task = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    api.post(f"/v1/tasks/{task['id']}/attempts", json={"count": 2}, headers=_as(CALLER_KEY))
    waiting = {"status": "running", "reason_kind": "attempts_to_pick", "reason_facts": {"count": 2, "attempts": [1, 2]}}
    api.post(f"/v1/tasks/{task['id']}/status", json=waiting, headers=_as(SERVICE_KEY))
    return task


def test_pause_resume_and_choose_reach_a_task_while_the_event_service_is_down(api, events):  # noqa: F811
    task = _running(api)

    def down(*args, **filters):
        raise remote.Unreachable("events", "GET /v1/events")

    events.read = down
    url = f"/v1/tasks/{task['id']}/messages"
    for body in ({"when": "pause"}, {"when": "resume"}, {"text": "2", "when": "choose"}):
        sent = api.post(url, json=body, headers=_as(CALLER_KEY))
        assert sent.status_code == 202, (body, sent.text)
    steer = api.post(url, json={"text": "Hi", "when": "next_turn"}, headers=_as(CALLER_KEY))
    assert steer.status_code == 502 and "did not answer" in steer.text


def test_every_events_read_waits_till_the_database_block_has_given_its_connection_back(api, events, held):  # noqa: F811
    task = _running(api)
    events.emit("run_prompt", {"run_id": "r-1", "kind": "task"}, task_id=task["id"], run_id="r-1")
    seen: list[tuple[str, int]] = []
    original = events.read

    def read(*args, **filters):
        seen.append((filters.get("event_type", ""), held[0]))
        return original(*args, **filters)

    events.read = read
    assert api.get("/v1/tasks", params={"limit": 5}, headers=_as(SERVICE_KEY)).status_code == 200
    assert api.get(f"/v1/tasks/{task['id']}", headers=_as(CALLER_KEY)).status_code == 200
    steer = api.post(
        f"/v1/tasks/{task['id']}/messages", json={"text": "Hi", "when": "next_turn"}, headers=_as(CALLER_KEY)
    )
    assert steer.status_code == 202, steer.text
    assert api.get(f"/v1/tasks/{task['id']}/reviews", headers=_as(CALLER_KEY)).status_code == 200
    assert api.get(f"/v1/tasks/{task['id']}/spend", headers=_as(CALLER_KEY)).status_code == 200

    assert len(seen) >= 5
    assert [what for what, out in seen if out] == [], "an events read held a pool connection"


def test_a_tasks_spend_and_review_rounds_count_what_comes_after_the_first_page_of_its_events(api, events):  # noqa: F811
    task = _running(api)
    for n in range(PAGE):
        events.emit("writing_checked", {"kind": "post", "usd_cost": "0"}, task_id=task["id"])
    events.emit("attempt_finished", {"tier": "standard", "spent_usd": "1.25"}, task_id=task["id"], run_id="r-1")
    reviewed = {"round": 1, "verdict": "approve", "reviewer": "a", "head_sha": "abc"}
    events.emit("pull_request_reviewed", reviewed, task_id=task["id"])

    spent = api.get(f"/v1/tasks/{task['id']}/spend", headers=_as(CALLER_KEY)).json()
    assert spent["totals"]["usd"] == "1.25" and spent["totals"]["runs"] == 1
    rounds = api.get(f"/v1/tasks/{task['id']}/reviews", headers=_as(CALLER_KEY)).json()["rounds"]
    assert [r["round"] for r in rounds] == [1]
