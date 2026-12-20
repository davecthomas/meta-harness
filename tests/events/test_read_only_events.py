"""A Muxxy dev reads the events of the goals Muxxy runs on itself, read and live (docs/technical-design.md, "Users";
access_levels.py). A user reads none of them."""

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners, work
from meta_harness.events import service, store
from meta_harness.events.client import new_event
from meta_harness.events.service import create_app

from .test_event_service import AUTH, KEYS, _service_key, migrated  # noqa: F401
import goal_rows

pytestmark = pytest.mark.db


def _for(user: str, role: str) -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {**AUTH, "X-MH-Actor": user, "X-MH-Role": role}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


@pytest.fixture
def system_goal() -> str:
    """A goal Muxxy runs on itself, with no event yet."""
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owners.SYSTEM, label=None, audience=owners.SYSADMIN)


def _post(goal_id: str, run: str, n: int) -> None:
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        event = new_event("debug_ping", "test", {"n": n}, run_id=run, tags={"goal_id": goal_id})
        assert http.post("/v1/events", json={"events": [event]}).status_code == 200


def test_a_muxxy_dev_reads_a_system_goals_events_and_a_user_reads_none(system_goal):
    run = f"run-{uuid.uuid4().hex[:8]}"
    _post(system_goal, run, 1)
    with TestClient(create_app(service_keys=KEYS)) as http:
        dev = http.get(f"/v1/events?goal_id={system_goal}", headers=_for("dev@example.com", "muxxy_dev"))
        assert [e["payload"]["n"] for e in dev.json()["events"]] == [1]
        user = http.get(f"/v1/events?goal_id={system_goal}", headers=_for("ana@example.com", "user"))
        assert user.json()["events"] == []


class Watching:
    """A request whose browser stays for a number of looks at it, then goes."""

    def __init__(self, looks: int) -> None:
        self.looks = looks

    async def is_disconnected(self) -> bool:
        self.looks -= 1
        return self.looks < 0


class NoWait:
    """A commit signal that never waits: each turn of the stream reads again at once."""

    async def wait(self, timeout: float) -> None:
        return None


async def _streamed(goal_id: str, run: str, user: str, role: str) -> list[int]:
    """What the live stream gives the person of an event that commits after they open it."""
    pool = db.pool()
    try:
        app = SimpleNamespace(state=SimpleNamespace(pool=pool, signal=NoWait()))
        with db.connect(autocommit=True) as conn:
            cursor = conn.execute("SELECT coalesce(max(position), 0) FROM events.event").fetchone()[0]
        seen = work.Work.from_request(user, role)
        stream = service._tail(app, Watching(2), {"run_id": run}, cursor, seen)  # type: ignore[arg-type]
        assert await anext(stream) == ": tail open\n\n"
        await asyncio.to_thread(_post, goal_id, run, 2)
        sent = [chunk async for chunk in stream]
    finally:
        pool.close()
    return [json.loads(c.split("data: ", 1)[1])["payload"]["n"] for c in sent if c.startswith("id: ")]


def test_the_live_stream_gives_a_muxxy_dev_a_system_goals_new_events(system_goal):
    run = f"run-{uuid.uuid4().hex[:8]}"
    assert asyncio.run(_streamed(system_goal, run, "dev@example.com", "muxxy_dev")) == [2]
    run = f"run-{uuid.uuid4().hex[:8]}"
    assert asyncio.run(_streamed(system_goal, run, "ana@example.com", "user")) == []


def test_a_system_goals_events_read_under_the_row_rules_follow_the_role(system_goal):
    run = f"run-{uuid.uuid4().hex[:8]}"
    _post(system_goal, run, 3)
    with db.connect(autocommit=True) as conn:
        with work.current().seen_by("dev@example.com", "muxxy_dev").run():
            assert [e["payload"]["n"] for e in store.read(conn, {"run_id": run}, 0, 100)] == [3]
        with work.current().seen_by("ana@example.com").run():
            assert store.read(conn, {"run_id": run}, 0, 100) == []


def test_a_team_goals_events_reach_another_dev_without_those_that_carry_spend(monkeypatch):
    """Spend stays the owner's on a goal the Muxxy devs share: another dev reads its events, less those that carry
    spend (owners.spend_events). Its owner reads both, and so does a sysadmin, who sees what every goal they read
    spent. A Muxxy dev reads a system goal's spend events."""
    from meta_harness.planner import muxxy_devs

    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "davecthomas/meta-harness")
    owner, dev, admin = (f"{role}-{uuid.uuid4().hex[:6]}@example.com" for role in ("owner", "dev", "admin"))
    run = f"run-{uuid.uuid4().hex[:8]}"
    finished = {"attempt": 1, "candidate": "a", "decision": "final", "detail": "done", "spent_usd": "2.50"}
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) VALUES "
            "(%s, 'user', true, 'active', 'test'), (%s, 'user', true, 'active', 'test'), "
            "(%s, 'admin', false, 'active', 'test')",
            (owner, dev, admin),
        )
        team = goal_rows.insert(conn, owner, label=None, repos=["davecthomas/meta-harness"])
        systems = goal_rows.insert(conn, owners.SYSTEM, label=None, audience=owners.SYSADMIN)
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        sent = [
            new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": team}),
            new_event("attempt_finished", "test", finished, schema_version=2, run_id=run, tags={"goal_id": team}),
            new_event("attempt_finished", "test", finished, schema_version=2, run_id=run, tags={"goal_id": systems}),
        ]
        assert http.post("/v1/events", json={"events": sent}).status_code == 200

        def seen(who: str, role: str) -> list[tuple[str, str]]:
            found = http.get(f"/v1/events?run_id={run}", headers=_for(who, role)).json()["events"]
            return sorted((e["event_type"], "team" if e["tags"]["goal_id"] == team else "system") for e in found)

        every = [("attempt_finished", "system"), ("attempt_finished", "team"), ("debug_ping", "team")]
        # The owner is a Muxxy dev too, so a system goal's events reach them as well.
        assert seen(owner, "muxxy_dev") == every
        assert seen(dev, "muxxy_dev") == [("attempt_finished", "system"), ("debug_ping", "team")]
        assert seen(admin, "admin") == every
